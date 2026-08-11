"""Orchestrate a full scrape run over the direct GraphQL API.

Two passes:
1. Catalog (always) — one `Movies` call per theater; writes movies + today's
   listings (theater × movie × date).
2. Showtimes (opt-in via `--showtimes`) — one `billboardByCinema` call per
   theater; writes per-showing rows covering the next ~16-25 days.

Discovery (one `Cities` call) runs once at the top.
"""
from __future__ import annotations
import argparse
import asyncio
import datetime as dt
import logging
import logging.handlers
import os
import random
import sys
from pathlib import Path

import structlog

from .core.http import BaseApiClient, CircuitOpenError
from .progress import (
    Progress,
    is_stderr_tty,
    progress_processor,
    set_progress,
    sleep_with_countdown,
)
from .chains import CHAIN_NAMES, ChainAdapter, get_adapter
from .config import Config
from .db import Database
from .models import Theater


def _configure_logging(cfg: Config, *, tty: bool) -> None:
    """Set up structlog + stdlib logging.

    In TTY mode we drop the stderr handler entirely — the human sees the
    tqdm bar there instead. All events still stream to `logs/scraper.log`
    for post-hoc debugging. Under cron / when stderr is redirected, we
    keep the JSON stderr output so log parsers pick it up.
    """
    Path(cfg.log_path).parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.setLevel(cfg.log_level)
    fmt = logging.Formatter("%(message)s")
    fh = logging.handlers.RotatingFileHandler(
        cfg.log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if not tty:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            progress_processor,   # ticks the bar for terminal events
            structlog.processors.JSONRenderer(),
        ],
        # Route through the stdlib logging system so our handlers (file
        # + optional stderr) are honored. Default PrintLoggerFactory
        # bypasses them and writes to stdout unconditionally.
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelName(cfg.log_level)
        ),
    )


log = structlog.get_logger(__name__)


async def _catalog_worker(
    worker_id: int,
    api: BaseApiClient,
    db: Database,
    queue: asyncio.Queue,
    counters: dict,
    *,
    adapter: ChainAdapter,
    today: str,
    run_id: int,
    attempt: int,
) -> None:
    while True:
        try:
            theater = queue.get_nowait()
        except asyncio.QueueEmpty:
            return
        scraped_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        try:
            movies, listings = await adapter.scrape_catalog(
                api, theater, show_date=today,
            )
            for m in movies:
                db.upsert_movie(m, today=today, chain=adapter.name)
            written = db.replace_showings_for_theater_day(
                theater_external_id=theater.external_id,
                show_date=today,
                showings=listings,
                run_id=run_id,
                scraped_at=scraped_at,
                chain=adapter.name,
            )
            counters["scraped"] += 1
            counters["listings"] += written
            # Track whether the theater is empty so future runs can skip it.
            db.mark_theater_scraped(
                theater_external_id=theater.external_id,
                was_empty=(len(movies) == 0),
                scraped_at=scraped_at,
                chain=adapter.name,
            )
        except CircuitOpenError:
            # Circuit breaker: propagate past asyncio.gather so the run aborts.
            raise
        except Exception as e:  # noqa: BLE001
            db.record_failure(
                run_id=run_id,
                theater_ref=theater.external_id,
                error=str(e)[:500],
                attempt=attempt,
            )
            counters["failed"] += 1
            log.warning(
                "catalog.failed",
                external_id=theater.external_id,
                attempt=attempt, error=str(e),
            )
        finally:
            queue.task_done()


async def _showtimes_worker(
    worker_id: int,
    api: BaseApiClient,
    db: Database,
    queue: asyncio.Queue,
    counters: dict,
    *,
    adapter: ChainAdapter,
    from_date: str,
    run_id: int,
    attempt: int,
) -> None:
    while True:
        try:
            theater = queue.get_nowait()
        except asyncio.QueueEmpty:
            return
        scraped_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        try:
            showtimes = await adapter.scrape_showtimes(api, theater)
            written, skipped = db.replace_showtimes_for_theater(
                theater_external_id=theater.external_id,
                from_date=from_date,
                showtimes=showtimes,
                run_id=run_id,
                scraped_at=scraped_at,
                chain=adapter.name,
            )
            counters["scraped"] += 1
            counters["showtimes"] += written
            counters["skipped_unknown_movie"] += skipped
            log.info(
                "showtimes.written",
                external_id=theater.external_id,
                written=written, skipped=skipped,
            )
        except CircuitOpenError:
            raise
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
        finally:
            queue.task_done()


async def _recycle_if_needed(api: BaseApiClient) -> bool:
    """Recycle the session if its budget is spent, announcing it on the bar."""
    from .progress import get_progress
    recycled = await api.maybe_recycle_session()
    progress = get_progress()
    if recycled and progress is not None:
        progress.print("↻ recycled HTTP session (budget refreshed)")
    return recycled


async def _run_in_batches(
    worker_fn,
    theaters: list[Theater],
    counters: dict,
    *,
    api: BaseApiClient,
    db: Database,
    batch_size: int,
    batch_sleep_seconds: float,
    concurrency: int,
    label: str,
    **worker_kwargs,
) -> None:
    """Run `worker_fn` concurrently over each batch, sleeping between batches.

    Keeps sustained load under Cloudflare's rolling rate limit — the
    single most reliable improvement we found. Batch runs at `concurrency`
    workers in parallel; batches are sequential with a fixed pause.
    """
    if not theaters:
        return
    batches = [theaters[i:i + batch_size] for i in range(0, len(theaters), batch_size)]

    from .progress import get_progress
    progress = get_progress()
    for i, batch in enumerate(batches, 1):
        log.info(
            "batch.start", pass_=label, batch=i, of=len(batches), size=len(batch),
        )
        if progress is not None:
            progress.set_batch_status(i, len(batches))

        # Carve this user-batch into micro-batches that each fit inside the
        # session's *remaining* budget. Sizing off the recycle threshold
        # alone is wrong: the request count carries across passes and
        # retries, so a pass can start mid-budget and blow through the
        # Cloudflare wall before ever reaching a recycle checkpoint.
        # Recycling only happens here, between micro-batches, where no
        # requests are in flight — that avoids racing concurrent workers.
        idx = 0
        while idx < len(batch):
            await _recycle_if_needed(api)
            take = min(len(batch) - idx, max(1, api.budget_remaining))
            micro = batch[idx:idx + take]
            idx += take
            q: asyncio.Queue[Theater] = asyncio.Queue()
            for t in micro:
                q.put_nowait(t)
            workers = [
                asyncio.create_task(worker_fn(
                    w, api, db, q, counters, **worker_kwargs,
                ))
                for w in range(concurrency)
            ]
            await asyncio.gather(*workers)

        # Between user batches: sleep the configured pause. (The next
        # batch's first micro recycles if the budget calls for it.)
        if i < len(batches):
            log.info("batch.sleep", pass_=label, seconds=batch_sleep_seconds)
            await sleep_with_countdown(batch_sleep_seconds)


async def _run_passes(
    api: BaseApiClient,
    db: Database,
    catalog_theaters: list[Theater],
    showtimes_theaters: list[Theater],
    counters: dict,
    st_counters: dict,
    *,
    adapter: ChainAdapter,
    today: str,
    run_id: int,
    concurrency: int,
    batch_size: int,
    batch_sleep_seconds: float,
    with_showtimes: bool,
) -> None:
    """Run the catalog pass in batches, then sequential retry, then optionally
    the showtimes pass in batches + its own retry.

    `catalog_theaters` and `showtimes_theaters` may be different lists
    (e.g. under --skip-fresh, catalog runs only over theaters not yet
    catalog-fresh, and showtimes only over theaters not yet
    showtimes-fresh — saving wasted calls when one pass is complete but
    the other isn't).

    Counter dicts are passed in by the caller and mutated in place so
    partial progress is visible even on early exit (CircuitOpenError etc.).
    """

    # Pass 1: batched concurrent catalog
    log.info(
        "catalog.pass_start",
        theaters=len(catalog_theaters),
        batch_size=batch_size,
        batch_sleep_seconds=batch_sleep_seconds,
    )
    from .progress import get_progress
    progress = get_progress()
    if catalog_theaters and progress is not None:
        progress.start_pass("Catalog  ", len(catalog_theaters))
    await _run_in_batches(
        _catalog_worker, catalog_theaters, counters,
        api=api, db=db,
        batch_size=batch_size, batch_sleep_seconds=batch_sleep_seconds,
        concurrency=concurrency, label="catalog",
        adapter=adapter, today=today, run_id=run_id, attempt=1,
    )
    if progress is not None:
        progress.close()

    # Sequential retry of catalog failures (no batching — slow anyway)
    failed_refs = [
        row["theater_ref"] for row in db.conn.execute(
            "SELECT theater_ref FROM theater_scrape_failures "
            "WHERE run_id=? AND attempt=1 AND error NOT LIKE 'showtimes: %'",
            (run_id,),
        ).fetchall()
    ]
    failed = [t for t in catalog_theaters if t.external_id in set(failed_refs)]
    log.info("catalog.retry_pass", count=len(failed))
    if failed:
        await _recycle_if_needed(api)
        rq: asyncio.Queue[Theater] = asyncio.Queue()
        for t in failed:
            rq.put_nowait(t)
        retry_c = {"scraped": 0, "failed": 0, "listings": 0}
        await _catalog_worker(99, api, db, rq, retry_c,
                              adapter=adapter, today=today,
                              run_id=run_id, attempt=2)
        counters["scraped"] += retry_c["scraped"]
        counters["listings"] += retry_c["listings"]
        counters["failed"] = max(0, counters["failed"] - retry_c["scraped"])

    # Pass 2: batched showtimes (opt-in)
    if with_showtimes and showtimes_theaters:
        log.info(
            "showtimes.pass_start",
            theaters=len(showtimes_theaters),
            batch_size=batch_size,
            batch_sleep_seconds=batch_sleep_seconds,
        )
        if progress is not None:
            progress.start_pass("Showtimes", len(showtimes_theaters))
        await _run_in_batches(
            _showtimes_worker, showtimes_theaters, st_counters,
            api=api, db=db,
            batch_size=batch_size, batch_sleep_seconds=batch_sleep_seconds,
            concurrency=concurrency, label="showtimes",
            adapter=adapter, from_date=today, run_id=run_id, attempt=1,
        )
        if progress is not None:
            progress.close()

        st_failed_refs = [
            row["theater_ref"] for row in db.conn.execute(
                "SELECT DISTINCT theater_ref FROM theater_scrape_failures "
                "WHERE run_id=? AND error LIKE 'showtimes: %'",
                (run_id,),
            ).fetchall()
        ]
        st_failed = [t for t in showtimes_theaters if t.external_id in set(st_failed_refs)]
        if st_failed:
            log.info("showtimes.retry_pass", count=len(st_failed))
            await _recycle_if_needed(api)
            rq: asyncio.Queue[Theater] = asyncio.Queue()
            for t in st_failed:
                rq.put_nowait(t)
            retry_c = {"scraped": 0, "failed": 0, "showtimes": 0, "skipped_unknown_movie": 0}
            await _showtimes_worker(99, api, db, rq, retry_c,
                                     adapter=adapter, from_date=today,
                                     run_id=run_id, attempt=2)
            st_counters["scraped"] += retry_c["scraped"]
            st_counters["showtimes"] += retry_c["showtimes"]
            st_counters["skipped_unknown_movie"] += retry_c["skipped_unknown_movie"]
            st_counters["failed"] = max(0, st_counters["failed"] - retry_c["scraped"])


async def run(
    cfg: Config,
    *,
    limit: int | None = None,
    only_slugs: set[str] | None = None,
    only_cities: set[str] | None = None,
    only_states: set[str] | None = None,
    with_showtimes: bool = False,
    force_recheck_dark: bool = False,
    skip_fresh: bool = False,
    chain: str = "cinepolis",
) -> int:
    tty = is_stderr_tty()
    _configure_logging(cfg, tty=tty)
    progress = Progress(enabled=tty)
    set_progress(progress)
    started_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    today = dt.date.today().isoformat()
    adapter = get_adapter(chain)
    if tty:
        progress.print(
            f"{adapter.name} scraper — run started {started_at} (today={today})"
        )

    db = Database(cfg.db_path)
    db.init_schema()
    run_id = db.start_run(started_at=started_at, chain=adapter.name)
    log.info(
        "run.start", run_id=run_id, chain=adapter.name, today=today,
        concurrency=cfg.concurrency, limit=limit,
        only_slugs=len(only_slugs) if only_slugs else None,
        only_cities=sorted(only_cities) if only_cities else None,
        only_states=sorted(only_states) if only_states else None,
        with_showtimes=with_showtimes,
    )

    total = 0
    counters = {"scraped": 0, "failed": 0, "listings": 0}
    st_counters = {"scraped": 0, "failed": 0, "showtimes": 0, "skipped_unknown_movie": 0}

    try:
        async with adapter.client(cfg) as api:
            theaters = await adapter.discover_theaters(api)
            for t in theaters:
                db.upsert_theater(t, today=today, chain=adapter.name)
            # Filters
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
                state_by_slug = {
                    row["external_id"]: (row["state"] or "").lower()
                    for row in db.conn.execute(
                        "SELECT external_id, state FROM theaters WHERE chain = ?",
                        (adapter.name,),
                    )
                }
                wanted = {s.lower() for s in only_states}
                theaters = [
                    t for t in theaters
                    if state_by_slug.get(t.external_id, "") in wanted
                ]
            # Skip theaters known to be "dark" (3+ consecutive empty scrapes,
            # last checked within 7 days). --force-recheck-dark overrides.
            if not force_recheck_dark:
                dark = db.get_dark_theater_slugs(chain=adapter.name)
                if dark:
                    before = len(theaters)
                    theaters = [t for t in theaters if t.external_id not in dark]
                    log.info(
                        "run.dark_skipped",
                        count=before - len(theaters),
                        sample=sorted(dark)[:5],
                    )
            random.shuffle(theaters)
            if limit is not None:
                theaters = theaters[:limit]
            total = len(theaters)
            log.info("run.filtered", total=total)

            # --skip-fresh: build per-pass work lists. Catalog pass skips
            # theaters whose catalog was already scraped today; showtimes
            # pass skips theaters that already have a showtimes row scraped
            # today. Under normal `--skip-fresh --showtimes`, if catalog is
            # 100% fresh but showtimes is partial, we'll do zero catalog
            # calls and only fill the showtime gaps.
            if skip_fresh:
                catalog_fresh = db.get_fresh_theater_slugs(chain=adapter.name)
                catalog_theaters = [t for t in theaters if t.external_id not in catalog_fresh]
                st_fresh = db.get_theaters_with_fresh_showtimes(chain=adapter.name)
                showtimes_theaters = [t for t in theaters if t.external_id not in st_fresh]
                log.info(
                    "run.skip_fresh",
                    catalog_todo=len(catalog_theaters),
                    catalog_skipped=total - len(catalog_theaters),
                    showtimes_todo=len(showtimes_theaters) if with_showtimes else None,
                    showtimes_skipped=(total - len(showtimes_theaters)) if with_showtimes else None,
                )
            else:
                catalog_theaters = theaters
                showtimes_theaters = theaters

            await _run_passes(
                api, db, catalog_theaters, showtimes_theaters,
                counters, st_counters,
                adapter=adapter, today=today, run_id=run_id,
                concurrency=cfg.concurrency,
                batch_size=cfg.batch_size,
                batch_sleep_seconds=cfg.batch_sleep_seconds,
                with_showtimes=with_showtimes,
            )

        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status="ok",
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
            showtimes_scraped=st_counters["scraped"] if with_showtimes else None,
            showtimes_written=st_counters["showtimes"] if with_showtimes else None,
            showtimes_failed=st_counters["failed"] if with_showtimes else None,
            showtimes_skipped_unknown_movie=(
                st_counters["skipped_unknown_movie"] if with_showtimes else None
            ),
        )
        if tty:
            progress.print(
                f"Done. Catalog: {counters['scraped']}/{total} scraped, "
                f"{counters['failed']} failed, {counters['listings']} listings."
            )
            if with_showtimes:
                progress.print(
                    f"      Showtimes: {st_counters['scraped']}/{total} scraped, "
                    f"{st_counters['failed']} failed, {st_counters['showtimes']} rows, "
                    f"{st_counters['skipped_unknown_movie']} skipped (unknown movie)."
                )
        return 0
    except CircuitOpenError as e:
        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status="aborted_rate_limited",
            theaters_total=total,
            theaters_scraped=counters["scraped"],
            theaters_failed=counters["failed"] if total else None,
            showings_written=counters["listings"],
            error=str(e)[:1000],
        )
        log.error(
            "run.aborted_rate_limited",
            run_id=run_id,
            scraped=counters["scraped"],
            error=str(e),
        )
        if tty:
            progress.print(
                f"ABORTED (rate limited). "
                f"Scraped {counters['scraped']} / {total} before hitting the wall."
            )
        return 2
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
        if tty:
            progress.print(f"ERROR: {e}")
        return 1
    finally:
        progress.close()
        set_progress(None)
        db.close()


def _load_slugs(path: str) -> set[str]:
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
    return set(lines)


def main() -> int:
    parser = argparse.ArgumentParser(prog="theater-scraper")
    parser.add_argument(
        "--chain", choices=CHAIN_NAMES, default="cinepolis",
        help="which cinema chain to scrape (default: cinepolis)",
    )
    parser.add_argument(
        "--limit", type=int, default=None,
        help="only scrape the first N discovered theaters (for smoke tests)",
    )
    parser.add_argument(
        "--theaters", type=str, default=None,
        help="comma-separated theater slugs to scrape",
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
        help="comma-separated state names (case-insensitive)",
    )
    parser.add_argument(
        "--showtimes", action="store_true",
        help="also scrape per-showing times (~16-25 days ahead per theater)",
    )
    parser.add_argument(
        "--batch-size", type=int, default=None,
        help="theaters per batch (default from env or 30)",
    )
    parser.add_argument(
        "--batch-sleep", type=float, default=None,
        help="seconds to pause between batches (default from env or 45)",
    )
    parser.add_argument(
        "--max-consecutive-429", type=int, default=None,
        help="abort run after N consecutive HTTP 429s (default from env or 5)",
    )
    parser.add_argument(
        "--recycle-after", type=int, default=None,
        help="recycle HTTP session after N requests (default from env or 140; "
             "0 to disable — but you probably want to leave this on)",
    )
    parser.add_argument(
        "--force-recheck-dark", action="store_true",
        help="don't skip theaters previously flagged as dark (3+ consecutive empties)",
    )
    parser.add_argument(
        "--skip-fresh", action="store_true",
        help="skip theaters already scraped today (for resuming after an aborted run)",
    )
    args = parser.parse_args()

    only_slugs: set[str] | None = None
    if args.theaters:
        only_slugs = {s.strip() for s in args.theaters.split(",") if s.strip()}
    if args.theaters_file:
        fs = _load_slugs(args.theaters_file)
        only_slugs = fs if only_slugs is None else (only_slugs | fs)

    only_cities = (
        {c.strip() for c in args.city.split(",") if c.strip()}
        if args.city else None
    )
    only_states = (
        {s.strip() for s in args.state.split(",") if s.strip()}
        if args.state else None
    )

    cfg = Config.from_env()
    overrides: dict[str, object] = {}
    if args.batch_size is not None:
        overrides["batch_size"] = args.batch_size
    if args.batch_sleep is not None:
        overrides["batch_sleep_seconds"] = args.batch_sleep
    if args.max_consecutive_429 is not None:
        overrides["max_consecutive_429"] = args.max_consecutive_429
    if args.recycle_after is not None:
        overrides["recycle_session_after"] = args.recycle_after

    # Chain defaults fill in only what the operator hasn't spoken to. The
    # Config defaults are Cinepolis's Cloudflare settings, and applying them
    # to Cinemex would spend 45-second pauses defending against a rate limit
    # that isn't there -- but an explicit flag or env var still wins.
    chain_defaults = get_adapter(args.chain).defaults
    for field, env_var in (
        ("concurrency", "CINEPOLIS_CONCURRENCY"),
        ("batch_size", "CINEPOLIS_BATCH_SIZE"),
        ("batch_sleep_seconds", "CINEPOLIS_BATCH_SLEEP"),
        ("recycle_session_after", "CINEPOLIS_RECYCLE_AFTER"),
    ):
        if env_var not in os.environ and field not in overrides:
            overrides[field] = getattr(chain_defaults, field)

    if overrides:
        cfg = Config(**{**cfg.__dict__, **overrides})

    return asyncio.run(run(
        cfg,
        limit=args.limit,
        only_slugs=only_slugs,
        only_cities=only_cities,
        only_states=only_states,
        with_showtimes=args.showtimes,
        force_recheck_dark=args.force_recheck_dark,
        skip_fresh=args.skip_fresh,
        chain=args.chain,
    ))


if __name__ == "__main__":
    raise SystemExit(main())
