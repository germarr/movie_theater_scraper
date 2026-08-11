"""Cinemex adapter: parsing, taxonomy, and the rate-limit failure mode.

Fixtures are real recorded responses (see scripts/capture_cinemex_fixtures.py),
not hand-written mocks, so a shape change upstream shows up here.
"""
import json

import pytest

from theater_scraper.chains.cinemex.api import ApiClient
from theater_scraper.chains.cinemex.parse import (
    parse_billboard_data,
    parse_cinemas_data,
    parse_duration,
    parse_movie,
    showings_from_showtimes,
)
from theater_scraper.chains.cinemex.taxonomy import split_version_type
from theater_scraper.core.http import CircuitOpenError


@pytest.fixture
def cinemas(fixtures_dir):
    return json.loads((fixtures_dir / "cinemex_cinemas.json").read_text("utf-8"))


@pytest.fixture
def billboard(fixtures_dir):
    return json.loads((fixtures_dir / "cinemex_billboard.json").read_text("utf-8"))


@pytest.fixture
def parsed(billboard):
    return parse_billboard_data(billboard, theater_external_id="1")


# --------------------------------------------------------------------------
# Duration
# --------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("1h 42m", 102),
    ("2h", 120),
    ("2h 2m", 122),
    ("58m", 58),
    ("1h 55m", 115),
    # "TBC" is what Cinemex writes for unannounced titles. It has to become
    # NULL, not 0, or an unannounced film reads as a zero-minute one.
    ("TBC", None),
    ("", None),
    (None, None),
    ("garbage", None),
])
def test_parse_duration(raw, expected):
    assert parse_duration(raw) == expected


# --------------------------------------------------------------------------
# Version taxonomy
# --------------------------------------------------------------------------

@pytest.mark.parametrize("tokens,expected", [
    # (format, language, experience) — every combination observed live.
    (["lang_es", "traditional"],            ("2D", "ESP", None)),
    (["lang_sub", "traditional"],           ("2D", "SUB", None)),
    (["lang_es", "v3d"],                    ("3D", "ESP", None)),
    (["lang_es", "premium"],                ("2D", "ESP", "Premium")),
    (["lang_sub", "platinum"],              ("2D", "SUB", "Platino")),
    (["confort", "lang_es", "premium"],     ("2D", "ESP", "Premium Confort")),
    (["confort", "lang_sub"],               ("2D", "SUB", "Confort")),
    (["lang_es", "premium", "v3d"],         ("3D", "ESP", "Premium")),
    (["lang_es", "platinum", "v3d"],        ("3D", "ESP", "Platino")),
    (["dolby_atmos", "lang_es"],            ("Dolby Atmos", "ESP", None)),
    (["lang_es", "imax"],                   ("IMAX", "ESP", None)),
    (["lang_sub", "v4d"],                   ("4DX", "SUB", None)),
])
def test_split_version_type(tokens, expected):
    assert split_version_type(tokens) == expected


def test_premium_confort_outranks_plain_premium():
    """Both tokens are present on the Confort product; order of rules matters."""
    _, _, exp = split_version_type(["premium", "confort", "lang_es"])
    assert exp == "Premium Confort"


def test_imax_outranks_3d_when_both_present():
    fmt, _, _ = split_version_type(["lang_es", "v3d", "imax"])
    assert fmt == "IMAX"


def test_unknown_language_token_stays_on_the_language_axis():
    """The `lang_` prefix rule, not an allow-list — a new language must not
    be mistaken for a format."""
    fmt, lang, _ = split_version_type(["lang_fr", "traditional"])
    assert (fmt, lang) == ("2D", "FR")


def test_empty_type_falls_back_to_2d():
    assert split_version_type([]) == ("2D", None, None)
    assert split_version_type(None) == ("2D", None, None)


# --------------------------------------------------------------------------
# Cinemas
# --------------------------------------------------------------------------

def test_parse_cinemas_extracts_state_and_address(cinemas):
    theaters = parse_cinemas_data(cinemas)
    assert theaters

    by_id = {t.external_id: t for t in theaters}
    ags = by_id["1"]
    assert ags.name == "Aguascalientes"
    assert ags.state == "Aguascalientes"
    assert ags.city == "Aguascalientes"       # `area`, the metro sub-region
    assert ags.address and "Trojes" in ags.address
    assert ags.url == "https://cinemex.com/cines/1"
    assert isinstance(ags.latitude, float) and isinstance(ags.longitude, float)

    # State arrives from the API, so unlike Cinepolis nothing needs backfilling.
    assert all(t.state for t in theaters)
    assert all(t.external_id and t.name for t in theaters)


def test_parse_cinemas_ignores_entries_without_an_id():
    assert parse_cinemas_data([{"name": "no id"}]) == []
    assert parse_cinemas_data([]) == []
    assert parse_cinemas_data(None) == []


# --------------------------------------------------------------------------
# Billboard -> movies
# --------------------------------------------------------------------------

def test_billboard_yields_unique_films_with_metadata(parsed):
    movies, _ = parsed
    assert movies
    ids = [m.external_id for m in movies]
    assert len(ids) == len(set(ids)), "each film must appear once"
    assert all(m.title and m.external_id for m in movies)

    # The free metadata this onboarding opted into.
    assert any(m.director for m in movies)
    assert any(m.cast_list for m in movies)
    assert any(m.country for m in movies)
    assert any(m.year for m in movies)


def test_release_date_is_left_null(parsed):
    """`date_created` is a CMS publish stamp, not a theatrical release, so
    populating release_date from it would poison the new-vs-holdover rule."""
    movies, _ = parsed
    assert all(m.release_date is None for m in movies)


def test_poster_url_is_absolute(parsed):
    movies, _ = parsed
    posters = [m.poster_url for m in movies if m.poster_url]
    assert posters
    assert all(p.startswith("https://") for p in posters), \
        "Cinemex posters need no CDN rewriting, unlike Cinepolis's Pimcore URLs"


def test_duration_parsed_into_minutes(parsed):
    movies, _ = parsed
    durations = [m.duration_min for m in movies if m.duration_min is not None]
    assert durations
    assert all(isinstance(d, int) and 30 < d < 300 for d in durations)


def test_parse_movie_handles_a_bare_node():
    m = parse_movie({"id": 5, "name": "  Spaced  ", "info": {}})
    assert m.external_id == "5"
    assert m.title == "Spaced"
    assert m.duration_min is None and m.genre is None


# --------------------------------------------------------------------------
# Billboard -> showtimes
# --------------------------------------------------------------------------

def test_showtimes_are_keyed_to_the_parent_film_not_the_version(billboard, parsed):
    """`versions[].sessions[].movie_id` is the version id; using it would
    shatter one film into several catalog rows and orphan its showtimes."""
    movies, showtimes = parsed
    film_ids = {m.external_id for m in movies}
    assert showtimes
    assert {st.movie_external_id for st in showtimes} <= film_ids

    # And prove the two ids really do differ in this fixture, so the test
    # would actually fail if the wrong one were used.
    version_ids = {
        str(s["movie_id"])
        for m in billboard for v in (m.get("versions") or [])
        for s in (v.get("sessions") or [])
    }
    assert version_ids - film_ids, "fixture no longer distinguishes the two ids"


def test_timezone_offset_is_stripped_not_converted(billboard, parsed):
    """A 22:30 screening stays 22:30 — the schema stores cinema-local naive
    datetimes, matching how Cinepolis showtimes are already written."""
    _, showtimes = parsed
    raw = next(
        s["datetime"]
        for m in billboard for v in (m.get("versions") or [])
        for s in (v.get("sessions") or [])
    )
    assert "+" in raw or raw.count("-") > 2, "fixture should carry an offset"

    st = next(st for st in showtimes if st.session_id)
    assert len(st.show_datetime) == 19
    assert "+" not in st.show_datetime
    assert st.show_datetime.endswith(st.show_time + ":00")
    assert st.show_datetime.startswith(st.show_date)
    assert len(st.show_time) == 5


def test_showtime_fields_are_populated(parsed):
    _, showtimes = parsed
    assert showtimes
    st = showtimes[0]
    assert st.theater_external_id == "1"
    assert st.session_id
    assert st.screen is not None
    assert st.format
    assert st.cinema_vista_id == "1"
    assert all(s.language in {"ESP", "SUB", "ORIGINAL"} or s.language is None
               for s in showtimes)


def test_sessions_without_a_datetime_are_dropped():
    movies, showtimes = parse_billboard_data(
        [{"id": 1, "name": "X", "info": {},
          "versions": [{"type": ["lang_es"], "sessions": [{"id": "a"}]}]}],
        theater_external_id="1",
    )
    assert len(movies) == 1
    assert showtimes == []


def test_film_with_no_sessions_still_enters_the_catalog():
    """Pre-sale titles must be catalogued or their showtimes get dropped by
    replace_showtimes_for_theater, which skips unknown films."""
    movies, showtimes = parse_billboard_data(
        [{"id": 9, "name": "Presale", "info": {}, "versions": []}],
        theater_external_id="1",
    )
    assert [m.external_id for m in movies] == ["9"]
    assert showtimes == []


def test_billboard_covers_a_forward_window(parsed):
    _, showtimes = parsed
    dates = {st.show_date for st in showtimes}
    assert len(dates) > 3, "one call should return many days, not just today"


# --------------------------------------------------------------------------
# Daily rollup
# --------------------------------------------------------------------------

def test_showings_rollup_groups_by_film_for_one_day(parsed):
    _, showtimes = parsed
    target = sorted({st.show_date for st in showtimes})[1]
    showings = showings_from_showtimes(showtimes, show_date=target)

    assert showings
    assert all(s.show_date == target for s in showings)
    ids = [s.movie_external_id for s in showings]
    assert len(ids) == len(set(ids)), "one row per film per day"

    expected = {st.movie_external_id for st in showtimes if st.show_date == target}
    assert set(ids) == expected

    row = showings[0]
    assert row.theater_external_id == "1"
    if row.formats:
        assert "," not in row.formats or row.formats == ",".join(
            sorted(set(row.formats.split(",")))
        )


def test_showings_rollup_is_empty_for_a_day_with_no_screenings(parsed):
    _, showtimes = parsed
    assert showings_from_showtimes(showtimes, show_date="1999-01-01") == []
    assert showings_from_showtimes([], show_date="2026-08-10") == []


# --------------------------------------------------------------------------
# Rate limiting — the trap this chain sets
# --------------------------------------------------------------------------

class _HtmlErrorResponse:
    """Cinemex answers 429 with an nginx HTML page, not JSON."""
    status_code = 429
    text = "<html>\n<head><title>429 Too Many Requests</title></head>\n<body>"

    def json(self):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")


class _FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    async def request(self, method, url, headers=None, **kwargs):
        self.calls += 1
        return self._responses.pop(0) if self._responses else _HtmlErrorResponse()

    async def close(self):
        pass


async def _client(session, **kw):
    import asyncio
    api = ApiClient(**kw)
    api._session = session
    api._recycle_lock = asyncio.Lock()
    return api


async def test_html_429_surfaces_as_a_rate_limit_not_a_json_error():
    """The body must never be parsed before the status is checked, or the
    operator sees a JSONDecodeError and goes looking for a parser bug."""
    api = await _client(_FakeSession([]), max_consecutive_429=3)
    with pytest.raises(CircuitOpenError):
        await api.fetch_cinemas()
    assert api._consecutive_429 >= 3


async def test_consumer_key_is_sent_on_every_request():
    api = await _client(_FakeSession([]), max_consecutive_429=1000)
    headers = api._headers()
    assert headers["X-API-Consumer-Key"]
    assert "cinemex.com" in headers["referer"]


async def test_a_200_after_429s_resets_the_breaker():
    class _Ok:
        status_code = 200
        text = ""
        def json(self):
            return [{"id": 1, "name": "C", "info": {}}]

    session = _FakeSession([_HtmlErrorResponse(), _HtmlErrorResponse(), _Ok()])
    api = await _client(session, max_consecutive_429=5)
    assert await api.fetch_cinemas() == [{"id": 1, "name": "C", "info": {}}]
    assert api._consecutive_429 == 0
