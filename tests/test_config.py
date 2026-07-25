import os

import pytest

from cinepolis_scraper.config import Config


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
