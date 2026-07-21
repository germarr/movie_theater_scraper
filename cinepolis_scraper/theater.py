"""Scrape one theater's movie catalog via SPA route interception.

Cinepolis's SPA fetches a nation-wide billboards GraphQL call on
render of `cinepolis.com/mx`. We install a route handler that rewrites
the `cinemas` variable to filter for a specific theater slug, then
capture the response.

Reusing the same page across many fetches proved unreliable — the SPA
client-caches results and subsequent reloads don't re-fire the query.
So each `.fetch(theater)` opens a fresh page in the shared context
(cookies persist across pages so the first-run warmup cost is
one-time per context) and closes it when done.
"""
from __future__ import annotations
import asyncio
import json
import random
import time

import structlog
from playwright.async_api import BrowserContext, TimeoutError as PWTimeout

from .models import Movie, Showing, Theater
from .parse import parse_movies_data

log = structlog.get_logger(__name__)

ROOT_URL = "https://cinepolis.com/mx"
BILLBOARDS_MATCH = "**/v2/billboards/graphql"
BILLBOARDS_URL_FRAG = "v2/billboards/graphql"

_CHALLENGE_MARKERS = ("Attention Required", "Just a moment")
_BACKOFFS = (1.0, 3.0)
_RESPONSE_POLL_S = 0.4
_RESPONSE_TIMEOUT_S = 20.0


class TheaterFetcher:
    """One-shot per-theater fetches; owns a BrowserContext but not a page."""

    def __init__(self, ctx: BrowserContext) -> None:
        self._ctx = ctx

    async def warmup(self) -> None:
        """No-op — kept for API compatibility. Cookies bootstrap on first fetch."""
        return

    async def close(self) -> None:
        return

    async def fetch(
        self, theater: Theater, *, show_date: str
    ) -> tuple[list[Movie], list[Showing]]:
        """Scrape one theater. Retries up to 3 total attempts."""
        last_err: Exception | None = None
        for attempt in range(len(_BACKOFFS) + 1):
            if attempt > 0:
                await asyncio.sleep(_BACKOFFS[attempt - 1])
            try:
                movies, listings = await self._fetch_once(theater, show_date=show_date)
                log.info(
                    "theater.scraped",
                    external_id=theater.external_id,
                    movies=len(movies),
                    listings=len(listings),
                    attempt=attempt + 1,
                )
                await asyncio.sleep(0.3 + random.random() * 0.3)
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

    async def _fetch_once(
        self, theater: Theater, *, show_date: str
    ) -> tuple[list[Movie], list[Showing]]:
        slug = theater.external_id
        captured: dict[str, dict] = {}

        page = await self._ctx.new_page()
        try:
            async def on_route(route):
                req = route.request
                if BILLBOARDS_URL_FRAG in req.url and req.method == "POST":
                    try:
                        body = json.loads(req.post_data or "{}")
                        vars_ = body.get("variables") or {}
                        if (
                            body.get("operationName") == "Movies"
                            and vars_.get("category") == "now-playing"
                        ):
                            vars_["cinemas"] = slug
                            body["variables"] = vars_
                            await route.continue_(post_data=json.dumps(body))
                            return
                    except Exception:  # noqa: BLE001
                        pass
                await route.continue_()

            async def on_response(resp):
                if "resp" in captured:
                    return
                if BILLBOARDS_URL_FRAG not in resp.url or resp.request.method != "POST":
                    return
                try:
                    reqbody = json.loads(resp.request.post_data or "{}")
                    vars_ = reqbody.get("variables") or {}
                    if (
                        reqbody.get("operationName") == "Movies"
                        and vars_.get("category") == "now-playing"
                        and vars_.get("cinemas") == slug
                    ):
                        captured["resp"] = await resp.json()
                except Exception:  # noqa: BLE001
                    pass

            await page.route(BILLBOARDS_MATCH, on_route)
            page.on("response", on_response)

            # Cache-buster query param defeats any SPA/browser client cache.
            url = f"{ROOT_URL}?_t={int(time.time() * 1000)}"
            await page.goto(url, wait_until="load", timeout=30_000)

            waited = 0.0
            while "resp" not in captured and waited < _RESPONSE_TIMEOUT_S:
                await asyncio.sleep(_RESPONSE_POLL_S)
                waited += _RESPONSE_POLL_S

            if "resp" not in captured:
                raise RuntimeError("no billboards response captured")

            data = captured["resp"]
            if _looks_like_challenge(json.dumps(data)[:2000]):
                raise RuntimeError("cloudflare challenge detected")

            movies, listings = parse_movies_data(data, show_date=show_date)
            for l in listings:
                l.theater_external_id = slug
            return movies, listings
        finally:
            try:
                await page.close()
            except Exception:  # noqa: BLE001
                pass


def _looks_like_challenge(text: str) -> bool:
    return any(m in text for m in _CHALLENGE_MARKERS)
