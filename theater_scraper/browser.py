"""Playwright headless-Chromium lifecycle."""
from __future__ import annotations
from contextlib import asynccontextmanager

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright


class BrowserPool:
    """Owns a single Chromium instance; hands out fresh contexts."""

    def __init__(self, *, headless: bool = True) -> None:
        self.headless = headless
        self._pw: Playwright | None = None
        self._browser: Browser | None = None

    async def start(self) -> None:
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=self.headless)

    async def stop(self) -> None:
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()
        self._browser = None
        self._pw = None

    @asynccontextmanager
    async def context(self):
        if not self._browser:
            raise RuntimeError("BrowserPool not started")
        ctx: BrowserContext = await self._browser.new_context(
            viewport={"width": 1366, "height": 900},
            locale="es-MX",
        )
        try:
            yield ctx
        finally:
            await ctx.close()
