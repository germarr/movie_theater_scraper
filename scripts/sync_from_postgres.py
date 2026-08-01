#!/usr/bin/env python3
"""Rebuild `data/cinepolis.db` from the Postgres mirror (`movies_prod`).

The scraper's normal system of record is SQLite — every write path in
`cli.py` / `scripts/snapshot_*.py` targets it, and `scripts/sync_postgres.py`
pushes those rows into Postgres out-of-band. This is the inverse: it treats
Postgres as the source of truth and rebuilds the SQLite file from it, so
you get an SQLite copy that reflects whatever the mirror currently holds
(including the showings/showtimes history that SQLite's sliding window has
already dropped).

Approach: create a fresh `<db>.new` next to the target, initialise the same
schema (`cinepolis_scraper.db.SCHEMA`), stream every table across, then
atomically swap. The previous file is kept as `<db>.bak` so `mv` reverts.
If anything fails before the swap the live database is untouched.

    uv run python scripts/sync_from_postgres.py
    uv run python scripts/sync_from_postgres.py --db data/cinepolis.db
    uv run python scripts/sync_from_postgres.py --dry-run     # build, don't swap
    uv run python scripts/sync_from_postgres.py --no-backup   # don't keep .bak

Id semantics: `theaters`, `movies`, `scrape_runs` carry their ids across
(they're the same on both sides). `showings`, `showtimes`, `seat_timeseries`
and `seat_manual_snapshots` use identity ids in Postgres — those are not
copied and SQLite renumbers them on load. Nothing references those ids
outside their own tables, so the renumber is invisible.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cinepolis_scraper.db import SCHEMA  # noqa: E402
from cinepolis_scraper.pg import (  # noqa: E402
    MissingCredentials,
    conninfo_from_env,
    load_dotenv,
)
from scripts.sync_postgres import TABLES  # noqa: E402

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "cinepolis.db"

# Rows per Postgres fetch / SQLite executemany batch. 5k keeps memory small
# on the biggest table (showtimes ~200k) while amortising the round-trips.
BATCH = 5000


def to_sqlite(pg_type: str, value):
    """Serialise a Postgres value to the exact TEXT form the scraper writes.

    Matching the scraper's on-disk shape matters because downstream readers
    (notebooks, --skip-fresh queries, etc.) do string comparisons on these
    columns. `time` in particular is stored as `HH:MM` in SQLite even though
    Python's `time.isoformat()` would give `HH:MM:00`.
    """
    if value is None:
        return None
    if pg_type == "date":
        return value.isoformat()
    if pg_type == "time":
        return value.strftime("%H:%M")
    if pg_type == "timestamp":  # naive: show_datetime, taken_at
        return value.replace(microsecond=0).isoformat()
    if pg_type == "timestamptz":  # aware: scraped_at, started_at, last_scrape_at
        return value.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    if pg_type == "jsonb":
        # by_area_json lands as parsed dict/list from psycopg; re-serialise
        # with default separators (", ", ": ") so it matches what the
        # scraper's own writer emits.
        return json.dumps(value, ensure_ascii=False)
    return value


def copy_table(pg_conn, sqlite_conn, table) -> int:
    cols = table.col_names
    col_list = ", ".join(cols)
    types = [t for _, t in table.columns]
    placeholders = ", ".join("?" for _ in cols)
    insert_sql = f"INSERT INTO {table.name} ({col_list}) VALUES ({placeholders})"

    with pg_conn.cursor() as cur:
        cur.execute(f"SELECT {col_list} FROM {table.name}")
        total = 0
        while True:
            rows = cur.fetchmany(BATCH)
            if not rows:
                break
            batch = [
                tuple(to_sqlite(pt, v) for pt, v in zip(types, row))
                for row in rows
            ]
            sqlite_conn.executemany(insert_sql, batch)
            total += len(rows)
    return total


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="sync_from_postgres",
        description="Rebuild data/cinepolis.db from the Postgres mirror.",
    )
    ap.add_argument(
        "--db",
        default=os.environ.get("CINEPOLIS_DB_PATH", str(DEFAULT_DB_PATH)),
        help="destination SQLite path (default: data/cinepolis.db)",
    )
    ap.add_argument("--env", default=".env", help="dotenv file with PG credentials")
    ap.add_argument(
        "--dry-run", action="store_true",
        help="build the fresh file but don't swap it in",
    )
    ap.add_argument(
        "--no-backup", action="store_true",
        help="don't keep the previous file as <db>.bak",
    )
    args = ap.parse_args()

    load_dotenv(args.env)

    try:
        conninfo_from_env()
    except MissingCredentials as e:
        print(str(e), file=sys.stderr)
        return 1

    try:
        import psycopg
    except ModuleNotFoundError:
        print("psycopg is not installed. Run: uv sync", file=sys.stderr)
        return 1

    target = Path(args.db).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".new")
    if tmp.exists():
        tmp.unlink()

    started = time.monotonic()
    sqlite_conn = sqlite3.connect(str(tmp))
    try:
        # FK enforcement stays off during the load — we insert in FK-safe
        # order (theaters/movies/scrape_runs before their referrers) so a
        # per-row check would just be overhead. `foreign_key_check` after
        # the load catches anything the source itself got wrong.
        sqlite_conn.executescript(SCHEMA)

        with psycopg.connect(conninfo_from_env()) as pg_conn:
            sqlite_conn.execute("BEGIN")
            totals = 0
            for t in TABLES:
                t0 = time.monotonic()
                n = copy_table(pg_conn, sqlite_conn, t)
                totals += n
                print(f"{t.name:<24} {n:>10,} rows ({time.monotonic() - t0:.1f}s)")
            sqlite_conn.commit()

        problems = sqlite_conn.execute("PRAGMA foreign_key_check").fetchall()
        if problems:
            print(
                f"foreign_key_check found {len(problems)} violation(s); "
                f"first few: {problems[:5]}",
                file=sys.stderr,
            )
            return 1

        sqlite_conn.execute("VACUUM")
    finally:
        sqlite_conn.close()

    if args.dry_run:
        print(
            f"\n--dry-run: wrote {tmp.name} ({totals:,} rows) but did not swap. "
            f"Total {time.monotonic() - started:.1f}s."
        )
        return 0

    bak = target.with_suffix(target.suffix + ".bak")
    if target.exists():
        if args.no_backup:
            target.unlink()
        else:
            if bak.exists():
                bak.unlink()
            target.rename(bak)
    tmp.rename(target)

    kept = "" if args.no_backup or not bak.exists() else f"; previous kept at {bak.name}"
    print(
        f"\nReplaced {target} with {totals:,} rows from Postgres"
        f"{kept}. Total {time.monotonic() - started:.1f}s."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
