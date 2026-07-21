"""Orchestrate a full scrape run."""
from __future__ import annotations
import argparse
import asyncio
import datetime as dt
import logging
import logging.handlers
import random
import sys
from pathlib import Path

import structlog

from .browser import BrowserPool
from .config import Config
from .db import Database
from .discovery import discover_theaters
from .models import Theater
from .showtimes import ShowtimesFetcher
from .theater import TheaterFetcher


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
    fetcher: TheaterFetcher,
    db: Database,
    theater: Theater,
    *,
    show_date: str,
    run_id: int,
    scraped_at: str,
    today: str,
    attempt: int,
) -> tuple[bool, int]:
    """Scrape one theater and write to DB. Returns (success, listings_written)."""
    try:
        movies, listings = await fetcher.fetch(theater, show_date=show_date)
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


async def _worker(
    worker_id: int,
    pool: BrowserPool,
    db: Database,
    queue: asyncio.Queue,
    counters: dict,
    *,
    today: str,
    run_id: int,
    attempt: int,
) -> None:
    """Owns a warmed page; drains theaters from the queue until empty."""
    async with pool.context() as ctx:
        fetcher = TheaterFetcher(ctx)
        try:
            await fetcher.warmup()
        except Exception as e:  # noqa: BLE001
            log.error("worker.warmup_failed", worker=worker_id, error=str(e))
            # Drain the queue so main doesn't wait forever.
            try:
                while True:
                    t = queue.get_nowait()
                    db.record_failure(
                        run_id=run_id,
                        theater_ref=t.external_id,
                        error=f"worker warmup failed: {e}"[:500],
                        attempt=attempt,
                    )
                    counters["failed"] += 1
                    queue.task_done()
            except asyncio.QueueEmpty:
                pass
            return

        log.info("worker.ready", worker=worker_id)
        while True:
            try:
                theater = queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            scraped_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            ok, n = await _process_theater(
                fetcher, db, theater,
                show_date=today, run_id=run_id,
                scraped_at=scraped_at, today=today, attempt=attempt,
            )
            if ok:
                counters["scraped"] += 1
                counters["listings"] += n
            else:
                counters["failed"] += 1
            queue.task_done()

        await fetcher.close()


async def _showtimes_worker(
    worker_id: int,
    pool: BrowserPool,
    db: Database,
    queue: asyncio.Queue,
    counters: dict,
    *,
    from_date: str,
    run_id: int,
    attempt: int,
) -> None:
    """Second pass: for each theater, fetch the full 16-day showtimes."""
    async with pool.context() as ctx:
        fetcher = ShowtimesFetcher(ctx)
        log.info("showtimes_worker.ready", worker=worker_id)
        while True:
            try:
                theater = queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            scraped_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            try:
                showtimes = await fetcher.fetch(theater)
                written, skipped = db.replace_showtimes_for_theater(
                    theater_external_id=theater.external_id,
                    from_date=from_date,
                    showtimes=showtimes,
                    run_id=run_id,
                    scraped_at=scraped_at,
                )
                counters["scraped"] += 1
                counters["showtimes"] += written
                counters["skipped_unknown_movie"] += skipped
                log.info(
                    "showtimes.written",
                    external_id=theater.external_id,
                    written=written, skipped=skipped,
                )
            except Exception as e:  # noqa: BLE001
                db.record_failure(
                    run_id=run_id,
                    theater_ref=theater.external_id,
                    error=f"showtimes: {e}"[:500],
                    attempt=attempt,
                )
                counters["failed"] += 1
                log.warning(
                    "showtimes.failed",
                    external_id=theater.external_id,
                    attempt=attempt, error=str(e),
                )
            queue.task_done()


async def run(
    cfg: Config,
    *,
    limit: int | None = None,
    only_slugs: set[str] | None = None,
    only_cities: set[str] | None = None,
    only_states: set[str] | None = None,
    with_showtimes: bool = False,
) -> int:
    _configure_logging(cfg)
    started_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    today = dt.date.today().isoformat()

    db = Database(cfg.db_path)
    db.init_schema()
    run_id = db.start_run(started_at=started_at)
    log.info(
        "run.start", run_id=run_id, today=today,
        concurrency=cfg.concurrency, limit=limit,
        only_slugs=len(only_slugs) if only_slugs else None,
        only_cities=sorted(only_cities) if only_cities else None,
        only_states=sorted(only_states) if only_states else None,
    )

    pool = BrowserPool(headless=cfg.headless)
    await pool.start()
    total = 0
    counters = {"scraped": 0, "failed": 0, "listings": 0}
    try:
        theaters = await discover_theaters(pool)
        for t in theaters:
            db.upsert_theater(t, today=today)
        # Filters (all case-insensitive; combined with AND):
        if only_slugs is not None:
            discovered = {t.external_id for t in theaters}
            missing = only_slugs - discovered
            if missing:
                log.warning("run.unknown_slugs", missing=sorted(missing))
            theaters = [t for t in theaters if t.external_id in only_slugs]
        if only_cities is not None:
            wanted = {c.lower() for c in only_cities}
            theaters = [t for t in theaters if (t.city or "").lower() in wanted]
        if only_states is not None:
            # State isn't populated by discovery — look it up in the DB
            # (backfilled via reverse-geocoding).
            state_by_slug = {
                row["external_id"]: (row["state"] or "").lower()
                for row in db.conn.execute(
                    "SELECT external_id, state FROM theaters"
                )
            }
            wanted = {s.lower() for s in only_states}
            theaters = [
                t for t in theaters
                if state_by_slug.get(t.external_id, "") in wanted
            ]
        # Shuffle so transient failures spread randomly instead of clustering
        # at the tail (e.g. alphabetical order puts all VIP theaters last —
        # they'd all fail together when the site starts throttling).
        random.shuffle(theaters)
        if limit is not None:
            theaters = theaters[:limit]
        total = len(theaters)
        log.info("run.filtered", total=total)

        # Pass 1: N workers drain the queue concurrently.
        queue: asyncio.Queue[Theater] = asyncio.Queue()
        for t in theaters:
            queue.put_nowait(t)
        workers = [
            asyncio.create_task(
                _worker(i, pool, db, queue, counters,
                        today=today, run_id=run_id, attempt=1)
            )
            for i in range(cfg.concurrency)
        ]
        await asyncio.gather(*workers)

        # Pass 2: sequential retry of failures via a single worker.
        failed_refs = [
            row["theater_ref"] for row in db.conn.execute(
                "SELECT theater_ref FROM theater_scrape_failures "
                "WHERE run_id=? AND attempt=1", (run_id,)
            ).fetchall()
        ]
        failed_theaters = [t for t in theaters if t.external_id in set(failed_refs)]
        log.info("run.retry_pass", count=len(failed_theaters))
        if failed_theaters:
            retry_counters = {"scraped": 0, "failed": 0, "listings": 0}
            retry_q: asyncio.Queue[Theater] = asyncio.Queue()
            for t in failed_theaters:
                retry_q.put_nowait(t)
            await _worker(
                99, pool, db, retry_q, retry_counters,
                today=today, run_id=run_id, attempt=2,
            )
            counters["scraped"] += retry_counters["scraped"]
            counters["listings"] += retry_counters["listings"]
            # Retry successes reduce the failed count from pass 1.
            counters["failed"] = max(0, counters["failed"] - retry_counters["scraped"])

        # Pass 3 (opt-in): showtimes — one billboardByCinema call per theater
        # yields ~16 days of per-showing detail.
        showtimes_counters = {
            "scraped": 0, "failed": 0,
            "showtimes": 0, "skipped_unknown_movie": 0,
        }
        if with_showtimes and theaters:
            log.info("showtimes_pass.start", count=len(theaters))
            st_q: asyncio.Queue[Theater] = asyncio.Queue()
            for t in theaters:
                st_q.put_nowait(t)
            st_workers = [
                asyncio.create_task(
                    _showtimes_worker(
                        i, pool, db, st_q, showtimes_counters,
                        from_date=today, run_id=run_id, attempt=1,
                    )
                )
                for i in range(cfg.concurrency)
            ]
            await asyncio.gather(*st_workers)

            # Sequential retry for showtimes failures.
            st_failed_refs = [
                row["theater_ref"] for row in db.conn.execute(
                    "SELECT DISTINCT theater_ref FROM theater_scrape_failures "
                    "WHERE run_id=? AND error LIKE 'showtimes: %' "
                    "AND theater_ref NOT IN (SELECT external_id FROM theaters t "
                    "  JOIN showtimes s ON s.theater_id=t.id WHERE s.run_id=?)",
                    (run_id, run_id),
                ).fetchall()
            ]
            st_failed_theaters = [
                t for t in theaters if t.external_id in set(st_failed_refs)
            ]
            if st_failed_theaters:
                log.info("showtimes_pass.retry", count=len(st_failed_theaters))
                retry_counters = {
                    "scraped": 0, "failed": 0,
                    "showtimes": 0, "skipped_unknown_movie": 0,
                }
                st_retry_q: asyncio.Queue[Theater] = asyncio.Queue()
                for t in st_failed_theaters:
                    st_retry_q.put_nowait(t)
                await _showtimes_worker(
                    99, pool, db, st_retry_q, retry_counters,
                    from_date=today, run_id=run_id, attempt=2,
                )
                showtimes_counters["scraped"] += retry_counters["scraped"]
                showtimes_counters["showtimes"] += retry_counters["showtimes"]
                showtimes_counters["skipped_unknown_movie"] += (
                    retry_counters["skipped_unknown_movie"]
                )
                showtimes_counters["failed"] = max(
                    0, showtimes_counters["failed"] - retry_counters["scraped"]
                )

        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        status = "ok" if counters["failed"] == 0 else "ok"  # partial failures are fine
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status=status,
            theaters_total=total,
            theaters_scraped=counters["scraped"],
            theaters_failed=counters["failed"],
            showings_written=counters["listings"],
        )
        log.info(
            "run.done",
            run_id=run_id,
            total=total,
            scraped=counters["scraped"],
            failed=counters["failed"],
            showings_written=counters["listings"],
            showtimes_scraped=showtimes_counters["scraped"] if with_showtimes else None,
            showtimes_written=showtimes_counters["showtimes"] if with_showtimes else None,
            showtimes_failed=showtimes_counters["failed"] if with_showtimes else None,
            showtimes_skipped_unknown_movie=(
                showtimes_counters["skipped_unknown_movie"] if with_showtimes else None
            ),
        )
        return 0
    except Exception as e:  # noqa: BLE001
        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status="error",
            theaters_total=total,
            theaters_scraped=counters["scraped"],
            theaters_failed=counters["failed"] if total else None,
            showings_written=counters["listings"],
            error=str(e)[:1000],
        )
        log.error("run.error", run_id=run_id, error=str(e))
        return 1
    finally:
        await pool.stop()
        db.close()


def _load_slugs(path: str) -> set[str]:
    """Parse a slug list file. Accepts a CSV with an `external_id` column
    (as produced by `sqlite3 -header -csv`), or one slug per line."""
    p = Path(path)
    text = p.read_text(encoding="utf-8").strip()
    if not text:
        return set()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    header = lines[0]
    if "," in header and "external_id" in header.lower():
        cols = [c.strip().lower() for c in header.split(",")]
        try:
            idx = cols.index("external_id")
        except ValueError:
            idx = 0
        return {ln.split(",")[idx].strip().strip('"') for ln in lines[1:]}
    # Plain newline-delimited slugs.
    return set(lines)


def main() -> int:
    parser = argparse.ArgumentParser(prog="cinepolis-scraper")
    parser.add_argument("--headed", action="store_true", help="run browser headed")
    parser.add_argument(
        "--limit", type=int, default=None,
        help="only scrape the first N discovered theaters (for smoke tests)",
    )
    parser.add_argument(
        "--theaters", type=str, default=None,
        help="comma-separated theater slugs to scrape (e.g. 'plaza-acambaro,acapulco-renacimiento')",
    )
    parser.add_argument(
        "--theaters-file", type=str, default=None,
        help="path to a CSV (with external_id column) or newline-delimited slug list",
    )
    parser.add_argument(
        "--city", type=str, default=None,
        help="comma-separated city names (case-insensitive), e.g. 'CDMX,Monterrey'",
    )
    parser.add_argument(
        "--state", type=str, default=None,
        help="comma-separated state names (case-insensitive), "
             "e.g. 'Ciudad de México,Jalisco'",
    )
    parser.add_argument(
        "--showtimes", action="store_true",
        help="also scrape per-showing times (~16 days ahead per theater) "
             "into the showtimes table",
    )
    args = parser.parse_args()

    only_slugs: set[str] | None = None
    if args.theaters:
        only_slugs = {s.strip() for s in args.theaters.split(",") if s.strip()}
    if args.theaters_file:
        file_slugs = _load_slugs(args.theaters_file)
        only_slugs = file_slugs if only_slugs is None else (only_slugs | file_slugs)

    only_cities = (
        {c.strip() for c in args.city.split(",") if c.strip()}
        if args.city else None
    )
    only_states = (
        {s.strip() for s in args.state.split(",") if s.strip()}
        if args.state else None
    )

    cfg = Config.from_env()
    if args.headed:
        cfg = Config(**{**cfg.__dict__, "headless": False})
    return asyncio.run(run(
        cfg,
        limit=args.limit,
        only_slugs=only_slugs,
        only_cities=only_cities,
        only_states=only_states,
        with_showtimes=args.showtimes,
    ))


if __name__ == "__main__":
    raise SystemExit(main())
