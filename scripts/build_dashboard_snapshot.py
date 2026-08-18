"""Cron target: precompute the dashboard aggregates into a JSON snapshot.

The web app serves this file and never opens the database. Pure read plus
one atomic write; takes a couple of seconds and is safe to re-run.

Two sources supported:

  --source sqlite   (default when unset)
      Reads the Pi's local `data/cinepolis.db`. What the Pi's cron has
      always used. Untouched by this rewrite.

  --source postgres
      Reads the Azure mirror. What the VM uses. Requires .env with the
      standard PG* vars (see .env.example) or CINEPOLIS_PG_DSN.

The output path defaults to the templated per-chain file
(`data/dashboard_snapshot_{chain}.json`) unless --out overrides it.
For deploy safety, the Pi's ancient bare `data/dashboard_snapshot.json`
default is still honoured by the Config -- it only matters if you're
still running the pre-chain-toggle FastAPI, which the plan retires in
Task 18.

Usage (via cron, after the 10:00 scrape or the 11:00 mirror sync):

  # Pi (SQLite, Cinépolis-only historical default):
  45 10 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py

  # VM (Postgres, both chains):
  15 11 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py \\
      --chain cinepolis --source postgres
  16 11 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py \\
      --chain cinemex   --source postgres

Args:
    --chain {cinepolis,cinemex}  which chain to summarise (default cinepolis)
    --source {sqlite,postgres}   where to read from (default: Config's value)
    --date YYYY-MM-DD            day to summarise (default: today, local time)
    --out PATH                   default: cfg.snapshot_path_for(chain)
    --db PATH                    sqlite path (ignored when --source postgres)
    --top N                      rows in the state/theater tables (default: 10)
    --stdout                     print the JSON instead of writing it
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

from theater_scraper.config import Config  # noqa: E402
from theater_scraper.dashboard.build import build_snapshot  # noqa: E402


def _open_source(source: str, db_path: str):
    """Return (db_handle, source_module, close_fn) for the chosen backend."""
    if source == "sqlite":
        from theater_scraper.dashboard import queries
        from theater_scraper.db import Database
        db = Database(db_path)
        return db, queries, db.close

    if source == "postgres":
        from theater_scraper.dashboard import queries_pg
        from theater_scraper.pg import connect, load_dotenv
        load_dotenv()
        conn = connect(autocommit=True)
        return conn, queries_pg, conn.close

    raise SystemExit(
        f"unknown --source {source!r}; expected 'sqlite' or 'postgres'"
    )


def main() -> int:
    cfg = Config.from_env()
    parser = argparse.ArgumentParser(prog="build-dashboard-snapshot")
    parser.add_argument("--chain", choices=("cinepolis", "cinemex"),
                        default="cinepolis")
    parser.add_argument("--source", choices=("sqlite", "postgres"),
                        default=cfg.dashboard_source,
                        help="default: CINEPOLIS_DASHBOARD_SOURCE or 'sqlite'")
    parser.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    parser.add_argument("--out", default=None,
                        help="default: cfg.snapshot_path_for(chain)")
    parser.add_argument("--db", default=cfg.db_path,
                        help="sqlite path; ignored when --source postgres")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--stdout", action="store_true", help="print instead of writing")
    args = parser.parse_args()

    show_date = args.date or dt.date.today().isoformat()

    db, source, close = _open_source(args.source, args.db)
    try:
        snapshot = build_snapshot(
            db, show_date=show_date, chain=args.chain, cfg=cfg,
            source=source, top_n=args.top,
        )
    finally:
        close()

    payload = json.dumps(snapshot, ensure_ascii=False, indent=2)

    if args.stdout:
        print(payload)
        return 0

    out = Path(args.out or cfg.snapshot_path_for(args.chain))
    out.parent.mkdir(parents=True, exist_ok=True)
    # Write-then-rename: the web app polls this file's mtime while we work,
    # and a same-filesystem replace is atomic, so it can never read a
    # partial file.
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, out)

    head = snapshot["headline"]
    print(
        f"wrote {out} for {args.chain} on {show_date} (source={args.source}): "
        f"{head['movies']['value']} movies, "
        f"{head['screenings']['value']} screenings, "
        f"{head['theaters']['value']} theaters, "
        f"{head['auditoriums']['value']} auditoriums"
    )
    base = head["screenings"]["baseline"]
    if base.get("median") is not None and base.get("delta_pct") is not None:
        print(
            f"  screenings vs median of {base['samples']} complete days "
            f"({base['median']}): {base['delta_pct']:+}% -> {base['verdict']}"
        )
    if base.get("excluded_days"):
        print(f"  excluded from baseline (scraped too late): {base['excluded_days']}")
    mv = snapshot.get("movies")
    if mv:
        top = mv["films"][0] if mv["films"] else None
        rot = mv.get("rotation")
        soon = mv.get("coming_soon", {}).get("rows", []) if mv.get("coming_soon") else []
        departed = mv.get("departed", []) if "departed" in mv else []
        parts = []
        if rot:
            parts.append(f"{rot['new_count']} estrenos since the {rot['date']} rotation")
        if departed:
            parts.append(f"{len(departed)} departed")
        if soon:
            parts.append(f"{len(soon)} coming")
        if top:
            parts.append(f"top film {top['title']} at {top['pct']}%")
        if parts:
            print("  " + "; ".join(parts))
        missing = sum(1 for f in mv["films"] if not f["poster_url"])
        if missing:
            print(f"  warning: {missing} films have no poster")
    unmapped = snapshot["tables"]["states"]["unmapped_screenings"]
    if unmapped:
        print(f"  warning: {unmapped} screenings at theaters with no state")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
