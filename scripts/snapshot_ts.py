"""Time-series seat snapshotting for a single theater.

Different intent from `snapshot_upcoming.py`: this script takes MANY
snapshots per screening over time (one per cron tick, typically every
5 min), so you can plot occupancy building up. Writes to a separate
`seat_timeseries` table so it never touches the analytical
`seat_snapshots` table.

Scope: one theater at a time (given as `--theater SLUG`). Each tick,
snapshots every one of that theater's screenings today that:
  - hasn't started yet (or started within the last N min), AND
  - starts within the next M hours

Duplicate-tick protection: UNIQUE(cinema_vista_id, session_id, taken_at)
means re-running within the same second is a no-op.

Cron:
    */5 * * * * cd $HOME/Documents/cinepolis_scrapper && \\
        .venv/bin/python scripts/snapshot_ts.py \\
        --theater cinepolis-oasis-coyoacan-cdmx \\
        >> logs/seat_ts.log 2>&1

Args:
    --theater SLUG          (required)
    --hours-ahead N         default 4  — how far ahead to sample
    --past-min N            default 15 — also sample screenings that started <=N min ago
    --concurrency N         default 5
    --dry-run               list what would be snapshotted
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


def _query_active_screenings(
    db: Database, *, theater_slug: str, past_min: int, hours_ahead: int,
) -> list[sqlite3.Row]:
    """Today's screenings at this theater currently in the sampling horizon."""
    return db.conn.execute(
        """
        SELECT s.session_id, s.cinema_vista_id, s.theater_id, s.movie_id,
               s.show_datetime, s.experience, s.show_time,
               m.title AS movie_title
        FROM showtimes s
        JOIN theaters t ON t.id = s.theater_id
        LEFT JOIN movies m ON m.id = s.movie_id
        WHERE t.external_id = ?
          AND s.show_date = date('now', 'localtime')
          -- SQLite datetime() uses space; Cinepolis stores ISO with 'T'.
          AND REPLACE(s.show_datetime, 'T', ' ') >= datetime('now', 'localtime', ? || ' minutes')
          AND REPLACE(s.show_datetime, 'T', ' ') <  datetime('now', 'localtime', ? || ' minutes')
        ORDER BY s.show_datetime
        """,
        (theater_slug, f"-{past_min}", f"+{hours_ahead * 60}"),
    ).fetchall()


def _summarize_seats(payload: dict) -> tuple[int | None, int | None, str | None]:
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

    inserted = db.insert_seat_timeseries(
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
        return "dup"
    return "ok" if err is None else "err"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--theater", required=True,
                    help="theater slug, e.g. cinepolis-oasis-coyoacan-cdmx")
    ap.add_argument("--hours-ahead", type=int, default=4)
    ap.add_argument("--past-min", type=int, default=15)
    ap.add_argument("--concurrency", type=int, default=5)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    db = Database(str(DB_PATH))
    db.init_schema()

    candidates = _query_active_screenings(
        db, theater_slug=args.theater,
        past_min=args.past_min, hours_ahead=args.hours_ahead,
    )
    now = dt.datetime.now().isoformat(timespec="seconds")
    print(f"[{now}] {len(candidates)} active screenings at {args.theater} "
          f"(window: -{args.past_min}m to +{args.hours_ahead}h)")

    if args.dry_run:
        for c in candidates:
            show_dt = dt.datetime.fromisoformat(c["show_datetime"])
            mins = int((show_dt - dt.datetime.now()).total_seconds() // 60)
            print(f"  {c['show_time']}  {(c['movie_title'] or '?')[:32]:<32}  t{mins:+d}m")
        db.close()
        return 0

    if not candidates:
        db.close()
        return 0

    apikey_store = ApiKeyStore(DB_PATH.parent / "apikey.txt")
    sem = asyncio.Semaphore(args.concurrency)

    async with ApiClient(apikey_store) as api:
        async def bound(row):
            async with sem:
                return await _snapshot_one(api, db, row)

        results = await asyncio.gather(*(bound(r) for r in candidates))

    ok = sum(1 for r in results if r == "ok")
    err = sum(1 for r in results if r == "err")
    dup = sum(1 for r in results if r == "dup")
    print(f"[{dt.datetime.now().isoformat(timespec='seconds')}] "
          f"done: ok={ok} err={err} dup={dup}")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
