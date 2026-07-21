"""Scrape one theater's movie catalog for a given date."""
from __future__ import annotations
import asyncio
import random

import structlog
from playwright.async_api import TimeoutError as PWTimeout

from .browser import BrowserPool
from .models import Movie, Showing, Theater
from .parse import parse_theater_page

log = structlog.get_logger(__name__)

_CHALLENGE_MARKERS = ("Attention Required", "Just a moment", "Cloudflare")
_BACKOFFS = (1.0, 3.0)  # up to 3 attempts: initial + 2 retries


def _looks_like_challenge(html: str) -> bool:
    head = html[:2000]
    return any(m in head for m in _CHALLENGE_MARKERS)


async def scrape_theater(
    pool: BrowserPool,
    theater: Theater,
    *,
    show_date: str,
) -> tuple[list[Movie], list[Showing]]:
    if not theater.url:
        raise ValueError(f"theater {theater.external_id!r} has no url")

    last_err: Exception | None = None
    for attempt in range(len(_BACKOFFS) + 1):
        if attempt > 0:
            await asyncio.sleep(_BACKOFFS[attempt - 1])
        try:
            async with pool.context() as ctx:
                page = await ctx.new_page()
                await page.goto(theater.url, wait_until="networkidle", timeout=30_000)
                await page.wait_for_selector(
                    "script#__CINEPOLIS_BILLBOARD_DATA__",
                    timeout=15_000, state="attached",
                )
                html = await page.content()

            if _looks_like_challenge(html):
                raise RuntimeError("cloudflare challenge detected")

            movies, listings = parse_theater_page(html, show_date=show_date)
            for l in listings:
                l.theater_external_id = theater.external_id
            log.info(
                "theater.scraped",
                external_id=theater.external_id,
                movies=len(movies),
                listings=len(listings),
                attempt=attempt + 1,
            )
            await asyncio.sleep(0.5 + random.random() * 0.5)
            return movies, listings

        except (PWTimeout, RuntimeError) as e:
            last_err = e
            log.warning(
                "theater.retry",
                external_id=theater.external_id,
                attempt=attempt + 1,
                error=str(e),
            )
    assert last_err is not None
    raise last_err
