"""Scrape per-showing times via the /mx/horarios URL trick.

Navigating to
    https://cinepolis.com/mx/horarios?country=mx&cinema=<slug>&movie=<any>
triggers a `Billboard` GraphQL POST on `api-g.cinepolis.com/v1/billboards/graphql`.
The `billboardByCinema` field returns all movies playing at that cinema for
the next ~16 days, with per-datetime, per-format, per-language, per-screen
detail. We intercept the response and flatten it into Showtime rows.

Same fresh-page-per-fetch pattern as `theater.py` — the SPA client-caches
otherwise.
"""
from __future__ import annotations
import asyncio
import json
import random
import time

import structlog
from playwright.async_api import BrowserContext, TimeoutError as PWTimeout

from .models import Showtime, Theater
from .parse import parse_billboard_by_cinema_data

log = structlog.get_logger(__name__)

HORARIOS_URL = "https://cinepolis.com/mx/horarios"
BILLBOARDS_URL_FRAG = "/v1/billboards/graphql"

_CHALLENGE_MARKERS = ("Attention Required", "Just a moment")
_BACKOFFS = (1.0, 3.0)
_RESPONSE_POLL_S = 0.4
_RESPONSE_TIMEOUT_S = 20.0
# Any movie slug will do — we ignore the `movieId` scoping and read the
# full `billboardByCinema` field. Using a movie that's likely to exist
# reduces the chance the SPA errors on the URL before firing the query.
_ANY_MOVIE_SLUG = "la-odisea"


class ShowtimesFetcher:
    """One-shot per-theater showtimes fetches; owns a BrowserContext."""

    def __init__(self, ctx: BrowserContext) -> None:
        self._ctx = ctx

    async def warmup(self) -> None:
        return

    async def close(self) -> None:
        return

    async def fetch(self, theater: Theater) -> list[Showtime]:
        """Fetch all showtimes for `theater`. Retries up to 3 total attempts."""
        last_err: Exception | None = None
        for attempt in range(len(_BACKOFFS) + 1):
            if attempt > 0:
                await asyncio.sleep(_BACKOFFS[attempt - 1])
            try:
                showtimes = await self._fetch_once(theater)
                log.info(
                    "showtimes.scraped",
                    external_id=theater.external_id,
                    showtimes=len(showtimes),
                    attempt=attempt + 1,
                )
                await asyncio.sleep(0.3 + random.random() * 0.3)
                return showtimes
            except (PWTimeout, RuntimeError) as e:
                last_err = e
                log.warning(
                    "showtimes.retry",
                    external_id=theater.external_id,
                    attempt=attempt + 1,
                    error=str(e),
                )
        assert last_err is not None
        raise last_err

    async def _fetch_once(self, theater: Theater) -> list[Showtime]:
        slug = theater.external_id
        captured: dict[str, dict] = {}

        page = await self._ctx.new_page()
        try:
            async def on_response(resp):
                if "resp" in captured:
                    return
                if (
                    BILLBOARDS_URL_FRAG not in resp.url
                    or resp.request.method != "POST"
                ):
                    return
                try:
                    reqbody = json.loads(resp.request.post_data or "{}")
                    variables = reqbody.get("variables") or {}
                    # Want the "all movies for a cinema" variant.
                    if (
                        variables.get("cinemaId") == slug
                        and not variables.get("movieId")
                    ):
                        captured["resp"] = await resp.json()
                except Exception:  # noqa: BLE001
                    pass

            page.on("response", on_response)

            url = (
                f"{HORARIOS_URL}?country=mx&cinema={slug}"
                f"&movie={_ANY_MOVIE_SLUG}&_t={int(time.time() * 1000)}"
            )
            await page.goto(url, wait_until="load", timeout=45_000)

            waited = 0.0
            while "resp" not in captured and waited < _RESPONSE_TIMEOUT_S:
                await asyncio.sleep(_RESPONSE_POLL_S)
                waited += _RESPONSE_POLL_S

            if "resp" not in captured:
                raise RuntimeError("no billboardByCinema response captured")

            data = captured["resp"]
            if _looks_like_challenge(json.dumps(data)[:2000]):
                raise RuntimeError("cloudflare challenge detected")

            return parse_billboard_by_cinema_data(
                data, theater_external_id=slug,
            )
        finally:
            try:
                await page.close()
            except Exception:  # noqa: BLE001
                pass


def _looks_like_challenge(text: str) -> bool:
    return any(m in text for m in _CHALLENGE_MARKERS)
