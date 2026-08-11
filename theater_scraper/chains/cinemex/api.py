"""REST calls to Cinemex's public API.

No GraphQL, no Cloudflare, no browser: `api.cinemex.com` serves plain JSON to
anyone presenting the consumer key that ships in the SPA bundle. The whole
chain is 279 cinemas, and `cinemas/{id}/movies` returns a cinema's films *and*
its full forward schedule in one response, so a complete scrape is 279 requests.

The one hazard is the rate limit: above roughly a dozen simultaneous
connections nginx starts answering 429 — and it answers with an HTML error
page, not JSON. `BaseApiClient` only parses the body on HTTP 200, which is
what keeps that surfacing as a rate-limit rather than a JSON decode error.
"""
from __future__ import annotations

import structlog

from ...core.http import BaseApiClient, CircuitOpenError  # noqa: F401  (re-exported)

log = structlog.get_logger(__name__)

API_HOST = "https://api.cinemex.com"
API_VERSION = "v2.37.2"
BASE_URL = f"{API_HOST}/rest/{API_VERSION}"

CINEMAS_URL = f"{BASE_URL}/cinemas/"
STATES_URL = f"{BASE_URL}/states/"
MOVIES_URL = f"{BASE_URL}/movies/"
COMING_SOON_URL = f"{BASE_URL}/movies/coming"

# Read straight out of the production bundle
# (statics3.cinemex.com/v2/static/js/main.*.chunk.js, `cinemexProd.appId`).
# Public by construction — every visitor's browser sends it — so it lives in
# source rather than in the environment, exactly like Cinepolis's x-apikey.
CONSUMER_KEY = "XXQha7vz4kdvoMSdixhN"


class ApiClient(BaseApiClient):
    """Cinemex REST client: endpoints + the consumer-key header."""

    def __init__(
        self,
        *,
        consumer_key: str = CONSUMER_KEY,
        max_consecutive_429: int = 5,
        recycle_session_after: int = 0,
    ) -> None:
        super().__init__(
            max_consecutive_429=max_consecutive_429,
            recycle_session_after=recycle_session_after,
        )
        self._consumer_key = consumer_key

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-Consumer-Key": self._consumer_key,
            "Accept": "application/json",
            "origin": "https://cinemex.com",
            "referer": "https://cinemex.com/",
        }

    async def fetch_cinemas(self) -> list[dict]:
        """Every cinema, with state, area, address and coordinates attached."""
        return await self._get(CINEMAS_URL)

    async def fetch_states(self) -> list[dict]:
        """States and their areas. Not needed for a scrape — `cinemas/` already
        embeds both — but useful for reconciling Cinemex's region naming."""
        return await self._get(STATES_URL)

    async def fetch_movies(self) -> list[dict]:
        """The national now-playing catalog."""
        return await self._get(MOVIES_URL)

    async def fetch_coming_soon(self) -> list[dict]:
        return await self._get(COMING_SOON_URL)

    async def fetch_billboard_for_cinema(self, cinema_id: str | int) -> list[dict]:
        """Films + nested `versions[].sessions[]` for one cinema.

        This is the whole scrape in one call: catalog, formats, languages and
        every individual screening across the forward window (about six weeks,
        including pre-sales).
        """
        return await self._get(f"{BASE_URL}/cinemas/{cinema_id}/movies")
