"""Runtime configuration loaded from environment."""
from __future__ import annotations
from dataclasses import dataclass
import os


def _bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


@dataclass(frozen=True)
class Config:
    db_path: str = "./data/cinepolis.db"
    concurrency: int = 3
    headless: bool = True
    log_path: str = "./logs/scraper.log"
    log_level: str = "INFO"
    # Parsed for future use; not currently enforced by cli.run().
    max_run_minutes: int = 45
    # Batching keeps sustained load below Cloudflare's rolling rate limit.
    # 30 theaters per batch × 45 s pause was proven clean end-to-end.
    batch_size: int = 30
    batch_sleep_seconds: float = 45.0
    # Circuit breaker: abort the run after this many consecutive HTTP 429s.
    # A single 200 anywhere resets the counter to zero.
    max_consecutive_429: int = 5
    # Session recycle: close+reopen the underlying HTTP session after this
    # many total requests. Cloudflare gives each fresh (IP, JA3) session
    # ~150 requests before it starts blocking; recycling under that number
    # restores the budget. 140 leaves a small safety margin.
    recycle_session_after: int = 140

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            db_path=os.environ.get("CINEPOLIS_DB_PATH", cls.db_path),
            concurrency=int(os.environ.get("CINEPOLIS_CONCURRENCY", cls.concurrency)),
            headless=_bool(os.environ.get("CINEPOLIS_HEADLESS", "true")),
            log_path=os.environ.get("CINEPOLIS_LOG_PATH", cls.log_path),
            log_level=os.environ.get("CINEPOLIS_LOG_LEVEL", cls.log_level),
            max_run_minutes=int(os.environ.get("CINEPOLIS_MAX_RUN_MINUTES", cls.max_run_minutes)),
            batch_size=int(os.environ.get("CINEPOLIS_BATCH_SIZE", cls.batch_size)),
            batch_sleep_seconds=float(
                os.environ.get("CINEPOLIS_BATCH_SLEEP", cls.batch_sleep_seconds)
            ),
            max_consecutive_429=int(
                os.environ.get("CINEPOLIS_MAX_CONSECUTIVE_429", cls.max_consecutive_429)
            ),
            recycle_session_after=int(
                os.environ.get("CINEPOLIS_RECYCLE_AFTER", cls.recycle_session_after)
            ),
        )
