"""Unit tests for the ApiClient circuit breaker.

The real httpx layer is stubbed with a fake session so we can drive
specific status-code sequences deterministically.
"""
import pytest

from theater_scraper.chains.cinepolis.api import ApiClient, CircuitOpenError


class _FakeResponse:
    def __init__(self, status_code, body=None):
        self.status_code = status_code
        self._body = body or {}
        self.text = "" if body is not None else "err"

    def json(self):
        return self._body


class _FakeSession:
    """Feeds successive responses off a queue.

    Mirrors curl_cffi's `session.request(method, url, ...)`, which is what
    `BaseApiClient` drives so that GraphQL POSTs and REST GETs share one
    retry/circuit-breaker path.
    """
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0
        self.methods: list[str] = []

    async def request(self, method, url, headers=None, **kwargs):
        self.calls += 1
        self.methods.append(method)
        if self._responses:
            return self._responses.pop(0)
        return _FakeResponse(500)

    async def close(self):
        pass


class _StubKeyStore:
    key = "test-key"

    async def refresh(self):
        return self.key


async def _client_with(session, *, max_consecutive_429, recycle_session_after=0):
    api = ApiClient(
        _StubKeyStore(),
        max_consecutive_429=max_consecutive_429,
        recycle_session_after=recycle_session_after,
    )
    api._session = session
    import asyncio as _asyncio
    api._recycle_lock = _asyncio.Lock()
    return api


async def test_success_does_not_open_circuit():
    session = _FakeSession([_FakeResponse(200, {"data": {"ok": True}})])
    api = await _client_with(session, max_consecutive_429=3)
    result = await api._post("http://x", {})
    assert result == {"data": {"ok": True}}
    assert api._consecutive_429 == 0


async def test_consecutive_429_opens_circuit():
    session = _FakeSession([_FakeResponse(429) for _ in range(50)])
    api = await _client_with(session, max_consecutive_429=3)
    with pytest.raises(CircuitOpenError):
        await api._post("http://x", {})
    assert api._consecutive_429 >= 3


async def test_request_count_increments_on_each_post():
    session = _FakeSession([_FakeResponse(200, {"data": {"ok": 1}}) for _ in range(3)])
    api = await _client_with(session, max_consecutive_429=3, recycle_session_after=100)
    for _ in range(3):
        await api._post("http://x", {})
    assert api._request_count == 3


async def test_maybe_recycle_below_threshold_is_noop():
    session = _FakeSession([_FakeResponse(200, {"data": {"ok": 1}}) for _ in range(3)])
    api = await _client_with(session, max_consecutive_429=3, recycle_session_after=100)
    for _ in range(3):
        await api._post("http://x", {})
    recycled = await api.maybe_recycle_session()
    assert recycled is False
    assert api._request_count == 3  # unchanged


async def test_maybe_recycle_at_threshold_recreates_session_and_resets_count(monkeypatch):
    session = _FakeSession([_FakeResponse(200, {"data": {"ok": 1}}) for _ in range(150)])
    api = await _client_with(session, max_consecutive_429=1000, recycle_session_after=140)
    for _ in range(140):
        await api._post("http://x", {})
    assert api._request_count == 140

    # Prevent the real curl_cffi AsyncSession from actually being created
    # in this unit test — just replace with another fake.
    from theater_scraper.core import http as api_mod
    class _Factory:
        def __call__(self, *a, **kw):
            return _FakeSession([_FakeResponse(200, {"data": {"ok": 1}}) for _ in range(10)])
    monkeypatch.setattr(api_mod, "cffi_requests", type("M", (), {"AsyncSession": _Factory()}))

    recycled = await api.maybe_recycle_session()
    assert recycled is True
    assert api._request_count == 0


async def test_recycle_does_not_reset_429_counter():
    """The 429 wall is server-side; recycling shouldn't hide an ongoing block."""
    session = _FakeSession([_FakeResponse(429), _FakeResponse(429)])
    api = await _client_with(session, max_consecutive_429=1000, recycle_session_after=1)
    for _ in range(2):
        try:
            await api._post("http://x", {})
        except Exception:
            pass
    assert api._consecutive_429 >= 2
    before = api._consecutive_429
    # Recycle
    from theater_scraper.core import http as api_mod
    import pytest as _pt
    class _F:
        def __call__(self, *a, **kw):
            return _FakeSession([])
    import unittest.mock as _mock
    with _mock.patch.object(api_mod, "cffi_requests", type("M", (), {"AsyncSession": _F()})):
        await api.recycle_session()
    assert api._consecutive_429 == before  # unchanged


async def test_200_between_429s_resets_counter():
    session = _FakeSession([
        _FakeResponse(429), _FakeResponse(429),        # count → 2
        _FakeResponse(200, {"data": {"ok": True}}),    # reset → 0
        _FakeResponse(429), _FakeResponse(429),        # count → 2 (no error)
    ])
    api = await _client_with(session, max_consecutive_429=3)
    # First _post: 429, 429, then a bunch more attempts fail — but we've
    # supplied only 2 429s at the start so attempt 3 will get the 200.
    result = await api._post("http://x", {})
    assert result == {"data": {"ok": True}}
    assert api._consecutive_429 == 0
