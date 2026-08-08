"""Aggregate queries against a small, hand-checkable in-memory database."""
import json

from cinepolis_scraper.config import Config
from cinepolis_scraper.dashboard import queries
from cinepolis_scraper.dashboard.build import build_snapshot
from cinepolis_scraper.db import Database

DAY = "2026-08-07"
PREV = "2026-08-06"


def _seeded_db() -> Database:
    """Three theaters, three catalog entries, ten showtimes on DAY.

    Small enough that every expected number below can be counted by hand.
    """
    db = Database(":memory:")
    db.init_schema()
    c = db.conn
    c.execute(
        "INSERT INTO theaters(id, external_id, name, city, state, first_seen_date, last_seen_date)"
        " VALUES (1, 'cinepolis-perisur', 'Perisur', 'CDMX', 'Ciudad de México',"
        " '2026-07-01', '2026-08-07')"
    )
    c.execute(
        "INSERT INTO theaters(id, external_id, name, city, state, first_seen_date, last_seen_date)"
        " VALUES (2, 'cinepolis-vip-perisur', 'Perisur', 'CDMX', 'Ciudad de México',"
        " '2026-07-01', '2026-08-07')"
    )
    # The one VIP complex that does NOT match 'cinepolis-vip-%'. This row is
    # the point of the test: a single-prefix filter drops it into 'regular'.
    c.execute(
        "INSERT INTO theaters(id, external_id, name, city, state, first_seen_date, last_seen_date)"
        " VALUES (3, 'vip-city-center-leon', 'City Center León', 'León', 'Guanajuato',"
        " '2026-07-01', '2026-08-07')"
    )
    c.execute(
        "INSERT INTO movies(id, external_id, title, genre, first_seen_date, last_seen_date)"
        " VALUES (1, 'spider-man', 'Spider-Man', 'AVENTURA,ACCIÓN', '2026-07-01', '2026-08-07')"
    )
    c.execute(
        "INSERT INTO movies(id, external_id, title, genre, first_seen_date, last_seen_date)"
        " VALUES (2, 'la-odisea', 'La Odisea', 'DRAMA', '2026-07-01', '2026-08-07')"
    )
    # Not a film: a themed food combo that has real showtimes.
    c.execute(
        "INSERT INTO movies(id, external_id, title, genre, first_seen_date, last_seen_date)"
        " VALUES (3, 'menu-tematico-spider-man', 'Menú Temático', 'AVENTURA,ACCIÓN',"
        " '2026-07-01', '2026-08-07')"
    )
    c.execute("INSERT INTO scrape_runs(id, started_at, status) VALUES (1, ?, 'ok')",
              (f"{DAY}T14:00:00+00:00",))

    rows = [
        # theater, movie, screen, format, experience, language
        (1, 1, "1", "2D", None, "ESP"),
        (1, 1, "1", "2D", None, "ESP"),   # same screen twice -> auditoriums < screenings
        (1, 1, "2", "3D", None, "SUB"),
        (1, 1, "3", "3D", "4DX", "ESP"),  # experience wins over format
        (1, 2, "4", "2D", "SP", "ESP"),   # Platino inside a REGULAR complex
        (1, 2, "5", "2D", "IMAX", "SUB"),
        (2, 1, "1", "2D", None, "ESP"),   # cinepolis-vip-*
        (3, 1, "1", "2D", None, "ESP"),   # vip-city-center-leon
        (3, 2, "2", "2D", None, "SUB"),
        (1, 3, "6", "2D", None, "ESP"),   # the non-film
    ]
    for i, (t, m, screen, fmt, exp, lang) in enumerate(rows):
        c.execute(
            "INSERT INTO showtimes(theater_id, movie_id, show_date, show_time, show_datetime,"
            " format, language, screen, experience, scraped_at, run_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (t, m, DAY, f"{12 + i:02d}:00", f"{DAY}T{12 + i:02d}:00:00",
             fmt, lang, screen, exp, f"{DAY}T14:00:00+00:00"),
        )
    # One prior day, so history/baselines have something to chew on.
    c.execute(
        "INSERT INTO showtimes(theater_id, movie_id, show_date, show_time, show_datetime,"
        " format, language, screen, experience, scraped_at, run_id)"
        " VALUES (1, 1, ?, '12:00', ?, '2D', 'ESP', '1', NULL, ?, 1)",
        (PREV, f"{PREV}T12:00:00", f"{PREV}T14:00:00+00:00"),
    )
    db.conn.commit()
    return db


def test_headline_excludes_non_films():
    db = _seeded_db()
    row = queries.headline(db, show_date=DAY)
    assert row["movies"] == 2          # the food combo does not count
    assert row["screenings"] == 9      # 10 rows minus the food combo
    assert row["theaters"] == 3
    # (1,'1') twice collapses; distinct (theater, screen) pairs = 8
    assert row["auditoriums"] == 8
    assert row["auditoriums"] < row["screenings"]
    db.close()


def test_vip_predicate_catches_the_non_prefixed_complex():
    db = _seeded_db()
    got = {r["key"]: (r["count"], r["theaters"]) for r in queries.by_complex_type(db, show_date=DAY)}
    # theater 2 (1 screening) + theater 3 (2 screenings) are both VIP
    assert got["vip"] == (3, 2)
    assert got["regular"] == (6, 1)
    db.close()


def test_screen_type_experience_wins_over_format():
    db = _seeded_db()
    got = {r["key"]: r["count"] for r in queries.by_screen_type(db, show_date=DAY)}
    # The 3D/4DX row lands under 4DX, not 3D.
    assert got["4DX"] == 1
    assert got["3D"] == 1
    assert got["SP"] == 1
    assert got["IMAX"] == 1
    assert got["2D"] == 5      # the food combo's 2D row is excluded
    assert sum(got.values()) == 9
    db.close()


def test_language_mix_reconciles_with_headline():
    db = _seeded_db()
    got = {r["key"]: r["count"] for r in queries.by_language(db, show_date=DAY)}
    assert got == {"ESP": 6, "SUB": 3}
    assert sum(got.values()) == queries.headline(db, show_date=DAY)["screenings"]
    db.close()


def test_by_state_reconciles_and_sorts():
    db = _seeded_db()
    rows = queries.by_state(db, show_date=DAY)
    got = {r["state"]: (r["screenings"], r["theaters"]) for r in rows}
    assert got == {"Ciudad de México": (7, 2), "Guanajuato": (2, 1)}
    assert rows[0]["state"] == "Ciudad de México"
    assert queries.unmapped_screenings(db, show_date=DAY) == 0
    db.close()


def test_by_theater_ranks_on_auditoriums_and_flags_vip():
    db = _seeded_db()
    rows = queries.by_theater(db, show_date=DAY, limit=10)
    assert rows[0]["name"] == "Perisur"
    assert rows[0]["auditoriums"] == 5   # screens 1-5, the food combo's 6 excluded
    assert rows[0]["screenings"] == 6
    assert not rows[0]["is_vip"]
    by_id = {(r["name"], r["city"]): bool(r["is_vip"]) for r in rows}
    assert by_id[("City Center León", "León")] is True
    db.close()


def test_genre_source_excludes_non_films():
    db = _seeded_db()
    titles = {r["title"] for r in queries.genre_source(db, show_date=DAY)}
    assert titles == {"Spider-Man", "La Odisea"}
    db.close()


def test_history_covers_past_days():
    db = _seeded_db()
    rows = queries.history(db, show_date=DAY, window_days=28)
    got = {r["show_date"]: r["screenings"] for r in rows}
    assert got == {PREV: 1, DAY: 9}
    db.close()


def test_snapshot_is_internally_consistent_and_serializable():
    db = _seeded_db()
    snap = build_snapshot(db, show_date=DAY, cfg=Config(), top_n=10)
    db.close()

    assert snap["version"] == 1
    assert snap["show_date"] == DAY
    assert set(snap) >= {"headline", "history", "breakdowns", "tables", "source"}

    total = snap["headline"]["screenings"]["value"]
    for name, panel in snap["breakdowns"].items():
        assert sum(i["count"] for i in panel["items"]) == panel["total"], name
        if panel["basis"] == "screenings":
            assert panel["total"] == total, name

    # Multi-genre films count toward each tag, so this base is larger.
    assert snap["breakdowns"]["genre"]["basis"] == "genre_tags"
    assert snap["breakdowns"]["genre"]["total"] > total

    # Catches a stray sqlite3.Row leaking into the payload.
    json.dumps(snap, ensure_ascii=False)


def test_movie_verdict_is_suppressed_but_others_are_not():
    db = _seeded_db()
    snap = build_snapshot(db, show_date=DAY, cfg=Config(), top_n=10)
    db.close()
    assert snap["headline"]["movies"]["baseline"]["verdict"] is None
    assert snap["headline"]["movies"]["baseline"]["note"] == "release_cycle"
    assert snap["headline"]["screenings"]["baseline"]["verdict"] is not None
