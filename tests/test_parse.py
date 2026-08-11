import json

from theater_scraper.chains.cinepolis.parse import (
    parse_billboard_by_cinema_data,
    parse_locations_page,
    parse_theater_page,
)


def test_parse_locations_returns_theaters(load_fixture):
    html = load_fixture("locations_page.html")
    theaters = parse_locations_page(html)

    # Recon showed 499 cinemas across 154 cities
    assert len(theaters) >= 400, f"expected >=400 theaters, got {len(theaters)}"

    for t in theaters:
        assert t.external_id           # cinema slug
        assert t.name
        assert t.city                  # city name populated
        # latitude/longitude may be None for some entries — allow both

    ids = [t.external_id for t in theaters]
    assert len(ids) == len(set(ids)), "duplicate external_ids"


def test_parse_locations_shape_of_first(load_fixture):
    """Sanity check: first theater has expected shape."""
    html = load_fixture("locations_page.html")
    theaters = parse_locations_page(html)
    t = theaters[0]
    # Fixture has 'plaza-acambaro' as first city's first cinema
    assert isinstance(t.external_id, str)
    assert t.url and t.url.startswith("https://cinepolis.com/mx/complejo/")


def test_parse_theater_produces_movies_and_listings(load_fixture):
    html = load_fixture("theater_page.html")
    movies, listings = parse_theater_page(html, show_date="2026-07-20")

    # Fixture theater (Ajusco) has 8 movies in __CINEPOLIS_BILLBOARD_DATA__
    assert len(movies) == len(listings), "one listing per movie"
    assert len(movies) >= 1

    for m in movies:
        assert m.external_id
        assert m.title
        # duration_min derived from strings like '172 min'
        if m.duration_min is not None:
            assert m.duration_min > 0

    for l in listings:
        assert l.theater_external_id == ""  # parser doesn't know theater id yet
        assert l.movie_external_id
        assert l.show_date == "2026-07-20"
        # formats & languages are CSV strings when present
        if l.formats is not None:
            assert "," in l.formats or len(l.formats) >= 2
        if l.languages is not None:
            assert "," in l.languages or len(l.languages) >= 2

    known = {m.external_id for m in movies}
    for l in listings:
        assert l.movie_external_id in known


def test_parse_billboard_by_cinema(load_fixture):
    """Verify the flattener on a real billboardByCinema fixture."""
    payload = json.loads(load_fixture("billboard_by_cinema.json"))
    showtimes = parse_billboard_by_cinema_data(payload, theater_external_id="ajusco-x")

    assert len(showtimes) > 100, f"expected many showtimes, got {len(showtimes)}"

    for st in showtimes:
        assert st.theater_external_id == "ajusco-x"
        assert st.movie_external_id
        # datetime string split into date + time
        assert len(st.show_date) == 10 and st.show_date[4] == "-"
        assert len(st.show_time) == 5 and st.show_time[2] == ":"
        assert st.show_datetime.startswith(st.show_date)
        # format is typically populated
        # language may be present (ESP/SUB/...)

    # Every showtime's date is in the future or today (fixture from live)
    dates = sorted({st.show_date for st in showtimes})
    assert len(dates) >= 3, f"expected multi-day horizon, got dates {dates}"

    # Each showtime's session_id is unique per (theater, datetime, screen)
    keys = [(st.session_id, st.show_datetime, st.screen) for st in showtimes if st.session_id]
    # sessionId should be unique within a scrape response
    assert len(set(keys)) == len(keys), "duplicate sessionId+datetime+screen"
