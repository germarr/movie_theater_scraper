#!/usr/bin/env python3
"""Replicate the SQLite database into Postgres (`movies_prod`).

SQLite remains the scraper's system of record. This script runs out-of-band
— after a scrape, or on its own cron — and carries the data over. Nothing in
the scraper's hot path touches the network for this, so a Postgres outage
can never fail a scrape; the next sync just catches up.

Every table is copied through a TEMP staging table (all-text columns, fed by
COPY) and merged with a single `INSERT ... SELECT ... ON CONFLICT`, so the
whole thing is idempotent: re-running is a no-op, and an interrupted run is
fixed by running it again.

    # Default: incremental. First run has no watermark, so it copies everything.
    uv run python scripts/sync_postgres.py

    # Rescan every row (still idempotent, just slower).
    uv run python scripts/sync_postgres.py --full

    # Compare row counts on both sides.
    uv run python scripts/sync_postgres.py --verify

Deletion note: this script NEVER deletes from Postgres. `showings` and
`showtimes` are delete-and-reinsert in SQLite (each scrape replaces a
theater's rows from today onward), so SQLite drops rows as its window slides
and as screenings are cancelled or relabelled; the mirror accumulates that
history. Postgres holding more rows than SQLite is the expected steady state,
not drift.

That surplus is reconciled at *restore* time instead —
`scripts/sync_from_postgres.py` reconstructs the as-of-latest-scrape view via
`RESTORE_SQL`. Deleting here was previously possible via `--prune`; it was
removed deliberately. Postgres is the system of record and SQLite lives on an
unreliable Pi, so an anti-join delete driven by a stale or partially-scraped
local file could silently destroy the durable copy. If you ever genuinely
need an exact mirror, build one with `sync_from_postgres.py --full-history`
into a scratch file and diff it by hand.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from theater_scraper.pg import (  # noqa: E402
    SHOWTIMES_CONFLICT_TARGET,
    MissingCredentials,
    conninfo_from_env,
    init_schema,
    load_dotenv,
)

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "cinepolis.db"


@dataclass(frozen=True)
class Table:
    """How one SQLite table maps onto its Postgres mirror.

    `columns` is (sqlite_column, postgres_type). The staging table holds every
    column as `text` — exactly what SQLite hands us — and the merge casts on
    the way in, so Postgres does the parsing rather than Python.
    """

    name: str
    columns: tuple[tuple[str, str], ...]
    conflict: str
    # Columns to overwrite on conflict. Empty tuple => DO NOTHING, which is
    # how the append-only seat tables mirror SQLite's INSERT OR IGNORE.
    update: tuple[str, ...] = ()
    # SQLite column driving `--incremental`. None => always copied in full.
    watermark: str | None = None

    @property
    def col_names(self) -> tuple[str, ...]:
        return tuple(c for c, _ in self.columns)

    @property
    def select_list(self) -> str:
        return ", ".join(f"s.{c}::{t}" for c, t in self.columns)

    @property
    def types(self) -> dict[str, str]:
        return dict(self.columns)


TABLES: tuple[Table, ...] = (
    # --- dimensions: tiny, mutate in place, always copied in full -----------
    Table(
        name="theaters",
        columns=(
            ("id", "bigint"),
            ("chain", "text"),
            ("external_id", "text"),
            ("name", "text"),
            ("city", "text"),
            ("state", "text"),
            ("address", "text"),
            ("latitude", "double precision"),
            ("longitude", "double precision"),
            ("url", "text"),
            ("first_seen_date", "date"),
            ("last_seen_date", "date"),
            ("consecutive_empty_scrapes", "integer"),
            ("last_scrape_at", "timestamptz"),
        ),
        conflict="(id)",
        update=(
            "chain", "external_id", "name", "city", "state", "address", "latitude",
            "longitude", "url", "first_seen_date", "last_seen_date",
            "consecutive_empty_scrapes", "last_scrape_at",
        ),
    ),
    Table(
        name="movies",
        columns=(
            ("id", "bigint"),
            ("chain", "text"),
            ("external_id", "text"),
            ("title", "text"),
            ("original_name", "text"),
            ("duration_min", "integer"),
            ("rating", "text"),
            ("genre", "text"),
            ("synopsis", "text"),
            ("poster_url", "text"),
            ("distributor", "text"),
            ("director", "text"),
            ("cast_list", "text"),
            ("country", "text"),
            ("year", "text"),
            ("release_date", "date"),
            ("first_seen_date", "date"),
            ("last_seen_date", "date"),
        ),
        conflict="(id)",
        update=(
            "chain", "external_id", "title", "original_name", "duration_min", "rating",
            "genre", "synopsis", "poster_url", "distributor",
            "director", "cast_list", "country", "year", "release_date",
            "first_seen_date", "last_seen_date",
        ),
    ),
    Table(
        name="scrape_runs",
        columns=(
            ("id", "bigint"),
            ("chain", "text"),
            ("started_at", "timestamptz"),
            ("finished_at", "timestamptz"),
            ("status", "text"),
            ("theaters_total", "integer"),
            ("theaters_scraped", "integer"),
            ("theaters_failed", "integer"),
            ("showings_written", "integer"),
            ("error", "text"),
        ),
        conflict="(id)",
        # A run row is written twice: once at start, once at finish. Both writes
        # carry the same started_at, so refreshing it is a no-op for a live run
        # -- but it matters when SQLite is rebuilt and renumbers from 1: the new
        # ids land on rows the mirror already holds, and an excluded started_at
        # would leave them frozen at the previous occupant's timestamp.
        update=(
            "chain", "started_at", "finished_at", "status", "theaters_total",
            "theaters_scraped", "theaters_failed", "showings_written", "error",
        ),
    ),
    # --- facts -------------------------------------------------------------
    Table(
        name="showings",
        columns=(
            ("theater_id", "bigint"),
            ("movie_id", "bigint"),
            ("show_date", "date"),
            ("formats", "text"),
            ("languages", "text"),
            ("scraped_at", "timestamptz"),
            ("run_id", "bigint"),
        ),
        conflict="(theater_id, movie_id, show_date)",
        update=("formats", "languages", "scraped_at", "run_id"),
        watermark="scraped_at",
    ),
    Table(
        name="showtimes",
        columns=(
            ("theater_id", "bigint"),
            ("movie_id", "bigint"),
            ("show_date", "date"),
            ("show_time", "time"),
            ("show_datetime", "timestamp"),
            ("format", "text"),
            ("language", "text"),
            ("screen", "text"),
            ("session_id", "text"),
            ("experience", "text"),
            ("movie_vista_id", "text"),
            ("cinema_vista_id", "text"),
            ("scraped_at", "timestamptz"),
            ("run_id", "bigint"),
        ),
        conflict=SHOWTIMES_CONFLICT_TARGET,
        update=(
            "show_date", "show_time", "session_id", "experience",
            "movie_vista_id", "cinema_vista_id", "scraped_at", "run_id",
        ),
        watermark="scraped_at",
    ),
    Table(
        name="theater_scrape_failures",
        columns=(
            ("run_id", "bigint"),
            ("theater_ref", "text"),
            ("error", "text"),
            ("attempt", "integer"),
        ),
        conflict="(run_id, theater_ref, attempt)",
        update=("error",),
    ),
    # --- append-only seat tables: first write wins, mirroring INSERT OR IGNORE
    Table(
        name="seat_snapshots",
        columns=(
            ("cinema_vista_id", "text"),
            ("session_id", "text"),
            ("theater_id", "bigint"),
            ("movie_id", "bigint"),
            ("show_datetime", "timestamp"),
            ("taken_at", "timestamp"),
            ("minutes_before", "integer"),
            ("sold", "integer"),
            ("total_seats", "integer"),
            ("by_area_json", "jsonb"),
            ("error", "text"),
        ),
        conflict="(cinema_vista_id, session_id)",
        watermark="taken_at",
    ),
    Table(
        name="seat_timeseries",
        columns=(
            ("cinema_vista_id", "text"),
            ("session_id", "text"),
            ("theater_id", "bigint"),
            ("movie_id", "bigint"),
            ("show_datetime", "timestamp"),
            ("taken_at", "timestamp"),
            ("minutes_before", "integer"),
            ("sold", "integer"),
            ("total_seats", "integer"),
            ("by_area_json", "jsonb"),
            ("error", "text"),
        ),
        conflict="(cinema_vista_id, session_id, taken_at)",
        watermark="taken_at",
    ),
    Table(
        name="seat_manual_snapshots",
        columns=(
            ("cinema_vista_id", "text"),
            ("session_id", "text"),
            ("theater_id", "bigint"),
            ("movie_id", "bigint"),
            ("show_datetime", "timestamp"),
            ("taken_at", "timestamp"),
            ("minutes_before", "integer"),
            ("sold", "integer"),
            ("total_seats", "integer"),
            ("by_area_json", "jsonb"),
            ("error", "text"),
        ),
        conflict="(cinema_vista_id, session_id, taken_at)",
        watermark="taken_at",
    ),
)

BY_NAME = {t.name: t for t in TABLES}


def read_watermarks(conn) -> dict[str, str | None]:
    with conn.cursor() as cur:
        cur.execute("SELECT table_name, watermark FROM sync_state")
        return {row[0]: row[1] for row in cur.fetchall()}


def sync_table(
    conn,
    sqlite_conn: sqlite3.Connection,
    table: Table,
    *,
    since: str | None,
) -> tuple[int, int, str | None]:
    """Copy one table across. Returns (read, affected, new_watermark).

    Never deletes: see the module docstring. The mirror is append-only and
    the surplus is reconciled by sync_from_postgres.py at restore time.
    """
    cols = table.col_names
    col_list = ", ".join(cols)
    stg = f"stg_{table.name}"

    where, params = "", ()
    if since and table.watermark:
        where = f" WHERE {table.watermark} >= ?"
        params = (since,)

    src = sqlite_conn.execute(f"SELECT {col_list} FROM {table.name}{where}", params)

    with conn.cursor() as cur:
        cur.execute(
            f"CREATE TEMP TABLE {stg} ({', '.join(f'{c} text' for c in cols)}) "
            "ON COMMIT DROP"
        )

        read = 0
        with cur.copy(f"COPY {stg} ({col_list}) FROM STDIN") as copy:
            copy.set_types(["text"] * len(cols))
            for row in src:
                copy.write_row([None if v is None else str(v) for v in row])
                read += 1

        if read == 0:
            return 0, 0, 0, None

        cur.execute(f"ANALYZE {stg}")

        if table.update:
            assignments = ", ".join(f"{c} = EXCLUDED.{c}" for c in table.update)
            action = f"DO UPDATE SET {assignments}"
        else:
            action = "DO NOTHING"

        # One INSERT can't touch the same conflict key twice, and SQLite's
        # UNIQUE doesn't always agree with ours: it treats NULLs as distinct,
        # so two Cinemex showtimes with a NULL screen both land there but
        # collapse under the COALESCE() key. Keep the newest row per key.
        key = table.conflict.strip()[1:-1]
        newest = f"{table.watermark} DESC, " if table.watermark else ""
        cur.execute(f"SELECT COUNT(*) FROM (SELECT 1 FROM {stg} GROUP BY {key}) k")
        dupes = read - cur.fetchone()[0]
        if dupes:
            print(
                f"{table.name}: {dupes:,} row(s) share a conflict key with "
                "another in this batch; keeping the newest of each",
                file=sys.stderr,
            )

        cur.execute(
            f"INSERT INTO {table.name} ({col_list}) "
            f"SELECT {table.select_list} FROM ("
            f"  SELECT *, row_number() OVER ("
            f"    PARTITION BY {key} ORDER BY {newest}ctid DESC) AS _rn"
            f"  FROM {stg}) s "
            "WHERE s._rn = 1 "
            f"ON CONFLICT {table.conflict} {action}"
        )
        affected = cur.rowcount

        new_watermark = None
        if table.watermark:
            cur.execute(f"SELECT max({table.watermark}) FROM {stg}")
            new_watermark = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO sync_state (table_name, watermark, rows_copied, synced_at) "
                "VALUES (%s, %s, %s, now()) "
                "ON CONFLICT (table_name) DO UPDATE SET "
                "  watermark = GREATEST(EXCLUDED.watermark, sync_state.watermark), "
                "  rows_copied = sync_state.rows_copied + EXCLUDED.rows_copied, "
                "  synced_at = EXCLUDED.synced_at",
                (table.name, new_watermark, read),
            )

    return read, affected, new_watermark


def verify(conn, sqlite_conn: sqlite3.Connection) -> int:
    print(f"{'table':<24} {'sqlite':>10} {'postgres':>10}   delta")
    print("-" * 60)
    surplus = False
    deficit = False
    with conn.cursor() as cur:
        for t in TABLES:
            n_lite = sqlite_conn.execute(f"SELECT COUNT(*) FROM {t.name}").fetchone()[0]
            cur.execute(f"SELECT COUNT(*) FROM {t.name}")
            n_pg = cur.fetchone()[0]
            delta = n_pg - n_lite
            surplus |= delta > 0
            deficit |= delta < 0
            flag = "" if delta == 0 else f"  {delta:+,}"
            print(f"{t.name:<24} {n_lite:>10,} {n_pg:>10,}{flag}")

    print()
    if deficit:
        print("Postgres is BEHIND on at least one table — run a sync.")
    elif surplus:
        print(
            "Postgres holds more rows than SQLite. This is the expected steady\n"
            "state for showings / showtimes, not drift: SQLite's window slides\n"
            "forward and drops cancelled and relabelled rows, while the mirror\n"
            "keeps them. sync_from_postgres.py filters them out on restore."
        )
    else:
        print("In sync.")
    return 1 if deficit else 0


def create_database(dbname: str) -> int:
    """CREATE DATABASE on the configured server, via the maintenance db."""
    import psycopg

    if os.environ.get("CINEPOLIS_PG_DSN") or os.environ.get("DATABASE_URL"):
        print(
            "Refusing to guess a maintenance connection from an explicit DSN.\n"
            f'Create it yourself: CREATE DATABASE "{dbname}";',
            file=sys.stderr,
        )
        return 1

    saved = os.environ.get("PGDATABASE")
    os.environ["PGDATABASE"] = os.environ.get("PGMAINTENANCE_DB", "postgres")
    try:
        with psycopg.connect(conninfo_from_env(), autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,))
                if cur.fetchone():
                    print(f"Database {dbname!r} already exists — nothing to do.")
                    return 0
                # dbname can't be parameterised in DDL; it comes from the
                # operator's own .env, and the quotes contain the identifier.
                cur.execute(f'CREATE DATABASE "{dbname}"')
                print(f"Created database {dbname!r}.")
        return 0
    finally:
        if saved is None:
            os.environ.pop("PGDATABASE", None)
        else:
            os.environ["PGDATABASE"] = saved


DISPATCH_REPO_DEFAULT = "germarr/movie_theater_scraper"
DISPATCH_EVENT = "mirror-updated"


def notify_publish() -> None:
    """Tell GitHub the mirror moved, so the dashboard republishes.

    The dashboard is a static site rebuilt from this mirror (ADR-0002), which
    means a publish has to be triggered by something. Triggering it here ties
    it to data actually arriving rather than to a clock: if the scrape fails
    there is no sync, so there is no dispatch, so the site keeps showing the
    last good day instead of publishing a hole.

    Deliberately never fatal. The mirror succeeded either way, and the sync's
    exit status is about the sync. A dispatch that silently stops working is
    caught by the staleness workflow, not by failing this script.

    Configured with GITHUB_DISPATCH_TOKEN (a fine-grained PAT with
    contents:write) and optionally GITHUB_DISPATCH_REPO. Absent token means
    absent feature -- useful for a laptop run that should not publish.
    """
    import json
    import urllib.error
    import urllib.request

    token = os.environ.get("GITHUB_DISPATCH_TOKEN")
    if not token:
        print("no GITHUB_DISPATCH_TOKEN; skipping publish trigger")
        return

    repo = os.environ.get("GITHUB_DISPATCH_REPO", DISPATCH_REPO_DEFAULT)
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/dispatches",
        data=json.dumps({"event_type": DISPATCH_EVENT}).encode(),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "cinepolis-sync",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            # 204 No Content is success for this endpoint.
            print(f"publish triggered: {repo} {DISPATCH_EVENT} ({response.status})")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:200]
        print(f"publish trigger failed: HTTP {exc.code} {body}", file=sys.stderr)
    except Exception as exc:  # network down, DNS, timeout
        print(f"publish trigger failed: {exc}", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(
        prog="sync_postgres",
        description="Replicate the SQLite scraper database into Postgres.",
    )
    ap.add_argument("--db", default=os.environ.get("CINEPOLIS_DB_PATH", str(DEFAULT_DB_PATH)),
                    help="SQLite source path")
    ap.add_argument("--env", default=".env", help="dotenv file with PG credentials")
    ap.add_argument("--full", action="store_true",
                    help="rescan every row instead of resuming from the watermark")
    ap.add_argument("--since", default=None,
                    help="only rows at/after this timestamp (e.g. 2026-07-30)")
    ap.add_argument("--tables", default=None,
                    help="comma-separated subset of tables to sync")
    ap.add_argument("--verify", action="store_true",
                    help="print row counts on both sides and exit")
    ap.add_argument("--no-dispatch", action="store_true",
                    help="skip the GitHub publish trigger after a successful sync")
    ap.add_argument("--create-database", action="store_true",
                    help="CREATE DATABASE (from PGDATABASE) on the server and exit")
    ap.add_argument("--dry-run", action="store_true",
                    help="roll back instead of committing")
    args = ap.parse_args()

    load_dotenv(args.env)

    try:
        import psycopg  # noqa: F401
    except ModuleNotFoundError:
        print("psycopg is not installed. Run: uv sync", file=sys.stderr)
        return 1

    try:
        conninfo_from_env()
    except MissingCredentials as e:
        print(str(e), file=sys.stderr)
        return 1

    if args.create_database:
        target = os.environ.get("PGDATABASE")
        if not target:
            print("PGDATABASE must be set to create a database.", file=sys.stderr)
            return 1
        return create_database(target)

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"SQLite database not found: {db_path}", file=sys.stderr)
        return 1

    selected = TABLES
    if args.tables:
        wanted = {t.strip() for t in args.tables.split(",") if t.strip()}
        unknown = wanted - set(BY_NAME)
        if unknown:
            print(f"Unknown table(s): {', '.join(sorted(unknown))}", file=sys.stderr)
            return 1
        # Keep declaration order — it satisfies the foreign keys.
        selected = tuple(t for t in TABLES if t.name in wanted)

    sqlite_conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)

    import psycopg

    with psycopg.connect(conninfo_from_env()) as conn:
        init_schema(conn)

        if args.verify:
            return verify(conn, sqlite_conn)

        watermarks = {} if args.full else read_watermarks(conn)
        started = time.monotonic()
        totals = {"read": 0, "affected": 0}

        for t in selected:
            since = args.since or (None if args.full else watermarks.get(t.name))
            t0 = time.monotonic()
            read, affected, wm = sync_table(conn, sqlite_conn, t, since=since)
            totals["read"] += read
            totals["affected"] += affected
            scope = f"since {since}" if since else "full"
            print(
                f"{t.name:<24} {read:>8,} read  {affected:>8,} written"
                f"  ({scope}, {time.monotonic() - t0:.1f}s)"
            )
            # Commit per table so an interruption keeps the work already done
            # along with the watermark that goes with it. `wm` is unused
            # beyond this — sync_state already holds it.
            del wm
            if not args.dry_run:
                conn.commit()

        if args.dry_run:
            conn.rollback()
            print("\n--dry-run: rolled back.")
        else:
            conn.commit()

        print(
            f"\n{totals['read']:,} rows read, {totals['affected']:,} written "
            f"in {time.monotonic() - started:.1f}s"
        )

    sqlite_conn.close()

    # A dry run changed nothing, so there is nothing to publish.
    if not args.dry_run and not args.no_dispatch:
        notify_publish()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
