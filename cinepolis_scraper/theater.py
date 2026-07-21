"""Scrape one theater's movie catalog via SPA route interception.

Cinepolis's SPA fetches a nation-wide billboards GraphQL call on every
render of `cinepolis.com/mx`. We install a route handler that rewrites
the `cinemas` variable to filter for a specific theater slug, reload the
page to fire the call, then capture the response.

Because setup + warmup is expensive, use a `TheaterFetcher` per worker —
one warmed page reused across many `.fetch(theater)` calls.
"""
from __future__ import annotations
import asyncio
import json
import random

import structlog
from playwright.async_api import BrowserContext, Page, TimeoutError as PWTimeout

from .models import Movie, Showing, Theater
from .parse import parse_movies_data

log = structlog.get_logger(__name__)

ROOT_URL = "https://cinepolis.com/mx"
BILLBOARDS_MATCH = "**/v2/billboards/graphql"
BILLBOARDS_URL_FRAG = "v2/billboards/graphql"

_CHALLENGE_MARKERS = ("Attention Required", "Just a moment")
_BACKOFFS = (1.0, 3.0)
_RESPONSE_POLL_S = 0.4
_RESPONSE_TIMEOUT_S = 15.0


class TheaterFetcher:
    """A worker with a warmed page + route handler for per-theater fetches."""

    def __init__(self, ctx: BrowserContext) -> None:
        self._ctx = ctx
        self._page: Page | None = None
        # State shared with the route/response handlers, one theater at a time.
        self._wanted_slug: str | None = None
        self._captured: dict | None = None

    async def warmup(self) -> None:
        """Open the page, install handlers, and load the SPA once."""
        self._page = await self._ctx.new_page()
        await self._page.route(BILLBOARDS_MATCH, self._on_route)
        self._page.on("response", self._on_response)
        await self._page.goto(ROOT_URL, wait_until="load", timeout=30_000)
        # Let initial calls settle so they don't collide with the first fetch.
        await asyncio.sleep(2.0)

    async def close(self) -> None:
        if self._page is not None:
            try:
                await self._page.close()
            except Exception:  # noqa: BLE001
                pass
            self._page = None

    async def _on_route(self, route) -> None:
        req = route.request
        slug = self._wanted_slug
        if slug and BILLBOARDS_URL_FRAG in req.url and req.method == "POST":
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

    async def _on_response(self, resp) -> None:
        slug = self._wanted_slug
        if not slug or self._captured is not None:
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
                self._captured = await resp.json()
        except Exception:  # noqa: BLE001
            pass

    async def fetch(
        self, theater: Theater, *, show_date: str
    ) -> tuple[list[Movie], list[Showing]]:
        """Scrape one theater. Retries up to 3 total attempts."""
        if self._page is None:
            raise RuntimeError("TheaterFetcher.warmup() must be called first")

        last_err: Exception | None = None
        for attempt in range(len(_BACKOFFS) + 1):
            if attempt > 0:
                await asyncio.sleep(_BACKOFFS[attempt - 1])

            self._wanted_slug = theater.external_id
            self._captured = None
            try:
                # Reload fires all XHRs; our route rewrites the billboards one.
                await self._page.reload(wait_until="load", timeout=30_000)

                # Wait for our targeted response to land.
                waited = 0.0
                while self._captured is None and waited < _RESPONSE_TIMEOUT_S:
                    await asyncio.sleep(_RESPONSE_POLL_S)
                    waited += _RESPONSE_POLL_S

                if self._captured is None:
                    raise RuntimeError("no billboards response captured")

                if _looks_like_challenge(json.dumps(self._captured)[:2000]):
                    raise RuntimeError("cloudflare challenge detected")

                movies, listings = parse_movies_data(
                    self._captured, show_date=show_date
                )
                for l in listings:
                    l.theater_external_id = theater.external_id

                log.info(
                    "theater.scraped",
                    external_id=theater.external_id,
                    movies=len(movies),
                    listings=len(listings),
                    attempt=attempt + 1,
                )
                # Politeness jitter.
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
            finally:
                self._wanted_slug = None
                self._captured = None

        assert last_err is not None
        raise last_err


def _looks_like_challenge(text: str) -> bool:
    return any(m in text for m in _CHALLENGE_MARKERS)
