"""Fetch the movie catalog for a single theater via direct GraphQL."""
from __future__ import annotations
import structlog

from .api import ApiClient
from .models import Movie, Showing, Theater
from .parse import parse_movies_data

log = structlog.get_logger(__name__)


async def scrape_theater_catalog(
    api: ApiClient,
    theater: Theater,
    *,
    show_date: str,
) -> tuple[list[Movie], list[Showing]]:
    """Return (movies playing at this cinema today, per-movie listings)."""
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
