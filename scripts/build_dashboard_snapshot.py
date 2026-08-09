"""Cron target: precompute the dashboard aggregates into a JSON snapshot.

The web app serves this file and never opens the database. Pure read plus one
atomic write; takes a couple of seconds and is safe to re-run at any time.

Usage (via cron, after the 10:00 scrape has finished):
    45 10 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py \\
        >> logs/dashboard_snapshot.log 2>&1

Args:
    --date YYYY-MM-DD  day to summarise (default: today, local time)
    --out PATH         default: ./data/dashboard_snapshot.json
    --db PATH          default: ./data/cinepolis.db
    --top N            rows in the state/theater tables (default: 10)
    --stdout           print the JSON instead of writing it
"""
from __future__ import annotations
import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from cinepolis_scraper.config import Config  # noqa: E402
from cinepolis_scraper.dashboard.build import build_snapshot  # noqa: E402
from cinepolis_scraper.db import Database  # noqa: E402


def main() -> int:
    cfg = Config.from_env()
    parser = argparse.ArgumentParser(prog="build-dashboard-snapshot")
    parser.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    parser.add_argument("--out", default=cfg.snapshot_path)
    parser.add_argument("--db", default=cfg.db_path)
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--stdout", action="store_true", help="print instead of writing")
    args = parser.parse_args()

    show_date = args.date or dt.date.today().isoformat()

    db = Database(args.db)
    try:
        snapshot = build_snapshot(db, show_date=show_date, cfg=cfg, top_n=args.top)
    finally:
        db.close()

    payload = json.dumps(snapshot, ensure_ascii=False, indent=2)

    if args.stdout:
        print(payload)
        return 0

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Write-then-rename: the web app polls this file's mtime while we work, and
    # a same-filesystem replace is atomic, so it can never read a partial file.
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, out)

    head = snapshot["headline"]
    print(
        f"wrote {out} for {show_date}: "
        f"{head['movies']['value']} movies, "
        f"{head['screenings']['value']} screenings, "
        f"{head['theaters']['value']} theaters, "
        f"{head['auditoriums']['value']} auditoriums"
    )
    base = head["screenings"]["baseline"]
    print(
        f"  screenings vs median of {base['samples']} complete days "
        f"({base['median']}): {base['delta_pct']:+}% -> {base['verdict']}"
    )
    if base["excluded_days"]:
        print(f"  excluded from baseline (scraped too late): {base['excluded_days']}")
    mv = snapshot.get("movies")
    if mv:
        top = mv["films"][0] if mv["films"] else None
        print(
            f"  {mv['rotation']['new_count']} estrenos since the {mv['rotation']['date']} "
            f"rotation, {len(mv['departed'])} departed, "
            f"{len(mv['coming_soon']['rows'])} coming"
            + (f"; top film {top['title']} at {top['pct']}%" if top else "")
        )
        missing = sum(1 for f in mv["films"] if not f["poster_url"])
        if missing:
            print(f"  warning: {missing} films have no poster "
                  f"(run scripts/backfill_movie_media.py)")
    unmapped = snapshot["tables"]["states"]["unmapped_screenings"]
    if unmapped:
        print(f"  warning: {unmapped} screenings at theaters with no state")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
