"""Direct GraphQL calls to Cinépolis's api-g backend.

Bypasses the browser entirely by using `curl_cffi` to impersonate Chrome's
TLS fingerprint (defeats Cloudflare's JA3/JA4 check) plus the SPA's
static `x-apikey` header. Order-of-magnitude faster than Playwright.

If a call returns HTTP 401, we call `ApiKeyStore.refresh()` (which opens
a headed Chromium via Playwright, sniffs the current key, and saves it)
and retry once. The retry/circuit-breaker/session-recycling machinery all
lives in `core.http.BaseApiClient`; only the endpoints, queries and headers
are here.
"""
from __future__ import annotations

import structlog

from ...core.http import BaseApiClient, CircuitOpenError  # noqa: F401  (re-exported)
from .apikey import ApiKeyStore

log = structlog.get_logger(__name__)

API_HOST = "https://api-g.cinepolis.com"
CITIES_URL = f"{API_HOST}/shared-services/locations/graphql"
MOVIES_URL = f"{API_HOST}/v2/billboards/graphql"
BILLBOARD_URL = f"{API_HOST}/v1/billboards/graphql"
TICKET_URL = f"{API_HOST}/v1/ticket/graphql"

_CITIES_QUERY = """
query Cities($countryId: String!) {
  cities(country_id: $countryId) {
    edges {
      node {
        id name timezone
        cinemas {
          id vistaId type name cityId lat lng businessType alias regionId
        }
        regions { regionId regionName }
      }
    }
  }
}
""".strip()

_MOVIES_QUERY = """
query Movies($countryId: String!, $category: String, $cinemas: String, $limit: Int) {
  movies(countryId: $countryId, category: $category, cinemas: $cinemas, limit: $limit) {
    totalCount
    edges {
      node {
        id name originalName rating ratingDescription
        genre synopsis length languages formats
        distributor releaseDate
        media { type code resource sizes { small medium large } }
      }
    }
  }
}
""".strip()

_SEATS_QUERY = """
query Seats($countryId: String!, $cinemaVistaId: String!, $sessionId: String!, $experience: String) {
  seats(countryId: $countryId, cinemaVistaId: $cinemaVistaId, sessionId: $sessionId, experience: $experience) {
    maxQuantity
    seatLayoutData {
      areas {
        description areaCategoryCode rowCount columnCount
        rows {
          physicalName
          seats { id status position { areaNumber rowIndex columnIndex } }
        }
      }
    }
  }
}
""".strip()


_BILLBOARD_QUERY = """
query Billboard($countryId: String!, $cinemaId: String!, $timezone: String!, $isOffSelectorDays: Boolean!) {
  billboardByCinema(countryId: $countryId, cinemaId: $cinemaId, timezone: $timezone, isOffSelectorDays: $isOffSelectorDays) {
    dates
    schedules {
      cinemaId cityId movieId
      dates {
        date
        languages {
          language displayLanguage
          showtimes {
            format { name }
            sessionId datetime screen
            experience { name }
            movieVistaId cinemaVistaId
          }
        }
      }
    }
  }
}
""".strip()


class ApiClient(BaseApiClient):
    """Cinepolis GraphQL client: endpoints + the x-apikey header."""

    def __init__(
        self,
        apikey_store: ApiKeyStore,
        *,
        max_consecutive_429: int = 5,
        recycle_session_after: int = 140,
    ) -> None:
        super().__init__(
            max_consecutive_429=max_consecutive_429,
            recycle_session_after=recycle_session_after,
        )
        self._store = apikey_store

    def _headers(self) -> dict[str, str]:
        return {
            "x-apikey": self._store.key,
            "country-id": "MX",
            "language": "es",
            "origin": "https://cinepolis.com",
            "referer": "https://cinepolis.com/",
        }

    async def _on_unauthorized(self) -> bool:
        """The api-key is a build-time constant in the SPA; re-sniff it."""
        await self._store.refresh()
        return True

    async def fetch_cities(self) -> dict:
        return await self._post(CITIES_URL, {
            "operationName": "Cities",
            "variables": {"countryId": "MX"},
            "query": _CITIES_QUERY,
        })

    async def fetch_national_movies_catalog(self, *, category: str = "now-playing") -> dict:
        """Return every movie playing anywhere in Mexico in a single call.

        Same `Movies` operation as `fetch_movies_for_cinema`, but with an
        empty `cinemas` variable so the backend returns the country-wide
        catalog rather than a cinema-scoped subset.
        """
        return await self.fetch_movies_for_cinema("", category=category)

    async def fetch_movies_for_cinema(self, cinema_slug: str, *, category: str = "now-playing") -> dict:
        return await self._post(MOVIES_URL, {
            "operationName": "Movies",
            "variables": {
                "countryId": "MX",
                "category": category,
                "cinemas": cinema_slug,
                "limit": 100,
            },
            "query": _MOVIES_QUERY,
        })

    async def fetch_catalog(self, *, category: str = "now-playing", limit: int = 100) -> dict:
        """The national movie catalog, not scoped to a cinema.

        `cinemas` is optional on this operation, and omitting it returns every
        title in the country in one request -- which is all we need for the
        artwork and release dates, rather than 500 per-theater calls.
        `category` is "now-playing" or "coming-soon".
        """
        return await self._post(MOVIES_URL, {
            "operationName": "Movies",
            "variables": {"countryId": "MX", "category": category, "limit": limit},
            "query": _MOVIES_QUERY,
        })

    async def fetch_billboard_for_cinema(self, cinema_slug: str, *,
                                         timezone: str = "America/Mexico_City") -> dict:
        return await self._post(BILLBOARD_URL, {
            "operationName": "Billboard",
            "variables": {
                "countryId": "MX",
                "cinemaId": cinema_slug,
                "timezone": timezone,
                "isOffSelectorDays": True,
            },
            "query": _BILLBOARD_QUERY,
        })

    async def fetch_seats(self, *, cinema_vista_id: str, session_id: str,
                          experience: str = "TRADICIONAL") -> dict:
        """Fetch the seat layout + current status for a single screening."""
        return await self._post(TICKET_URL, {
            "operationName": "Seats",
            "variables": {
                "countryId": "MX",
                "cinemaVistaId": cinema_vista_id,
                "sessionId": session_id,
                "experience": experience,
            },
            "query": _SEATS_QUERY,
        })
