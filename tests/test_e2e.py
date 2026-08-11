"""End-to-end smoke test (opt-in, hits the live chain APIs).

Run with:
    uv run pytest -m e2e tests/test_e2e.py -v

Parametrized over every registered chain, so onboarding a chain automatically
gets it a live smoke test — and a chain whose API shape drifts fails here
before it fails in the cron.
"""
import pytest

from theater_scraper.chains import CHAIN_NAMES, get_adapter
from theater_scraper.config import Config


@pytest.mark.e2e
@pytest.mark.parametrize("chain", CHAIN_NAMES)
async def test_discover_scrape_and_showtimes(chain, tmp_path):
    adapter = get_adapter(chain)
    cfg = Config(db_path=str(tmp_path / "e2e.db"))

    async with adapter.client(cfg) as api:
        theaters = await adapter.discover_theaters(api)
        assert len(theaters) >= 20
        assert all(t.external_id and t.name for t in theaters)

        target = theaters[0]
        movies, listings = await adapter.scrape_catalog(
            api, target, show_date="2026-08-10",
        )
        assert isinstance(movies, list)
        assert isinstance(listings, list)

        showtimes = await adapter.scrape_showtimes(api, target)
        assert isinstance(showtimes, list)
