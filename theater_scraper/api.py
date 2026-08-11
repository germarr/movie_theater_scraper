"""Direct GraphQL calls to Cinépolis's api-g backend.

Bypasses the browser entirely by using `curl_cffi` to impersonate Chrome's
TLS fingerprint (defeats Cloudflare's JA3/JA4 check) plus the SPA's
static `x-apikey` header. Order-of-magnitude faster than Playwright.

If a call returns HTTP 401, we call `ApiKeyStore.refresh()` (which opens
a headed Chromium via Playwright, sniffs the current key, and saves it)
and retry once.
"""
from __future__ import annotations
import asyncio
import random
import sys
from typing import Any

import structlog
from curl_cffi import requests as cffi_requests

from .apikey import ApiKeyStore

log = structlog.get_logger(__name__)

API_HOST = "https://api-g.cinepolis.com"
CITIES_URL = f"{API_HOST}/shared-services/locations/graphql"
MOVIES_URL = f"{API_HOST}/v2/billboards/graphql"
BILLBOARD_URL = f"{API_HOST}/v1/billboards/graphql"
TICKET_URL = f"{API_HOST}/v1/ticket/graphql"

_IMPERSONATE = "chrome124"
_TIMEOUT_S = 20
_BACKOFFS = (1.0, 3.0)  # up to 3 attempts on transient errors


class CircuitOpenError(RuntimeError):
    """Cloudflare is rate-limiting us hard; no point continuing this run.

    Propagates all the way out of asyncio.gather so sibling workers are
    cancelled. The CLI catches it and finishes the scrape_run row with
    status='aborted_rate_limited'.
    """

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


class ApiClient:
    """Wraps a curl_cffi AsyncSession + our ApiKeyStore.

    Reuse one instance for the whole scrape — the session pools TCP
    connections to api-g.cinepolis.com.
    """

    def __init__(
        self,
        apikey_store: ApiKeyStore,
        *,
        max_consecutive_429: int = 5,
        recycle_session_after: int = 140,
    ) -> None:
        self._store = apikey_store
        self._session: cffi_requests.AsyncSession | None = None
        self._max_consecutive_429 = max_consecutive_429
        self._consecutive_429 = 0
        self._recycle_after = recycle_session_after
        self._request_count = 0
        # Serialize recycle so N concurrent workers don't all rip the
        # session out from under each other.
        self._recycle_lock: asyncio.Lock | None = None

    async def __aenter__(self) -> "ApiClient":
        self._session = cffi_requests.AsyncSession(
            impersonate=_IMPERSONATE, timeout=_TIMEOUT_S,
        )
        self._recycle_lock = asyncio.Lock()
        return self

    async def __aexit__(self, *exc) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def recycle_session(self) -> int:
        """Close the current AsyncSession and open a fresh one.

        Returns the request count that had accumulated on the old session
        (useful for logging). Cloudflare tracks per (IP, TLS fingerprint,
        connection) budget of ~150 requests; recycling restores it.
        """
        assert self._recycle_lock is not None, "ApiClient not entered"
        async with self._recycle_lock:
            old_count = self._request_count
            log.info("api.recycle_session", requests_since_last=old_count)
            if self._session is not None:
                try:
                    await self._session.close()
                except Exception as e:  # noqa: BLE001
                    log.warning("api.recycle_close_failed", error=str(e)[:200])
            self._session = cffi_requests.AsyncSession(
                impersonate=_IMPERSONATE, timeout=_TIMEOUT_S,
            )
            self._request_count = 0
            # The 429 counter is orthogonal — a real 429 wall from the
            # server persists across sessions, so don't reset it here.
            return old_count

    async def maybe_recycle_session(self) -> bool:
        """Recycle if request count has reached the threshold. Returns True if recycled."""
        if self._recycle_after <= 0:
            return False
        if self._request_count >= self._recycle_after:
            await self.recycle_session()
            return True
        return False

    @property
    def budget_remaining(self) -> int:
        """Requests left on this session before it should be recycled.

        The count is per-session, not per-pass: it carries across the
        catalog pass, its retries and the showtimes pass. Callers that
        decide *when* it's safe to stop and recycle must size their work
        chunks off this, not off `recycle_session_after`.
        """
        if self._recycle_after <= 0:
            return sys.maxsize
        return max(0, self._recycle_after - self._request_count)

    def _headers(self) -> dict[str, str]:
        return {
            "x-apikey": self._store.key,
            "country-id": "MX",
            "language": "es",
            "origin": "https://cinepolis.com",
            "referer": "https://cinepolis.com/",
        }

    async def _post(self, url: str, payload: dict[str, Any]) -> dict:
        """POST with retry: transient errors get backoff; 401 triggers key refresh."""
        assert self._session is not None, "ApiClient not entered"

        last_err: Exception | None = None
        refreshed_once = False

        for attempt in range(len(_BACKOFFS) + 1):
            if attempt > 0:
                await asyncio.sleep(_BACKOFFS[attempt - 1] * (0.8 + random.random() * 0.4))
            try:
                r = await self._session.post(url, json=payload, headers=self._headers())
                self._request_count += 1
                if r.status_code == 401 and not refreshed_once:
                    log.warning("api.unauthorized_refreshing_key", url=url)
                    await self._store.refresh()
                    refreshed_once = True
                    r = await self._session.post(url, json=payload, headers=self._headers())
                    self._request_count += 1
                if r.status_code == 200:
                    # Any success resets the circuit-breaker counter.
                    self._consecutive_429 = 0
                    return r.json()
                if r.status_code == 429:
                    self._consecutive_429 += 1
                    if self._consecutive_429 >= self._max_consecutive_429:
                        raise CircuitOpenError(
                            f"aborting: {self._consecutive_429} consecutive HTTP 429 "
                            f"responses (threshold={self._max_consecutive_429})"
                        )
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            except CircuitOpenError:
                # Never swallow — must propagate past every retry loop.
                raise
            except Exception as e:  # noqa: BLE001
                last_err = e
                log.warning(
                    "api.retry", url=url, attempt=attempt + 1, error=str(e)[:200],
                )
        assert last_err is not None
        raise last_err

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
