"""HTTP behaviour of the dashboard, including its failure modes."""
import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

from theater_scraper.web.app import create_app
from theater_scraper.web.store import SnapshotStore, age_days


def _movie(title, **kw):
    base = {
        "movie_id": 1, "title": title, "rating": "B", "duration_min": 145,
        "genres": ["Acción"], "poster_url": "https://pimcore-content.cinepolis.com/a/p.jpg",
        "distributor": "Sony", "release_date": "2026-07-29", "status": "holdover",
        "start_unknown": False, "screenings": 7821, "pct": 50.79, "theaters": 494,
        "auditoriums": 2618, "screens_per_theater": 5.3, "premium": 450,
        "premium_pct": 5.8, "show_pct": True,
        "week_over_week": {"prev_screenings": 9139, "prev_theaters": 497, "delta_pct": -14.4},
        "formats": {"total": 7821, "basis": "screenings", "only_2d": False,
                    "items": [{"key": "2D", "label": "2D", "count": 7006, "pct": 89.6},
                              {"key": "3D", "label": "3D (sala regular)", "count": 815, "pct": 10.4}],
                    "extra": [{"key": "3D", "label": "3D (sala regular)", "count": 815, "pct": 10.4}]},
        "languages": {"total": 7821, "basis": "screenings", "single": False,
                      "items": [{"key": "ESP", "label": "Español (doblada)", "count": 6419, "pct": 82.1},
                                {"key": "SUB", "label": "Subtitulada", "count": 1402, "pct": 17.9}]},
        "series": [0, 0, 8689, 9139, 9449, 8830, 7709, 7821],
    }
    base.update(kw)
    return base


def _movies_section():
    return {
        "basis": "screenings", "total_screenings": 15399, "film_count": 3,
        "card_limit": 12,
        "series_dates": ["2026-07-31", "2026-08-01", "2026-08-02", "2026-08-03",
                         "2026-08-04", "2026-08-05", "2026-08-06", "2026-08-07"],
        "rotation": {"date": "2026-08-06", "label": "jueves 6 de agosto de 2026",
                     "preview_lead_days": 1, "new_count": 1, "start_unknown_count": 1,
                     "data_floor": "2026-07-25"},
        "week_over_week": {"compare_date": "2026-07-31", "available": True},
        "concentration": {"top1_pct": 50.79, "top3_pct": 73.41, "top5_pct": 84.55,
                          "tail_films": 16, "tail_pct": 7.45},
        "films": [
            _movie("Spider-Man: Un Nuevo Día"),
            _movie("La Muerte De Robin Hood", movie_id=2, status="new",
                   release_date="2026-08-06", screenings=1835, pct=11.92,
                   week_over_week={"prev_screenings": 0, "prev_theaters": 0, "delta_pct": None}),
            # No release date and first seen on the earliest day we hold: we
            # genuinely do not know when it opened.
            _movie("La Odisea", movie_id=3, start_unknown=True, release_date=None,
                   screenings=8, pct=0.05, show_pct=False, premium_pct=None,
                   formats={"total": 8, "basis": "screenings", "only_2d": True,
                            "items": [{"key": "2D", "label": "2D", "count": 8, "pct": 100.0}],
                            "extra": []},
                   languages={"total": 8, "basis": "screenings", "single": True,
                              "items": [{"key": "SUB", "label": "Subtitulada",
                                         "count": 8, "pct": 100.0}]}),
        ],
        "departed": [{"movie_id": 9, "title": "Supergirl", "poster_url": None,
                      "prev_screenings": 5, "prev_theaters": 4,
                      "last_show_date": "2026-08-05"}],
        "format_owners": [{"key": "IMAX", "label": "IMAX", "count": 53,
                           "films": [{"title": "La Odisea", "count": 53}]}],
        "coming_soon": {"horizon_days": 21, "reliable_through": "2026-08-12", "rows": [
            {"movie_id": 20, "title": "PAW Patrol: La Dino Película", "poster_url": None,
             "distributor": "Paramount", "rating": "A", "debut_date": "2026-08-12",
             "debut_screenings": 1522, "debut_theaters": 393, "presale_only": False},
            {"movie_id": 21, "title": "Mulholland Drive", "poster_url": None,
             "distributor": "Studio Canal", "rating": "C", "debut_date": "2026-08-13",
             "debut_screenings": 72, "debut_theaters": 72, "presale_only": True},
        ]},
    }


def _snapshot(show_date="2026-08-07", generated_at=None, movies=True):
    generated_at = generated_at or f"{show_date}T10:45:00+00:00"
    snap = {
        "version": 2,
        "generated_at": generated_at,
        "show_date": show_date,
        "show_date_label": "viernes 7 de agosto de 2026",
        "source": {"latest_run_id": 19, "showtimes_last_scraped_at": f"{show_date}T14:21:28+00:00"},
        "headline": {
            m: {
                "value": v,
                "baseline": {
                    "samples": 12, "median": 100.0, "delta_pct": 0.2,
                    "verdict": None if m == "movies" else "typical",
                    "confidence": "low", "excluded_days": ["2026-07-25"],
                    "same_weekday": {"samples": 1, "median": 100.0, "delta_pct": -1.3,
                                     "verdict": "insufficient", "confidence": "low"},
                },
            }
            for m, v in (("movies", 23), ("screenings", 15399),
                         ("theaters", 494), ("auditoriums", 4013))
        },
        "history": [
            {"show_date": "2026-08-06", "dow": 4, "screenings": 15189, "movies": 24,
             "theaters": 492, "auditoriums": 4000, "complete": True},
            {"show_date": show_date, "dow": 5, "screenings": 15399, "movies": 23,
             "theaters": 494, "auditoriums": 4013, "complete": True},
        ],
        "breakdowns": {
            "screen_type": {"total": 15399, "basis": "screenings", "items": [
                {"key": "2D", "label": "2D", "count": 15399, "pct": 100.0}]},
            "language": {"total": 15399, "basis": "screenings", "items": [
                {"key": "ESP", "label": "Español (doblada)", "count": 15399, "pct": 100.0}]},
            "genre": {"total": 200, "basis": "genre_tags", "note": "varios géneros", "items": [
                {"key": "Drama", "label": "Drama", "count": 200, "pct": 100.0,
                 "pct_of_screenings": 1.3}]},
            "complex_type": {"total": 15399, "basis": "screenings", "items": [
                {"key": "regular", "label": "Complejos regulares", "count": 13978,
                 "pct": 90.77, "theaters": 415},
                {"key": "vip", "label": "Cinépolis VIP", "count": 1421, "pct": 9.23,
                 "theaters": 79}]},
        },
        "tables": {
            "states": {"truncated_to": 10, "total_states": 32, "unmapped_screenings": 0,
                       "rows": [{"state": "Estado de México", "screenings": 1937,
                                 "theaters": 60, "pct": 12.58}]},
            "theaters": {"truncated_to": 10, "sort": "auditoriums",
                         "rows": [{"name": "City Center León", "city": "León",
                                   "state": "Guanajuato", "is_vip": True,
                                   "auditoriums": 12, "screenings": 40, "movies": 9}]},
        },
    }
    if movies:
        snap["movies"] = _movies_section()
    return snap


@pytest.fixture
def snap_file(tmp_path):
    p = tmp_path / "dashboard_snapshot.json"
    p.write_text(json.dumps(_snapshot()), encoding="utf-8")
    return p


def _client(path, tmp_path):
    return TestClient(create_app(snapshot_path=str(path), static_dir=str(tmp_path / "static")))


def test_dashboard_renders_the_headline_numbers(snap_file, tmp_path):
    body = _client(snap_file, tmp_path).get("/").text
    assert "Cartelera de hoy" in body
    assert "15 399" in body           # thousands filter applied
    assert "viernes 7 de agosto de 2026" in body
    assert "Estado de México" in body


def test_dashboard_shows_the_vip_badge(snap_file, tmp_path):
    # Names repeat across regular and VIP complexes; without the badge the
    # theater table reads as duplicate rows.
    body = _client(snap_file, tmp_path).get("/").text
    assert "City Center León" in body
    assert ">VIP<" in body


def test_movie_verdict_is_not_rendered_but_others_are(snap_file, tmp_path):
    body = _client(snap_file, tmp_path).get("/").text
    assert "la cartelera rota los jueves" in body
    assert "en lo normal" in body


def test_api_snapshot_round_trips(snap_file, tmp_path):
    got = _client(snap_file, tmp_path).get("/api/snapshot").json()
    assert got == json.loads(snap_file.read_text(encoding="utf-8"))


def test_healthz_ok_for_a_fresh_snapshot(tmp_path):
    p = tmp_path / "s.json"
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    p.write_text(json.dumps(_snapshot(generated_at=now)), encoding="utf-8")
    r = _client(p, tmp_path).get("/healthz")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_healthz_fails_when_the_snapshot_is_old(tmp_path):
    # Past STALE_AFTER_HOURS the nightly rebuild has failed, and /healthz is
    # the one place that should say so instead of serving old numbers quietly.
    p = tmp_path / "s.json"
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=3)).isoformat(timespec="seconds")
    p.write_text(json.dumps(_snapshot(generated_at=old)), encoding="utf-8")
    r = _client(p, tmp_path).get("/healthz")
    assert r.status_code == 503
    assert r.json()["ok"] is False
    assert r.json()["age_hours"] > 36


def test_missing_snapshot_still_serves_the_page_with_instructions(tmp_path):
    client = _client(tmp_path / "absent.json", tmp_path)
    r = client.get("/")
    # A 500 on a fresh checkout would hide the one thing the reader needs.
    assert r.status_code == 200
    assert "build_dashboard_snapshot.py" in r.text
    assert client.get("/healthz").status_code == 503
    assert client.get("/api/snapshot").status_code == 503


def test_stale_snapshot_renders_with_a_banner(tmp_path):
    p = tmp_path / "s.json"
    yesterday = (dt.date.today() - dt.timedelta(days=2)).isoformat()
    p.write_text(json.dumps(_snapshot(show_date=yesterday)), encoding="utf-8")
    body = _client(p, tmp_path).get("/").text
    assert "no se ha regenerado" in body.lower()
    assert yesterday in body


def test_corrupt_snapshot_keeps_serving_the_last_good_copy(snap_file, tmp_path):
    client = _client(snap_file, tmp_path)
    assert "15 399" in client.get("/").text

    snap_file.write_text("{ not json", encoding="utf-8")
    r = client.get("/")
    assert r.status_code == 200
    assert "15 399" in r.text          # last good payload, no traceback


def test_unknown_version_is_refused(tmp_path):
    p = tmp_path / "s.json"
    bad = _snapshot()
    bad["version"] = 99
    p.write_text(json.dumps(bad), encoding="utf-8")
    r = _client(p, tmp_path).get("/")
    assert r.status_code == 200
    assert "build_dashboard_snapshot.py" in r.text   # falls back to "no data"


def test_store_reloads_when_the_file_changes(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps(_snapshot()), encoding="utf-8")
    store = SnapshotStore(p)
    assert store.get()["headline"]["screenings"]["value"] == 15399

    updated = _snapshot()
    updated["headline"]["screenings"]["value"] = 16000
    p.write_text(json.dumps(updated), encoding="utf-8")
    # mtime_ns granularity is fine here; the write above is a distinct stat.
    import os
    os.utime(p, ns=(0, 10**18))
    assert store.get()["headline"]["screenings"]["value"] == 16000


def test_age_days_measures_from_show_date():
    # A rebuild that re-emits yesterday's billboard is still stale, however
    # recently it ran.
    assert age_days("2026-08-05", today=dt.date(2026, 8, 7)) == 2
    assert age_days("2026-08-07", today=dt.date(2026, 8, 7)) == 0


# --- movies section -------------------------------------------------------

def test_dashboard_renders_movie_cards_with_posters(snap_file, tmp_path):
    body = _client(snap_file, tmp_path).get("/").text
    assert "Spider-Man: Un Nuevo Día" in body
    assert "pimcore-content.cinepolis.com" in body
    assert "7 821" in body                      # thousands filter
    assert 'loading="lazy"' in body


def test_movie_card_renders_without_a_poster(tmp_path):
    # Posters are a bonus, not a crutch: rating, duration and genres carry the
    # header on their own, and the box keeps its size so the grid holds.
    p = tmp_path / "s.json"
    snap = _snapshot()
    for f in snap["movies"]["films"]:
        f["poster_url"] = None
    p.write_text(json.dumps(snap), encoding="utf-8")
    body = _client(p, tmp_path).get("/").text
    assert "Spider-Man: Un Nuevo Día" in body
    assert "pimcore-content.cinepolis.com" not in body
    assert "h-24 w-16" in body                  # the placeholder keeps the footprint


def test_new_film_shows_a_badge_and_no_delta(snap_file, tmp_path):
    body = _client(snap_file, tmp_path).get("/").text
    assert "Estreno" in body
    assert "-14.4% vs. hace 7 días" in body     # the holdover has one
    assert "+0.0% vs. hace 7 días" not in body  # the new film does not


def test_film_with_unknown_start_never_shows_a_release_date(snap_file, tmp_path):
    # We began recording mid-run, so for some films the opening date is simply
    # not knowable. Saying "desde <the day we started scraping>" would be a
    # fabrication.
    body = _client(snap_file, tmp_path).get("/").text
    assert "Ya en cartelera" in body
    assert "desde 2026-07-25" not in body


def test_only_2d_film_renders_text_not_a_bar(snap_file, tmp_path):
    body = _client(snap_file, tmp_path).get("/").text
    assert "Sólo 2D" in body


def test_single_language_film_says_so(snap_file, tmp_path):
    body = _client(snap_file, tmp_path).get("/").text
    assert "Sólo subtitulada" in body


def test_dominant_film_gets_the_concentration_callout(snap_file, tmp_path):
    body = _client(snap_file, tmp_path).get("/").text
    assert "50.79" in body
    assert "sola es el" in body


def test_coming_soon_marks_presale_dates(snap_file, tmp_path):
    body = _client(snap_file, tmp_path).get("/").text
    assert "PAW Patrol" in body
    assert "Mulholland Drive" in body
    assert "preventa" in body


def test_departed_film_reports_when_it_last_played(snap_file, tmp_path):
    body = _client(snap_file, tmp_path).get("/").text
    assert "Supergirl" in body
    assert "última función el 2026-08-05" in body


def test_format_owners_panel_names_the_film(snap_file, tmp_path):
    body = _client(snap_file, tmp_path).get("/").text
    assert "Quién ocupa cada formato" in body
    assert "IMAX" in body


def test_an_older_snapshot_without_the_movies_section_still_renders(tmp_path):
    """The deploy-safety guard.

    The snapshot on disk is only rebuilt by cron, so new code always starts
    against an older file. It must render everything it does understand and
    silently omit the rest -- not fall back to the "no data" page for a day.

    v1 has aged out of SUPPORTED_VERSIONS; v2 is still accepted alongside
    the current v3 for exactly this reason.
    """
    p = tmp_path / "s.json"
    old = _snapshot(movies=False)   # already v2
    p.write_text(json.dumps(old), encoding="utf-8")
    r = _client(p, tmp_path).get("/")
    assert r.status_code == 200
    assert "15 399" in r.text            # the rest of the page still works
    assert "Quién ocupa cada formato" not in r.text
