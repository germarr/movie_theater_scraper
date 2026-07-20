from cinepolis_scraper.parse import parse_locations_page, parse_theater_page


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
