"""Unit tests for the ApiClient circuit breaker.

The real httpx layer is stubbed with a fake session so we can drive
specific status-code sequences deterministically.
"""
import pytest

from cinepolis_scraper.api import ApiClient, CircuitOpenError


class _FakeResponse:
    def __init__(self, status_code, body=None):
        self.status_code = status_code
        self._body = body or {}
        self.text = "" if body is not None else "err"

    def json(self):
        return self._body


class _FakeSession:
    """Feeds successive responses off a queue."""
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    async def post(self, url, json=None, headers=None):
        self.calls += 1
        if self._responses:
            return self._responses.pop(0)
        return _FakeResponse(500)

    async def close(self):
        pass


class _StubKeyStore:
    key = "test-key"

    async def refresh(self):
        return self.key


async def _client_with(session, *, max_consecutive_429):
    api = ApiClient(_StubKeyStore(), max_consecutive_429=max_consecutive_429)
    api._session = session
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
