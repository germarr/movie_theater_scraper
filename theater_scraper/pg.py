"""PostgreSQL mirror: connection helper and schema.

SQLite (`data/cinepolis.db`) stays the scraper's system of record — every
write path in `cli.py` / `scripts/snapshot_*.py` is unchanged. This module
describes a *mirror* of that data in Postgres, populated out-of-band by
`scripts/sync_postgres.py`.

Two deliberate departures from a byte-for-byte copy:

1.  **Native types.** SQLite stores every timestamp as TEXT. Here they land
    as `date` / `time` / `timestamp` / `timestamptz` / `jsonb` so the data
    is actually queryable from SQL.

2.  **Surrogate ids.** `theaters.id`, `movies.id` and `scrape_runs.id` are
    stable in SQLite (rows are never deleted), so they're carried over
    verbatim and every foreign key lines up for free. `showings.id` and
    `showtimes.id` are *not* stable — those tables are delete-and-reinsert
    on each scrape, so their ids churn. Postgres owns those, via identity
    columns, and the sync matches rows on the natural key instead.

Timezone semantics, preserved exactly as the scraper records them:

  - `scraped_at`, `started_at`, `finished_at`, `last_scrape_at` are UTC
    (`datetime.now(timezone.utc)`) -> `timestamptz`.
  - `show_datetime` is cinema-local wall time with no offset, and
    `taken_at` is the scraping machine's local wall time. Both are
    `timestamp` (no tz) so that `minutes_before` arithmetic keeps meaning
    the same thing it does in SQLite.
"""
from __future__ import annotations

import os
from pathlib import Path

# `showtimes` is the one table whose natural key has nullable parts
# (format / language / screen). Postgres treats NULLs as distinct in a
# UNIQUE constraint, which would let a NULL-bearing row insert a fresh
# duplicate on every sync. A unique index over COALESCE() expressions
# closes that hole on every server version (no PG 15+ NULLS NOT DISTINCT
# dependency), and the sync's ON CONFLICT targets the same expressions.
SHOWTIMES_CONFLICT_TARGET = (
    "(theater_id, movie_id, show_datetime, "
    "COALESCE(format, ''), COALESCE(language, ''), COALESCE(screen, ''))"
)

PG_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS theaters (
    id                        bigint PRIMARY KEY,
    chain                     text NOT NULL DEFAULT 'cinepolis',
    external_id               text NOT NULL,
    name                      text NOT NULL,
    city                      text,
    state                     text,
    address                   text,
    latitude                  double precision,
    longitude                 double precision,
    url                       text,
    first_seen_date           date NOT NULL,
    last_seen_date            date NOT NULL,
    consecutive_empty_scrapes integer NOT NULL DEFAULT 0,
    last_scrape_at            timestamptz,
    UNIQUE (chain, external_id)
);

CREATE TABLE IF NOT EXISTS movies (
    id              bigint PRIMARY KEY,
    chain           text NOT NULL DEFAULT 'cinepolis',
    external_id     text NOT NULL,
    title           text NOT NULL,
    original_name   text,
    duration_min    integer,
    rating          text,
    genre           text,
    synopsis        text,
    poster_url      text,
    distributor     text,
    director        text,
    cast_list       text,
    country         text,
    year            text,
    release_date    date,
    first_seen_date date NOT NULL,
    last_seen_date  date NOT NULL,
    UNIQUE (chain, external_id)
);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id               bigint PRIMARY KEY,
    chain            text NOT NULL DEFAULT 'cinepolis',
    started_at       timestamptz NOT NULL,
    finished_at      timestamptz,
    status           text NOT NULL,
    theaters_total   integer,
    theaters_scraped integer,
    theaters_failed  integer,
    showings_written integer,
    error            text
);

CREATE TABLE IF NOT EXISTS showings (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    theater_id bigint      NOT NULL REFERENCES theaters(id),
    movie_id   bigint      NOT NULL REFERENCES movies(id),
    show_date  date        NOT NULL,
    formats    text,
    languages  text,
    scraped_at timestamptz NOT NULL,
    run_id     bigint      NOT NULL REFERENCES scrape_runs(id),
    UNIQUE (theater_id, movie_id, show_date)
);

CREATE INDEX IF NOT EXISTS ix_showings_date         ON showings (show_date);
CREATE INDEX IF NOT EXISTS ix_showings_theater_date ON showings (theater_id, show_date);
CREATE INDEX IF NOT EXISTS ix_showings_movie_date   ON showings (movie_id, show_date);

CREATE TABLE IF NOT EXISTS showtimes (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    theater_id      bigint      NOT NULL REFERENCES theaters(id),
    movie_id        bigint      NOT NULL REFERENCES movies(id),
    show_date       date        NOT NULL,
    show_time       time        NOT NULL,
    show_datetime   timestamp   NOT NULL,   -- cinema local, no offset
    format          text,
    language        text,
    screen          text,
    session_id      text,
    experience      text,
    movie_vista_id  text,
    cinema_vista_id text,
    scraped_at      timestamptz NOT NULL,
    run_id          bigint      NOT NULL REFERENCES scrape_runs(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_showtimes_natural
    ON showtimes {SHOWTIMES_CONFLICT_TARGET};

CREATE INDEX IF NOT EXISTS ix_showtimes_date         ON showtimes (show_date);
CREATE INDEX IF NOT EXISTS ix_showtimes_theater_date ON showtimes (theater_id, show_date);
CREATE INDEX IF NOT EXISTS ix_showtimes_movie_date   ON showtimes (movie_id, show_date);
CREATE INDEX IF NOT EXISTS ix_showtimes_datetime     ON showtimes (show_datetime);
CREATE INDEX IF NOT EXISTS ix_showtimes_scraped_at   ON showtimes (scraped_at);

CREATE TABLE IF NOT EXISTS theater_scrape_failures (
    run_id      bigint  NOT NULL REFERENCES scrape_runs(id),
    theater_ref text    NOT NULL,
    error       text    NOT NULL,
    attempt     integer NOT NULL,
    PRIMARY KEY (run_id, theater_ref, attempt)
);

CREATE TABLE IF NOT EXISTS seat_snapshots (
    cinema_vista_id text      NOT NULL,
    session_id      text      NOT NULL,
    theater_id      bigint    NOT NULL REFERENCES theaters(id),
    movie_id        bigint             REFERENCES movies(id),
    show_datetime   timestamp NOT NULL,
    taken_at        timestamp NOT NULL,
    minutes_before  integer   NOT NULL,
    sold            integer,
    total_seats     integer,
    by_area_json    jsonb,
    error           text,
    PRIMARY KEY (cinema_vista_id, session_id)
);

CREATE INDEX IF NOT EXISTS ix_seat_snapshots_datetime ON seat_snapshots (show_datetime);
CREATE INDEX IF NOT EXISTS ix_seat_snapshots_theater  ON seat_snapshots (theater_id);
CREATE INDEX IF NOT EXISTS ix_seat_snapshots_movie    ON seat_snapshots (movie_id);
CREATE INDEX IF NOT EXISTS ix_seat_snapshots_taken_at ON seat_snapshots (taken_at);

CREATE TABLE IF NOT EXISTS seat_timeseries (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cinema_vista_id text      NOT NULL,
    session_id      text      NOT NULL,
    theater_id      bigint    NOT NULL REFERENCES theaters(id),
    movie_id        bigint             REFERENCES movies(id),
    show_datetime   timestamp NOT NULL,
    taken_at        timestamp NOT NULL,
    minutes_before  integer   NOT NULL,
    sold            integer,
    total_seats     integer,
    by_area_json    jsonb,
    error           text,
    UNIQUE (cinema_vista_id, session_id, taken_at)
);

CREATE INDEX IF NOT EXISTS ix_seat_ts_session_time ON seat_timeseries (cinema_vista_id, session_id, taken_at);
CREATE INDEX IF NOT EXISTS ix_seat_ts_theater_dt   ON seat_timeseries (theater_id, show_datetime);

CREATE TABLE IF NOT EXISTS seat_manual_snapshots (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cinema_vista_id text      NOT NULL,
    session_id      text      NOT NULL,
    theater_id      bigint    NOT NULL REFERENCES theaters(id),
    movie_id        bigint             REFERENCES movies(id),
    show_datetime   timestamp NOT NULL,
    taken_at        timestamp NOT NULL,
    minutes_before  integer   NOT NULL,
    sold            integer,
    total_seats     integer,
    by_area_json    jsonb,
    error           text,
    UNIQUE (cinema_vista_id, session_id, taken_at)
);

CREATE INDEX IF NOT EXISTS ix_seat_manual_session_time ON seat_manual_snapshots (cinema_vista_id, session_id, taken_at);
CREATE INDEX IF NOT EXISTS ix_seat_manual_theater_dt   ON seat_manual_snapshots (theater_id, show_datetime);

-- Bookkeeping for scripts/sync_postgres.py. `watermark` is the highest
-- source-column value carried over for that table, as its raw SQLite TEXT
-- form, so `--incremental` can resume without rescanning.
CREATE TABLE IF NOT EXISTS sync_state (
    table_name  text PRIMARY KEY,
    watermark   text,
    rows_copied bigint      NOT NULL DEFAULT 0,
    synced_at   timestamptz NOT NULL DEFAULT now()
);
"""


class MissingCredentials(RuntimeError):
    """Raised when .env doesn't carry a usable Postgres connection."""


def load_dotenv(path: str | Path = ".env") -> None:
    """Load KEY=VALUE pairs from `path` into os.environ.

    Existing environment variables win, so an explicit `PGDATABASE=... uv run`
    overrides the file. Kept dependency-free and deliberately dumb: no
    interpolation, no `export` prefixes beyond stripping, no multiline values.
    """
    p = Path(path)
    if not p.is_file():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def conninfo_from_env() -> str:
    """Build a libpq conninfo string from the environment.

    `CINEPOLIS_PG_DSN` (or `DATABASE_URL`) wins if set; otherwise the
    standard PG* variables are assembled. Defaults `sslmode=require`, which
    Azure Database for PostgreSQL enforces anyway.
    """
    dsn = os.environ.get("CINEPOLIS_PG_DSN") or os.environ.get("DATABASE_URL")
    if dsn:
        return dsn

    required = ("PGHOST", "PGUSER", "PGPASSWORD", "PGDATABASE")
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        raise MissingCredentials(
            "Postgres credentials incomplete — missing "
            + ", ".join(missing)
            + ". Set them in ./.env (see .env.example) or provide "
            "CINEPOLIS_PG_DSN."
        )

    parts = {
        "host": os.environ["PGHOST"],
        "port": os.environ.get("PGPORT", "5432"),
        "dbname": os.environ["PGDATABASE"],
        "user": os.environ["PGUSER"],
        "password": os.environ["PGPASSWORD"],
        "sslmode": os.environ.get("PGSSLMODE", "require"),
        "connect_timeout": os.environ.get("PGCONNECT_TIMEOUT", "15"),
    }
    return " ".join(f"{k}={_quote(v)}" for k, v in parts.items())


def _quote(value: str) -> str:
    if value and not any(c in value for c in " '\\"):
        return value
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def connect(*, autocommit: bool = False):
    """Open a psycopg3 connection using the environment's credentials."""
    import psycopg  # imported lazily so the scraper runs without psycopg

    return psycopg.connect(conninfo_from_env(), autocommit=autocommit)


# PG_SCHEMA is CREATE TABLE IF NOT EXISTS throughout, which is silently
# useless against a mirror that already exists — the table is there, so the
# new columns never arrive and the next COPY fails on "column chain does not
# exist". Postgres has idempotent DDL for exactly this, so the migration is
# just a list rather than SQLite's rebuild-and-rename dance.
#
# The unique swap matters as much as the columns: the old
# `external_id UNIQUE` would reject a Cinemex id that collided with a
# Cinepolis one. Nothing collides today (slugs vs numeric strings), but the
# constraint would be enforcing the wrong rule.
PG_MIGRATIONS = """
ALTER TABLE theaters    ADD COLUMN IF NOT EXISTS chain text NOT NULL DEFAULT 'cinepolis';
ALTER TABLE movies      ADD COLUMN IF NOT EXISTS chain text NOT NULL DEFAULT 'cinepolis';
ALTER TABLE scrape_runs ADD COLUMN IF NOT EXISTS chain text NOT NULL DEFAULT 'cinepolis';

ALTER TABLE movies ADD COLUMN IF NOT EXISTS director  text;
ALTER TABLE movies ADD COLUMN IF NOT EXISTS cast_list text;
ALTER TABLE movies ADD COLUMN IF NOT EXISTS country   text;
ALTER TABLE movies ADD COLUMN IF NOT EXISTS year      text;

-- Pre-existing drift, unrelated to chains: these three were added to the
-- SQLite schema after the mirror was first created, and CREATE TABLE IF NOT
-- EXISTS never backfilled them. The mirror has been silently missing them
-- since; `tests/test_pg_sync.py` compares the three *definitions* and so
-- couldn't see a live database lagging behind them.
ALTER TABLE movies ADD COLUMN IF NOT EXISTS original_name text;
ALTER TABLE movies ADD COLUMN IF NOT EXISTS distributor   text;
ALTER TABLE movies ADD COLUMN IF NOT EXISTS release_date  date;

ALTER TABLE theaters DROP CONSTRAINT IF EXISTS theaters_external_id_key;
ALTER TABLE movies   DROP CONSTRAINT IF EXISTS movies_external_id_key;

CREATE UNIQUE INDEX IF NOT EXISTS theaters_chain_external_id_key
    ON theaters (chain, external_id);
CREATE UNIQUE INDEX IF NOT EXISTS movies_chain_external_id_key
    ON movies (chain, external_id);
"""


def init_schema(conn) -> None:
    """Create the mirror's tables and indexes, then bring an older one forward."""
    with conn.cursor() as cur:
        cur.execute(PG_SCHEMA)
        cur.execute(PG_MIGRATIONS)
    conn.commit()
