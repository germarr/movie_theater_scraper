"""Prototype: fetch per-showing times via the /mx/horarios URL trick.

Navigating to `cinepolis.com/mx/horarios?country=mx&cinema=<slug>&movie=<any>`
triggers a `billboardByCinema` GraphQL POST that returns all movies at that
cinema × up to 16 days ahead × per language × per showtime. Intercept the
response, dump a summary. No DB writes — just exploration.

Usage:
    uv run python scripts/prototype_showtimes.py [--theaters slug1,slug2,...]

Defaults to a curated mix if no slugs given.
"""
from __future__ import annotations
import argparse
import asyncio
import json
import time
from collections import Counter

from playwright.async_api import async_playwright

BILLBOARD_URL_FRAG = "/v1/billboards/graphql"
DEFAULT_SAMPLE = [
    "cinepolis-alameda-guadalajara",       # non-CDMX regular
    "cinepolis-ajusco-cdmx",               # CDMX regular
    "cinepolis-vip-oasis-coyoacan-cdmx",   # CDMX VIP
    "cinepolis-vip-mitikah-cdmx",          # CDMX VIP flagship
    "plaza-acambaro",                      # small city
]


async def fetch_billboard(page, slug: str, *, movie_slug: str = "la-odisea") -> dict | None:
    """Navigate the horarios URL for `slug` and capture the billboardByCinema response."""
    captured: dict[str, dict] = {}

    async def on_response(resp):
        if BILLBOARD_URL_FRAG not in resp.url or resp.request.method != "POST":
            return
        try:
            reqbody = json.loads(resp.request.post_data or "{}")
            variables = reqbody.get("variables") or {}
            # We want the `billboardByCinema` variant (no movieId).
            if (
                variables.get("cinemaId") == slug
                and not variables.get("movieId")
                and "resp" not in captured
            ):
                captured["resp"] = await resp.json()
        except Exception:  # noqa: BLE001
            pass

    page.on("response", on_response)
    url = (
        f"https://cinepolis.com/mx/horarios"
        f"?country=mx&cinema={slug}&movie={movie_slug}&_t={int(time.time() * 1000)}"
    )
    await page.goto(url, wait_until="load", timeout=45_000)

    # Wait up to 20s for the billboard response.
    waited = 0.0
    while "resp" not in captured and waited < 20.0:
        await asyncio.sleep(0.4)
        waited += 0.4

    page.remove_listener("response", on_response)
    return captured.get("resp")


def summarize(slug: str, payload: dict | None) -> None:
    print(f"\n{'=' * 70}\n{slug}\n{'=' * 70}")
    if payload is None:
        print("  ✗ no response captured")
        return
    bbc = (payload.get("data") or {}).get("billboardByCinema")
    if not bbc:
        print(f"  ✗ no billboardByCinema in response. Data keys: {list((payload.get('data') or {}).keys())}")
        return
    dates = bbc.get("dates", [])
    schedules = bbc.get("schedules", [])
    print(f"  dates available: {len(dates)}  ({dates[0]} → {dates[-1] if dates else 'n/a'})")
    print(f"  schedules (movies): {len(schedules)}")

    total_showtimes = 0
    formats = Counter()
    languages = Counter()
    per_movie: list[tuple[str, int, int]] = []  # (movieId, date_count, showtime_count)
    for sched in schedules:
        movie_id = sched.get("movieId")
        movie_dates = sched.get("dates") or []
        movie_showtime_count = 0
        for d in movie_dates:
            for lang in d.get("languages") or []:
                languages[lang.get("language")] += 1
                for st in lang.get("showtimes") or []:
                    formats[st.get("format", {}).get("name")] += 1
                    movie_showtime_count += 1
        total_showtimes += movie_showtime_count
        per_movie.append((movie_id, len(movie_dates), movie_showtime_count))

    print(f"  total showtimes: {total_showtimes}")
    print(f"  formats seen: {dict(formats)}")
    print(f"  languages seen: {dict(languages)}")
    print(f"  per movie:")
    for movie_id, ndates, nshow in sorted(per_movie, key=lambda x: -x[2]):
        print(f"    {movie_id:<40} {ndates:>2} dates, {nshow:>3} showtimes")

    # Show a sample showtime
    for sched in schedules:
        for d in sched.get("dates") or []:
            for lang in d.get("languages") or []:
                for st in lang.get("showtimes") or []:
                    print(f"\n  sample: {sched['movieId']} on {d['date']} ({lang['language']}):")
                    print(f"    {json.dumps(st, indent=2, ensure_ascii=False)}")
                    return


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--theaters", type=str, default=None,
                    help="comma-separated theater slugs (defaults to a curated 5-theater sample)")
    ap.add_argument("--headless", action="store_true",
                    help="run headless (probably won't work — Cinepolis blocks)")
    args = ap.parse_args()
    slugs = ([s.strip() for s in args.theaters.split(",") if s.strip()]
             if args.theaters else DEFAULT_SAMPLE)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=args.headless)
        for slug in slugs:
            # Fresh context per theater — same pattern as production scraper.
            ctx = await browser.new_context(
                viewport={"width": 1366, "height": 900}, locale="es-MX",
            )
            page = await ctx.new_page()
            payload = await fetch_billboard(page, slug)
            summarize(slug, payload)
            await ctx.close()
        await browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
