"""Load, cache, and refresh the Cinépolis API key.

The `x-apikey` header is a static string baked into the SPA's JavaScript
bundle. Cinépolis rotates it occasionally. This module:
- reads the cached key from `./data/apikey.txt` (or the configured path);
- falls back to a bundled default if the cache is missing;
- refreshes on demand by opening Chromium via Playwright, intercepting
  a real GraphQL request, and reading `x-apikey` out of its headers;
- serializes concurrent refresh attempts with an `asyncio.Lock`.
"""
from __future__ import annotations
import asyncio
import json
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)

# The key currently baked into cinepolis.com's SPA (as of 2026-07-21).
# When Cinépolis rotates it we hit HTTP 401 on the first call and refresh.
DEFAULT_APIKEY = "lQM6Mkvri1iHksKKCfpAiwGXq0YUZA7Nn6XAXRPr4i13LwXo"

# Any endpoint under api-g.cinepolis.com that fires on `/mx` load carries
# the key in its `x-apikey` request header.
_REFRESH_URL = "https://cinepolis.com/mx"
_API_HOST = "api-g.cinepolis.com"


class ApiKeyStore:
    """Owns the current key. Persists it to a file across runs."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = asyncio.Lock()
        self._key = self._load_from_disk() or DEFAULT_APIKEY

    @property
    def key(self) -> str:
        return self._key

    def _load_from_disk(self) -> str | None:
        if not self.path.exists():
            return None
        text = self.path.read_text(encoding="utf-8").strip()
        return text or None

    def _save_to_disk(self, key: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(key + "\n", encoding="utf-8")

    async def refresh(self) -> str:
        """Sniff a live api-key from a real browser session.

        Serialized: if multiple workers hit 401 at once, only the first
        one actually opens a browser; the rest await the same result.
        """
        async with self._lock:
            old = self._key
            log.info("apikey.refresh.start", old_prefix=old[:6])
            try:
                new = await _sniff_apikey_via_playwright()
            except Exception as e:  # noqa: BLE001
                log.error("apikey.refresh.failed", error=str(e))
                raise
            if not new:
                raise RuntimeError("apikey refresh returned empty value")
            self._key = new
            self._save_to_disk(new)
            log.info(
                "apikey.refresh.done",
                new_prefix=new[:6],
                changed=(new != old),
                saved_to=str(self.path),
            )
            return new


async def _sniff_apikey_via_playwright() -> str | None:
    """Open cinepolis.com/mx in a real browser and grab x-apikey off the wire."""
    from .browser import BrowserPool

    captured: dict[str, str] = {}

    pool = BrowserPool(headless=False)
    await pool.start()
    try:
        async with pool.context() as ctx:
            page = await ctx.new_page()

            async def on_request(req):
                if _API_HOST not in req.url:
                    return
                if req.method == "POST" and "graphql" in req.url:
                    key = req.headers.get("x-apikey")
                    if key and "key" not in captured:
                        captured["key"] = key

            page.on("request", on_request)
            await page.goto(_REFRESH_URL, wait_until="load", timeout=30_000)
            for _ in range(30):
                if "key" in captured:
                    break
                await asyncio.sleep(0.5)
    finally:
        await pool.stop()

    return captured.get("key")


def _resolve_default_path() -> Path:
    """Path used when none is provided — matches the default DB directory."""
    return Path("./data/apikey.txt")
