"""SQLite schema and connection wrapper."""
from __future__ import annotations
import sqlite3
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)

SCHEMA = """
-- `chain` namespaces external_id: Cinepolis slugs ("cinepolis-ajusco-cdmx")
-- and Cinemex numeric ids ("1") are only unique *within* a chain, so every
-- natural key here is (chain, external_id). The integer `id` stays globally
-- unique, which is why showings/showtimes need no chain column of their own.
CREATE TABLE IF NOT EXISTS theaters (
    id                        INTEGER PRIMARY KEY,
    chain                     TEXT NOT NULL DEFAULT 'cinepolis',
    external_id               TEXT NOT NULL,
    name                      TEXT NOT NULL,
    city                      TEXT,
    state                     TEXT,
    address                   TEXT,
    latitude                  REAL,
    longitude                 REAL,
    url                       TEXT,
    first_seen_date           TEXT NOT NULL,
    last_seen_date            TEXT NOT NULL,
    consecutive_empty_scrapes INTEGER NOT NULL DEFAULT 0,
    last_scrape_at            TEXT,
    UNIQUE(chain, external_id)
);

CREATE TABLE IF NOT EXISTS movies (
    id              INTEGER PRIMARY KEY,
    chain           TEXT NOT NULL DEFAULT 'cinepolis',
    external_id     TEXT NOT NULL,
    title           TEXT NOT NULL,
    original_name   TEXT,
    duration_min    INTEGER,
    rating          TEXT,
    genre           TEXT,
    synopsis        TEXT,
    poster_url      TEXT,          -- media[code=poster].sizes.medium, 107x160
    distributor     TEXT,
    -- Free metadata from the Cinemex billboard response; NULL for Cinepolis,
    -- whose API exposes none of it. `cast_list` rather than `cast` because
    -- CAST is a SQL keyword.
    director        TEXT,
    cast_list       TEXT,
    country         TEXT,
    year            TEXT,
    -- Real theatrical release from the API, NOT the date we first saw the film.
    -- `first_seen_date` is when the title entered our catalog, which for 65% of
    -- rows is just the day scraping started, and can lead the first showtime by
    -- up to a month for pre-sale titles. Anything reasoning about "new this
    -- week" must use this column.
    release_date    TEXT,
    first_seen_date TEXT NOT NULL,
    last_seen_date  TEXT NOT NULL,
    UNIQUE(chain, external_id)
);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    chain             TEXT NOT NULL DEFAULT 'cinepolis',
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    status            TEXT NOT NULL,
    theaters_total    INTEGER,
    theaters_scraped  INTEGER,
    theaters_failed   INTEGER,
    showings_written  INTEGER,
    error             TEXT
);

CREATE TABLE IF NOT EXISTS showings (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    theater_id   INTEGER NOT NULL REFERENCES theaters(id),
    movie_id     INTEGER NOT NULL REFERENCES movies(id),
    show_date    TEXT NOT NULL,
    formats      TEXT,            -- CSV: "2D,IMAX"
    languages    TEXT,            -- CSV: "es,en"
    scraped_at   TEXT NOT NULL,
    run_id       INTEGER NOT NULL REFERENCES scrape_runs(id),
    UNIQUE(theater_id, movie_id, show_date)
);

CREATE INDEX IF NOT EXISTS ix_showings_date         ON showings(show_date);
CREATE INDEX IF NOT EXISTS ix_showings_theater_date ON showings(theater_id, show_date);
CREATE INDEX IF NOT EXISTS ix_showings_movie_date   ON showings(movie_id, show_date);

CREATE TABLE IF NOT EXISTS theater_scrape_failures (
    run_id       INTEGER NOT NULL REFERENCES scrape_runs(id),
    theater_ref  TEXT    NOT NULL,
    error        TEXT    NOT NULL,
    attempt      INTEGER NOT NULL,
    PRIMARY KEY (run_id, theater_ref, attempt)
);

-- Per-showing data (one row per {theater, movie, datetime, format, language, screen}).
-- Populated by the optional `--showtimes` pass; up to ~16 days ahead per theater.
CREATE TABLE IF NOT EXISTS showtimes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    theater_id      INTEGER NOT NULL REFERENCES theaters(id),
    movie_id        INTEGER NOT NULL REFERENCES movies(id),
    show_date       TEXT    NOT NULL,              -- YYYY-MM-DD
    show_time       TEXT    NOT NULL,              -- HH:MM
    show_datetime   TEXT    NOT NULL,              -- YYYY-MM-DDTHH:MM:SS (cinema local)
    format          TEXT,                          -- e.g. "2D", "IMAX"
    language        TEXT,                          -- e.g. "ESP", "SUB"
    screen          TEXT,                          -- auditorium number
    session_id      TEXT,                          -- Vista session id
    experience      TEXT,                          -- e.g. "VIP", null when regular
    movie_vista_id  TEXT,
    cinema_vista_id TEXT,
    scraped_at      TEXT    NOT NULL,
    run_id          INTEGER NOT NULL REFERENCES scrape_runs(id),
    UNIQUE(theater_id, movie_id, show_datetime, format, language, screen)
);

CREATE INDEX IF NOT EXISTS ix_showtimes_date         ON showtimes(show_date);
CREATE INDEX IF NOT EXISTS ix_showtimes_theater_date ON showtimes(theater_id, show_date);
CREATE INDEX IF NOT EXISTS ix_showtimes_movie_date   ON showtimes(movie_id, show_date);
CREATE INDEX IF NOT EXISTS ix_showtimes_datetime     ON showtimes(show_datetime);

-- One-shot seat occupancy snapshot per screening, taken close to showtime.
-- (cinema_vista_id, session_id) is the natural Vista key — session_ids
-- are not unique across theaters.
CREATE TABLE IF NOT EXISTS seat_snapshots (
    cinema_vista_id TEXT    NOT NULL,
    session_id      TEXT    NOT NULL,
    theater_id      INTEGER NOT NULL REFERENCES theaters(id),
    movie_id        INTEGER          REFERENCES movies(id),
    show_datetime   TEXT    NOT NULL,
    taken_at        TEXT    NOT NULL,
    minutes_before  INTEGER NOT NULL,     -- taken_at - show_datetime, in minutes; negative means late
    sold            INTEGER,              -- null on error
    total_seats     INTEGER,              -- null on error
    by_area_json    TEXT,                 -- JSON: {"Tradicional":{"Empty":140,"Sold":9,...}}
    error           TEXT,                 -- null on success
    PRIMARY KEY (cinema_vista_id, session_id)
);

CREATE INDEX IF NOT EXISTS ix_seat_snapshots_datetime ON seat_snapshots(show_datetime);
CREATE INDEX IF NOT EXISTS ix_seat_snapshots_theater  ON seat_snapshots(theater_id);
CREATE INDEX IF NOT EXISTS ix_seat_snapshots_movie    ON seat_snapshots(movie_id);

-- Time-series seat data: many rows per screening, one per 5-min tick.
-- Populated by scripts/snapshot_ts.py (opt-in). Kept intentionally
-- separate from seat_snapshots so the analytical single-point-per-screening
-- table stays clean.
CREATE TABLE IF NOT EXISTS seat_timeseries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    cinema_vista_id TEXT    NOT NULL,
    session_id      TEXT    NOT NULL,
    theater_id      INTEGER NOT NULL REFERENCES theaters(id),
    movie_id        INTEGER          REFERENCES movies(id),
    show_datetime   TEXT    NOT NULL,
    taken_at        TEXT    NOT NULL,
    minutes_before  INTEGER NOT NULL,
    sold            INTEGER,
    total_seats     INTEGER,
    by_area_json    TEXT,
    error           TEXT,
    UNIQUE(cinema_vista_id, session_id, taken_at)
);

CREATE INDEX IF NOT EXISTS ix_seat_ts_session_time ON seat_timeseries(cinema_vista_id, session_id, taken_at);
CREATE INDEX IF NOT EXISTS ix_seat_ts_theater_dt   ON seat_timeseries(theater_id, show_datetime);

-- On-demand seat snapshots taken by scripts/snapshot_seats.py. Like
-- seat_timeseries it accumulates history (many rows per screening), but
-- it's driven manually over an arbitrary theater/date/min-time filter
-- rather than by the near-showtime cron. Kept separate so ad-hoc pokes
-- never pollute the automated seat_snapshots / seat_timeseries tables.
CREATE TABLE IF NOT EXISTS seat_manual_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    cinema_vista_id TEXT    NOT NULL,
    session_id      TEXT    NOT NULL,
    theater_id      INTEGER NOT NULL REFERENCES theaters(id),
    movie_id        INTEGER          REFERENCES movies(id),
    show_datetime   TEXT    NOT NULL,
    taken_at        TEXT    NOT NULL,
    minutes_before  INTEGER NOT NULL,
    sold            INTEGER,
    total_seats     INTEGER,
    by_area_json    TEXT,
    error           TEXT,
    UNIQUE(cinema_vista_id, session_id, taken_at)
);

CREATE INDEX IF NOT EXISTS ix_seat_manual_session_time ON seat_manual_snapshots(cinema_vista_id, session_id, taken_at);
CREATE INDEX IF NOT EXISTS ix_seat_manual_theater_dt   ON seat_manual_snapshots(theater_id, show_datetime);
"""

# One-time rebuild for databases created before `chain` existed. Everything
# already in such a file is by definition Cinepolis, so the new column is
# populated with that literal. Column lists are spelled out rather than
# `SELECT *` so the copy still lines up if the column order ever drifts.
_CHAIN_REBUILD_SQL = """
BEGIN;

CREATE TABLE theaters_chain_new (
    id                        INTEGER PRIMARY KEY,
    chain                     TEXT NOT NULL DEFAULT 'cinepolis',
    external_id               TEXT NOT NULL,
    name                      TEXT NOT NULL,
    city                      TEXT,
    state                     TEXT,
    address                   TEXT,
    latitude                  REAL,
    longitude                 REAL,
    url                       TEXT,
    first_seen_date           TEXT NOT NULL,
    last_seen_date            TEXT NOT NULL,
    consecutive_empty_scrapes INTEGER NOT NULL DEFAULT 0,
    last_scrape_at            TEXT,
    UNIQUE(chain, external_id)
);

INSERT INTO theaters_chain_new (
    id, chain, external_id, name, city, state, address, latitude, longitude,
    url, first_seen_date, last_seen_date, consecutive_empty_scrapes, last_scrape_at
)
SELECT id, 'cinepolis', external_id, name, city, state, address, latitude, longitude,
       url, first_seen_date, last_seen_date, consecutive_empty_scrapes, last_scrape_at
  FROM theaters;

DROP TABLE theaters;
ALTER TABLE theaters_chain_new RENAME TO theaters;

CREATE TABLE movies_chain_new (
    id              INTEGER PRIMARY KEY,
    chain           TEXT NOT NULL DEFAULT 'cinepolis',
    external_id     TEXT NOT NULL,
    title           TEXT NOT NULL,
    original_name   TEXT,
    duration_min    INTEGER,
    rating          TEXT,
    genre           TEXT,
    synopsis        TEXT,
    poster_url      TEXT,
    distributor     TEXT,
    director        TEXT,
    cast_list       TEXT,
    country         TEXT,
    year            TEXT,
    release_date    TEXT,
    first_seen_date TEXT NOT NULL,
    last_seen_date  TEXT NOT NULL,
    UNIQUE(chain, external_id)
);

INSERT INTO movies_chain_new (
    id, chain, external_id, title, original_name, duration_min, rating, genre,
    synopsis, poster_url, distributor, director, cast_list, country, year,
    release_date, first_seen_date, last_seen_date
)
SELECT id, 'cinepolis', external_id, title, original_name, duration_min, rating, genre,
       synopsis, poster_url, distributor, director, cast_list, country, year,
       release_date, first_seen_date, last_seen_date
  FROM movies;

DROP TABLE movies;
ALTER TABLE movies_chain_new RENAME TO movies;

COMMIT;
"""


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # The Cinepolis and Cinemex scrapes can overlap when Cinepolis runs
        # long. WAL lets a reader run alongside the writer, and the 60s busy
        # timeout makes a second writer wait instead of failing immediately
        # with "database is locked". WAL persists in the file once set.
        self.conn = sqlite3.connect(path, timeout=60)
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA busy_timeout = 60000")
        # Checkpoint every ~80 MB of WAL instead of SQLite's default 4 MB.
        # A theater's showtimes replace dirties ~1000 pages, so the default
        # checkpointed on every other commit, each time writing back pages
        # scattered across a 500 MB file on the Pi's SD card -- ~4s apiece,
        # which pushed the Cinemex scrape past its 20 min ceiling. Fewer,
        # larger checkpoints rewrite hot index pages once instead of each time.
        self.conn.execute("PRAGMA wal_autocheckpoint = 20000")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.row_factory = sqlite3.Row

    def init_schema(self) -> None:
        with self.conn:
            self.conn.executescript(SCHEMA)
        self._migrate()

    def _columns(self, table: str) -> set[str]:
        return {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def _migrate(self) -> None:
        """Add columns SCHEMA CREATE IF NOT EXISTS can't add to existing tables."""
        with self.conn:
            cols = self._columns("theaters")
            if "consecutive_empty_scrapes" not in cols:
                self.conn.execute(
                    "ALTER TABLE theaters ADD COLUMN "
                    "consecutive_empty_scrapes INTEGER NOT NULL DEFAULT 0"
                )
            if "last_scrape_at" not in cols:
                self.conn.execute(
                    "ALTER TABLE theaters ADD COLUMN last_scrape_at TEXT"
                )
            if "chain" not in self._columns("scrape_runs"):
                self.conn.execute(
                    "ALTER TABLE scrape_runs ADD COLUMN "
                    "chain TEXT NOT NULL DEFAULT 'cinepolis'"
                )
            movie_cols = self._columns("movies")
            for name in ("original_name", "distributor", "release_date",
                         "director", "cast_list", "country", "year"):
                if name not in movie_cols:
                    self.conn.execute(f"ALTER TABLE movies ADD COLUMN {name} TEXT")
        self._migrate_chain()

    def _migrate_chain(self) -> None:
        """Introduce `chain` and re-key on (chain, external_id).

        ALTER TABLE can add the column but cannot swap `external_id UNIQUE`
        for a composite unique, so a pre-chain database needs the full
        rebuild-and-rename dance. The integer `id` is carried over verbatim,
        which is what keeps the showings/showtimes/seat_* foreign keys valid
        across the swap.
        """
        if "chain" in self._columns("theaters"):
            return  # already migrated, or created fresh from SCHEMA

        log.info("db.migrate_chain.start", path=self.path)
        # PRAGMA foreign_keys is a no-op inside a transaction, so it has to be
        # set while none is open — hence the commit first.
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        try:
            # executescript, not `with self.conn`: the script carries its own
            # BEGIN/COMMIT so the rebuild is atomic on its own terms.
            self.conn.executescript(_CHAIN_REBUILD_SQL)
        finally:
            self.conn.execute("PRAGMA foreign_keys = ON")

        broken = self.conn.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            raise RuntimeError(
                f"chain migration left {len(broken)} dangling foreign keys; "
                "database has been left as-is for inspection"
            )
        log.info("db.migrate_chain.done")

    def close(self) -> None:
        self.conn.close()

    def upsert_theater(self, t, today: str, *, chain: str = "cinepolis") -> int:
        with self.conn:
            cur = self.conn.execute(
                """
                INSERT INTO theaters (chain, external_id, name, city, state, address,
                                      latitude, longitude, url,
                                      first_seen_date, last_seen_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chain, external_id) DO UPDATE SET
                    name           = excluded.name,
                    city           = excluded.city,
                    -- state/address come from Nominatim reverse-geocoding,
                    -- not from Cinepolis discovery. Preserve existing
                    -- backfilled values instead of clobbering with NULL.
                    state          = COALESCE(excluded.state, state),
                    address        = COALESCE(excluded.address, address),
                    latitude       = excluded.latitude,
                    longitude      = excluded.longitude,
                    url            = excluded.url,
                    last_seen_date = excluded.last_seen_date
                """,
                (chain, t.external_id, t.name, t.city, t.state, t.address,
                 t.latitude, t.longitude, t.url, today, today),
            )
            if cur.lastrowid and cur.rowcount == 1:
                return cur.lastrowid
            row = self.conn.execute(
                "SELECT id FROM theaters WHERE chain=? AND external_id=?",
                (chain, t.external_id),
            ).fetchone()
            return row["id"]

    def upsert_movie(self, m, today: str, *, chain: str = "cinepolis") -> int:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO movies (chain, external_id, title, original_name, duration_min,
                                    rating, genre, synopsis, poster_url,
                                    distributor, release_date,
                                    director, cast_list, country, year,
                                    first_seen_date, last_seen_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chain, external_id) DO UPDATE SET
                    title          = excluded.title,
                    duration_min   = excluded.duration_min,
                    rating         = excluded.rating,
                    genre          = excluded.genre,
                    synopsis       = excluded.synopsis,
                    -- These four only arrive from the national catalog query.
                    -- A theater-scoped response that omits them must not blank
                    -- what a previous run already learned.
                    original_name  = COALESCE(excluded.original_name, original_name),
                    poster_url     = COALESCE(excluded.poster_url, poster_url),
                    distributor    = COALESCE(excluded.distributor, distributor),
                    release_date   = COALESCE(excluded.release_date, release_date),
                    director       = COALESCE(excluded.director, director),
                    cast_list      = COALESCE(excluded.cast_list, cast_list),
                    country        = COALESCE(excluded.country, country),
                    year           = COALESCE(excluded.year, year),
                    last_seen_date = excluded.last_seen_date
                """,
                (chain, m.external_id, m.title, m.original_name, m.duration_min, m.rating,
                 m.genre, m.synopsis, m.poster_url, m.distributor, m.release_date,
                 m.director, m.cast_list, m.country, m.year,
                 today, today),
            )
            row = self.conn.execute(
                "SELECT id FROM movies WHERE chain=? AND external_id=?",
                (chain, m.external_id),
            ).fetchone()
            return row["id"]

    def start_run(self, started_at: str, *, chain: str = "cinepolis") -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO scrape_runs (chain, started_at, status) "
                "VALUES (?, ?, 'running')",
                (chain, started_at),
            )
            return cur.lastrowid

    def finish_run(
        self,
        run_id: int,
        *,
        finished_at: str,
        status: str,
        theaters_total: int | None = None,
        theaters_scraped: int | None = None,
        theaters_failed: int | None = None,
        showings_written: int | None = None,
        error: str | None = None,
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                UPDATE scrape_runs
                   SET finished_at=?, status=?, theaters_total=?,
                       theaters_scraped=?, theaters_failed=?,
                       showings_written=?, error=?
                 WHERE id=?
                """,
                (finished_at, status, theaters_total, theaters_scraped,
                 theaters_failed, showings_written, error, run_id),
            )

    def replace_showings_for_theater_day(
        self,
        *,
        theater_external_id: str,
        show_date: str,
        showings,
        run_id: int,
        scraped_at: str,
        chain: str = "cinepolis",
    ) -> int:
        theater_row = self.conn.execute(
            "SELECT id FROM theaters WHERE chain=? AND external_id=?",
            (chain, theater_external_id),
        ).fetchone()
        if not theater_row:
            raise ValueError(f"unknown theater external_id={theater_external_id!r}")
        theater_id = theater_row["id"]

        with self.conn:
            self.conn.execute(
                "DELETE FROM showings WHERE theater_id=? AND show_date=?",
                (theater_id, show_date),
            )
            written = 0
            for s in showings:
                mrow = self.conn.execute(
                    "SELECT id FROM movies WHERE chain=? AND external_id=?",
                    (chain, s.movie_external_id),
                ).fetchone()
                if not mrow:
                    raise ValueError(f"unknown movie external_id={s.movie_external_id!r}")
                self.conn.execute(
                    """
                    INSERT INTO showings (theater_id, movie_id, show_date,
                                          formats, languages, scraped_at, run_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (theater_id, mrow["id"], s.show_date,
                     s.formats, s.languages, scraped_at, run_id),
                )
                written += 1
            return written

    def replace_showtimes_for_theater(
        self,
        *,
        theater_external_id: str,
        from_date: str,
        showtimes,
        run_id: int,
        scraped_at: str,
        chain: str = "cinepolis",
    ) -> tuple[int, int]:
        """Replace all showtimes for a theater from `from_date` onwards.

        Skips (silently drops) any showtime whose movie_external_id isn't in
        the movies table — this filters out non-movie entries like themed
        food menus that Cinepolis serves through the same billboard call.

        Duplicate sessions for one screening are dropped too, logged as
        `showtimes.duplicate_session`. Note the dedupe can't fire when
        `screen` is NULL, since SQLite (like Postgres) treats NULLs in a
        UNIQUE key as distinct — no chain has produced that case so far.

        Returns (written, skipped_unknown_movie); `written` counts rows
        actually inserted, so duplicates are excluded from it.
        """
        theater_row = self.conn.execute(
            "SELECT id FROM theaters WHERE chain=? AND external_id=?",
            (chain, theater_external_id),
        ).fetchone()
        if not theater_row:
            raise ValueError(f"unknown theater external_id={theater_external_id!r}")
        theater_id = theater_row["id"]

        # Cache movie lookups.
        movie_ids: dict[str, int | None] = {}

        def movie_id_for(slug: str) -> int | None:
            if slug not in movie_ids:
                row = self.conn.execute(
                    "SELECT id FROM movies WHERE chain=? AND external_id=?",
                    (chain, slug),
                ).fetchone()
                movie_ids[slug] = row["id"] if row else None
            return movie_ids[slug]

        with self.conn:
            self.conn.execute(
                "DELETE FROM showtimes WHERE theater_id=? AND show_date>=?",
                (theater_id, from_date),
            )
            written = 0
            skipped = 0
            for s in showtimes:
                mid = movie_id_for(s.movie_external_id)
                if mid is None:
                    skipped += 1
                    continue
                cur = self.conn.execute(
                    """
                    INSERT INTO showtimes (theater_id, movie_id, show_date,
                                           show_time, show_datetime, format,
                                           language, screen, session_id,
                                           experience, movie_vista_id,
                                           cinema_vista_id, scraped_at, run_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(theater_id, movie_id, show_datetime,
                                format, language, screen) DO NOTHING
                    """,
                    (theater_id, mid, s.show_date, s.show_time, s.show_datetime,
                     s.format, s.language, s.screen, s.session_id, s.experience,
                     s.movie_vista_id, s.cinema_vista_id, scraped_at, run_id),
                )
                if cur.rowcount:
                    written += 1
                else:
                    # Same film, minute, screen, format and language under two
                    # Vista session ids -- one screening published twice, not
                    # two screenings. Keeping the first preserves the table's
                    # one-row-per-screening grain, which the seat snapshots and
                    # every occupancy figure downstream assume. Before the
                    # conflict target was here the duplicate aborted the whole
                    # transaction, rolling back the DELETE too, so one ghost
                    # session cost a theater its entire billboard on every run.
                    log.warning(
                        "showtimes.duplicate_session",
                        theater_id=theater_id,
                        movie_id=mid,
                        show_datetime=s.show_datetime,
                        screen=s.screen,
                        session_id=s.session_id,
                    )
            return written, skipped

    def insert_seat_snapshot(
        self,
        *,
        cinema_vista_id: str,
        session_id: str,
        theater_id: int,
        movie_id: int | None,
        show_datetime: str,
        taken_at: str,
        minutes_before: int,
        sold: int | None,
        total_seats: int | None,
        by_area_json: str | None,
        error: str | None,
    ) -> bool:
        """Insert a snapshot. Returns True if inserted, False if a snapshot
        already existed for this (cinema_vista_id, session_id)."""
        with self.conn:
            cur = self.conn.execute(
                """
                INSERT OR IGNORE INTO seat_snapshots (
                    cinema_vista_id, session_id, theater_id, movie_id,
                    show_datetime, taken_at, minutes_before,
                    sold, total_seats, by_area_json, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cinema_vista_id, session_id, theater_id, movie_id,
                 show_datetime, taken_at, minutes_before,
                 sold, total_seats, by_area_json, error),
            )
            return cur.rowcount > 0

    def insert_seat_timeseries(
        self,
        *,
        cinema_vista_id: str,
        session_id: str,
        theater_id: int,
        movie_id: int | None,
        show_datetime: str,
        taken_at: str,
        minutes_before: int,
        sold: int | None,
        total_seats: int | None,
        by_area_json: str | None,
        error: str | None,
    ) -> bool:
        """Insert one time-series data point. UNIQUE on (cvid, session, taken_at)
        keeps same-tick duplicates from same-tick reruns from stacking up."""
        with self.conn:
            cur = self.conn.execute(
                """
                INSERT OR IGNORE INTO seat_timeseries (
                    cinema_vista_id, session_id, theater_id, movie_id,
                    show_datetime, taken_at, minutes_before,
                    sold, total_seats, by_area_json, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cinema_vista_id, session_id, theater_id, movie_id,
                 show_datetime, taken_at, minutes_before,
                 sold, total_seats, by_area_json, error),
            )
            return cur.rowcount > 0

    def insert_seat_manual_snapshot(
        self,
        *,
        cinema_vista_id: str,
        session_id: str,
        theater_id: int,
        movie_id: int | None,
        show_datetime: str,
        taken_at: str,
        minutes_before: int,
        sold: int | None,
        total_seats: int | None,
        by_area_json: str | None,
        error: str | None,
    ) -> bool:
        """Insert one on-demand snapshot. UNIQUE(cvid, session, taken_at) makes
        same-second reruns a no-op while letting successive runs accumulate a
        history for the same screening."""
        with self.conn:
            cur = self.conn.execute(
                """
                INSERT OR IGNORE INTO seat_manual_snapshots (
                    cinema_vista_id, session_id, theater_id, movie_id,
                    show_datetime, taken_at, minutes_before,
                    sold, total_seats, by_area_json, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cinema_vista_id, session_id, theater_id, movie_id,
                 show_datetime, taken_at, minutes_before,
                 sold, total_seats, by_area_json, error),
            )
            return cur.rowcount > 0

    def mark_theater_scraped(
        self, *, theater_external_id: str, was_empty: bool, scraped_at: str,
        chain: str = "cinepolis",
    ) -> None:
        """Record the outcome of a theater's catalog scrape.

        Empty result increments `consecutive_empty_scrapes`; any non-empty
        result resets it to 0. `last_scrape_at` always updates.
        """
        with self.conn:
            if was_empty:
                self.conn.execute(
                    "UPDATE theaters "
                    "SET consecutive_empty_scrapes = consecutive_empty_scrapes + 1, "
                    "    last_scrape_at = ? "
                    "WHERE chain = ? AND external_id = ?",
                    (scraped_at, chain, theater_external_id),
                )
            else:
                self.conn.execute(
                    "UPDATE theaters "
                    "SET consecutive_empty_scrapes = 0, last_scrape_at = ? "
                    "WHERE chain = ? AND external_id = ?",
                    (scraped_at, chain, theater_external_id),
                )

    def get_fresh_theater_slugs(self, *, chain: str = "cinepolis") -> set[str]:
        """Theaters whose `last_scrape_at` is on or after today's local date.

        Used by `main.py --skip-fresh` (without `--showtimes`) to resume
        an aborted run without re-scraping what's already been done today.

        `last_scrape_at` is stored in UTC, so it has to be converted before
        being compared against a local date. Comparing the raw string instead
        silently over-matches whenever the local date is behind UTC's — after
        20:00 in UTC-4, yesterday's `2026-08-07T…+00:00` still sorts above
        today's local `2026-08-07`, and --skip-fresh then skips theaters that
        were never scraped today.
        """
        rows = self.conn.execute(
            "SELECT external_id FROM theaters "
            "WHERE chain = ? "
            "  AND date(last_scrape_at, 'localtime') >= date('now', 'localtime')",
            (chain,),
        ).fetchall()
        return {r["external_id"] for r in rows}

    def get_theaters_with_fresh_showtimes(self, *, chain: str = "cinepolis") -> set[str]:
        """Theaters with at least one showtimes row scraped today (local time).

        Used by `--skip-fresh` in combination with `--showtimes` — since
        `last_scrape_at` is updated by the catalog pass alone, checking it
        would incorrectly mark a theater "fresh" when only its catalog
        was refreshed today but showtimes are still stale.

        `scraped_at` is UTC and has to be converted first, for the same reason
        as `get_fresh_theater_slugs` above.
        """
        rows = self.conn.execute(
            """
            SELECT DISTINCT t.external_id
            FROM theaters t
            JOIN showtimes s ON s.theater_id = t.id
            WHERE t.chain = ?
              AND date(s.scraped_at, 'localtime') >= date('now', 'localtime')
            """,
            (chain,),
        ).fetchall()
        return {r["external_id"] for r in rows}

    def get_dark_theater_slugs(
        self, *, empty_threshold: int = 3, recheck_after_days: int = 7,
        chain: str = "cinepolis",
    ) -> set[str]:
        """Return external_ids of theaters we should skip this run.

        A theater is "dark" if it has returned empty >= `empty_threshold`
        consecutive times AND was last checked within `recheck_after_days`
        days. Older dark theaters get re-tested to avoid permanently
        blacklisting a theater that comes back online.
        """
        rows = self.conn.execute(
            """
            SELECT external_id FROM theaters
            WHERE chain = ?
              AND consecutive_empty_scrapes >= ?
              AND last_scrape_at IS NOT NULL
              AND julianday('now') - julianday(last_scrape_at) < ?
            """,
            (chain, empty_threshold, recheck_after_days),
        ).fetchall()
        return {r["external_id"] for r in rows}

    def record_failure(self, *, run_id: int, theater_ref: str, error: str, attempt: int) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO theater_scrape_failures
                    (run_id, theater_ref, error, attempt)
                VALUES (?, ?, ?, ?)
                """,
                (run_id, theater_ref, error, attempt),
            )
