#!/usr/bin/env python3
"""Rebuild `data/cinepolis.db` from the Postgres mirror (`movies_prod`).

Postgres is the system of record; the SQLite file on the Pi is a disposable
local cache. This script rebuilds that cache from the mirror.

The mirror is append-only — `scripts/sync_postgres.py` never deletes, so
Postgres accumulates rows SQLite has since dropped. Two kinds:

  * cancellations — a screening pulled from the billboard. SQLite's
    delete-and-reinsert (`db.py:replace_showtimes_for_theater`) removes it;
    the mirror keeps it.
  * relabels — `SHOWTIMES_CONFLICT_TARGET` excludes `session_id`, so a
    re-scrape that changes `screen` (NULL -> '5') or `format` (2D -> 3D) at
    the same `show_datetime` *inserts a second row* rather than updating.

A verbatim copy of the mirror would therefore materialise both into SQLite,
and permanently: the scraper only ever deletes `show_date >= today`, so junk
landing on a past date is never cleaned up and inflates the dashboard's
28-day baseline forever. `RESTORE_SQL` below reconstructs the
as-of-latest-scrape view instead, which is what the scraper would have had.

Approach: create a fresh `<db>.new` next to the target, initialise the same
schema (`theater_scraper.db.SCHEMA`), stream every table across, then
atomically swap. The previous file is kept as `<db>.bak` so `mv` reverts.
If anything fails before the swap the live database is untouched.

    uv run python scripts/sync_from_postgres.py
    uv run python scripts/sync_from_postgres.py --db data/cinepolis.db
    uv run python scripts/sync_from_postgres.py --dry-run       # build, don't swap
    uv run python scripts/sync_from_postgres.py --no-backup     # don't keep .bak
    uv run python scripts/sync_from_postgres.py --full-history  # analysis only

This is non-destructive to the system of record: it only reads from Postgres,
and the next forward sync is append-only and watermark-driven, so it neither
deletes the filtered-out rows nor re-imports them. Restore is idempotent.

Id semantics: `theaters`, `movies`, `scrape_runs` carry their ids across
(they're the same on both sides). `showings`, `showtimes`, `seat_timeseries`
and `seat_manual_snapshots` use identity ids in Postgres — those are not
copied and SQLite renumbers them on load. Nothing references those ids
outside their own tables, so the renumber is invisible. Row order also
differs between two restores of identical data (the CTEs mean Postgres no
longer returns heap order); inert for the same reason.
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

from theater_scraper.db import SCHEMA  # noqa: E402
from theater_scraper.pg import (  # noqa: E402
    MissingCredentials,
    conninfo_from_env,
    load_dotenv,
)
from scripts.sync_postgres import TABLES  # noqa: E402

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "cinepolis.db"

# Rows per Postgres fetch / SQLite executemany batch. 5k keeps memory small
# on the biggest table (showtimes ~200k) while amortising the round-trips.
# Only effective with a *named* (server-side) cursor — see copy_table.
BATCH = 5000


# Reconstruct the as-of-latest-scrape view from the append-only mirror.
#
# Grain: MAX(scraped_at) per (theater_id, show_date). This is exact, not an
# approximation, because the scraper computes `scraped_at` once per theater
# per worker iteration and stamps every row it writes with it, having first
# deleted the whole affected range — so there is exactly one scrape stamp per
# (theater, day). `test_live_database_has_one_scrape_stamp_per_theater_day`
# pins that invariant.
#
# Do NOT coarsen this to MAX(scraped_at) per *theater*, and do not reach for
# `theaters.last_scrape_at`:
#   * the scraper's DELETE is `show_date >= today`, so past dates are never
#     rewritten and keep the stamp of the day they were last scraped. A
#     per-theater MAX judges the entire history stale — measured against the
#     live file it keeps 146,186 of 437,918 rows, destroying the very
#     baseline the dashboard median is computed from.
#   * `last_scrape_at` is written only by `_catalog_worker`, never by
#     `_showtimes_worker` (see db.py `mark_theater_scraped`). It is the
#     catalog stamp; the daily cron runs --showtimes.
#
# The `window_start` guard covers the one case the day-grain alone misses: a
# day the newest scrape *covered* but returned nothing for (theater goes dark
# on that date) would otherwise have its per-day MAX pinned to the previous
# scrape and leak stale rows. Inside the newest scrape's replacement window a
# row must come from the newest scrape itself.
#
# `from_date` is read off the data rather than derived from `scraped_at`:
# recovering the run's local "today" would mean assuming the Pi's timezone,
# which is exactly the bug fixed in dc03f85 (see db.py's note on
# `date(last_scrape_at, 'localtime')`). Every comparison here is
# timestamp-to-timestamp or date-to-date; nothing converts between them.
# `min(show_date)` can only skew *later* than the true from_date, so the
# filter is conservative by construction — uncertainty keeps rows, which is
# the right failure direction when SQLite is the disposable copy.
#
# Known, deliberate limitation — dark days. A (theater, day) that a scrape
# covered but returned zero rows for is indistinguishable, from the mirror
# alone, from one that was never scraped: no row carries the newer stamp, so
# the mirror's pre-deletion rows are still that day's max and survive.
#
# The window_start guard catches this only while the day is at or after
# from_date. Once the date passes into history the first branch
# (`show_date < from_date`) admits it and the leak becomes PERMANENT — it
# does not decay. Measured against the live mirror: 158 rows over 14
# (theater, day) pairs, 0.036% of showtimes, and every one of them a day the
# theater genuinely went dark.
#
# Accepted rather than fixed because the failure direction is right. The
# filter over-keeps and never under-keeps (verified: zero rows present in
# SQLite are dropped by it), whereas discriminating a dark theater from a
# failed one means matching an error-string prefix in
# theater_scrape_failures — fragile, and it fails closed into data loss. The
# cancellation/relabel surplus it does remove is ~11.7k and unbounded.
#
# `chain` is correctly absent: theaters are per-chain rows (UNIQUE(chain,
# external_id)), so theater_id already partitions by chain.
#
# Kept portable (CTEs and joins only — no FILTER, DISTINCT ON or window
# functions) so the behavioural tests can run it against SQLite with no
# Postgres. `test_restore_filter_is_dialect_portable` pins that.
LIVE_ROWS_TEMPLATE = """
WITH theater_last AS (
    SELECT theater_id, max(scraped_at) AS last_at
    FROM {table}
    GROUP BY theater_id
),
window_start AS (
    SELECT s.theater_id, min(s.show_date) AS from_date
    FROM {table} s
    JOIN theater_last tl
      ON tl.theater_id = s.theater_id
     AND s.scraped_at  = tl.last_at
    GROUP BY s.theater_id
),
day_last AS (
    SELECT theater_id, show_date, max(scraped_at) AS last_at
    FROM {table}
    GROUP BY theater_id, show_date
)
SELECT {{cols}}
FROM {table} s
JOIN theater_last tl ON tl.theater_id = s.theater_id
JOIN window_start w  ON w.theater_id  = s.theater_id
JOIN day_last     d  ON d.theater_id  = s.theater_id
                    AND d.show_date   = s.show_date
WHERE s.scraped_at = d.last_at
  AND (s.show_date < w.from_date OR s.scraped_at = tl.last_at)
"""

# Only the two tables the scraper rebuilds by delete-and-reinsert accumulate
# superseded rows in the mirror. Everything else is either immutable history
# (scrape_runs, theater_scrape_failures) or already deduplicated by an
# ON CONFLICT DO NOTHING natural key (the seat tables).
RESTORE_SQL: dict[str, str] = {
    name: LIVE_ROWS_TEMPLATE.format(table=name)
    for name in ("showings", "showtimes")
}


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


def copy_table(pg_conn, sqlite_conn, table, *, full_history: bool = False) -> int:
    cols = table.col_names
    col_list = ", ".join(cols)                      # INSERT target
    qualified = ", ".join(f"s.{c}" for c in cols)   # SELECT list, alias `s`
    types = [t for _, t in table.columns]
    placeholders = ", ".join("?" for _ in cols)
    insert_sql = f"INSERT INTO {table.name} ({col_list}) VALUES ({placeholders})"

    template = None if full_history else RESTORE_SQL.get(table.name)
    select_sql = (
        template.format(cols=qualified)
        if template
        else f"SELECT {qualified} FROM {table.name} s"
    )

    # A *named* cursor is what makes BATCH mean anything: psycopg's default
    # client-side cursor materialises the whole result inside execute()
    # before fetchmany ever sees it, which on a Pi is the difference between
    # a stream and an OOM.
    with pg_conn.cursor(name=f"restore_{table.name}") as cur:
        cur.itersize = BATCH
        cur.execute(select_sql)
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
    ap.add_argument(
        "--full-history", action="store_true",
        help="restore every mirrored row, including cancelled screenings and "
             "superseded labels. For analysis only — the result is NOT a "
             "dashboard-safe database (it inflates screening counts and the "
             "28-day baseline, permanently for past dates).",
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
                n = copy_table(
                    pg_conn, sqlite_conn, t, full_history=args.full_history
                )
                totals += n
                scope = (
                    "as-of-latest-scrape"
                    if not args.full_history and t.name in RESTORE_SQL
                    else "full"
                )
                print(
                    f"{t.name:<24} {n:>10,} rows  ({scope}, "
                    f"{time.monotonic() - t0:.1f}s)"
                )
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

    warning = (
        "\n  NOTE: --full-history — this file includes cancelled screenings and "
        "superseded\n  labels. Do not point build_dashboard_snapshot.py at it."
        if args.full_history else ""
    )

    if args.dry_run:
        print(
            f"\n--dry-run: wrote {tmp.name} ({totals:,} rows) but did not swap. "
            f"Total {time.monotonic() - started:.1f}s.{warning}"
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
        f"{kept}. Total {time.monotonic() - started:.1f}s.{warning}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
