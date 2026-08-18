import os

import pytest

from theater_scraper.config import Config


def test_defaults(monkeypatch):
    for k in list(os.environ):
        if k.startswith("CINEPOLIS_"):
            monkeypatch.delenv(k)

    cfg = Config.from_env()

    assert cfg.db_path == "./data/cinepolis.db"
    assert cfg.concurrency == 3
    assert cfg.headless is True
    assert cfg.log_path == "./logs/scraper.log"
    assert cfg.log_level == "INFO"
    assert cfg.max_run_minutes == 45
    assert cfg.batch_size == 30
    assert cfg.batch_sleep_seconds == 45.0
    assert cfg.max_consecutive_429 == 5
    assert cfg.recycle_session_after == 140


def test_snapshot_path_template_defaults_to_per_chain_file():
    cfg = Config()
    assert cfg.snapshot_path_for("cinepolis") == "./data/dashboard_snapshot_cinepolis.json"
    assert cfg.snapshot_path_for("cinemex") == "./data/dashboard_snapshot_cinemex.json"


def test_snapshot_path_template_env_override(monkeypatch):
    monkeypatch.setenv("CINEPOLIS_SNAPSHOT_PATH_TEMPLATE", "/srv/snap_{chain}.json")
    cfg = Config.from_env()
    assert cfg.snapshot_path_for("cinemex") == "/srv/snap_cinemex.json"


def test_dashboard_source_defaults_to_sqlite_for_the_pi():
    # The Pi's cron keeps reading SQLite; the VM overrides via env.
    assert Config().dashboard_source == "sqlite"


def test_dashboard_source_env_override(monkeypatch):
    monkeypatch.setenv("CINEPOLIS_DASHBOARD_SOURCE", "postgres")
    cfg = Config.from_env()
    assert cfg.dashboard_source == "postgres"


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("CINEPOLIS_DB_PATH", "/tmp/x.db")
    monkeypatch.setenv("CINEPOLIS_CONCURRENCY", "7")
    monkeypatch.setenv("CINEPOLIS_HEADLESS", "false")
    monkeypatch.setenv("CINEPOLIS_MAX_RUN_MINUTES", "10")
    monkeypatch.setenv("CINEPOLIS_BATCH_SIZE", "50")
    monkeypatch.setenv("CINEPOLIS_BATCH_SLEEP", "30")
    monkeypatch.setenv("CINEPOLIS_MAX_CONSECUTIVE_429", "8")
    monkeypatch.setenv("CINEPOLIS_RECYCLE_AFTER", "100")

    cfg = Config.from_env()

    assert cfg.db_path == "/tmp/x.db"
    assert cfg.concurrency == 7
    assert cfg.headless is False
    assert cfg.max_run_minutes == 10
    assert cfg.batch_size == 50
    assert cfg.batch_sleep_seconds == 30.0
    assert cfg.max_consecutive_429 == 8
    assert cfg.recycle_session_after == 100


@pytest.mark.parametrize("val,expected", [
    ("true", True), ("True", True), ("1", True), ("yes", True),
    ("false", False), ("False", False), ("0", False), ("no", False),
])
def test_headless_parsing(monkeypatch, val, expected):
    monkeypatch.setenv("CINEPOLIS_HEADLESS", val)
    assert Config.from_env().headless is expected
