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
        "INSERT INTO showings(theater_id, movie_id, show_date, "
        "formats, languages, scraped_at, run_id) "
        "VALUES (1, 1, '2026-07-20', '2D', 'es', '2026-07-20T06:00:00', 1)"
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
        Showing("t1", "m1", "2026-07-20", "2D", "es"),
        Showing("t1", "m1", "2026-07-20", "IMAX", "en"),  # same day, same movie — different formats but same UNIQUE key by (t,m,d) → second overwrites first
    ]
    # NOTE: the UNIQUE(theater_id, movie_id, show_date) means only ONE row per (t,m,d) — the parser must aggregate formats/languages BEFORE calling this writer.
    # We test single-listing per (t,m,d) to reflect intended usage.
    listings = [Showing("t1", "m1", "2026-07-20", "2D,IMAX", "es,en")]
    n = db.replace_showings_for_theater_day(
        theater_external_id="t1", show_date="2026-07-20",
        showings=listings, run_id=run_id, scraped_at="2026-07-20T06:00:00",
    )
    assert n == 1

    # rerun same day with different data → old gone, new in place
    n = db.replace_showings_for_theater_day(
        theater_external_id="t1", show_date="2026-07-20",
        showings=[Showing("t1", "m1", "2026-07-20", "4DX", "es")],
        run_id=run_id, scraped_at="2026-07-20T06:05:00",
    )
    assert n == 1

    rows = db.conn.execute(
        "SELECT formats, languages FROM showings WHERE theater_id=1 AND show_date='2026-07-20'"
    ).fetchall()
    assert [(r["formats"], r["languages"]) for r in rows] == [("4DX", "es")]


def test_record_failure():
    db = _fresh_db()
    run_id = db.start_run(started_at="2026-07-20T06:00:00")
    db.record_failure(run_id=run_id, theater_ref="cnp-999", error="timeout", attempt=1)
    db.record_failure(run_id=run_id, theater_ref="cnp-999", error="challenge", attempt=2)

    rows = db.conn.execute(
        "SELECT attempt, error FROM theater_scrape_failures WHERE theater_ref='cnp-999' ORDER BY attempt"
    ).fetchall()
    assert [(r["attempt"], r["error"]) for r in rows] == [(1, "timeout"), (2, "challenge")]
