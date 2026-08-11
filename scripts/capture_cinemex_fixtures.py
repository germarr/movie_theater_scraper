#!/usr/bin/env python
"""Record live Cinemex responses into tests/fixtures/.

The Cinepolis equivalent (capture_fixtures.py) needs headed Playwright to
sniff an api-key out of a running SPA. Cinemex needs none of that — the
consumer key is a constant and the endpoints are plain GETs — so this is
just four requests saved to disk.

    uv run python scripts/capture_cinemex_fixtures.py
    uv run python scripts/capture_cinemex_fixtures.py --cinema 1

Fixtures are trimmed: the full `cinemas/` response is ~280 cinemas and a
billboard is ~200 KB, which is more than a unit test needs. `--full` keeps
everything if you're investigating a shape change rather than refreshing
the test corpus.
"""
from __future__ import annotations
import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from theater_scraper.chains.cinemex.api import ApiClient  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"

# Aguascalientes: a small single-complex city, so its billboard is compact
# while still carrying several versions and a pre-sale title.
DEFAULT_CINEMA = 1


def _write(name: str, payload) -> None:
    path = FIXTURES / name
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8",
    )
    print(f"  wrote {path.relative_to(ROOT)} ({path.stat().st_size:,} bytes)")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cinema", type=int, default=DEFAULT_CINEMA)
    ap.add_argument("--full", action="store_true",
                    help="don't trim the responses down to fixture size")
    args = ap.parse_args()

    FIXTURES.mkdir(parents=True, exist_ok=True)
    async with ApiClient() as api:
        print("fetching cinemas/ ...")
        cinemas = await api.fetch_cinemas()
        print(f"  {len(cinemas)} cinemas")
        _write(
            "cinemex_cinemas.json",
            cinemas if args.full else _sample_cinemas(cinemas, args.cinema),
        )

        print(f"fetching cinemas/{args.cinema}/movies ...")
        billboard = await api.fetch_billboard_for_cinema(args.cinema)
        sessions = sum(
            len(v.get("sessions") or [])
            for m in billboard for v in (m.get("versions") or [])
        )
        print(f"  {len(billboard)} films, {sessions} sessions")
        _write("cinemex_billboard.json", billboard)

        print("fetching movies/ ...")
        movies = await api.fetch_movies()
        print(f"  {len(movies)} films")
        _write("cinemex_movies.json", movies if args.full else movies[:3])

    return 0


def _sample_cinemas(cinemas: list[dict], keep_id: int) -> list[dict]:
    """Keep the target cinema plus a spread of others.

    Deliberately includes a Platinum complex and one in a multi-area state,
    so the fixture exercises the region/area mapping rather than just the
    happy path.
    """
    picked = [c for c in cinemas if c.get("id") == keep_id]
    picked += [c for c in cinemas if c.get("platinum")][:2]
    picked += [
        c for c in cinemas
        if (c.get("state") or {}).get("name", "").startswith("CDMX")
    ][:2]
    seen, out = set(), []
    for c in picked:
        if c["id"] not in seen:
            seen.add(c["id"])
            out.append(c)
    return out


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
