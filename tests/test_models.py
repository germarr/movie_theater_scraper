from cinepolis_scraper.models import Movie, ScrapeRun, Showing, Theater


def test_theater_defaults():
    t = Theater(external_id="cnp-001", name="Plaza Universidad")
    assert t.external_id == "cnp-001"
    assert t.name == "Plaza Universidad"
    assert t.city is None
    assert t.state is None
    assert t.latitude is None
    assert t.longitude is None


def test_movie_defaults():
    m = Movie(external_id="mov-123", title="Dune Part Three")
    assert m.title == "Dune Part Three"
    assert m.duration_min is None
    assert m.rating is None


def test_showing_required_fields():
    s = Showing(
        theater_external_id="cnp-001",
        movie_external_id="mov-123",
        show_date="2026-07-20",
        show_time="19:30",
    )
    assert s.theater_external_id == "cnp-001"
    assert s.show_time == "19:30"
    assert s.format is None


def test_scrape_run_has_status():
    r = ScrapeRun(id=1, started_at="2026-07-20T06:00:00", status="running")
    assert r.status == "running"
    assert r.finished_at is None
