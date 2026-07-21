"""Discover the full list of Cinépolis MX theaters."""
from __future__ import annotations
import structlog

from .browser import BrowserPool
from .models import Theater
from .parse import parse_locations_page

LOCATIONS_URL = "https://cinepolis.com/mx"

log = structlog.get_logger(__name__)


async def discover_theaters(pool: BrowserPool) -> list[Theater]:
    async with pool.context() as ctx:
        page = await ctx.new_page()
        log.info("discovery.navigate", url=LOCATIONS_URL)
        await page.goto(LOCATIONS_URL, wait_until="networkidle", timeout=45_000)
        # Wait for the SSR-hydrated locations JSON to be present.
        try:
            await page.wait_for_selector(
                "script#__CINEPOLIS_LOCATIONS_DATA__", timeout=15_000, state="attached"
            )
        except Exception:  # noqa: BLE001
            log.warning("discovery.selector_missing")
        html = await page.content()
    theaters = parse_locations_page(html)
    log.info("discovery.complete", count=len(theaters))
    if not theaters:
        raise RuntimeError("discovery produced 0 theaters — aborting run")
    return theaters
