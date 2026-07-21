"""End-to-end smoke test (opt-in, hits the live site).

Run with:
    uv run pytest -m e2e tests/test_e2e.py -v
"""
import pytest

from cinepolis_scraper.browser import BrowserPool
from cinepolis_scraper.discovery import discover_theaters
from cinepolis_scraper.theater import TheaterFetcher


@pytest.mark.e2e
async def test_discover_and_scrape_one_theater():
    pool = BrowserPool(headless=True)
    await pool.start()
    try:
        theaters = await discover_theaters(pool)
        assert len(theaters) >= 20

        target = theaters[0]
        async with pool.context() as ctx:
            fetcher = TheaterFetcher(ctx)
            await fetcher.warmup()
            try:
                movies, listings = await fetcher.fetch(target, show_date="2026-07-20")
            finally:
                await fetcher.close()
        # A closed theater or off-day may return zero — shape must be right
        assert isinstance(movies, list)
        assert isinstance(listings, list)
    finally:
        await pool.stop()
