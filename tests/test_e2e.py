"""End-to-end smoke test (opt-in, hits the live site).

Run with:
    uv run pytest -m e2e tests/test_e2e.py -v
"""
import pytest

from cinepolis_scraper.api import ApiClient
from cinepolis_scraper.apikey import ApiKeyStore
from cinepolis_scraper.discovery import discover_theaters
from cinepolis_scraper.showtimes import scrape_theater_showtimes
from cinepolis_scraper.theater import scrape_theater_catalog


@pytest.mark.e2e
async def test_discover_scrape_and_showtimes(tmp_path):
    apikey_store = ApiKeyStore(tmp_path / "apikey.txt")
    async with ApiClient(apikey_store) as api:
        theaters = await discover_theaters(api)
        assert len(theaters) >= 20

        target = theaters[0]
        movies, listings = await scrape_theater_catalog(
            api, target, show_date="2026-07-21",
        )
        assert isinstance(movies, list)
        assert isinstance(listings, list)

        showtimes = await scrape_theater_showtimes(api, target)
        assert isinstance(showtimes, list)
