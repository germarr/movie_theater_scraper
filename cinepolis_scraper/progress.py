"""Human-friendly progress reporting for interactive runs.

Two flavors:
- **TTY mode:** a `tqdm` bar plus a countdown between batches, quiet
  structlog stream output. Enabled when stderr is a real terminal.
- **Non-TTY mode:** disabled; the caller falls back to structlog's JSON
  output so cron logs stay parseable.

Wiring pattern: `run()` creates a `Progress`, calls `set_progress(p)` so
the structlog processor can find it, and the workers just log their
normal events. The processor ticks the bar for each terminal event
(success or failure) — no extra plumbing in the workers.
"""
from __future__ import annotations
import asyncio
import sys
import time
from typing import Any

from tqdm.auto import tqdm

_active: "Progress | None" = None


def set_progress(p: "Progress | None") -> None:
    """Register / unregister the active progress reporter."""
    global _active
    _active = p


def get_progress() -> "Progress | None":
    return _active


def is_stderr_tty() -> bool:
    return sys.stderr.isatty()


# Events that map 1:1 to "one theater's turn done in this pass."
_TERMINAL_EVENTS = frozenset({
    "theater.scraped",     # catalog pass success
    "catalog.failed",      # catalog pass failure
    "showtimes.written",   # showtimes pass success
    "showtimes.failed",    # showtimes pass failure
})


def progress_processor(logger, method_name, event_dict):
    """structlog processor: ticks the active bar on terminal events."""
    p = _active
    if p is None:
        return event_dict
    event = event_dict.get("event", "")
    if event in _TERMINAL_EVENTS:
        p.tick()
    return event_dict


class Progress:
    """Owns a tqdm bar. No-op when `enabled` is False."""

    def __init__(self, enabled: bool | None = None) -> None:
        self.enabled = enabled if enabled is not None else is_stderr_tty()
        self._bar: tqdm | None = None

    def _open(self, total: int, desc: str) -> None:
        if self._bar is not None:
            self._bar.close()
        self._bar = tqdm(
            total=total,
            desc=desc,
            unit="th",
            leave=True,
            bar_format="{desc}: {n_fmt}/{total_fmt} |{bar}| {percentage:3.0f}% {postfix}",
            file=sys.stderr,
        )

    def start_pass(self, name: str, total: int) -> None:
        if not self.enabled:
            return
        self._open(total, name)

    def tick(self) -> None:
        if self.enabled and self._bar is not None:
            self._bar.update(1)

    def set_batch_status(self, batch: int, of: int) -> None:
        if self.enabled and self._bar is not None:
            self._bar.set_postfix_str(f"batch {batch}/{of}", refresh=True)

    def clear_status(self) -> None:
        if self.enabled and self._bar is not None:
            self._bar.set_postfix_str("", refresh=True)

    def close(self) -> None:
        if self._bar is not None:
            self._bar.close()
            self._bar = None

    def print(self, msg: str) -> None:
        """TTY-safe emission. Uses tqdm.write when a bar is active."""
        if self.enabled and self._bar is not None:
            self._bar.write(msg, file=sys.stderr)
        else:
            print(msg, file=sys.stderr, flush=True)


async def sleep_with_countdown(seconds: float) -> None:
    """Sleep, updating the active bar's postfix once per second."""
    p = _active
    if p is None or not p.enabled or p._bar is None:
        await asyncio.sleep(seconds)
        return
    end = time.monotonic() + seconds
    while (remaining := end - time.monotonic()) > 0:
        p._bar.set_postfix_str(
            f"next batch in {int(remaining) + 1}s", refresh=True,
        )
        await asyncio.sleep(min(1.0, remaining))
    p.clear_status()
