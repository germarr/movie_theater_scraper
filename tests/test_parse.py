from cinepolis_scraper.parse import parse_locations_page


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
