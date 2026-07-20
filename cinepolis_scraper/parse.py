"""Extract theaters, movies, and listings from Cinépolis SSR-hydrated JSON."""
from __future__ import annotations
import json
import re
from typing import List

from .models import Movie, Showing, Theater

_BASE = "https://cinepolis.com"

_LOCATIONS_RE = re.compile(
    r'<script[^>]*id="__CINEPOLIS_LOCATIONS_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL,
)
_BILLBOARD_RE = re.compile(
    r'<script[^>]*id="__CINEPOLIS_BILLBOARD_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL,
)


def _parse_float(v) -> float | None:
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_locations_page(html: str) -> List[Theater]:
    m = _LOCATIONS_RE.search(html)
    if not m:
        raise ValueError("locations JSON not found in page")
    data = json.loads(m.group(1).strip())

    theaters: list[Theater] = []
    edges = data["data"]["cities"]["edges"]
    for edge in edges:
        city = edge["node"]
        city_name = city.get("name") or city.get("id")
        for cinema in city.get("cinemas") or []:
            slug = cinema.get("id")
            if not slug:
                continue
            theaters.append(
                Theater(
                    external_id=slug,
                    name=cinema.get("name") or slug,
                    city=city_name,
                    state=None,             # not present in this JSON
                    address=None,           # not present
                    latitude=_parse_float(cinema.get("lat")),
                    longitude=_parse_float(cinema.get("lng")),
                    url=f"{_BASE}/mx/complejo/{slug}",
                )
            )
    return theaters


_LENGTH_RE = re.compile(r"(\d+)\s*min", re.IGNORECASE)


def _duration_min(length: str | None) -> int | None:
    if not length:
        return None
    m = _LENGTH_RE.search(length)
    return int(m.group(1)) if m else None


def _csv(seq) -> str | None:
    if not seq:
        return None
    return ",".join(str(x) for x in seq)


def parse_theater_page(html: str, *, show_date: str) -> tuple[list[Movie], list[Showing]]:
    m = _BILLBOARD_RE.search(html)
    if not m:
        raise ValueError("billboard JSON not found in page")
    data = json.loads(m.group(1).strip())

    edges = data["data"]["movies"]["edges"]
    movies: list[Movie] = []
    listings: list[Showing] = []
    for edge in edges:
        node = edge["node"]
        slug = node.get("id")
        if not slug:
            continue
        movies.append(
            Movie(
                external_id=slug,
                title=node.get("name") or slug,
                duration_min=_duration_min(node.get("length")),
                rating=node.get("rating"),
                genre=_csv(node.get("genre")),
                synopsis=node.get("synopsis"),
                poster_url=None,   # not in this JSON
            )
        )
        listings.append(
            Showing(
                theater_external_id="",   # filled by caller
                movie_external_id=slug,
                show_date=show_date,
                formats=_csv(node.get("formats")),
                languages=_csv(node.get("languages")),
            )
        )
    return movies, listings
