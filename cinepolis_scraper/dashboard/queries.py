"""Read-only aggregate queries behind the dashboard snapshot.

Every function takes an open `Database` and returns `list[sqlite3.Row]`,
matching the house pattern in `scripts/snapshot_upcoming.py`. Nothing here
transforms or labels anything — that lives in `build.py`, so it stays
testable without a database.

`ix_showtimes_date` covers all of these; the whole set runs in well under a
second against the full 106 MB file.
"""
from __future__ import annotations
import sqlite3

from ..db import Database

# `movies` is a catalog of things that have showtimes, not strictly of films.
# A themed food combo and a festival accreditation both live in there and
# both would otherwise inflate "movies playing today" and pollute the genre
# mix. Matched on external_id prefix; add new ones here.
NON_FILM_PREFIXES = ("menu-tematico-", "acreditaciones-")

_NOT_A_FILM = " AND ".join(f"m.external_id NOT LIKE '{p}%'" for p in NON_FILM_PREFIXES)

# Every panel filters non-films the same way, so each number on the page
# describes the same set of screenings. Skip it anywhere and that panel's
# percentages stop reconciling with the headline.
FILMS_ONLY = f"JOIN movies m ON m.id = s.movie_id AND {_NOT_A_FILM}"

# Cinepolis VIP is a separate complex brand, not a hall type inside a regular
# complex (that's `experience`, e.g. Sala Platino). 78 theaters are slugged
# `cinepolis-vip-*`, but `vip-city-center-leon` is a real VIP complex that a
# single-prefix filter silently drops into the regular bucket.
IS_VIP_SQL = "(t.external_id LIKE 'cinepolis-vip-%' OR t.external_id LIKE 'vip-%')"

# A national auditorium count has to key on (theater, screen): `screen` is
# only ever "1".."19", so COUNT(DISTINCT screen) alone collapses to 19.
_AUDITORIUMS = "COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))"


def headline(db: Database, *, show_date: str) -> sqlite3.Row:
    """Totals for one day, excluding non-films."""
    return db.conn.execute(
        f"""
        SELECT COUNT(DISTINCT s.movie_id)   AS movies,
               COUNT(*)                     AS screenings,
               COUNT(DISTINCT s.theater_id) AS theaters,
               {_AUDITORIUMS}               AS auditoriums
        FROM showtimes s
        {FILMS_ONLY}
        WHERE s.show_date = ?
        """,
        (show_date,),
    ).fetchone()


def by_state(db: Database, *, show_date: str) -> list[sqlite3.Row]:
    return db.conn.execute(
        f"""
        SELECT t.state                AS state,
               COUNT(*)               AS screenings,
               COUNT(DISTINCT t.id)   AS theaters,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {FILMS_ONLY}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ? AND t.state IS NOT NULL
        GROUP BY t.state
        ORDER BY screenings DESC, state ASC
        """,
        (show_date,),
    ).fetchall()


def unmapped_screenings(db: Database, *, show_date: str) -> int:
    """Screenings at theaters with no state. Surfaced rather than dropped, so
    a theater added after the last state backfill shows up as a number."""
    return db.conn.execute(
        f"""
        SELECT COUNT(*) FROM showtimes s
        {FILMS_ONLY}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ? AND t.state IS NULL
        """,
        (show_date,),
    ).fetchone()[0]


def by_theater(db: Database, *, show_date: str, limit: int = 10) -> list[sqlite3.Row]:
    """Ranked by auditoriums in use, screenings breaking ties.

    Within a single theater `COUNT(DISTINCT s.screen)` is the honest count of
    auditoriums actually showing something today — MAX(screen) would over-report
    a complex with a dark screen.
    """
    return db.conn.execute(
        f"""
        SELECT t.name, t.city, t.state,
               {IS_VIP_SQL}               AS is_vip,
               COUNT(DISTINCT s.screen)   AS auditoriums,
               COUNT(*)                   AS screenings,
               COUNT(DISTINCT s.movie_id) AS movies
        FROM showtimes s
        {FILMS_ONLY}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ?
        GROUP BY t.id
        ORDER BY auditoriums DESC, screenings DESC, t.name ASC
        LIMIT ?
        """,
        (show_date, limit),
    ).fetchall()


def by_screen_type(db: Database, *, show_date: str) -> list[sqlite3.Row]:
    """Format and premium experience collapsed into one dimension.

    `format` only ever holds 2D/3D; anything premium lives in `experience`,
    which is NULL for a regular hall. Experience wins, so a 3D 4DX screening
    counts as 4DX — nobody thinks of 4DX as a kind of 3D. The 3D bucket is
    therefore "3D in a regular hall", and is labelled that way.
    """
    return db.conn.execute(
        f"""
        SELECT CASE WHEN s.experience IS NULL THEN s.format ELSE s.experience END AS key,
               COUNT(*) AS count,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {FILMS_ONLY}
        WHERE s.show_date = ?
        GROUP BY key
        ORDER BY count DESC, key ASC
        """,
        (show_date,),
    ).fetchall()


def by_language(db: Database, *, show_date: str) -> list[sqlite3.Row]:
    return db.conn.execute(
        f"""
        SELECT s.language AS key, COUNT(*) AS count,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {FILMS_ONLY}
        WHERE s.show_date = ?
        GROUP BY s.language
        ORDER BY count DESC, key ASC
        """,
        (show_date,),
    ).fetchall()


def by_complex_type(db: Database, *, show_date: str) -> list[sqlite3.Row]:
    return db.conn.execute(
        f"""
        SELECT CASE WHEN {IS_VIP_SQL} THEN 'vip' ELSE 'regular' END AS key,
               COUNT(*)             AS count,
               COUNT(DISTINCT t.id) AS theaters,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {FILMS_ONLY}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ?
        GROUP BY key
        ORDER BY count DESC
        """,
        (show_date,),
    ).fetchall()


def genre_source(db: Database, *, show_date: str) -> list[sqlite3.Row]:
    """One row per film with its raw comma-joined genre string and screening
    count. SQLite has no split, and this is ~25 rows, so `build.split_genres`
    does the unnesting in Python where it can be unit tested."""
    return db.conn.execute(
        f"""
        SELECT m.id AS movie_id, m.title, m.genre, COUNT(*) AS count
        FROM showtimes s
        {FILMS_ONLY}
        WHERE s.show_date = ?
        GROUP BY m.id
        ORDER BY count DESC
        """,
        (show_date,),
    ).fetchall()


def history(db: Database, *, show_date: str, window_days: int) -> list[sqlite3.Row]:
    """Daily totals up to and including `show_date`, for baselines and the
    sparkline. `last_scraped_at` lets `build` drop days whose scrape ran too
    late in the day to have seen the full billboard."""
    return db.conn.execute(
        f"""
        SELECT s.show_date,
               CAST(strftime('%w', s.show_date) AS INTEGER) AS dow,
               COUNT(*)                     AS screenings,
               COUNT(DISTINCT s.movie_id)   AS movies,
               COUNT(DISTINCT s.theater_id) AS theaters,
               {_AUDITORIUMS}               AS auditoriums,
               MAX(s.scraped_at)            AS last_scraped_at
        FROM showtimes s
        {FILMS_ONLY}
        WHERE s.show_date <= ? AND s.show_date >= date(?, '-' || ? || ' days')
        GROUP BY s.show_date
        ORDER BY s.show_date
        """,
        (show_date, show_date, window_days),
    ).fetchall()


def latest_run(db: Database) -> sqlite3.Row | None:
    return db.conn.execute(
        "SELECT id, started_at, finished_at, status FROM scrape_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()


def last_scraped_at(db: Database, *, show_date: str) -> str | None:
    row = db.conn.execute(
        "SELECT MAX(scraped_at) FROM showtimes WHERE show_date = ?", (show_date,)
    ).fetchone()
    return row[0] if row else None
