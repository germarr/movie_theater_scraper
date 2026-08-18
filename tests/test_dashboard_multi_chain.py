"""build_snapshot for both chains, over the same seeded database.

The Cinemex snapshot is intentionally a subset -- panels that need a
Cinemex-specific vocab map are absent by design. This test locks that
contract so a well-meaning refactor cannot silently start emitting empty
`breakdowns.screen_type` or a fabricated `movies.rotation`.

Uses the same in-memory SQLite seed as test_dashboard_queries so the
numbers are hand-countable, plus a small Cinemex fixture added here.
"""
from theater_scraper.config import Config
from theater_scraper.dashboard.build import build_snapshot
from theater_scraper.db import Database

from tests.test_dashboard_queries import DAY, _seeded_db


def _add_cinemex_rows(db: Database) -> None:
    """Two Cinemex theaters, one film, three showtimes on DAY.

    Small enough to hand-count and disjoint from the Cinépolis seed so
    the two never contaminate each other. Every value is what the
    scraper actually writes for Cinemex: numeric external_ids, format
    always '2D', experience always NULL, mixed federal-entity /
    marketing-region states.
    """
    c = db.conn
    c.execute(
        "INSERT INTO theaters(id, chain, external_id, name, city, state,"
        " first_seen_date, last_seen_date)"
        " VALUES (101, 'cinemex', '1', 'Cinemex Metepec',"
        " 'Metepec', 'CDMX y Área Metropolitana',"
        " '2026-07-01', '2026-08-07')"
    )
    c.execute(
        "INSERT INTO theaters(id, chain, external_id, name, city, state,"
        " first_seen_date, last_seen_date)"
        " VALUES (102, 'cinemex', '2', 'CinemexPlatino Reforma',"
        " 'CDMX', 'CDMX y Área Metropolitana',"
        " '2026-07-01', '2026-08-07')"
    )
    c.execute(
        "INSERT INTO movies(id, chain, external_id, title, genre,"
        " first_seen_date, last_seen_date)"
        " VALUES (201, 'cinemex', 'mx-1', 'La Odisea', 'DRAMA',"
        " '2026-07-01', '2026-08-07')"
    )
    c.execute("INSERT INTO scrape_runs(id, chain, started_at, status)"
              " VALUES (2, 'cinemex', ?, 'ok')",
              (f"{DAY}T14:30:00+00:00",))
    for theater_id, screen in ((101, "1"), (101, "2"), (102, "1")):
        c.execute(
            "INSERT INTO showtimes(theater_id, movie_id, show_date, show_time,"
            " show_datetime, format, language, screen, scraped_at, run_id)"
            " VALUES (?, 201, ?, '18:00', ?, '2D', 'ESP', ?,"
            " '2026-08-07T14:30:00+00:00', 2)",
            (theater_id, DAY, f"{DAY}T18:00:00", screen),
        )
    db.conn.commit()


def _build(chain: str):
    db = _seeded_db()
    _add_cinemex_rows(db)
    try:
        return build_snapshot(db, show_date=DAY, chain=chain, cfg=Config())
    finally:
        db.close()


def test_snapshot_carries_the_chain_at_the_top_level():
    # The Astro app dispatches on this without inspecting individual panels.
    assert _build("cinepolis")["chain"] == "cinepolis"
    assert _build("cinemex")["chain"] == "cinemex"


def test_cinepolis_snapshot_has_all_full_panels():
    snap = _build("cinepolis")
    assert snap["version"] == 3
    assert set(snap["breakdowns"]) == {
        "screen_type", "language", "genre", "complex_type"
    }
    assert "movies" in snap
    mv = snap["movies"]
    assert "rotation" in mv
    assert "coming_soon" in mv
    assert "departed" in mv
    assert "format_owners" in mv
    assert "week_over_week" in mv


def test_cinemex_snapshot_is_reduced():
    snap = _build("cinemex")
    assert snap["version"] == 3
    assert snap["chain"] == "cinemex"

    # Headline four numbers are always safe. From the fixture:
    # 2 theaters, 1 movie, 3 screenings, 3 auditoriums (theater-screen pairs).
    assert snap["headline"]["screenings"]["value"] == 3
    assert snap["headline"]["theaters"]["value"] == 2
    assert snap["headline"]["movies"]["value"] == 1

    # Only the language breakdown is emitted for Cinemex v1.
    assert set(snap["breakdowns"]) == {"language"}

    # Movies list is present, but rotation / coming_soon / departed /
    # format_owners / week_over_week are not.
    assert "films" in snap["movies"]
    for absent in ("rotation", "coming_soon", "departed",
                   "format_owners", "week_over_week"):
        assert absent not in snap["movies"], absent

    # State + theater tables are always safe.
    assert snap["tables"]["states"]["rows"][0]["state"] == "CDMX y Área Metropolitana"
    assert snap["tables"]["theaters"]["rows"][0]["name"] == "Cinemex Metepec"


def test_cinemex_theaters_are_never_vip():
    # The is_vip predicate is None for Cinemex (no VIP concept mapped);
    # every row must serialise as False rather than crash or leak
    # cinepolis-slug patterns.
    snap = _build("cinemex")
    for row in snap["tables"]["theaters"]["rows"]:
        assert row["is_vip"] is False


def test_cinemex_films_carry_status_holdover_and_no_release_dates():
    # Without rotation support, every film is holdover and start_unknown
    # is never set -- the code path that would compute those is gated off.
    snap = _build("cinemex")
    for f in snap["movies"]["films"]:
        assert f["status"] == "holdover"
        assert f["start_unknown"] is False
        assert f["week_over_week"] is None


def test_cinepolis_and_cinemex_scoping_is_disjoint():
    # Both snapshots read from the same database. Their headline counts
    # must reflect chain-scoped subsets, never the union.
    cp = _build("cinepolis")
    cm = _build("cinemex")
    assert cp["headline"]["theaters"]["value"] != cm["headline"]["theaters"]["value"]
    assert cp["headline"]["screenings"]["value"] > cm["headline"]["screenings"]["value"]
