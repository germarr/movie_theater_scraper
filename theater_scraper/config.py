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
    # --- dashboard ---
    # Precomputed aggregates the web app serves. Rebuilt daily by
    # scripts/build_dashboard_snapshot.py; the app never opens the database.
    # `snapshot_path` is the Pi's Cinepolis-only default (unchanged for
    # deploy safety). New callers use `snapshot_path_for(chain)` which
    # substitutes `{chain}` into the template.
    snapshot_path: str = "./data/dashboard_snapshot.json"
    snapshot_path_template: str = "./data/dashboard_snapshot_{chain}.json"
    # Where the builder reads from. sqlite is the Pi's fast local path;
    # postgres is the VM's canonical read from the mirror. Overridable
    # via --source on the command line or CINEPOLIS_DASHBOARD_SOURCE env.
    dashboard_source: str = "sqlite"
    static_dir: str = "./frontend/src"
    # Baselines compare today against the median of recent complete days.
    baseline_window_days: int = 28
    # "Typical" band. Robust sigma (1.4826 x MAD) on the first 12 clean days
    # was 2.98% of the median, so +/-5% is roughly +/-1.68 sigma - the middle
    # ~90% of ordinary days. Revisit once a couple of months have accumulated.
    baseline_band_pct: float = 5.0
    # A day only counts as a baseline sample if its last scrape landed before
    # this UTC time. Scrape late enough and the API has already dropped that
    # morning's showtimes, which reads as a low day rather than a short one.
    baseline_scrape_cutoff_utc: str = "19:00"
    # --- movies section ---
    movies_card_limit: int = 12          # cards; the rest go in a compact tail table
    movies_series_days: int = 13         # per-film sparkline lookback
    movies_coming_soon_days: int = 21
    # Below this many screenings a percentage is noise -- one screening is not
    # "100% Sala Platino" -- so the card shows raw counts instead.
    movies_min_screenings_for_pct: int = 10
    # Cinepolis rotates the billboard on Thursdays (Python Monday=0).
    billboard_rotation_weekday: int = 3
    # Tentpoles open Wednesday for previews: Spider-Man opened 2026-07-29, the
    # day before its rotation. Without a day of lead it reads as a holdover on
    # its own opening week.
    billboard_preview_lead_days: int = 1

    def snapshot_path_for(self, chain: str) -> str:
        """Fill the chain into the snapshot-path template. The VM's
        cron writes one file per chain via this helper; the Pi's legacy
        cron keeps writing to the unchained `snapshot_path` default."""
        return self.snapshot_path_template.replace("{chain}", chain)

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
            snapshot_path=os.environ.get("CINEPOLIS_SNAPSHOT_PATH", cls.snapshot_path),
            snapshot_path_template=os.environ.get(
                "CINEPOLIS_SNAPSHOT_PATH_TEMPLATE", cls.snapshot_path_template
            ),
            dashboard_source=os.environ.get(
                "CINEPOLIS_DASHBOARD_SOURCE", cls.dashboard_source
            ),
            static_dir=os.environ.get("CINEPOLIS_STATIC_DIR", cls.static_dir),
            baseline_window_days=int(
                os.environ.get("CINEPOLIS_BASELINE_WINDOW_DAYS", cls.baseline_window_days)
            ),
            baseline_band_pct=float(
                os.environ.get("CINEPOLIS_BASELINE_BAND_PCT", cls.baseline_band_pct)
            ),
            baseline_scrape_cutoff_utc=os.environ.get(
                "CINEPOLIS_BASELINE_SCRAPE_CUTOFF_UTC", cls.baseline_scrape_cutoff_utc
            ),
            movies_card_limit=int(
                os.environ.get("CINEPOLIS_MOVIES_CARD_LIMIT", cls.movies_card_limit)
            ),
            movies_series_days=int(
                os.environ.get("CINEPOLIS_MOVIES_SERIES_DAYS", cls.movies_series_days)
            ),
            movies_coming_soon_days=int(
                os.environ.get("CINEPOLIS_MOVIES_COMING_SOON_DAYS", cls.movies_coming_soon_days)
            ),
            movies_min_screenings_for_pct=int(
                os.environ.get(
                    "CINEPOLIS_MOVIES_MIN_SCREENINGS_FOR_PCT",
                    cls.movies_min_screenings_for_pct,
                )
            ),
            billboard_rotation_weekday=int(
                os.environ.get("CINEPOLIS_ROTATION_WEEKDAY", cls.billboard_rotation_weekday)
            ),
            billboard_preview_lead_days=int(
                os.environ.get("CINEPOLIS_PREVIEW_LEAD_DAYS", cls.billboard_preview_lead_days)
            ),
        )
