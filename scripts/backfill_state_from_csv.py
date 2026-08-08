"""One-shot: populate theaters.state and theaters.address from theaters.csv.

`theaters.state` is NULL for every row in the live database, because
discovery only ever learns city/lat/lng from Cinepolis. The states were
derived once by reverse-geocoding and exported to `theaters.csv`, but were
never written back into this database file.

This reads that CSV and writes the values straight in. It is NOT the same as
`scripts/backfill_state.py`, which re-derives them through Nominatim at 1
request/second (~9 minutes for 500 theaters). Use this one unless the CSV
itself is stale.

Safe to re-run: pure UPDATE keyed on external_id, no inserts. The values
survive future scrapes because `Database.upsert_theater` merges state and
address with `COALESCE(excluded.state, state)`.

Usage:
    uv run python scripts/backfill_state_from_csv.py
    uv run python scripts/backfill_state_from_csv.py --dry-run

Args:
    --csv PATH   default: ./theaters.csv
    --db PATH    default: ./data/cinepolis.db
    --dry-run    report what would change, write nothing
"""
from __future__ import annotations
import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from cinepolis_scraper.db import Database  # noqa: E402

DB_PATH = _ROOT / "data" / "cinepolis.db"
CSV_PATH = _ROOT / "theaters.csv"


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    missing = {"external_id", "state", "address"} - set(rows[0] if rows else {})
    if missing:
        raise SystemExit(f"{path} is missing required columns: {sorted(missing)}")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(prog="backfill-state-from-csv")
    parser.add_argument("--csv", default=str(CSV_PATH), help="source CSV (default ./theaters.csv)")
    parser.add_argument("--db", default=str(DB_PATH), help="target SQLite file")
    parser.add_argument(
        "--dry-run", action="store_true", help="report what would change, write nothing"
    )
    args = parser.parse_args()

    csv_path = Path(args.csv)
    if not csv_path.exists():
        print(f"error: {csv_path} not found", file=sys.stderr)
        return 1

    rows = _read_csv(csv_path)
    print(f"read {len(rows)} rows from {csv_path}")

    db = Database(args.db)
    try:
        known = {r["external_id"] for r in db.conn.execute("SELECT external_id FROM theaters")}

        matched, unmatched, blank = 0, [], 0
        by_state: Counter[str] = Counter()
        for row in rows:
            ext = (row["external_id"] or "").strip()
            state = (row["state"] or "").strip() or None
            address = (row["address"] or "").strip() or None
            if state is None:
                blank += 1
                continue
            if ext not in known:
                unmatched.append(ext)
                continue
            matched += 1
            by_state[state] += 1
            if not args.dry_run:
                db.conn.execute(
                    "UPDATE theaters SET state = ?, address = ? WHERE external_id = ?",
                    (state, address, ext),
                )
        if not args.dry_run:
            db.conn.commit()

        still_null = db.conn.execute(
            "SELECT COUNT(*) FROM theaters WHERE state IS NULL"
        ).fetchone()[0]

        verb = "would update" if args.dry_run else "updated"
        print(f"{verb} {matched} theaters across {len(by_state)} states")
        if blank:
            print(f"  {blank} CSV rows had no state and were skipped")
        if unmatched:
            print(f"  {len(unmatched)} CSV external_ids not in the database: {unmatched[:5]}")
        print(f"  theaters still without a state: {still_null}")

        print("\nper state:")
        for state, n in by_state.most_common():
            print(f"  {n:>4}  {state}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
