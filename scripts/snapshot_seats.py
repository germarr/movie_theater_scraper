"""One-shot seat-availability snapshot for a set of screenings.

Reads (session_id, cinema_vista_id) rows from the DB for a theater +
date + minimum time filter, calls the Seats API for each, prints a
table showing per-screening occupancy right now, AND persists each
reading to the `seat_manual_snapshots` table.

Unlike snapshot_upcoming.py (one row per screening, ever) this
accumulates history: re-run it whenever you like and each run appends a
fresh row per screening — same append-history shape as seat_timeseries,
but driven manually. Same-second reruns are de-duped by the table's
UNIQUE(cinema_vista_id, session_id, taken_at) constraint.

Requests are batched with HTTP-session recycling, mirroring the CLI
scraper: the session is restarted every `--recycle-after` calls so we
stay under Cloudflare's per-connection request budget.

Usage:
    uv run python scripts/snapshot_seats.py \\
        --theater cinepolis-oasis-coyoacan-cdmx \\
        --min-time 19:00 \\
        [--date YYYY-MM-DD]  # defaults to today
        [--dry-run]          # list matches, no API calls, no writes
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


def _summarize_seats(payload: dict) -> tuple[int | None, int | None, str | None]:
    """Return (sold, bookable_total, by_area_json). None values mean no data.

    "Special" = walkway/spacing; "Companion" = accessibility paired seat
    that comes free with a paid one. Treat Sold + Empty + Companion as the
    real per-butt inventory.
    """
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


async def _snapshot_one(api: ApiClient, db: Database, row: sqlite3.Row) -> dict:
    """Fetch seats for one screening, store a row, return display fields."""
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

    stored = db.insert_seat_manual_snapshot(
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
    return {
        "row": row, "sold": sold, "total": total,
        "minutes_before": minutes_before, "experience": experience,
        "err": err, "stored": stored,
    }


async def _run_batched(
    api: ApiClient, db: Database, candidates: list[sqlite3.Row], *,
    concurrency: int, recycle_after: int, batch_sleep: float,
) -> list[dict]:
    """Snapshot every candidate, recycling the HTTP session the same way the
    CLI scraper does: split the work into micro-batches sized to the recycle
    budget, run each concurrently, then recycle *between* batches — only when
    no request is in flight, so N concurrent workers never rip the session out
    from under each other. Results stay in the input (show_time) order.
    """
    sem = asyncio.Semaphore(concurrency)

    async def bound(row: sqlite3.Row) -> dict:
        async with sem:
            return await _snapshot_one(api, db, row)

    micro = recycle_after if recycle_after > 0 else len(candidates) or 1
    batches = [candidates[i:i + micro] for i in range(0, len(candidates), micro)]
    results: list[dict] = []
    for k, batch in enumerate(batches, 1):
        results.extend(await asyncio.gather(*(bound(r) for r in batch)))
        if k < len(batches):
            if await api.maybe_recycle_session():
                print("↻ recycled HTTP session (budget refreshed)")
            if batch_sleep > 0:
                await asyncio.sleep(batch_sleep)
    return results


def _print_table(results: list[dict]) -> None:
    header = f"{'time':<6} {'movie':<24} {'fmt':<5} {'lang':<4} {'scr':<4} " \
             f"{'exp':<8} {'sold':>5}/{'seats':<5} {'occ':>6}  {'ttL':>6}"
    print(header)
    print("-" * len(header))
    for res in results:
        r = res["row"]
        sold, total, err = res["sold"], res["total"], res["err"]
        if err is not None:
            pct = "  err"
        elif total:
            pct = f"{100 * sold / total:5.1f}%"
        else:
            pct = "  n/a"
        sold_s = str(sold) if sold is not None else "-"
        total_s = str(total) if total is not None else "-"
        ttl = f"{res['minutes_before']:>4}m"
        print(
            f"{r['show_time']:<6} "
            f"{(r['title'] or '')[:24]:<24} "
            f"{(r['format'] or '')[:5]:<5} "
            f"{(r['language'] or '')[:4]:<4} "
            f"{(r['screen'] or '')[:4]:<4} "
            f"{(res['experience'] or '-')[:8]:<8} "
            f"{sold_s:>5}/{total_s:<5} {pct:>6}  {ttl:>6}"
        )
        if err is not None:
            print(f"# error on {r['session_id']}: {err}")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--theater", default="cinepolis-oasis-coyoacan-cdmx")
    ap.add_argument("--min-time", default="19:00", help="HH:MM local time")
    ap.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    ap.add_argument("--concurrency", type=int, default=5)
    ap.add_argument("--recycle-after", type=int, default=140,
                    help="restart the HTTP session after this many API calls "
                         "(0 disables); mirrors the CLI scraper's session budget")
    ap.add_argument("--batch-sleep", type=float, default=0.0,
                    help="seconds to pause between micro-batches (default 0)")
    ap.add_argument("--dry-run", action="store_true",
                    help="list matching screenings; no API calls, no DB writes")
    args = ap.parse_args()
    show_date = args.date or dt.date.today().isoformat()

    db = Database(str(DB_PATH))
    db.init_schema()

    rows = db.conn.execute(
        """
        SELECT s.session_id, s.cinema_vista_id, s.theater_id, s.movie_id,
               s.show_date, s.show_time, s.show_datetime, s.format,
               s.language, s.screen, s.experience, m.title
        FROM showtimes s
        JOIN theaters t ON t.id = s.theater_id
        JOIN movies m ON m.id = s.movie_id
        WHERE t.external_id = ?
          AND s.show_date = ?
          AND s.show_time >= ?
        ORDER BY s.show_time, s.screen
        """,
        (args.theater, show_date, args.min_time),
    ).fetchall()

    if not rows:
        print(f"no screenings match theater={args.theater!r} "
              f"date={show_date} min_time={args.min_time!r}")
        db.close()
        return 1

    print(f"# seat snapshot: {args.theater}  {show_date}  ≥ {args.min_time}")
    print(f"# taken at: {dt.datetime.now().isoformat(timespec='seconds')}")
    print(f"# {len(rows)} screenings")
    print()

    if args.dry_run:
        for r in rows:
            print(f"  {r['show_time']}  {(r['title'] or '?')[:32]:<32}  "
                  f"{(r['format'] or ''):<5} {(r['experience'] or '-')}")
        db.close()
        return 0

    apikey_store = ApiKeyStore(DB_PATH.parent / "apikey.txt")
    async with ApiClient(
        apikey_store, recycle_session_after=args.recycle_after,
    ) as api:
        results = await _run_batched(
            api, db, list(rows),
            concurrency=args.concurrency,
            recycle_after=args.recycle_after,
            batch_sleep=args.batch_sleep,
        )

    _print_table(results)

    stored = sum(1 for r in results if r["stored"])
    dup = sum(1 for r in results if not r["stored"])
    err = sum(1 for r in results if r["err"] is not None)
    print()
    print(f"# stored {stored} new row(s) in seat_manual_snapshots "
          f"(dup={dup}, err={err})")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
