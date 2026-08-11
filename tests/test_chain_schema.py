"""The `chain` dimension: isolation between chains, and the migration onto it.

The migration test matters most — it is what stands between a schema change
and a 112 MB production database whose foreign keys all point at `theaters.id`
and `movies.id`.
"""
import sqlite3

import pytest

from theater_scraper.db import Database
from theater_scraper.models import Movie, Showtime, Theater


def _fresh_db():
    db = Database(":memory:")
    db.init_schema()
    return db


# --------------------------------------------------------------------------
# Schema shape
# --------------------------------------------------------------------------

@pytest.mark.parametrize("table", ["theaters", "movies", "scrape_runs"])
def test_chain_column_exists_and_defaults_to_cinepolis(table):
    db = _fresh_db()
    cols = {r[1]: r for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()}
    assert "chain" in cols, f"{table} is missing the chain column"
    assert cols["chain"][4] == "'cinepolis'", f"{table}.chain default changed"
    assert cols["chain"][3] == 1, f"{table}.chain must be NOT NULL"


@pytest.mark.parametrize("table", ["theaters", "movies"])
def test_external_id_is_unique_per_chain_not_globally(table):
    db = _fresh_db()
    cols = "external_id, title" if table == "movies" else "external_id, name"
    ins = (
        f"INSERT INTO {table}(chain, {cols}, first_seen_date, last_seen_date) "
        "VALUES (?, 'shared-id', 'X', '2026-08-10', '2026-08-10')"
    )
    # The same external_id under two chains is two distinct rows...
    db.conn.execute(ins, ("cinepolis",))
    db.conn.execute(ins, ("cinemex",))
    assert db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 2

    # ...but a repeat within one chain still collides.
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute(ins, ("cinemex",))


# --------------------------------------------------------------------------
# Write-path isolation
# --------------------------------------------------------------------------

def test_upsert_theater_keys_on_chain():
    db = _fresh_db()
    a = db.upsert_theater(
        Theater(external_id="1", name="Cinepolis One"), today="2026-08-10",
        chain="cinepolis",
    )
    b = db.upsert_theater(
        Theater(external_id="1", name="Cinemex One"), today="2026-08-10",
        chain="cinemex",
    )
    assert a != b, "same external_id under different chains must not collide"

    # Re-upserting one chain leaves the other's name alone.
    db.upsert_theater(
        Theater(external_id="1", name="Cinemex One Renamed"), today="2026-08-11",
        chain="cinemex",
    )
    names = dict(db.conn.execute("SELECT chain, name FROM theaters").fetchall())
    assert names == {"cinepolis": "Cinepolis One", "cinemex": "Cinemex One Renamed"}


def test_upsert_movie_keys_on_chain_and_stores_new_metadata():
    db = _fresh_db()
    db.upsert_movie(Movie(external_id="99", title="Dune"), today="2026-08-10",
                    chain="cinepolis")
    db.upsert_movie(
        Movie(external_id="99", title="Duna", director="D. Villeneuve",
              cast_list="T. Chalamet", country="Estados Unidos", year="2026"),
        today="2026-08-10", chain="cinemex",
    )
    rows = {
        r["chain"]: r
        for r in db.conn.execute(
            "SELECT chain, title, director, cast_list, country, year FROM movies"
        ).fetchall()
    }
    assert rows["cinepolis"]["title"] == "Dune"
    assert rows["cinepolis"]["director"] is None
    assert rows["cinemex"]["director"] == "D. Villeneuve"
    assert rows["cinemex"]["cast_list"] == "T. Chalamet"
    assert rows["cinemex"]["country"] == "Estados Unidos"
    assert rows["cinemex"]["year"] == "2026"


def test_replace_showtimes_resolves_ids_within_its_own_chain():
    """Both chains use external_id "1"; each must write against its own rows."""
    db = _fresh_db()
    for chain in ("cinepolis", "cinemex"):
        db.upsert_theater(Theater(external_id="1", name=f"{chain} T"),
                          today="2026-08-10", chain=chain)
        db.upsert_movie(Movie(external_id="1", title=f"{chain} M"),
                        today="2026-08-10", chain=chain)
    run = db.start_run("2026-08-10T06:00:00", chain="cinemex")

    written, skipped = db.replace_showtimes_for_theater(
        theater_external_id="1",
        from_date="2026-08-10",
        showtimes=[Showtime(
            theater_external_id="1", movie_external_id="1",
            show_datetime="2026-08-10T18:00:00", show_date="2026-08-10",
            show_time="18:00", format="traditional", language="ESP", screen="7",
        )],
        run_id=run, scraped_at="2026-08-10T06:00:00", chain="cinemex",
    )
    assert (written, skipped) == (1, 0)

    row = db.conn.execute(
        "SELECT t.chain AS tchain, m.chain AS mchain FROM showtimes s "
        "JOIN theaters t ON t.id = s.theater_id "
        "JOIN movies m   ON m.id = s.movie_id"
    ).fetchone()
    assert row["tchain"] == "cinemex" and row["mchain"] == "cinemex"


def test_freshness_and_dark_queries_are_chain_scoped():
    db = _fresh_db()
    for chain in ("cinepolis", "cinemex"):
        db.upsert_theater(Theater(external_id="1", name="T"),
                          today="2026-08-10", chain=chain)
    # Only the Cinemex theater gets scraped, and only it goes dark.
    db.mark_theater_scraped(theater_external_id="1", was_empty=True,
                            scraped_at="2026-08-10T06:00:00", chain="cinemex")
    db.conn.execute(
        "UPDATE theaters SET consecutive_empty_scrapes = 5, "
        "last_scrape_at = datetime('now') WHERE chain = 'cinemex'"
    )
    db.conn.commit()

    assert db.get_dark_theater_slugs(chain="cinemex") == {"1"}
    assert db.get_dark_theater_slugs(chain="cinepolis") == set()
    assert db.get_fresh_theater_slugs(chain="cinepolis") == set()


def test_start_run_records_its_chain():
    db = _fresh_db()
    db.start_run("2026-08-10T06:00:00", chain="cinemex")
    assert db.conn.execute("SELECT chain FROM scrape_runs").fetchone()[0] == "cinemex"


# --------------------------------------------------------------------------
# Migration off the pre-chain schema
# --------------------------------------------------------------------------

# The exact shape of theaters/movies before `chain` existed, including the
# `external_id TEXT UNIQUE` that the rebuild has to replace.
_PRE_CHAIN_SCHEMA = """
CREATE TABLE theaters (
    id INTEGER PRIMARY KEY, external_id TEXT UNIQUE, name TEXT NOT NULL,
    city TEXT, state TEXT, address TEXT, latitude REAL, longitude REAL, url TEXT,
    first_seen_date TEXT NOT NULL, last_seen_date TEXT NOT NULL,
    consecutive_empty_scrapes INTEGER NOT NULL DEFAULT 0, last_scrape_at TEXT
);
CREATE TABLE movies (
    id INTEGER PRIMARY KEY, external_id TEXT UNIQUE, title TEXT NOT NULL,
    original_name TEXT, duration_min INTEGER, rating TEXT, genre TEXT,
    synopsis TEXT, poster_url TEXT, distributor TEXT, release_date TEXT,
    first_seen_date TEXT NOT NULL, last_seen_date TEXT NOT NULL
);
CREATE TABLE scrape_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL,
    finished_at TEXT, status TEXT NOT NULL, theaters_total INTEGER,
    theaters_scraped INTEGER, theaters_failed INTEGER, showings_written INTEGER,
    error TEXT
);
CREATE TABLE showtimes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    theater_id INTEGER NOT NULL REFERENCES theaters(id),
    movie_id INTEGER NOT NULL REFERENCES movies(id),
    show_date TEXT NOT NULL, show_time TEXT NOT NULL, show_datetime TEXT NOT NULL,
    format TEXT, language TEXT, screen TEXT, session_id TEXT, experience TEXT,
    movie_vista_id TEXT, cinema_vista_id TEXT, scraped_at TEXT NOT NULL,
    run_id INTEGER NOT NULL REFERENCES scrape_runs(id),
    UNIQUE(theater_id, movie_id, show_datetime, format, language, screen)
);
INSERT INTO theaters(id, external_id, name, state, first_seen_date, last_seen_date)
VALUES (7, 'cinepolis-ajusco-cdmx', 'Ajusco', 'Ciudad de México', '2026-07-01', '2026-08-10');
INSERT INTO movies(id, external_id, title, distributor, first_seen_date, last_seen_date)
VALUES (3, 'toy-story-5', 'Toy Story 5', 'Disney', '2026-07-01', '2026-08-10');
INSERT INTO scrape_runs(id, started_at, status) VALUES (1, '2026-08-10T06:00:00', 'ok');
INSERT INTO showtimes(theater_id, movie_id, show_date, show_time, show_datetime,
                      format, language, screen, scraped_at, run_id)
VALUES (7, 3, '2026-08-10', '18:00', '2026-08-10T18:00:00', '2D', 'ESP', '4',
        '2026-08-10T06:00:00', 1);
"""


@pytest.fixture
def pre_chain_db(tmp_path):
    """A database on the old schema, with a showtime whose FKs must survive."""
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(_PRE_CHAIN_SCHEMA)
    conn.commit()
    conn.close()
    return str(path)


def test_migration_backfills_chain_and_preserves_rows(pre_chain_db):
    db = Database(pre_chain_db)
    db.init_schema()

    theater = db.conn.execute(
        "SELECT id, chain, external_id, state FROM theaters"
    ).fetchone()
    assert theater["id"] == 7, "surrogate id must survive — FKs point at it"
    assert theater["chain"] == "cinepolis"
    assert theater["external_id"] == "cinepolis-ajusco-cdmx"
    assert theater["state"] == "Ciudad de México", "backfilled state must survive"

    movie = db.conn.execute(
        "SELECT id, chain, title, distributor, director FROM movies"
    ).fetchone()
    assert (movie["id"], movie["chain"]) == (3, "cinepolis")
    assert movie["distributor"] == "Disney"
    assert movie["director"] is None, "new column arrives empty"

    assert db.conn.execute("SELECT chain FROM scrape_runs").fetchone()[0] == "cinepolis"


def test_migration_keeps_foreign_keys_intact(pre_chain_db):
    db = Database(pre_chain_db)
    db.init_schema()

    assert db.conn.execute("PRAGMA foreign_key_check").fetchall() == []
    joined = db.conn.execute(
        "SELECT t.external_id AS t, m.external_id AS m FROM showtimes s "
        "JOIN theaters t ON t.id = s.theater_id "
        "JOIN movies m   ON m.id = s.movie_id"
    ).fetchone()
    assert joined["t"] == "cinepolis-ajusco-cdmx"
    assert joined["m"] == "toy-story-5"
    assert db.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1, \
        "foreign key enforcement must be restored after the rebuild"


def test_migration_installs_the_composite_unique(pre_chain_db):
    """The whole point of the rebuild: external_id alone is no longer unique."""
    db = Database(pre_chain_db)
    db.init_schema()

    db.upsert_theater(
        Theater(external_id="cinepolis-ajusco-cdmx", name="Ajusco (Cinemex)"),
        today="2026-08-10", chain="cinemex",
    )
    assert db.conn.execute("SELECT COUNT(*) FROM theaters").fetchone()[0] == 2


def test_migration_is_idempotent(pre_chain_db):
    db = Database(pre_chain_db)
    db.init_schema()
    db.init_schema()  # second boot must not rebuild or duplicate anything
    assert db.conn.execute("SELECT COUNT(*) FROM theaters").fetchone()[0] == 1
    assert db.conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE name LIKE '%_chain_new'"
    ).fetchone()[0] == 0, "scratch tables must not be left behind"
