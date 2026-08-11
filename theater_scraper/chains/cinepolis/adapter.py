"""Cinepolis chain adapter.

Absorbs what used to be the `discovery.py` / `theater.py` / `showtimes.py`
shims: each was a single API call plus a single parse, which is exactly what
a `ChainAdapter` method is.
"""
from __future__ import annotations
from pathlib import Path

import structlog

from ...config import Config
from ...models import Movie, Showing, Showtime, Theater
from ..base import ChainDefaults
from .api import ApiClient
from .apikey import ApiKeyStore
from .parse import (
    parse_billboard_by_cinema_data,
    parse_cities_data,
    parse_movies_data,
)

log = structlog.get_logger(__name__)


class CinepolisAdapter:
    name = "cinepolis"

    # Tuned the hard way against Cloudflare: 30 theaters per batch x 45 s
    # pause was proven clean end-to-end, and a fresh (IP, JA3) session gets
    # ~150 requests before it starts being blocked.
    defaults = ChainDefaults(
        concurrency=3,
        batch_size=30,
        batch_sleep_seconds=45.0,
        recycle_session_after=140,
    )

    def client(self, cfg: Config) -> ApiClient:
        store = ApiKeyStore(Path(cfg.db_path).parent / "apikey.txt")
        return ApiClient(
            store,
            max_consecutive_429=cfg.max_consecutive_429,
            recycle_session_after=cfg.recycle_session_after,
        )

    async def discover_theaters(self, api: ApiClient) -> list[Theater]:
        log.info("discovery.fetch")
        theaters = parse_cities_data(await api.fetch_cities())
        log.info("discovery.complete", count=len(theaters))
        if not theaters:
            raise RuntimeError("discovery produced 0 theaters — aborting run")
        return theaters

    async def scrape_catalog(
        self, api: ApiClient, theater: Theater, *, show_date: str,
    ) -> tuple[list[Movie], list[Showing]]:
        data = await api.fetch_movies_for_cinema(theater.external_id)
        movies, listings = parse_movies_data(data, show_date=show_date)
        for l in listings:
            l.theater_external_id = theater.external_id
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
        data = await api.fetch_billboard_for_cinema(theater.external_id)
        showtimes = parse_billboard_by_cinema_data(
            data, theater_external_id=theater.external_id,
        )
        log.info(
            "showtimes.scraped",
            external_id=theater.external_id,
            showtimes=len(showtimes),
        )
        return showtimes
