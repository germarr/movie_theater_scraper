"""Aggregate queries against a small, hand-checkable in-memory database."""
import json

from theater_scraper.config import Config
from theater_scraper.dashboard import queries
from theater_scraper.dashboard.build import build_snapshot
from theater_scraper.db import Database

DAY = "2026-08-07"
PREV = "2026-08-06"
WEEK_AGO = "2026-07-31"
FUTURE = "2026-08-12"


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
        "INSERT INTO movies(id, external_id, title, genre, release_date,"
        " first_seen_date, last_seen_date)"
        " VALUES (1, 'spider-man', 'Spider-Man', 'AVENTURA,ACCIÓN', '2026-07-29',"
        " '2026-07-01', '2026-08-07')"
    )
    c.execute(
        "INSERT INTO movies(id, external_id, title, genre, release_date,"
        " first_seen_date, last_seen_date)"
        " VALUES (2, 'la-odisea', 'La Odisea', 'DRAMA', '2026-07-16',"
        " '2026-07-01', '2026-08-07')"
    )
    # Played a week ago, gone today -- the departed case.
    c.execute(
        "INSERT INTO movies(id, external_id, title, genre, release_date,"
        " first_seen_date, last_seen_date)"
        " VALUES (4, 'supergirl', 'Supergirl', 'ACCIÓN', '2026-07-02',"
        " '2026-07-01', '2026-08-01')"
    )
    # No showtimes until after today -- the coming-soon case.
    c.execute(
        "INSERT INTO movies(id, external_id, title, genre, release_date,"
        " first_seen_date, last_seen_date)"
        " VALUES (5, 'paw-patrol', 'PAW Patrol', 'FAMILIAR', '2026-08-12',"
        " '2026-08-01', '2026-08-07')"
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
        (1, 1, "7", "2D", "SJ", "ESP"),   # kids' hall -- NOT a premium upsell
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

    def _add(theater, movie, day, screen, time="12:00"):
        c.execute(
            "INSERT INTO showtimes(theater_id, movie_id, show_date, show_time,"
            " show_datetime, format, language, screen, experience, scraped_at, run_id)"
            " VALUES (?, ?, ?, ?, ?, '2D', 'ESP', ?, NULL, ?, 1)",
            (theater, movie, day, time, f"{day}T{time}:00", screen,
             f"{day}T14:00:00+00:00"),
        )

    # A week ago: La Odisea played twice, Supergirl once. Gives week-over-week
    # a real previous value and departed_movies something to find.
    _add(1, 2, WEEK_AGO, "1")
    _add(1, 2, WEEK_AGO, "2", time="15:00")
    _add(1, 4, WEEK_AGO, "3")
    # PAW Patrol opens in the future: 2 theaters on debut day, 3 the day after,
    # so debut-day and lifetime counts differ and can be told apart.
    _add(1, 5, FUTURE, "1")
    _add(2, 5, FUTURE, "1")
    _add(1, 5, "2026-08-13", "1")
    _add(2, 5, "2026-08-13", "1")
    _add(3, 5, "2026-08-13", "1")
    db.conn.commit()
    return db


def test_headline_excludes_non_films():
    db = _seeded_db()
    row = queries.headline(db, show_date=DAY)
    assert row["movies"] == 2          # the food combo does not count
    assert row["screenings"] == 10     # 11 rows minus the food combo
    assert row["theaters"] == 3
    # (1,'1') twice collapses; distinct (theater, screen) pairs = 9
    assert row["auditoriums"] == 9
    assert row["auditoriums"] < row["screenings"]
    db.close()


def test_vip_predicate_catches_the_non_prefixed_complex():
    db = _seeded_db()
    got = {r["key"]: (r["count"], r["theaters"]) for r in queries.by_complex_type(db, show_date=DAY)}
    # theater 2 (1 screening) + theater 3 (2 screenings) are both VIP
    assert got["vip"] == (3, 2)
    assert got["regular"] == (7, 1)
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
    assert got["SJ"] == 1
    assert sum(got.values()) == 10
    db.close()


def test_language_mix_reconciles_with_headline():
    db = _seeded_db()
    got = {r["key"]: r["count"] for r in queries.by_language(db, show_date=DAY)}
    assert got == {"ESP": 7, "SUB": 3}
    assert sum(got.values()) == queries.headline(db, show_date=DAY)["screenings"]
    db.close()


def test_by_state_reconciles_and_sorts():
    db = _seeded_db()
    rows = queries.by_state(db, show_date=DAY)
    got = {r["state"]: (r["screenings"], r["theaters"]) for r in rows}
    assert got == {"Ciudad de México": (8, 2), "Guanajuato": (2, 1)}
    assert rows[0]["state"] == "Ciudad de México"
    assert queries.unmapped_screenings(db, show_date=DAY) == 0
    db.close()


def test_by_theater_ranks_on_auditoriums_and_flags_vip():
    db = _seeded_db()
    rows = queries.by_theater(db, show_date=DAY, limit=10)
    assert rows[0]["name"] == "Perisur"
    assert rows[0]["auditoriums"] == 6   # screens 1-5 and 7; the food combo's 6 excluded
    assert rows[0]["screenings"] == 7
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
    assert got == {WEEK_AGO: 3, PREV: 1, DAY: 10}
    db.close()


def test_snapshot_is_internally_consistent_and_serializable():
    db = _seeded_db()
    snap = build_snapshot(db, show_date=DAY, cfg=Config(), top_n=10)
    db.close()

    assert snap["version"] == 3
    assert snap["chain"] == "cinepolis"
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


# --- movies section -------------------------------------------------------

def test_by_movie_reconciles_with_the_headline():
    db = _seeded_db()
    rows = queries.by_movie(db, show_date=DAY)
    assert {r["title"] for r in rows} == {"Spider-Man", "La Odisea"}   # no food combo
    assert sum(r["screenings"] for r in rows) == queries.headline(db, show_date=DAY)["screenings"]
    assert round(sum(r["pct"] for r in rows), 2) == 100.0
    assert rows[0]["title"] == "Spider-Man"    # ordered by screenings
    db.close()


def test_by_movie_premium_excludes_sala_junior():
    db = _seeded_db()
    got = {r["title"]: (r["screenings"], r["premium"]) for r in queries.by_movie(db, show_date=DAY)}
    # Spider-Man plays 4DX (premium) and Sala Junior (a kids' hall, not an
    # upsell). Counting SJ as premium is what makes family titles look like
    # they sell a premium experience when they do not.
    assert got["Spider-Man"] == (7, 1)
    assert got["La Odisea"] == (3, 2)          # Platino + IMAX
    db.close()


def test_by_movie_counts_auditoriums_per_theater_screen_pair():
    db = _seeded_db()
    got = {r["title"]: r["auditoriums"] for r in queries.by_movie(db, show_date=DAY)}
    # Spider-Man: (1,'1') x2 collapses, plus (1,'2'), (1,'3'), (1,'7'), (2,'1'), (3,'1')
    assert got["Spider-Man"] == 6
    db.close()


def test_movie_language_is_per_film():
    db = _seeded_db()
    got = {}
    for r in queries.movie_language(db, show_date=DAY):
        got.setdefault(r["movie_id"], {})[r["key"]] = r["count"]
    assert got[1] == {"ESP": 6, "SUB": 1}
    assert got[2] == {"ESP": 1, "SUB": 2}
    db.close()


def test_movie_screen_type_experience_wins_per_film():
    db = _seeded_db()
    got = {}
    for r in queries.movie_screen_type(db, show_date=DAY):
        got.setdefault(r["movie_id"], {})[r["key"]] = r["count"]
    assert got[1] == {"2D": 4, "3D": 1, "4DX": 1, "SJ": 1}   # the 3D/4DX row lands on 4DX
    assert got[2] == {"2D": 1, "SP": 1, "IMAX": 1}
    db.close()


def test_week_over_week_pairs_today_with_seven_days_earlier():
    db = _seeded_db()
    got = {r["movie_id"]: (r["screenings"], r["prev_screenings"]) for r
           in queries.movie_week_over_week(db, show_date=DAY)}
    assert got[2] == (3, 2)     # La Odisea played twice a week ago
    assert got[1] == (7, 0)     # Spider-Man did not play then
    assert got[4] == (0, 1)     # Supergirl played then and not now
    db.close()


def test_movie_debuts_reports_the_databases_own_floor():
    db = _seeded_db()
    rows = queries.movie_debuts(db, show_date=DAY)
    # Not a constant: the guard against calling a pre-existing film "new" has
    # to dissolve on its own as history accumulates.
    assert {r["data_floor"] for r in rows} == {WEEK_AGO}
    db.close()


def test_departed_finds_the_film_that_stopped():
    db = _seeded_db()
    rows = queries.departed_movies(db, show_date=DAY)
    assert [r["title"] for r in rows] == ["Supergirl"]
    assert rows[0]["prev_screenings"] == 1
    # Carried so the page can say when it actually last played, rather than
    # implying it vanished on the comparison date.
    assert rows[0]["last_show_date"] == WEEK_AGO
    db.close()


def test_movie_series_is_per_film_per_day():
    db = _seeded_db()
    got = {}
    for r in queries.movie_series(db, show_date=DAY, window_days=28):
        got.setdefault(r["movie_id"], {})[r["show_date"]] = r["count"]
    assert got[1] == {PREV: 1, DAY: 7}
    assert got[2] == {WEEK_AGO: 2, DAY: 3}
    db.close()


def test_coming_soon_excludes_films_already_playing():
    db = _seeded_db()
    rows = queries.coming_soon(db, show_date=DAY, horizon_days=21)
    assert [r["title"] for r in rows] == ["PAW Patrol"]
    db.close()


def test_coming_soon_reports_debut_day_not_lifetime():
    db = _seeded_db()
    row = queries.coming_soon(db, show_date=DAY, horizon_days=21)[0]
    # PAW Patrol opens in 2 complexes and reaches 3 the next day. Reporting the
    # lifetime figure would overstate every upcoming title.
    assert row["debut_date"] == FUTURE
    assert row["debut_theaters"] == 2
    assert row["debut_screenings"] == 2
    db.close()


def test_forward_billboard_depth_reports_each_future_day():
    db = _seeded_db()
    got = {r["show_date"]: r["movies"] for r
           in queries.forward_billboard_depth(db, show_date=DAY, horizon_days=21)}
    assert got == {FUTURE: 1, "2026-08-13": 1}
    db.close()


def test_movies_section_is_consistent_and_serializable():
    db = _seeded_db()
    snap = build_snapshot(db, show_date=DAY, cfg=Config(), top_n=10)
    db.close()
    mv = snap["movies"]

    assert sum(f["screenings"] for f in mv["films"]) == snap["headline"]["screenings"]["value"]
    axis = mv["series_dates"]
    assert all(len(f["series"]) == len(axis) for f in mv["films"])
    for f in mv["films"]:
        assert sum(i["count"] for i in f["formats"]["items"]) == f["screenings"]
        assert sum(i["count"] for i in f["languages"]["items"]) == f["screenings"]
    json.dumps(snap, ensure_ascii=False)


def test_movies_section_classifies_against_the_rotation():
    db = _seeded_db()
    snap = build_snapshot(db, show_date=DAY, cfg=Config(), top_n=10)
    db.close()
    mv = snap["movies"]
    assert mv["rotation"]["date"] == "2026-08-06"
    got = {f["title"]: f["status"] for f in mv["films"]}
    # Spider-Man released 2026-07-29, before this rotation; La Odisea 07-16.
    assert got == {"Spider-Man": "holdover", "La Odisea": "holdover"}
    assert [r["title"] for r in mv["departed"]] == ["Supergirl"]
    assert [r["title"] for r in mv["coming_soon"]["rows"]] == ["PAW Patrol"]


def test_movies_section_suppresses_comparisons_without_a_prior_week():
    """A database younger than a week must not report its whole billboard as
    departed, nor invent week-over-week deltas."""
    db = _seeded_db()
    db.conn.execute("DELETE FROM showtimes WHERE show_date < ?", (PREV,))
    db.conn.commit()
    snap = build_snapshot(db, show_date=DAY, cfg=Config(), top_n=10)
    db.close()
    mv = snap["movies"]
    assert mv["week_over_week"]["available"] is False
    assert mv["departed"] == []
    assert all(f["week_over_week"] is None for f in mv["films"])


def test_low_volume_film_reports_counts_not_percentages():
    db = _seeded_db()
    snap = build_snapshot(db, show_date=DAY, cfg=Config(), top_n=10)
    db.close()
    # Every seeded film is well under the 10-screening floor.
    assert all(f["show_pct"] is False for f in snap["movies"]["films"])
    assert all(f["premium_pct"] is None for f in snap["movies"]["films"])
