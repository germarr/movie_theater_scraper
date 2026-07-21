"""Orchestrate a full scrape run."""
from __future__ import annotations
import argparse
import asyncio
import datetime as dt
import logging
import logging.handlers
import sys
from pathlib import Path

import structlog

from .browser import BrowserPool
from .config import Config
from .db import Database
from .discovery import discover_theaters
from .models import Theater
from .theater import scrape_theater


def _configure_logging(cfg: Config) -> None:
    Path(cfg.log_path).parent.mkdir(parents=True, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
        cfg.log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    stream_handler = logging.StreamHandler(sys.stderr)
    logging.basicConfig(
        level=cfg.log_level,
        format="%(message)s",
        handlers=[file_handler, stream_handler],
    )
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelName(cfg.log_level)
        ),
    )


log = structlog.get_logger(__name__)


async def _process_theater(
    pool: BrowserPool,
    db: Database,
    theater: Theater,
    *,
    show_date: str,
    run_id: int,
    scraped_at: str,
    today: str,
    sem: asyncio.Semaphore,
    attempt: int,
) -> tuple[bool, int]:
    """Returns (success, listings_written). Records failure to DB on error."""
    async with sem:
        try:
            movies, listings = await scrape_theater(pool, theater, show_date=show_date)
            for m in movies:
                db.upsert_movie(m, today=today)
            written = db.replace_showings_for_theater_day(
                theater_external_id=theater.external_id,
                show_date=show_date,
                showings=listings,
                run_id=run_id,
                scraped_at=scraped_at,
            )
            return True, written
        except Exception as e:  # noqa: BLE001
            db.record_failure(
                run_id=run_id,
                theater_ref=theater.external_id,
                error=str(e)[:500],
                attempt=attempt,
            )
            log.warning(
                "theater.failed",
                external_id=theater.external_id,
                attempt=attempt,
                error=str(e),
            )
            return False, 0


async def run(cfg: Config) -> int:
    _configure_logging(cfg)
    started_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    today = dt.date.today().isoformat()

    db = Database(cfg.db_path)
    db.init_schema()
    run_id = db.start_run(started_at=started_at)
    log.info("run.start", run_id=run_id, today=today)

    pool = BrowserPool(headless=cfg.headless)
    await pool.start()
    total = 0
    scraped_ok = 0
    listings_written = 0
    try:
        theaters = await discover_theaters(pool)
        for t in theaters:
            db.upsert_theater(t, today=today)
        total = len(theaters)

        sem = asyncio.Semaphore(cfg.concurrency)
        scraped_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

        # Pass 1 — concurrent
        results = await asyncio.gather(
            *[
                _process_theater(
                    pool, db, t,
                    show_date=today, run_id=run_id, scraped_at=scraped_at,
                    today=today, sem=sem, attempt=1,
                )
                for t in theaters
            ],
            return_exceptions=False,
        )
        failed = [t for t, (ok, _) in zip(theaters, results) if not ok]
        for ok, n in results:
            if ok:
                scraped_ok += 1
                listings_written += n

        # Pass 2 — sequential retry of failures
        log.info("run.retry_pass", count=len(failed))
        for t in failed:
            await asyncio.sleep(5)
            ok, n = await _process_theater(
                pool, db, t,
                show_date=today, run_id=run_id,
                scraped_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                today=today, sem=asyncio.Semaphore(1), attempt=2,
            )
            if ok:
                scraped_ok += 1
                listings_written += n

        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status="ok",
            theaters_total=total,
            theaters_scraped=scraped_ok,
            theaters_failed=total - scraped_ok,
            showings_written=listings_written,
        )
        log.info(
            "run.done",
            run_id=run_id,
            total=total,
            scraped=scraped_ok,
            failed=total - scraped_ok,
            showings_written=listings_written,
        )
        return 0
    except Exception as e:  # noqa: BLE001
        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status="error",
            theaters_total=total,
            theaters_scraped=scraped_ok,
            theaters_failed=(total - scraped_ok) if total else None,
            showings_written=listings_written,
            error=str(e)[:1000],
        )
        log.error("run.error", run_id=run_id, error=str(e))
        return 1
    finally:
        await pool.stop()
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(prog="cinepolis-scraper")
    parser.add_argument("--headed", action="store_true", help="run browser headed")
    args = parser.parse_args()
    cfg = Config.from_env()
    if args.headed:
        cfg = Config(**{**cfg.__dict__, "headless": False})
    return asyncio.run(run(cfg))


if __name__ == "__main__":
    raise SystemExit(main())
