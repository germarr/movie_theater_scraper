"""Chain-agnostic HTTP transport: retry, circuit breaker, session recycling.

Everything here was learned against Cinepolis/Cloudflare but none of it is
Cinepolis-specific, so a new chain inherits the whole apparatus and supplies
only its headers and endpoints. `curl_cffi` impersonates Chrome's TLS
fingerprint, which is what defeats Cloudflare's JA3/JA4 check; against a chain
that doesn't fingerprint (Cinemex) it is simply harmless.

Subclasses implement `_headers()`, and may override `_on_unauthorized()` if the
chain's credential can be refreshed mid-run.
"""
from __future__ import annotations
import asyncio
import random
import sys
from typing import Any

import structlog
from curl_cffi import requests as cffi_requests

log = structlog.get_logger(__name__)

_IMPERSONATE = "chrome124"
_TIMEOUT_S = 20
_BACKOFFS = (1.0, 3.0)  # up to 3 attempts on transient errors


class CircuitOpenError(RuntimeError):
    """The chain is rate-limiting us hard; no point continuing this run.

    Propagates all the way out of asyncio.gather so sibling workers are
    cancelled. The CLI catches it and finishes the scrape_run row with
    status='aborted_rate_limited'.
    """


class BaseApiClient:
    """Wraps one `curl_cffi` AsyncSession with the defensive machinery.

    Reuse a single instance for a whole scrape — the session pools TCP
    connections to the chain's API host.
    """

    def __init__(
        self,
        *,
        max_consecutive_429: int = 5,
        recycle_session_after: int = 140,
    ) -> None:
        self._session: cffi_requests.AsyncSession | None = None
        self._max_consecutive_429 = max_consecutive_429
        self._consecutive_429 = 0
        self._recycle_after = recycle_session_after
        self._request_count = 0
        # Serialize recycle so N concurrent workers don't all rip the
        # session out from under each other.
        self._recycle_lock: asyncio.Lock | None = None

    async def __aenter__(self):
        self._session = cffi_requests.AsyncSession(
            impersonate=_IMPERSONATE, timeout=_TIMEOUT_S,
        )
        self._recycle_lock = asyncio.Lock()
        return self

    async def __aexit__(self, *exc) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    # --- session budget -------------------------------------------------

    async def recycle_session(self) -> int:
        """Close the current AsyncSession and open a fresh one.

        Returns the request count that had accumulated on the old session
        (useful for logging). Cloudflare tracks a per (IP, TLS fingerprint,
        connection) budget of ~150 requests; recycling restores it.
        """
        assert self._recycle_lock is not None, "client not entered"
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

    # --- subclass hooks -------------------------------------------------

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    async def _on_unauthorized(self) -> bool:
        """Called once on HTTP 401. Return True if a retry is now worthwhile.

        Default: the chain's credential can't be refreshed, so a 401 is fatal
        and falls through to the normal error path.
        """
        return False

    # --- the request path -----------------------------------------------

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        """Issue one request with retry; 401 gets one credential-refresh attempt.

        The response body is only ever parsed on HTTP 200. That ordering is
        load-bearing: Cinemex serves its 429 as an nginx *HTML* page, so
        parsing before checking the status turns a rate-limit into a
        misleading JSON decode error.
        """
        assert self._session is not None, "client not entered"

        last_err: Exception | None = None
        refreshed_once = False

        for attempt in range(len(_BACKOFFS) + 1):
            if attempt > 0:
                await asyncio.sleep(_BACKOFFS[attempt - 1] * (0.8 + random.random() * 0.4))
            try:
                r = await self._session.request(
                    method, url, headers=self._headers(), **kwargs
                )
                self._request_count += 1
                if r.status_code == 401 and not refreshed_once:
                    log.warning("api.unauthorized_refreshing_credential", url=url)
                    if await self._on_unauthorized():
                        refreshed_once = True
                        r = await self._session.request(
                            method, url, headers=self._headers(), **kwargs
                        )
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

    async def _post(self, url: str, payload: dict[str, Any]) -> Any:
        return await self._request("POST", url, json=payload)

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> Any:
        return await self._request("GET", url, params=params or {})
