import datetime as dt
import sqlite3
import time
from zoneinfo import ZoneInfo

import pytest

from theater_scraper.db import Database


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
        "showtimes",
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


from theater_scraper.models import Movie, Theater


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


def test_upsert_theater_preserves_state_and_address_when_new_values_are_null():
    """Regression: state/address come from Nominatim, not discovery. Discovery
    upserts must not overwrite backfilled values with NULL."""
    db = _fresh_db()
    # First upsert: discovery inserts with no state/address (typical)
    t = Theater(external_id="cnp-001", name="Plaza U", city="CDMX")
    db.upsert_theater(t, today="2026-07-19")
    # Backfill script fills in state + address
    db.conn.execute(
        "UPDATE theaters SET state=?, address=? WHERE external_id=?",
        ("Ciudad de México", "Av. Insurgentes Sur 1725, CDMX", "cnp-001"),
    )
    db.conn.commit()
    # Next discovery: still no state/address in the Theater dataclass
    db.upsert_theater(t, today="2026-07-20")

    row = db.conn.execute(
        "SELECT state, address FROM theaters WHERE external_id='cnp-001'"
    ).fetchone()
    assert row["state"] == "Ciudad de México"
    assert row["address"] == "Av. Insurgentes Sur 1725, CDMX"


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


from theater_scraper.models import Showing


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


def test_mark_theater_scraped_increments_and_resets():
    db = _fresh_db()
    db.conn.execute(
        "INSERT INTO theaters(id, external_id, name, first_seen_date, last_seen_date) "
        "VALUES (1, 'cnp-x', 'X', '2026-07-20', '2026-07-20')"
    )

    # First empty scrape: 0 → 1
    db.mark_theater_scraped(
        theater_external_id="cnp-x", was_empty=True, scraped_at="2026-07-22T06:00:00",
    )
    row = db.conn.execute(
        "SELECT consecutive_empty_scrapes, last_scrape_at FROM theaters WHERE external_id='cnp-x'"
    ).fetchone()
    assert row["consecutive_empty_scrapes"] == 1
    assert row["last_scrape_at"] == "2026-07-22T06:00:00"

    # Second empty scrape: 1 → 2
    db.mark_theater_scraped(
        theater_external_id="cnp-x", was_empty=True, scraped_at="2026-07-23T06:00:00",
    )
    assert db.conn.execute(
        "SELECT consecutive_empty_scrapes FROM theaters WHERE external_id='cnp-x'"
    ).fetchone()["consecutive_empty_scrapes"] == 2

    # A non-empty scrape: back to 0
    db.mark_theater_scraped(
        theater_external_id="cnp-x", was_empty=False, scraped_at="2026-07-24T06:00:00",
    )
    assert db.conn.execute(
        "SELECT consecutive_empty_scrapes FROM theaters WHERE external_id='cnp-x'"
    ).fetchone()["consecutive_empty_scrapes"] == 0


def test_get_fresh_theater_slugs_returns_only_todays_scrapes():
    db = _fresh_db()
    for i, (slug, days_ago) in enumerate([
        ("cnp-never",  None),
        ("cnp-today",  0),
        ("cnp-yesterday", 1),
        ("cnp-week-old",  7),
    ], start=1):
        if days_ago is None:
            db.conn.execute(
                "INSERT INTO theaters(id, external_id, name, first_seen_date, last_seen_date) "
                "VALUES (?, ?, ?, '2026-07-20', '2026-07-20')",
                (i, slug, slug),
            )
        else:
            # Seed the format the scraper actually writes: UTC, ISO-8601, with
            # an explicit +00:00 offset.
            db.conn.execute(
                "INSERT INTO theaters(id, external_id, name, first_seen_date, last_seen_date, last_scrape_at) "
                "VALUES (?, ?, ?, '2026-07-20', '2026-07-20', "
                f"strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-{days_ago} days'))",
                (i, slug, slug),
            )
    db.conn.commit()

    assert db.get_fresh_theater_slugs() == {"cnp-today"}


def test_get_theaters_with_fresh_showtimes_ignores_stale_showtime_rows():
    db = _fresh_db()
    # Seed two theaters + a movie + a scrape run.
    db.conn.execute(
        "INSERT INTO theaters(id, external_id, name, first_seen_date, last_seen_date) "
        "VALUES (1, 'cnp-fresh', 'F', '2026-07-20', '2026-07-20'), "
        "       (2, 'cnp-stale', 'S', '2026-07-20', '2026-07-20')"
    )
    db.conn.execute(
        "INSERT INTO movies(id, external_id, title, first_seen_date, last_seen_date) "
        "VALUES (1, 'm1', 'M1', '2026-07-20', '2026-07-20')"
    )
    run_id = db.start_run(started_at="2026-07-22T06:00:00")
    # `scraped_at` is written in UTC with an explicit offset, not local time.
    # cnp-fresh: showtime scraped today
    db.conn.execute(
        "INSERT INTO showtimes(theater_id, movie_id, show_date, show_time, show_datetime, "
        "scraped_at, run_id) VALUES (1, 1, '2026-07-25', '19:00', "
        "'2026-07-25T19:00:00', strftime('%Y-%m-%dT%H:%M:%S+00:00','now'), ?)", (run_id,),
    )
    # cnp-stale: showtime scraped yesterday
    db.conn.execute(
        "INSERT INTO showtimes(theater_id, movie_id, show_date, show_time, show_datetime, "
        "scraped_at, run_id) VALUES (2, 1, '2026-07-25', '19:00', "
        "'2026-07-25T19:00:00', strftime('%Y-%m-%dT%H:%M:%S+00:00','now','-1 day'), ?)",
        (run_id,),
    )
    db.conn.commit()

    assert db.get_theaters_with_fresh_showtimes() == {"cnp-fresh"}


def test_get_dark_theater_slugs_applies_threshold_and_recheck_window():
    db = _fresh_db()
    # Seed:
    # cnp-active     : 0 empties → active
    # cnp-recent     : 3 empties, checked today → dark, skip
    # cnp-stale      : 3 empties, checked 10 days ago → re-check due, don't skip
    # cnp-just-below : 2 empties → still active
    for i, (slug, empties, days_ago) in enumerate([
        ("cnp-active", 0, 0),
        ("cnp-recent", 3, 0),
        ("cnp-stale", 3, 10),
        ("cnp-just-below", 2, 0),
    ], start=1):
        db.conn.execute(
            "INSERT INTO theaters(id, external_id, name, first_seen_date, last_seen_date, "
            "consecutive_empty_scrapes, last_scrape_at) "
            f"VALUES ({i}, ?, ?, '2026-07-20', '2026-07-20', ?, datetime('now', '-{days_ago} days'))",
            (slug, slug, empties),
        )
    db.conn.commit()

    dark = db.get_dark_theater_slugs(empty_threshold=3, recheck_after_days=7)
    assert dark == {"cnp-recent"}


def test_record_failure():
    db = _fresh_db()
    run_id = db.start_run(started_at="2026-07-20T06:00:00")
    db.record_failure(run_id=run_id, theater_ref="cnp-999", error="timeout", attempt=1)
    db.record_failure(run_id=run_id, theater_ref="cnp-999", error="challenge", attempt=2)

    rows = db.conn.execute(
        "SELECT attempt, error FROM theater_scrape_failures WHERE theater_ref='cnp-999' ORDER BY attempt"
    ).fetchall()
    assert [(r["attempt"], r["error"]) for r in rows] == [(1, "timeout"), (2, "challenge")]


from theater_scraper.models import Showtime


def test_replace_showtimes_writes_and_filters_unknown_movies():
    db = _fresh_db()
    run_id = _seed_run_theater_movie(db)

    times = [
        Showtime("t1", "m1", "2026-07-25T18:00:00", "2026-07-25", "18:00",
                 format="2D", language="ESP", screen="5", session_id="s1"),
        Showtime("t1", "m1", "2026-07-25T21:00:00", "2026-07-25", "21:00",
                 format="IMAX", language="SUB", screen="7", session_id="s2"),
        # Should be filtered out — movie 'menu-tematico-x' isn't in movies table
        Showtime("t1", "menu-tematico-x", "2026-07-25T20:00:00", "2026-07-25", "20:00",
                 format="2D", language="ESP", screen="2", session_id="s3"),
    ]
    written, skipped = db.replace_showtimes_for_theater(
        theater_external_id="t1", from_date="2026-07-25",
        showtimes=times, run_id=run_id, scraped_at="2026-07-25T06:00:00",
    )
    assert written == 2
    assert skipped == 1

    all_rows = db.conn.execute(
        "SELECT show_date, show_time, format, language, screen, session_id "
        "FROM showtimes ORDER BY show_datetime"
    ).fetchall()
    assert [tuple(r) for r in all_rows] == [
        ("2026-07-25", "18:00", "2D", "ESP", "5", "s1"),
        ("2026-07-25", "21:00", "IMAX", "SUB", "7", "s2"),
    ]


def test_seat_timeseries_accepts_multiple_points_per_screening():
    db = _fresh_db()
    _seed_run_theater_movie(db)
    common = dict(
        cinema_vista_id="264", session_id="12345",
        theater_id=1, movie_id=1,
        show_datetime="2026-07-21T19:00:00",
        total_seats=100, by_area_json=None, error=None,
    )

    # 3 ticks over 20 min — sold rising as booking builds up
    a = db.insert_seat_timeseries(**common, taken_at="2026-07-21T18:40:00", minutes_before=20, sold=10)
    b = db.insert_seat_timeseries(**common, taken_at="2026-07-21T18:45:00", minutes_before=15, sold=30)
    c = db.insert_seat_timeseries(**common, taken_at="2026-07-21T18:50:00", minutes_before=10, sold=50)
    assert (a, b, c) == (True, True, True)

    # Same tick again: UNIQUE constraint prevents duplicate.
    d = db.insert_seat_timeseries(**common, taken_at="2026-07-21T18:50:00", minutes_before=10, sold=99)
    assert d is False

    rows = db.conn.execute(
        "SELECT taken_at, sold FROM seat_timeseries ORDER BY taken_at"
    ).fetchall()
    assert [(r["taken_at"], r["sold"]) for r in rows] == [
        ("2026-07-21T18:40:00", 10),
        ("2026-07-21T18:45:00", 30),
        ("2026-07-21T18:50:00", 50),
    ]


def test_seat_snapshot_insert_and_dedup():
    db = _fresh_db()
    _seed_run_theater_movie(db)

    inserted = db.insert_seat_snapshot(
        cinema_vista_id="264", session_id="12345",
        theater_id=1, movie_id=1,
        show_datetime="2026-07-21T19:00:00",
        taken_at="2026-07-21T18:55:00",
        minutes_before=5,
        sold=42, total_seats=157,
        by_area_json='{"Tradicional":{"Empty":115,"Sold":42}}',
        error=None,
    )
    assert inserted is True

    # Same key: should NOT overwrite
    inserted_again = db.insert_seat_snapshot(
        cinema_vista_id="264", session_id="12345",
        theater_id=1, movie_id=1,
        show_datetime="2026-07-21T19:00:00",
        taken_at="2026-07-21T19:00:00",
        minutes_before=0,
        sold=99, total_seats=157, by_area_json=None, error=None,
    )
    assert inserted_again is False

    rows = db.conn.execute(
        "SELECT sold, total_seats, minutes_before FROM seat_snapshots"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["sold"] == 42  # first-write-wins


def test_replace_showtimes_deletes_future_before_insert():
    db = _fresh_db()
    run_id = _seed_run_theater_movie(db)

    # Pre-seed a stale showtime for a future date.
    db.conn.execute(
        "INSERT INTO showtimes (theater_id, movie_id, show_date, show_time, "
        "show_datetime, format, scraped_at, run_id) "
        "VALUES (1, 1, '2026-07-28', '10:00', '2026-07-28T10:00:00', '2D', "
        "'2026-07-25T06:00:00', ?)", (run_id,),
    )
    db.conn.commit()

    fresh = [Showtime("t1", "m1", "2026-07-25T18:00:00", "2026-07-25", "18:00",
                     format="2D", language="ESP")]
    db.replace_showtimes_for_theater(
        theater_external_id="t1", from_date="2026-07-25",
        showtimes=fresh, run_id=run_id, scraped_at="2026-07-26T06:00:00",
    )
    remaining = db.conn.execute(
        "SELECT show_date FROM showtimes WHERE theater_id=1 ORDER BY show_date"
    ).fetchall()
    # The stale 2026-07-28 row must be gone.
    assert [r["show_date"] for r in remaining] == ["2026-07-25"]


@pytest.fixture
def tz_new_york(monkeypatch):
    """Pin the process timezone for both Python and SQLite's 'localtime'.

    SQLite reads the zone from libc, so the TZ environment variable only takes
    effect after tzset(); it has to be called again on the way out or the rest
    of the session keeps running in New York.
    """
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield ZoneInfo("America/New_York")
    monkeypatch.undo()
    time.tzset()


def test_freshness_helpers_compare_utc_stamps_against_the_local_date(tz_new_york):
    """A scrape from late yesterday must not count as today's.

    `last_scrape_at` and `scraped_at` are stored in UTC, but "fresh" means
    "today where the scraper runs". West of UTC those disagree for the last
    few hours of every local day: a scrape at 23:00 local on the 6th is
    stamped 03:00 UTC on the 7th, so comparing the raw string against the
    local date '2026-08-07' matches it. `--skip-fresh` would then skip a
    theater that has not been scraped today at all.
    """
    tz = tz_new_york
    local_today = dt.datetime.now(tz).date()
    late_yesterday = dt.datetime.combine(
        local_today - dt.timedelta(days=1), dt.time(23, 0), tzinfo=tz
    ).astimezone(dt.timezone.utc).isoformat(timespec="seconds")
    this_morning = dt.datetime.combine(
        local_today, dt.time(9, 0), tzinfo=tz
    ).astimezone(dt.timezone.utc).isoformat(timespec="seconds")

    # The premise: that UTC stamp really does carry today's local date.
    assert late_yesterday.startswith(local_today.isoformat())

    db = _fresh_db()
    db.conn.execute(
        "INSERT INTO theaters(id, external_id, name, first_seen_date, last_seen_date, last_scrape_at)"
        " VALUES (1, 'cnp-late-yesterday', 'L', '2026-07-20', '2026-07-20', ?),"
        "        (2, 'cnp-this-morning',   'T', '2026-07-20', '2026-07-20', ?)",
        (late_yesterday, this_morning),
    )
    db.conn.execute(
        "INSERT INTO movies(id, external_id, title, first_seen_date, last_seen_date)"
        " VALUES (1, 'm1', 'M1', '2026-07-20', '2026-07-20')"
    )
    run_id = db.start_run(started_at="2026-07-22T06:00:00")
    for theater_id, stamp in ((1, late_yesterday), (2, this_morning)):
        db.conn.execute(
            "INSERT INTO showtimes(theater_id, movie_id, show_date, show_time, show_datetime,"
            " scraped_at, run_id) VALUES (?, 1, '2026-07-25', '19:00', '2026-07-25T19:00:00', ?, ?)",
            (theater_id, stamp, run_id),
        )
    db.conn.commit()

    assert db.get_fresh_theater_slugs() == {"cnp-this-morning"}
    assert db.get_theaters_with_fresh_showtimes() == {"cnp-this-morning"}


def test_duplicate_session_does_not_abort_the_theaters_whole_billboard():
    """Cinemex publishes the same screening under two Vista session ids
    (seen at cinema 364: sessions 65323616 and 65323658, both `Superman`
    at 12:40 in screen 4). The bare INSERT let that one row's UNIQUE
    violation roll back the surrounding transaction — DELETE included —
    so the theater kept yesterday's rows and lost all of today's, on
    every run, since the retry hit the same deterministic collision."""
    db = _fresh_db()
    run_id = _seed_run_theater_movie(db)

    times = [
        Showtime("t1", "m1", "2026-07-25T12:40:00", "2026-07-25", "12:40",
                 format="2D", language="ESP", screen="4", session_id="65323616"),
        # The ghost: same film, minute, screen, format, language.
        Showtime("t1", "m1", "2026-07-25T12:40:00", "2026-07-25", "12:40",
                 format="2D", language="ESP", screen="4", session_id="65323658"),
        Showtime("t1", "m1", "2026-07-25T18:00:00", "2026-07-25", "18:00",
                 format="2D", language="ESP", screen="5", session_id="s2"),
    ]
    written, skipped = db.replace_showtimes_for_theater(
        theater_external_id="t1", from_date="2026-07-25",
        showtimes=times, run_id=run_id, scraped_at="2026-07-25T06:00:00",
    )

    # The rest of the billboard survives, and `written` counts real rows.
    assert (written, skipped) == (2, 0)
    rows = db.conn.execute(
        "SELECT show_time, screen, session_id FROM showtimes ORDER BY show_datetime"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("12:40", "4", "65323616"),   # first wins, ghost dropped
        ("18:00", "5", "s2"),
    ]


def test_duplicate_session_is_dropped_not_stored_under_a_wider_key():
    """Guards the fix's shape: dedupe, never a second row. Widening the
    UNIQUE key with session_id would keep both and double-count a
    screening that physically happens once, which every occupancy figure
    downstream would then read as two."""
    db = _fresh_db()
    run_id = _seed_run_theater_movie(db)

    dupe = [
        Showtime("t1", "m1", "2026-07-25T12:40:00", "2026-07-25", "12:40",
                 format="2D", language="ESP", screen="4", session_id=sid)
        for sid in ("a", "b", "c")
    ]
    written, _ = db.replace_showtimes_for_theater(
        theater_external_id="t1", from_date="2026-07-25",
        showtimes=dupe, run_id=run_id, scraped_at="2026-07-25T06:00:00",
    )
    assert written == 1
    assert db.conn.execute("SELECT COUNT(*) FROM showtimes").fetchone()[0] == 1
