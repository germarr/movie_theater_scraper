"""Experimental catalog-lite orchestrator.

Trades the per-theater catalog pass (~498 calls) for a single national
`Movies` call. Net API load per full run drops from ~1000 to ~500. The
`movies` table is populated once from the country-wide catalog; the
`showings` table is intentionally left empty (its "which formats does
cinema X offer for movie Y" aggregation is derivable from `showtimes`
via SQL).

Kept intentionally close in shape to `cli.py` so it's easy to compare.
Not wired into the main entry point — use `main_v2.py` at project root.
"""
from __future__ import annotations
import argparse
import asyncio
import datetime as dt
import random

import structlog

from .chains.cinepolis.api import ApiClient, CircuitOpenError
from .chains.cinepolis.apikey import ApiKeyStore
from .cli import (
    _configure_logging,
    _load_slugs,
    _run_in_batches,
    _showtimes_worker,
)
from .config import Config
from .db import Database
from .chains.cinepolis.adapter import CinepolisAdapter
from .models import Theater
from .chains.cinepolis.parse import parse_movies_data
from .progress import (
    Progress,
    is_stderr_tty,
    set_progress,
)

log = structlog.get_logger(__name__)


async def run(
    cfg: Config,
    *,
    limit: int | None = None,
    only_slugs: set[str] | None = None,
    only_cities: set[str] | None = None,
    only_states: set[str] | None = None,
    force_recheck_dark: bool = False,
    skip_fresh: bool = False,
) -> int:
    tty = is_stderr_tty()
    _configure_logging(cfg, tty=tty)
    progress = Progress(enabled=tty)
    set_progress(progress)
    started_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    today = dt.date.today().isoformat()
    if tty:
        progress.print(
            f"Cinépolis scraper (v2 catalog-lite) — "
            f"run started {started_at} (today={today})"
        )

    db = Database(cfg.db_path)
    db.init_schema()
    run_id = db.start_run(started_at=started_at)
    log.info(
        "run.start", run_id=run_id, today=today, variant="v2",
        concurrency=cfg.concurrency, limit=limit,
        only_slugs=len(only_slugs) if only_slugs else None,
        only_cities=sorted(only_cities) if only_cities else None,
        only_states=sorted(only_states) if only_states else None,
    )

    apikey_store = ApiKeyStore(Path(cfg.db_path).parent / "apikey.txt")
    total = 0
    counters = {"scraped": 0, "failed": 0, "listings": 0}  # unused in v2
    st_counters = {"scraped": 0, "failed": 0, "showtimes": 0,
                   "skipped_unknown_movie": 0}
    national_movie_count = 0

    try:
        async with ApiClient(
            apikey_store,
            max_consecutive_429=cfg.max_consecutive_429,
            recycle_session_after=cfg.recycle_session_after,
        ) as api:
            # Discovery — one call, all theaters
            theaters = await CinepolisAdapter().discover_theaters(api)
            for t in theaters:
                db.upsert_theater(t, today=today)

            # National catalog — one call, every movie's metadata
            if tty:
                progress.print("Fetching national movie catalog (1 call)...")
            movies_payload = await api.fetch_national_movies_catalog()
            movies, _ = parse_movies_data(movies_payload, show_date=today)
            for m in movies:
                db.upsert_movie(m, today=today)
            national_movie_count = len(movies)
            log.info("catalog.national_complete", movies=national_movie_count)
            if tty:
                progress.print(f"  ↳ {national_movie_count} movies loaded")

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
                    for row in db.conn.execute("SELECT external_id, state FROM theaters")
                }
                wanted = {s.lower() for s in only_states}
                theaters = [
                    t for t in theaters
                    if state_by_slug.get(t.external_id, "") in wanted
                ]
            if not force_recheck_dark:
                dark = db.get_dark_theater_slugs()
                if dark:
                    before = len(theaters)
                    theaters = [t for t in theaters if t.external_id not in dark]
                    log.info("run.dark_skipped", count=before - len(theaters))
            random.shuffle(theaters)
            if limit is not None:
                theaters = theaters[:limit]
            total = len(theaters)
            log.info("run.filtered", total=total)

            # Only one pass in v2 — showtimes — so skip-fresh is unambiguous:
            # skip theaters that already have a showtimes row scraped today.
            if skip_fresh:
                st_fresh = db.get_theaters_with_fresh_showtimes()
                showtimes_theaters = [
                    t for t in theaters if t.external_id not in st_fresh
                ]
                log.info(
                    "run.skip_fresh",
                    showtimes_todo=len(showtimes_theaters),
                    showtimes_skipped=total - len(showtimes_theaters),
                )
            else:
                showtimes_theaters = theaters

            # Showtimes pass — batched, same shape as v1
            if showtimes_theaters:
                log.info(
                    "showtimes.pass_start",
                    theaters=len(showtimes_theaters),
                    batch_size=cfg.batch_size,
                    batch_sleep_seconds=cfg.batch_sleep_seconds,
                )
                progress.start_pass("Showtimes", len(showtimes_theaters))
                await _run_in_batches(
                    _showtimes_worker, showtimes_theaters, st_counters,
                    api=api, db=db,
                    batch_size=cfg.batch_size,
                    batch_sleep_seconds=cfg.batch_sleep_seconds,
                    concurrency=cfg.concurrency, label="showtimes",
                    from_date=today, run_id=run_id, attempt=1,
                )
                progress.close()

                # Sequential retry pass for showtimes failures
                st_failed_refs = [
                    row["theater_ref"] for row in db.conn.execute(
                        "SELECT DISTINCT theater_ref FROM theater_scrape_failures "
                        "WHERE run_id=? AND error LIKE 'showtimes: %'",
                        (run_id,),
                    ).fetchall()
                ]
                st_failed = [
                    t for t in showtimes_theaters
                    if t.external_id in set(st_failed_refs)
                ]
                if st_failed:
                    log.info("showtimes.retry_pass", count=len(st_failed))
                    rq: asyncio.Queue[Theater] = asyncio.Queue()
                    for t in st_failed:
                        rq.put_nowait(t)
                    retry_c = {"scraped": 0, "failed": 0,
                               "showtimes": 0, "skipped_unknown_movie": 0}
                    await _showtimes_worker(
                        99, api, db, rq, retry_c,
                        from_date=today, run_id=run_id, attempt=2,
                    )
                    st_counters["scraped"] += retry_c["scraped"]
                    st_counters["showtimes"] += retry_c["showtimes"]
                    st_counters["skipped_unknown_movie"] += retry_c["skipped_unknown_movie"]
                    st_counters["failed"] = max(
                        0, st_counters["failed"] - retry_c["scraped"]
                    )

        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status="ok",
            theaters_total=total,
            theaters_scraped=st_counters["scraped"],
            theaters_failed=st_counters["failed"],
            showings_written=0,  # v2 doesn't populate showings
        )
        log.info(
            "run.done",
            run_id=run_id,
            variant="v2",
            total=total,
            national_movies=national_movie_count,
            showtimes_scraped=st_counters["scraped"],
            showtimes_written=st_counters["showtimes"],
            showtimes_failed=st_counters["failed"],
        )
        if tty:
            progress.print(
                f"Done. National movies: {national_movie_count}. "
                f"Showtimes: {st_counters['scraped']}/{total} scraped, "
                f"{st_counters['failed']} failed, "
                f"{st_counters['showtimes']} rows."
            )
        return 0
    except CircuitOpenError as e:
        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status="aborted_rate_limited",
            theaters_total=total,
            theaters_scraped=st_counters["scraped"],
            theaters_failed=st_counters["failed"] if total else None,
            showings_written=0,
            error=str(e)[:1000],
        )
        log.error("run.aborted_rate_limited", run_id=run_id,
                  scraped=st_counters["scraped"], error=str(e))
        if tty:
            progress.print(
                f"ABORTED (rate limited). "
                f"Scraped {st_counters['scraped']} / {total} before hitting the wall."
            )
        return 2
    except Exception as e:  # noqa: BLE001
        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status="error",
            theaters_total=total,
            theaters_scraped=st_counters["scraped"],
            theaters_failed=st_counters["failed"] if total else None,
            showings_written=0,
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


def main() -> int:
    parser = argparse.ArgumentParser(prog="cinepolis-scraper-v2")
    parser.add_argument("--limit", type=int, default=None,
                        help="only scrape the first N discovered theaters")
    parser.add_argument("--theaters", type=str, default=None,
                        help="comma-separated theater slugs")
    parser.add_argument("--theaters-file", type=str, default=None,
                        help="CSV with external_id column, or one slug per line")
    parser.add_argument("--city", type=str, default=None,
                        help="comma-separated city names (case-insensitive)")
    parser.add_argument("--state", type=str, default=None,
                        help="comma-separated state names (case-insensitive)")
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--batch-sleep", type=float, default=None)
    parser.add_argument("--max-consecutive-429", type=int, default=None)
    parser.add_argument("--recycle-after", type=int, default=None,
                        help="recycle HTTP session after N requests (default 140)")
    parser.add_argument("--force-recheck-dark", action="store_true")
    parser.add_argument("--skip-fresh", action="store_true",
                        help="skip theaters that already have showtimes scraped today")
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
    if overrides:
        cfg = Config(**{**cfg.__dict__, **overrides})

    return asyncio.run(run(
        cfg,
        limit=args.limit,
        only_slugs=only_slugs,
        only_cities=only_cities,
        only_states=only_states,
        force_recheck_dark=args.force_recheck_dark,
        skip_fresh=args.skip_fresh,
    ))


if __name__ == "__main__":
    raise SystemExit(main())
