"""Turn Cinemex REST payloads into the shared dataclasses."""
from __future__ import annotations
import re
from collections import defaultdict

import structlog

from ...models import Movie, Showing, Showtime, Theater
from .taxonomy import split_version_type

log = structlog.get_logger(__name__)

_CINEMA_URL = "https://cinemex.com/cines/{id}"

# "1h 42m", "2h", "58m" -> minutes. Cinemex writes "TBC" for unannounced
# titles, which must land as NULL rather than 0.
_DURATION_RE = re.compile(r"(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?", re.IGNORECASE)


def parse_duration(raw: str | None) -> int | None:
    if not raw:
        return None
    m = _DURATION_RE.fullmatch(raw.strip())
    if not m or not any(m.groups()):
        return None
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2) or 0)
    total = hours * 60 + minutes
    return total or None


def _csv(values) -> str | None:
    """Join a list field into the CSV form the schema stores."""
    if not values:
        return None
    return ",".join(str(v).strip() for v in values if str(v).strip()) or None


def _clean(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _absolute(url: str | None) -> str | None:
    """Cinemex mixes two CDN path shapes in the same response.

    Newer artwork is fully-qualified `https://statics.cinemex.com/uploads/...`
    while older rows are protocol-relative `//statics.cinemex.com/...`, which
    is fine in a browser and useless in a database column.
    """
    text = _clean(url)
    if text is None:
        return None
    if text.startswith("//"):
        return "https:" + text
    return text


def parse_cinemas_data(payload) -> list[Theater]:
    """`cinemas/` -> Theaters.

    Cinemex publishes `state` and the street address directly, so unlike
    Cinepolis there is no Nominatim backfill step. Note the caveat recorded
    on `Theater.state`: Cinemex's "states" are marketing regions, so values
    like "CDMX y Área Metropolitana" appear where Cinepolis stores a real
    federal entity.
    """
    theaters: list[Theater] = []
    for c in payload or []:
        cid = c.get("id")
        if cid is None:
            continue
        info = c.get("info") or {}
        theaters.append(Theater(
            external_id=str(cid),
            name=_clean(c.get("name")) or str(cid),
            # `area` is the metro sub-region (e.g. "Sur", "Monterrey"), which
            # is the closest thing Cinemex has to Cinepolis's city.
            city=_clean((c.get("area") or {}).get("name")),
            state=_clean((c.get("state") or {}).get("name")),
            address=_clean(info.get("address")),
            latitude=c.get("lat"),
            longitude=c.get("lng"),
            url=_CINEMA_URL.format(id=cid),
        ))
    return theaters


def parse_movie(node: dict) -> Movie:
    """One billboard/catalog element -> Movie.

    `release_date` is deliberately left None: Cinemex's `date_created` is a
    CMS publish timestamp, not a theatrical release (a film in active release
    can carry a date months back), so filling it would be worse than empty.
    """
    info = node.get("info") or {}
    return Movie(
        external_id=str(node.get("id")),
        title=_clean(node.get("name")) or str(node.get("id")),
        original_name=_clean(info.get("original_title")),
        duration_min=parse_duration(info.get("duration")),
        rating=_clean(info.get("rating")),
        genre=_csv(info.get("genre")),
        synopsis=_clean(info.get("sinopsis")),
        # Just needs a scheme where one is missing — none of the Pimcore
        # instance-prefix surgery the Cinepolis poster URLs need.
        poster_url=_absolute(node.get("poster_medium")) or _absolute(node.get("poster")),
        distributor=_clean(info.get("distributor")),
        release_date=None,
        director=_clean(info.get("director")),
        cast_list=_clean(info.get("cast")),
        country=_clean(info.get("country")),
        year=_clean(info.get("year")),
    )


def parse_billboard_data(
    payload, *, theater_external_id: str,
) -> tuple[list[Movie], list[Showtime]]:
    """`cinemas/{id}/movies` -> (every film in the window, every screening).

    Movies covers the *whole* forward window, not just today. That matters:
    `Database.replace_showtimes_for_theater` silently drops any showtime whose
    film isn't in `movies`, so restricting the catalog to today's titles would
    throw away every pre-sale screening — and Cinemex publishes those weeks
    ahead.

    The film key is `parent_movie_id`, not the session's `movie_id`. The
    latter identifies the *version* (dubbed 3D, subtitled Platino, ...) and
    would shatter one film into several catalog rows.
    """
    movies: list[Movie] = []
    showtimes: list[Showtime] = []
    seen_movies: set[str] = set()

    for node in payload or []:
        movie = parse_movie(node)
        if movie.external_id in seen_movies:
            continue
        seen_movies.add(movie.external_id)
        movies.append(movie)

        for version in node.get("versions") or []:
            fmt, language, experience = split_version_type(version.get("type"))
            for session in version.get("sessions") or []:
                st = _parse_session(
                    session,
                    theater_external_id=theater_external_id,
                    movie_external_id=movie.external_id,
                    fmt=fmt, language=language, experience=experience,
                )
                if st is not None:
                    showtimes.append(st)

    return movies, showtimes


def _parse_session(
    session: dict,
    *,
    theater_external_id: str,
    movie_external_id: str,
    fmt: str | None,
    language: str | None,
    experience: str | None,
) -> Showtime | None:
    raw = session.get("datetime") or session.get("timestamp")
    if not raw:
        return None
    # "2026-08-11T18:00:00-06:00" -> the naive cinema-local form the schema
    # stores. Dropping the offset rather than converting is correct here: a
    # 22:30 screening must stay 22:30 whichever timezone Mexico's cinemas sit
    # in, and Cinepolis showtimes are already stored the same way.
    local = raw[:19]
    if "T" not in local:
        return None
    show_date, show_time = local.split("T", 1)

    screen = session.get("screen_number")
    return Showtime(
        theater_external_id=theater_external_id,
        movie_external_id=movie_external_id,
        show_datetime=local,
        show_date=show_date,
        show_time=show_time[:5],
        format=fmt,
        language=language,
        screen=str(screen) if screen is not None else None,
        session_id=_clean(session.get("id")),
        experience=experience,
        # Cinemex has no Vista ids; its own numeric ids play the same role of
        # identifying the version and the cinema on a booking.
        movie_vista_id=_clean(session.get("movie_id")),
        cinema_vista_id=_clean(session.get("cinema_id")),
    )


def showings_from_showtimes(
    showtimes: list[Showtime], *, show_date: str,
) -> list[Showing]:
    """Roll individual screenings up into the per-day listing rows.

    Cinepolis gets `showings` from a separate catalog endpoint; Cinemex needs
    no second call because the billboard response already carries everything.
    """
    by_movie: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: {"formats": set(), "languages": set()}
    )
    for st in showtimes:
        if st.show_date != show_date:
            continue
        bucket = by_movie[st.movie_external_id]
        if st.format:
            bucket["formats"].add(st.format)
        if st.language:
            bucket["languages"].add(st.language)

    return [
        Showing(
            theater_external_id=showtimes[0].theater_external_id if showtimes else "",
            movie_external_id=movie_id,
            show_date=show_date,
            formats=_csv(sorted(v["formats"])),
            languages=_csv(sorted(v["languages"])),
        )
        for movie_id, v in by_movie.items()
    ]
