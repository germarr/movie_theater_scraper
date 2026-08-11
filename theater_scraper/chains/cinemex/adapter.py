"""Cinemex chain adapter."""
from __future__ import annotations

import structlog

from ...config import Config
from ...models import Movie, Showing, Showtime, Theater
from ..base import ChainDefaults
from .api import ApiClient
from .parse import (
    parse_billboard_data,
    parse_cinemas_data,
    showings_from_showtimes,
)

log = structlog.get_logger(__name__)


class CinemexAdapter:
    name = "cinemex"

    # No Cloudflare and no per-session request wall, so the Cinepolis
    # defences would only cost time here. The one real limit is concurrent
    # connections: a 20-way burst draws 429s while 8-way is clean, so 6
    # leaves headroom. 279 cinemas at that rate is about a minute per pass,
    # which is why batching is a single batch with no pause.
    defaults = ChainDefaults(
        concurrency=6,
        batch_size=100,
        batch_sleep_seconds=0.0,
        recycle_session_after=0,
    )

    def client(self, cfg: Config) -> ApiClient:
        return ApiClient(
            max_consecutive_429=cfg.max_consecutive_429,
            recycle_session_after=cfg.recycle_session_after,
        )

    async def discover_theaters(self, api: ApiClient) -> list[Theater]:
        log.info("discovery.fetch")
        theaters = parse_cinemas_data(await api.fetch_cinemas())
        log.info("discovery.complete", count=len(theaters))
        if not theaters:
            raise RuntimeError("discovery produced 0 theaters — aborting run")
        return theaters

    async def scrape_catalog(
        self, api: ApiClient, theater: Theater, *, show_date: str,
    ) -> tuple[list[Movie], list[Showing]]:
        """Films in the theater's whole forward window, plus today's listings.

        The same endpoint answers `scrape_showtimes`, so a run with
        `--showtimes` fetches each cinema twice. That is deliberate: caching
        279 billboard responses (~200 KB each) across two passes would cost
        more than the second request does, and keeping the passes independent
        is what lets `--skip-fresh` resume either one on its own.
        """
        payload = await api.fetch_billboard_for_cinema(theater.external_id)
        movies, showtimes = parse_billboard_data(
            payload, theater_external_id=theater.external_id,
        )
        listings = showings_from_showtimes(showtimes, show_date=show_date)
        log.info(
            "theater.scraped",
            external_id=theater.external_id,
            movies=len(movies),
            listings=len(listings),
        )
        return movies, listings

    async def scrape_showtimes(
        self, api: ApiClient, theater: Theater,
    ) -> list[Showtime]:
        payload = await api.fetch_billboard_for_cinema(theater.external_id)
        _, showtimes = parse_billboard_data(
            payload, theater_external_id=theater.external_id,
        )
        log.info(
            "showtimes.scraped",
            external_id=theater.external_id,
            showtimes=len(showtimes),
        )
        return showtimes
