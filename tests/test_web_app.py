"""HTTP behaviour of the dashboard, including its failure modes."""
import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

from cinepolis_scraper.web.app import create_app
from cinepolis_scraper.web.store import SnapshotStore, age_days


def _snapshot(show_date="2026-08-07", generated_at=None):
    generated_at = generated_at or f"{show_date}T10:45:00+00:00"
    return {
        "version": 1,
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
