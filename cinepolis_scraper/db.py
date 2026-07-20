"""SQLite schema and connection wrapper."""
from __future__ import annotations
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS theaters (
    id              INTEGER PRIMARY KEY,
    external_id     TEXT UNIQUE,
    name            TEXT NOT NULL,
    city            TEXT,
    state           TEXT,
    address         TEXT,
    latitude        REAL,
    longitude       REAL,
    url             TEXT,
    first_seen_date TEXT NOT NULL,
    last_seen_date  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS movies (
    id              INTEGER PRIMARY KEY,
    external_id     TEXT UNIQUE,
    title           TEXT NOT NULL,
    duration_min    INTEGER,
    rating          TEXT,
    genre           TEXT,
    synopsis        TEXT,
    poster_url      TEXT,
    first_seen_date TEXT NOT NULL,
    last_seen_date  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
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
    show_time    TEXT NOT NULL,
    format       TEXT,
    language     TEXT,
    room         TEXT,
    booking_url  TEXT,
    scraped_at   TEXT NOT NULL,
    run_id       INTEGER NOT NULL REFERENCES scrape_runs(id),
    UNIQUE(theater_id, movie_id, show_date, show_time, format, language, room)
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
"""


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.row_factory = sqlite3.Row

    def init_schema(self) -> None:
        with self.conn:
            self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def upsert_theater(self, t, today: str) -> int:
        with self.conn:
            cur = self.conn.execute(
                """
                INSERT INTO theaters (external_id, name, city, state, address,
                                      latitude, longitude, url,
                                      first_seen_date, last_seen_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(external_id) DO UPDATE SET
                    name           = excluded.name,
                    city           = excluded.city,
                    state          = excluded.state,
                    address        = excluded.address,
                    latitude       = excluded.latitude,
                    longitude      = excluded.longitude,
                    url            = excluded.url,
                    last_seen_date = excluded.last_seen_date
                """,
                (t.external_id, t.name, t.city, t.state, t.address,
                 t.latitude, t.longitude, t.url, today, today),
            )
            if cur.lastrowid and cur.rowcount == 1:
                return cur.lastrowid
            row = self.conn.execute(
                "SELECT id FROM theaters WHERE external_id=?", (t.external_id,)
            ).fetchone()
            return row["id"]

    def upsert_movie(self, m, today: str) -> int:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO movies (external_id, title, duration_min, rating,
                                    genre, synopsis, poster_url,
                                    first_seen_date, last_seen_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(external_id) DO UPDATE SET
                    title          = excluded.title,
                    duration_min   = excluded.duration_min,
                    rating         = excluded.rating,
                    genre          = excluded.genre,
                    synopsis       = excluded.synopsis,
                    poster_url     = excluded.poster_url,
                    last_seen_date = excluded.last_seen_date
                """,
                (m.external_id, m.title, m.duration_min, m.rating,
                 m.genre, m.synopsis, m.poster_url, today, today),
            )
            row = self.conn.execute(
                "SELECT id FROM movies WHERE external_id=?", (m.external_id,)
            ).fetchone()
            return row["id"]
