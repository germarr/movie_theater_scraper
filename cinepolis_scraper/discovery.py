"""Discover the full list of Cinépolis MX theaters via intercepted GraphQL."""
from __future__ import annotations
import asyncio

import structlog

from .browser import BrowserPool
from .models import Theater
from .parse import parse_cities_data

ROOT_URL = "https://cinepolis.com/mx"
LOCATIONS_GRAPHQL = "shared-services/locations/graphql"

log = structlog.get_logger(__name__)


async def discover_theaters(pool: BrowserPool) -> list[Theater]:
    """Navigate the SPA once and intercept its `cities` GraphQL response."""
    async with pool.context() as ctx:
        page = await ctx.new_page()

        captured: dict = {}

        async def on_response(resp):
            if captured or LOCATIONS_GRAPHQL not in resp.url:
                return
            try:
                body = await resp.json()
            except Exception:  # noqa: BLE001
                return
            if "cities" in body.get("data", {}):
                captured["data"] = body

        page.on("response", on_response)

        log.info("discovery.navigate", url=ROOT_URL)
        await page.goto(ROOT_URL, wait_until="load", timeout=30_000)

        # Wait up to 20s for the cities response to land.
        for _ in range(40):
            if "data" in captured:
                break
            await asyncio.sleep(0.5)

    if "data" not in captured:
        raise RuntimeError("discovery: cities GraphQL response never arrived")

    theaters = parse_cities_data(captured["data"])
    log.info("discovery.complete", count=len(theaters))
    if not theaters:
        raise RuntimeError("discovery produced 0 theaters — aborting run")
    return theaters
