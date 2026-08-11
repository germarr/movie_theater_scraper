"""Fetch per-showing times for a theater via direct GraphQL.

One call to `billboardByCinema` returns every movie playing at that
cinema across the next ~16-25 days, with per-datetime, per-format,
per-language, per-screen detail.
"""
from __future__ import annotations
import structlog

from .api import ApiClient
from .models import Showtime, Theater
from .parse import parse_billboard_by_cinema_data

log = structlog.get_logger(__name__)


async def scrape_theater_showtimes(
    api: ApiClient, theater: Theater,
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
