"""One-shot seat-availability snapshot for a set of screenings.

MVP: reads (session_id, cinema_vista_id) rows from the DB for a theater +
date + minimum time filter, calls the Seats API for each, prints a
table showing per-screening occupancy right now. No DB writes.

Usage:
    uv run python scripts/snapshot_seats.py \\
        --theater cinepolis-oasis-coyoacan-cdmx \\
        --min-time 19:00 \\
        [--date YYYY-MM-DD]  # defaults to today
"""
from __future__ import annotations
import argparse
import asyncio
import datetime as dt
import sqlite3
import sys
from collections import Counter
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from cinepolis_scraper.api import ApiClient  # noqa: E402
from cinepolis_scraper.apikey import ApiKeyStore  # noqa: E402

DB_PATH = _ROOT / "data" / "cinepolis.db"


def _bookable_and_sold(payload: dict) -> tuple[int, int, dict]:
    """Return (bookable_total, sold, per-area breakdown) for one screening."""
    seats = (payload.get("data") or {}).get("seats") or {}
    areas = (seats.get("seatLayoutData") or {}).get("areas") or []
    total_bookable = 0
    total_sold = 0
    per_area: dict[str, Counter] = {}
    for a in areas:
        c: Counter[str] = Counter()
        for row in a.get("rows") or []:
            for s in row.get("seats") or []:
                c[s.get("status")] += 1
        per_area[a.get("description") or "?"] = c
        # "Special" = walkway/spacing; "Companion" = accessibility paired
        # seat that comes free with a paid one. Treat Sold + Empty +
        # Companion as the real per-butt inventory.
        bookable = c["Empty"] + c["Sold"] + c["Companion"]
        total_bookable += bookable
        total_sold += c["Sold"]
    return total_bookable, total_sold, per_area


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--theater", default="cinepolis-oasis-coyoacan-cdmx")
    ap.add_argument("--min-time", default="19:00", help="HH:MM local time")
    ap.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    args = ap.parse_args()
    show_date = args.date or dt.date.today().isoformat()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT s.session_id, s.cinema_vista_id, s.show_time, s.format,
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
        return 1

    print(f"# seat snapshot: {args.theater}  {show_date}  ≥ {args.min_time}")
    print(f"# taken at: {dt.datetime.now().isoformat(timespec='seconds')}")
    print(f"# {len(rows)} screenings")
    print()

    apikey_store = ApiKeyStore(DB_PATH.parent / "apikey.txt")
    now_hm = dt.datetime.now().strftime("%H:%M")

    header = f"{'time':<6} {'movie':<24} {'fmt':<5} {'lang':<4} {'scr':<4} " \
             f"{'exp':<8} {'sold':>5}/{'seats':<5} {'occ':>6}  {'ttL':>6}"
    print(header)
    print("-" * len(header))

    async with ApiClient(apikey_store) as api:
        # Sequential so we're gentle on the API for the MVP.
        for r in rows:
            experience = r["experience"] or "TRADICIONAL"
            try:
                payload = await api.fetch_seats(
                    cinema_vista_id=r["cinema_vista_id"],
                    session_id=r["session_id"],
                    experience=experience,
                )
                bookable, sold, _ = _bookable_and_sold(payload)
                pct = f"{100 * sold / bookable:5.1f}%" if bookable else "  n/a"
                # minutes until showtime
                sh_h, sh_m = int(r["show_time"][:2]), int(r["show_time"][3:5])
                now = dt.datetime.now()
                show_dt = now.replace(hour=sh_h, minute=sh_m, second=0, microsecond=0)
                mins = int((show_dt - now).total_seconds() // 60)
                ttl = f"{mins:>4}m"
            except Exception as e:  # noqa: BLE001
                bookable, sold, pct, ttl = 0, 0, "  err", "     "
                print(f"# error on {r['session_id']}: {e}")
                continue

            print(
                f"{r['show_time']:<6} "
                f"{(r['title'] or '')[:24]:<24} "
                f"{(r['format'] or '')[:5]:<5} "
                f"{(r['language'] or '')[:4]:<4} "
                f"{(r['screen'] or '')[:4]:<4} "
                f"{(experience or '-')[:8]:<8} "
                f"{sold:>5}/{bookable:<5} {pct:>6}  {ttl:>6}"
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
