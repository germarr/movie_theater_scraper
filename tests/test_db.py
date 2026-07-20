import sqlite3

from cinepolis_scraper.db import Database


def test_init_creates_all_tables():
    db = Database(":memory:")
    db.init_schema()

    rows = db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    names = {r[0] for r in rows}

    assert names >= {
        "theaters", "movies", "showings",
        "scrape_runs", "theater_scrape_failures",
    }


def test_init_is_idempotent():
    db = Database(":memory:")
    db.init_schema()
    db.init_schema()  # must not raise


def test_showings_composite_unique():
    db = Database(":memory:")
    db.init_schema()
    # seed theater, movie, run
    db.conn.execute(
        "INSERT INTO theaters(id, external_id, name, first_seen_date, last_seen_date) "
        "VALUES (1, 't1', 'T1', '2026-07-20', '2026-07-20')"
    )
    db.conn.execute(
        "INSERT INTO movies(id, external_id, title, first_seen_date, last_seen_date) "
        "VALUES (1, 'm1', 'M1', '2026-07-20', '2026-07-20')"
    )
    db.conn.execute(
        "INSERT INTO scrape_runs(id, started_at, status) VALUES (1, '2026-07-20T06:00:00', 'running')"
    )
    insert = (
        "INSERT INTO showings(theater_id, movie_id, show_date, show_time, "
        "format, language, room, booking_url, scraped_at, run_id) "
        "VALUES (1, 1, '2026-07-20', '19:00', '2D', 'SUB', 'S1', NULL, '2026-07-20T06:00:00', 1)"
    )
    db.conn.execute(insert)
    try:
        db.conn.execute(insert)
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("expected UNIQUE constraint violation")


from cinepolis_scraper.models import Movie, Theater


def _fresh_db():
    db = Database(":memory:")
    db.init_schema()
    return db


def test_upsert_theater_inserts():
    db = _fresh_db()
    t = Theater(external_id="cnp-001", name="Plaza U", city="CDMX", state="CDMX")
    tid = db.upsert_theater(t, today="2026-07-20")

    row = db.conn.execute("SELECT * FROM theaters WHERE id=?", (tid,)).fetchone()
    assert row["external_id"] == "cnp-001"
    assert row["name"] == "Plaza U"
    assert row["first_seen_date"] == "2026-07-20"
    assert row["last_seen_date"] == "2026-07-20"


def test_upsert_theater_updates_last_seen():
    db = _fresh_db()
    t = Theater(external_id="cnp-001", name="Plaza U")
    db.upsert_theater(t, today="2026-07-19")
    db.upsert_theater(t, today="2026-07-20")

    row = db.conn.execute(
        "SELECT first_seen_date, last_seen_date FROM theaters WHERE external_id='cnp-001'"
    ).fetchone()
    assert row["first_seen_date"] == "2026-07-19"
    assert row["last_seen_date"] == "2026-07-20"


def test_upsert_movie_inserts_and_updates():
    db = _fresh_db()
    m = Movie(external_id="mv-1", title="Dune", duration_min=160)
    mid = db.upsert_movie(m, today="2026-07-20")

    db.upsert_movie(Movie(external_id="mv-1", title="Dune (updated)", duration_min=165), today="2026-07-21")

    row = db.conn.execute("SELECT * FROM movies WHERE id=?", (mid,)).fetchone()
    assert row["title"] == "Dune (updated)"
    assert row["duration_min"] == 165
    assert row["first_seen_date"] == "2026-07-20"
    assert row["last_seen_date"] == "2026-07-21"
