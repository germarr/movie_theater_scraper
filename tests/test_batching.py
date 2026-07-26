"""Tests for `_run_in_batches`' session-budget accounting.

The Cloudflare wall is per HTTP session (~150 requests), and the request
count carries across passes — catalog, its retries, then showtimes. The
batching loop must therefore chunk work by the session's *remaining*
budget, not by the recycle threshold, or a pass that starts mid-budget
runs past the wall before it ever reaches a recycle checkpoint.
"""
import asyncio
import sys

from cinepolis_scraper.cli import _run_in_batches
from cinepolis_scraper.models import Theater


class _FakeApi:
    """Counts requests and recycles like ApiClient, without any I/O."""

    def __init__(self, recycle_after: int, *, start_count: int = 0) -> None:
        self._recycle_after = recycle_after
        self._request_count = start_count
        self.recycles = 0
        self.max_seen_count = start_count

    def spend(self, n: int = 1) -> None:
        self._request_count += n
        self.max_seen_count = max(self.max_seen_count, self._request_count)

    @property
    def budget_remaining(self) -> int:
        if self._recycle_after <= 0:
            return sys.maxsize
        return max(0, self._recycle_after - self._request_count)

    async def maybe_recycle_session(self) -> bool:
        if self._recycle_after <= 0:
            return False
        if self._request_count >= self._recycle_after:
            self._request_count = 0
            self.recycles += 1
            return True
        return False


def _theaters(n: int) -> list[Theater]:
    return [
        Theater(external_id=f"t{i}", name=f"T{i}")
        for i in range(n)
    ]


def _worker_factory(api: _FakeApi, micros: list[int]):
    """A worker that spends one request per theater, recording micro sizes."""
    async def worker(w, _api, _db, queue, counters, **kwargs):
        drained = 0
        while True:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            api.spend()
            drained += 1
            queue.task_done()
        if drained:
            micros.append(drained)
    return worker


async def _run(api, theaters, *, batch_size, concurrency=1):
    micros: list[int] = []
    await _run_in_batches(
        _worker_factory(api, micros), theaters, {},
        api=api, db=None,
        batch_size=batch_size, batch_sleep_seconds=0,
        concurrency=concurrency, label="test",
    )
    return micros


async def test_never_exceeds_session_budget():
    api = _FakeApi(recycle_after=140)
    await _run(api, _theaters(497), batch_size=150)
    assert api.max_seen_count <= 140
    assert api.recycles == 3


async def test_pass_starting_mid_budget_chunks_to_remaining():
    """A second pass inherits the count left by the first one."""
    api = _FakeApi(recycle_after=140, start_count=57)
    micros = await _run(api, _theaters(497), batch_size=150)
    assert api.max_seen_count <= 140
    # First micro is capped at the 83 requests actually left, not 140.
    assert micros[0] == 83


async def test_recycles_at_pass_start_when_budget_is_spent():
    api = _FakeApi(recycle_after=140, start_count=140)
    await _run(api, _theaters(10), batch_size=150)
    assert api.recycles == 1
    assert api.max_seen_count <= 140


async def test_no_recycling_configured_runs_whole_batches():
    api = _FakeApi(recycle_after=0)
    micros = await _run(api, _theaters(50), batch_size=20)
    assert api.recycles == 0
    assert micros == [20, 20, 10]
