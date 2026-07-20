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


from cinepolis_scraper.models import Showing


def test_start_and_finish_run():
    db = _fresh_db()
    run_id = db.start_run(started_at="2026-07-20T06:00:00")
    row = db.conn.execute("SELECT * FROM scrape_runs WHERE id=?", (run_id,)).fetchone()
    assert row["status"] == "running"

    db.finish_run(run_id, finished_at="2026-07-20T06:10:00", status="ok",
                  theaters_total=100, theaters_scraped=98, theaters_failed=2,
                  showings_written=1234)
    row = db.conn.execute("SELECT * FROM scrape_runs WHERE id=?", (run_id,)).fetchone()
    assert row["status"] == "ok"
    assert row["theaters_scraped"] == 98
    assert row["showings_written"] == 1234


def _seed_run_theater_movie(db):
    db.conn.execute(
        "INSERT INTO theaters(id, external_id, name, first_seen_date, last_seen_date) "
        "VALUES (1, 't1', 'T1', '2026-07-20', '2026-07-20')"
    )
    db.conn.execute(
        "INSERT INTO movies(id, external_id, title, first_seen_date, last_seen_date) "
        "VALUES (1, 'm1', 'M1', '2026-07-20', '2026-07-20')"
    )
    return db.start_run(started_at="2026-07-20T06:00:00")


def test_replace_showings_for_theater_day():
    db = _fresh_db()
    run_id = _seed_run_theater_movie(db)

    first = [
        Showing("t1", "m1", "2026-07-20", "19:00", "2D", "SUB", "S1"),
        Showing("t1", "m1", "2026-07-20", "22:00", "2D", "SUB", "S1"),
    ]
    n = db.replace_showings_for_theater_day(
        theater_external_id="t1", show_date="2026-07-20",
        showings=first, run_id=run_id, scraped_at="2026-07-20T06:00:00",
    )
    assert n == 2

    # rerun same day with different set → old ones gone
    second = [Showing("t1", "m1", "2026-07-20", "20:30", "IMAX", "SUB", "S3")]
    n = db.replace_showings_for_theater_day(
        theater_external_id="t1", show_date="2026-07-20",
        showings=second, run_id=run_id, scraped_at="2026-07-20T06:05:00",
    )
    assert n == 1

    rows = db.conn.execute(
        "SELECT show_time, format FROM showings WHERE theater_id=1 AND show_date='2026-07-20' ORDER BY show_time"
    ).fetchall()
    assert [(r["show_time"], r["format"]) for r in rows] == [("20:30", "IMAX")]


def test_record_failure():
    db = _fresh_db()
    run_id = db.start_run(started_at="2026-07-20T06:00:00")
    db.record_failure(run_id=run_id, theater_ref="cnp-999", error="timeout", attempt=1)
    db.record_failure(run_id=run_id, theater_ref="cnp-999", error="challenge", attempt=2)

    rows = db.conn.execute(
        "SELECT attempt, error FROM theater_scrape_failures WHERE theater_ref='cnp-999' ORDER BY attempt"
    ).fetchall()
    assert [(r["attempt"], r["error"]) for r in rows] == [(1, "timeout"), (2, "challenge")]
