"""Opt-in tests for the Postgres-native dashboard queries.

Runs only when explicitly selected:

    uv run pytest -m pg_live

Requires the same `.env` credentials as `scripts/sync_postgres.py`. Uses
bounded assertions (>= 1, is not None) rather than exact counts, because
the mirror grows daily and hardcoded numbers would rot.

Mirrors the existing `-m e2e` opt-in pattern for live-chain tests -- the
default CI run (`uv run pytest`) still skips this file entirely.

Every test picks a `show_date` that is guaranteed to have data by
querying for the latest available date for that chain first. That keeps
the tests correct as the archive moves forward.
"""
from __future__ import annotations

import pytest

from theater_scraper.dashboard import queries_pg
from theater_scraper.pg import connect, load_dotenv


pytestmark = pytest.mark.pg_live


@pytest.fixture(scope="module")
def conn():
    load_dotenv()
    with connect(autocommit=True) as c:
        yield c


def _latest_show_date(conn, chain: str) -> str:
    from psycopg.rows import dict_row
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT MAX(s.show_date)::text AS d
              FROM showtimes s
              JOIN movies m ON m.id = s.movie_id
             WHERE m.chain = %s AND s.show_date <= CURRENT_DATE
            """,
            (chain,),
        )
        row = cur.fetchone()
    assert row and row["d"], f"no showtimes for chain={chain} in the mirror"
    return row["d"]


# ---------------- headline & scoping ---------------------------------------


def test_headline_returns_the_expected_shape_for_cinepolis(conn):
    date = _latest_show_date(conn, "cinepolis")
    head = queries_pg.headline(conn, show_date=date, chain="cinepolis")
    assert set(head) == {"movies", "screenings", "theaters", "auditoriums"}
    assert head["screenings"] >= 1
    assert head["theaters"] >= 1
    assert head["movies"] >= 1


def test_headline_scopes_to_chain(conn):
    date = _latest_show_date(conn, "cinepolis")
    cine = queries_pg.headline(conn, show_date=date, chain="cinepolis")
    cx = queries_pg.headline(conn, show_date=date, chain="cinemex")
    # Same date, different chains -- theater sets are disjoint (Pi-side
    # invariant enforced by scraper), so screenings must not match.
    # Bounded assertion: both > 0 and different.
    assert cine["screenings"] >= 1
    assert cx["screenings"] >= 1
    assert cine["theaters"] != cx["theaters"]


# ---------------- by-dimension aggregates ----------------------------------


def test_by_state_cinepolis_uses_federal_entities(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.by_state(conn, show_date=date, chain="cinepolis")
    assert len(rows) >= 1
    top = rows[0]
    assert set(top) == {"state", "screenings", "theaters", "pct"}
    # Cinepolis stores federal entities. "CDMX y Área Metropolitana" is
    # Cinemex's marketing region -- must never appear here.
    assert all("y Área Metropolitana" not in r["state"] for r in rows)


def test_by_state_cinemex_may_include_marketing_regions(conn):
    date = _latest_show_date(conn, "cinemex")
    rows = queries_pg.by_state(conn, show_date=date, chain="cinemex")
    assert len(rows) >= 1
    # We accept whatever Cinemex uses; the point is that the query
    # completes and returns state-keyed rows without crashing.


def test_by_theater_ranked_by_auditoriums(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.by_theater(conn, show_date=date, chain="cinepolis", limit=5)
    assert 1 <= len(rows) <= 5
    top = rows[0]
    assert set(top) == {"name", "city", "state", "is_vip",
                        "auditoriums", "screenings", "movies"}
    assert top["auditoriums"] >= 1
    # Order invariant: ranked by auditoriums desc.
    aud = [r["auditoriums"] for r in rows]
    assert aud == sorted(aud, reverse=True)


def test_by_theater_is_vip_flag_is_bool_shaped(conn):
    # Cinemex has no VIP predicate mapped, so every row must be false.
    date = _latest_show_date(conn, "cinemex")
    rows = queries_pg.by_theater(conn, show_date=date, chain="cinemex", limit=3)
    for r in rows:
        assert r["is_vip"] is False or r["is_vip"] == 0


def test_by_screen_type_returns_key_count_pct(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.by_screen_type(conn, show_date=date, chain="cinepolis")
    assert len(rows) >= 1
    assert set(rows[0]) == {"key", "count", "pct"}
    # Percentages sum to ~100 within rounding tolerance.
    total_pct = sum(r["pct"] for r in rows)
    assert 99.0 <= total_pct <= 101.0


def test_by_language_returns_key_count_pct(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.by_language(conn, show_date=date, chain="cinepolis")
    assert len(rows) >= 1
    assert set(rows[0]) == {"key", "count", "pct"}


def test_by_complex_type_two_keys_max(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.by_complex_type(conn, show_date=date, chain="cinepolis")
    keys = {r["key"] for r in rows}
    assert keys.issubset({"regular", "vip"})


# ---------------- movies / history / rotation ------------------------------


def test_by_movie_returns_pct_summing_to_100(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.by_movie(conn, show_date=date, chain="cinepolis")
    assert len(rows) >= 1
    assert 99.0 <= sum(r["pct"] for r in rows) <= 101.0
    top = rows[0]
    assert {"movie_id", "title", "screenings", "theaters",
            "auditoriums", "premium", "pct"}.issubset(top)


def test_history_covers_the_requested_window(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.history(
        conn, show_date=date, chain="cinepolis", window_days=14
    )
    assert len(rows) >= 1
    # last row is the requested date.
    assert rows[-1]["show_date"] == date
    # dow is in [0, 6]. Postgres extract(dow) is Sunday=0..Saturday=6.
    for r in rows:
        assert 0 <= r["dow"] <= 6


def test_movie_debuts_returns_data_floor(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.movie_debuts(conn, show_date=date, chain="cinepolis")
    assert len(rows) >= 1
    # data_floor is the same value on every row (single subquery).
    floors = {r["data_floor"] for r in rows}
    assert len(floors) == 1
    assert next(iter(floors)) is not None


def test_movie_series_ragged_output_within_window(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.movie_series(
        conn, show_date=date, chain="cinepolis", window_days=7
    )
    assert len(rows) >= 1
    for r in rows:
        assert r["show_date"] <= date
        assert r["count"] >= 1


def test_coming_soon_horizon_bounded(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.coming_soon(
        conn, show_date=date, chain="cinepolis", horizon_days=21
    )
    # May be empty (no upcoming debuts); shape check is the point.
    for r in rows:
        assert r["debut_date"] > date
        assert r["debut_screenings"] >= 1


def test_forward_billboard_depth_strictly_future(conn):
    date = _latest_show_date(conn, "cinepolis")
    rows = queries_pg.forward_billboard_depth(
        conn, show_date=date, chain="cinepolis", horizon_days=14
    )
    for r in rows:
        assert r["show_date"] > date
        assert r["movies"] >= 1


# ---------------- metadata -------------------------------------------------


def test_latest_run_per_chain(conn):
    cine = queries_pg.latest_run(conn, chain="cinepolis")
    cx = queries_pg.latest_run(conn, chain="cinemex")
    assert cine is not None and cine["id"] > 0
    assert cx is not None and cx["id"] > 0


def test_last_scraped_at_is_a_timestamp_string(conn):
    date = _latest_show_date(conn, "cinepolis")
    ts = queries_pg.last_scraped_at(conn, show_date=date, chain="cinepolis")
    assert ts is not None
    assert len(ts) >= 10  # at minimum a YYYY-MM-DD prefix
