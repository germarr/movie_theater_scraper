"""Cron target: snapshot seats for screenings starting soon.

For each screening in the target city that is starting within a small
window ahead (or just started), if we haven't snapshotted it yet, call
the Seats API and write one row into `seat_snapshots`.

Designed to be run every 5 minutes via cron during operating hours.
Idempotent — safe to re-run any time. The seat_snapshots table's
PRIMARY KEY (cinema_vista_id, session_id) means each screening is
snapshotted at most once ever.

Usage (via cron):
    */5 10-23 * * * cd $HOME/Documents/cinepolis_scrapper && \\
        .venv/bin/python scripts/snapshot_upcoming.py \\
        >> logs/snapshot_seats.log 2>&1

Args:
    --city CITY_NAME    default: CDMX
    --window-past-min N default: 5  (also snapshot screenings that started up to N min ago)
    --window-ahead-min N default: 10 (screenings starting up to N min from now)
    --concurrency N     default: 5
    --dry-run           print what would be snapshotted, don't call API
"""
from __future__ import annotations
import argparse
import asyncio
import datetime as dt
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from theater_scraper.chains.cinepolis.api import ApiClient  # noqa: E402
from theater_scraper.chains.cinepolis.apikey import ApiKeyStore  # noqa: E402
from theater_scraper.db import Database  # noqa: E402

DB_PATH = _ROOT / "data" / "cinepolis.db"


def _query_candidates(
    db: Database, *, city: str, theater: str | None, past_min: int, ahead_min: int,
) -> list[sqlite3.Row]:
    """Screenings starting between now-past_min and now+ahead_min, not yet
    snapshotted. Scoped to one theater (by slug) if `theater` is given,
    otherwise to a whole city."""
    if theater is not None:
        scope_clause = "t.external_id = ?"
        scope_val = theater
    else:
        scope_clause = "t.city = ?"
        scope_val = city
    return db.conn.execute(
        f"""
        SELECT s.session_id, s.cinema_vista_id, s.theater_id, s.movie_id,
               s.show_datetime, s.experience, s.show_time,
               t.name AS theater_name, m.title AS movie_title
        FROM showtimes s
        JOIN theaters t ON t.id = s.theater_id
        LEFT JOIN movies m ON m.id = s.movie_id
        LEFT JOIN seat_snapshots ss
            ON ss.cinema_vista_id = s.cinema_vista_id
           AND ss.session_id = s.session_id
        WHERE {scope_clause}
          AND ss.session_id IS NULL
          -- Cinepolis emits ISO 8601 with 'T'; SQLite's datetime() uses a
          -- space. Normalize on the fly to keep string comparison honest.
          AND REPLACE(s.show_datetime, 'T', ' ') >= datetime('now', 'localtime', ? || ' minutes')
          AND REPLACE(s.show_datetime, 'T', ' ') <  datetime('now', 'localtime', ? || ' minutes')
        ORDER BY s.show_datetime
        """,
        (scope_val, f"-{past_min}", f"+{ahead_min}"),
    ).fetchall()


def _summarize_seats(payload: dict) -> tuple[int | None, int | None, str | None]:
    """Return (sold, total, by_area_json). None values mean no data."""
    seats = (payload.get("data") or {}).get("seats") or {}
    areas = (seats.get("seatLayoutData") or {}).get("areas") or []
    if not areas:
        return None, None, None
    total_bookable = 0
    total_sold = 0
    per_area: dict[str, dict[str, int]] = {}
    for a in areas:
        c: Counter[str] = Counter()
        for row in a.get("rows") or []:
            for s in row.get("seats") or []:
                c[s.get("status")] += 1
        per_area[a.get("description") or "?"] = dict(c)
        total_bookable += c["Empty"] + c["Sold"] + c["Companion"]
        total_sold += c["Sold"]
    return total_sold, total_bookable, json.dumps(per_area, ensure_ascii=False)


async def _snapshot_one(api: ApiClient, db: Database, row: sqlite3.Row) -> str:
    """Snapshot one screening; write to DB. Returns 'ok', 'err', or 'skip'."""
    taken_at = dt.datetime.now().isoformat(timespec="seconds")
    show_dt = dt.datetime.fromisoformat(row["show_datetime"])
    now = dt.datetime.now()
    minutes_before = int((show_dt - now).total_seconds() // 60)
    experience = row["experience"] or "TRADICIONAL"

    try:
        payload = await api.fetch_seats(
            cinema_vista_id=row["cinema_vista_id"],
            session_id=row["session_id"],
            experience=experience,
        )
        sold, total, by_area = _summarize_seats(payload)
        err = None if total is not None else "empty layout"
    except Exception as e:  # noqa: BLE001
        sold, total, by_area = None, None, None
        err = str(e)[:200]

    inserted = db.insert_seat_snapshot(
        cinema_vista_id=row["cinema_vista_id"],
        session_id=row["session_id"],
        theater_id=row["theater_id"],
        movie_id=row["movie_id"],
        show_datetime=row["show_datetime"],
        taken_at=taken_at,
        minutes_before=minutes_before,
        sold=sold,
        total_seats=total,
        by_area_json=by_area,
        error=err,
    )
    if not inserted:
        return "skip"
    return "ok" if err is None else "err"


async def _run_batched(
    api: ApiClient, db: Database, candidates: list[sqlite3.Row], *,
    concurrency: int, recycle_after: int, batch_sleep: float,
) -> list[str]:
    """Snapshot every candidate, recycling the HTTP session the same way the
    CLI scraper does: split the work into micro-batches sized to the recycle
    budget, run each concurrently, then recycle *between* batches — only when
    no request is in flight, so N concurrent workers never rip the session out
    from under each other. Optionally sleep `batch_sleep`s between batches.
    """
    sem = asyncio.Semaphore(concurrency)

    async def bound(row: sqlite3.Row) -> str:
        async with sem:
            return await _snapshot_one(api, db, row)

    micro = recycle_after if recycle_after > 0 else len(candidates) or 1
    batches = [candidates[i:i + micro] for i in range(0, len(candidates), micro)]
    results: list[str] = []
    for k, batch in enumerate(batches, 1):
        results.extend(await asyncio.gather(*(bound(r) for r in batch)))
        if k < len(batches):
            if await api.maybe_recycle_session():
                print("↻ recycled HTTP session (budget refreshed)")
            if batch_sleep > 0:
                await asyncio.sleep(batch_sleep)
    return results


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", default="CDMX")
    ap.add_argument("--theater", default=None,
                    help="theater slug (e.g. cinepolis-perisur-cdmx); "
                         "overrides --city when set")
    ap.add_argument("--window-past-min", type=int, default=5)
    ap.add_argument("--window-ahead-min", type=int, default=10)
    ap.add_argument("--concurrency", type=int, default=5)
    ap.add_argument("--recycle-after", type=int, default=140,
                    help="restart the HTTP session after this many API calls "
                         "(0 disables); mirrors the CLI scraper's session budget")
    ap.add_argument("--batch-sleep", type=float, default=0.0,
                    help="seconds to pause between micro-batches (default 0; "
                         "snapshots are time-sensitive so we don't pause by default)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    db = Database(str(DB_PATH))
    db.init_schema()

    candidates = _query_candidates(
        db, city=args.city, theater=args.theater,
        past_min=args.window_past_min, ahead_min=args.window_ahead_min,
    )
    scope = args.theater if args.theater else args.city
    now = dt.datetime.now().isoformat(timespec="seconds")
    print(f"[{now}] {len(candidates)} candidate screenings in {scope} "
          f"(window: -{args.window_past_min}m to +{args.window_ahead_min}m)")

    if args.dry_run:
        for c in candidates:
            show_dt = dt.datetime.fromisoformat(c["show_datetime"])
            mins = int((show_dt - dt.datetime.now()).total_seconds() // 60)
            print(f"  {c['show_time']}  {c['theater_name']:<32}  "
                  f"{(c['movie_title'] or '?')[:24]:<24}  t{mins:+d}m")
        db.close()
        return 0

    if not candidates:
        db.close()
        return 0

    apikey_store = ApiKeyStore(DB_PATH.parent / "apikey.txt")

    async with ApiClient(
        apikey_store, recycle_session_after=args.recycle_after,
    ) as api:
        results = await _run_batched(
            api, db, candidates,
            concurrency=args.concurrency,
            recycle_after=args.recycle_after,
            batch_sleep=args.batch_sleep,
        )

    ok = sum(1 for r in results if r == "ok")
    err = sum(1 for r in results if r == "err")
    skip = sum(1 for r in results if r == "skip")
    print(f"[{dt.datetime.now().isoformat(timespec='seconds')}] "
          f"done: ok={ok} err={err} skip={skip}")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
