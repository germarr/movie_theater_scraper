"""Extract theaters, movies, and listings from Cinépolis data.

Two entry points per shape:
- `parse_*_page(html)` — pull data out of the SSR-hydrated `<script>` tag
  (used by the fixture-based tests and by the initial reconnaissance).
- `parse_*_data(data)` — parse an already-decoded GraphQL JSON dict
  (used at runtime when we intercept the SPA's network responses).
"""
from __future__ import annotations
import json
import re
from typing import List

from ...models import Movie, Showing, Showtime, Theater

_BASE = "https://cinepolis.com"

_LOCATIONS_RE = re.compile(
    r'<script[^>]*id="__CINEPOLIS_LOCATIONS_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL,
)
_BILLBOARD_RE = re.compile(
    r'<script[^>]*id="__CINEPOLIS_BILLBOARD_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL,
)

_LENGTH_RE = re.compile(r"(\d+)\s*min", re.IGNORECASE)

# Movie artwork lives in Cinepolis's Pimcore DAM. `media` is a list of
# {type, code, resource, sizes{small,medium,large}}; `code` distinguishes
# poster from movie_card, carousel, trailer_mp4 and the header variants.
_POSTER_HOST = "https://pimcore-content.cinepolis.com"
# sizes.* are paths carrying a Pimcore instance prefix the CDN does not serve.
_PIMCORE_PREFIX_RE = re.compile(r"^/pimcore/\d+")
# small=80x80, medium=107x160, large=720x1022. Medium is ~15 KB against ~350 KB
# for large, which is what makes a page of twenty-odd posters reasonable.
POSTER_SIZE = "medium"


def poster_url_from_media(media, *, size: str = POSTER_SIZE) -> str | None:
    """Absolute poster URL from a movie node's `media` list, or None.

    The API hands back a directory-ish path and a separate filename, and the
    path carries an instance prefix that 403s if you leave it on. The three
    steps below were each verified against the live CDN.
    """
    if not media:
        return None
    entry = next((m for m in media if (m or {}).get("code") == "poster"), None)
    if entry is None:
        return None
    path = (entry.get("sizes") or {}).get(size)
    if not path:
        return None
    suffix = ""
    resource = entry.get("resource") or ""
    if "." in resource:
        suffix = resource[resource.rindex("."):]
    return _POSTER_HOST + _PIMCORE_PREFIX_RE.sub("", path).rstrip("/") + (suffix or ".jpg")


def _release_date(raw) -> str | None:
    """`2026-07-29T06:00` -> `2026-07-29`. The time is always 06:00 and means nothing."""
    if not raw or not isinstance(raw, str):
        return None
    return raw[:10] or None


def _parse_float(v) -> float | None:
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _duration_min(length: str | None) -> int | None:
    if not length:
        return None
    m = _LENGTH_RE.search(length)
    return int(m.group(1)) if m else None


def _csv(seq) -> str | None:
    if not seq:
        return None
    return ",".join(str(x) for x in seq)


# --- Dict-based (runtime intercept path) -----------------------------------

def parse_cities_data(data: dict) -> List[Theater]:
    """Build Theater list from a `cities` GraphQL response."""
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
                    state=None,
                    address=None,
                    latitude=_parse_float(cinema.get("lat")),
                    longitude=_parse_float(cinema.get("lng")),
                    url=f"{_BASE}/mx/complejo/{slug}",
                )
            )
    return theaters


def parse_movies_data(
    data: dict, *, show_date: str
) -> tuple[list[Movie], list[Showing]]:
    """Build (Movies, Showings) from a `movies` billboard GraphQL response."""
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
                # Some titles come back padded ("Moana ", "Hasta El Fin Del Mundo ").
                title=(node.get("name") or slug).strip(),
                duration_min=_duration_min(node.get("length")),
                rating=node.get("rating"),
                genre=_csv(node.get("genre")),
                synopsis=node.get("synopsis"),
                poster_url=poster_url_from_media(node.get("media")),
                original_name=(node.get("originalName") or "").strip() or None,
                distributor=(node.get("distributor") or "").strip() or None,
                release_date=_release_date(node.get("releaseDate")),
            )
        )
        listings.append(
            Showing(
                theater_external_id="",
                movie_external_id=slug,
                show_date=show_date,
                formats=_csv(node.get("formats")),
                languages=_csv(node.get("languages")),
            )
        )
    return movies, listings


def parse_billboard_by_cinema_data(
    data: dict, *, theater_external_id: str,
) -> list[Showtime]:
    """Flatten a `billboardByCinema` response into a list of Showtime rows.

    The response shape is:
        data.billboardByCinema.schedules[].dates[].languages[].showtimes[]
    Each innermost `showtimes` entry carries the format, screen, sessionId,
    Vista IDs, and an ISO datetime in the cinema's local timezone.
    """
    out: list[Showtime] = []
    bbc = (data.get("data") or {}).get("billboardByCinema") or {}
    for sched in bbc.get("schedules") or []:
        movie_slug = sched.get("movieId")
        if not movie_slug:
            continue
        for date_entry in sched.get("dates") or []:
            for lang_entry in date_entry.get("languages") or []:
                lang_code = lang_entry.get("language")
                for st in lang_entry.get("showtimes") or []:
                    datetime_str = st.get("datetime")
                    if not datetime_str or "T" not in datetime_str:
                        continue
                    show_date, show_time_full = datetime_str.split("T", 1)
                    show_time = show_time_full[:5]  # HH:MM
                    fmt = (st.get("format") or {}).get("name")
                    # `experience` is null OR a dict {icon, name, __typename} —
                    # store just the name string.
                    exp_raw = st.get("experience")
                    exp = exp_raw.get("name") if isinstance(exp_raw, dict) else exp_raw
                    out.append(
                        Showtime(
                            theater_external_id=theater_external_id,
                            movie_external_id=movie_slug,
                            show_datetime=datetime_str,
                            show_date=show_date,
                            show_time=show_time,
                            format=fmt,
                            language=lang_code,
                            screen=st.get("screen"),
                            session_id=st.get("sessionId"),
                            experience=exp,
                            movie_vista_id=st.get("movieVistaId"),
                            cinema_vista_id=st.get("cinemaVistaId"),
                        )
                    )
    return out


# --- HTML-based (fixture/reconnaissance path) ------------------------------

def parse_locations_page(html: str) -> List[Theater]:
    m = _LOCATIONS_RE.search(html)
    if not m:
        raise ValueError("locations JSON not found in page")
    return parse_cities_data(json.loads(m.group(1).strip()))


def parse_theater_page(
    html: str, *, show_date: str
) -> tuple[list[Movie], list[Showing]]:
    m = _BILLBOARD_RE.search(html)
    if not m:
        raise ValueError("billboard JSON not found in page")
    return parse_movies_data(json.loads(m.group(1).strip()), show_date=show_date)
