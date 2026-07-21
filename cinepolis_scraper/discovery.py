"""Discover all Cinépolis MX theaters via direct GraphQL."""
from __future__ import annotations

import structlog

from .api import ApiClient
from .models import Theater
from .parse import parse_cities_data

log = structlog.get_logger(__name__)


async def discover_theaters(api: ApiClient) -> list[Theater]:
    log.info("discovery.fetch")
    data = await api.fetch_cities()
    theaters = parse_cities_data(data)
    log.info("discovery.complete", count=len(theaters))
    if not theaters:
        raise RuntimeError("discovery produced 0 theaters — aborting run")
    return theaters
