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


def parse_theater_page(html: str, *, show_date: str) -> tuple[list[Movie], list[Showing]]:
    """Parse a theater's page (implemented in Task 10)."""
    raise NotImplementedError
