"""Read-only aggregate queries behind the SQLite-based dashboard snapshot.

Sibling to `queries_pg.py` (Postgres). Same public function names,
kwargs and return shapes so `build.py` can be data-source-agnostic --
see ADR-0001. This adapter runs on the Pi where the scraper's SQLite
lives; the VM uses the Postgres sibling.

Every function takes an open `Database` and returns `list[sqlite3.Row]`
(dict-like by column name). Chain is a bound `?` parameter so the SQL
text stays invariant. In practice this adapter is only wired to
Cinépolis today -- the non-film prefixes and VIP predicate below are
still Cinépolis-shaped constants. If Cinemex ever consumes this
adapter, promote both to `chain_config` first.

`ix_showtimes_date` covers all of these; the whole set runs in well
under a second against the full 106 MB file.
"""
from __future__ import annotations
import sqlite3

from ..db import Database

# `movies` is a catalog of things that have showtimes, not strictly of films.
# A themed food combo and a festival accreditation both live in there and
# both would otherwise inflate "movies playing today" and pollute the genre
# mix. Cinépolis-flavour list; Cinemex has no equivalent pattern in its
# fixtures. See `chain_config.CINEPOLIS.non_film_prefixes`.
NON_FILM_PREFIXES = ("menu-tematico-", "acreditaciones-")

_NOT_A_FILM = " AND ".join(f"m.external_id NOT LIKE '{p}%'" for p in NON_FILM_PREFIXES)

# Every panel filters non-films the same way, so each number on the page
# describes the same set of screenings. Skip it anywhere and that panel's
# percentages stop reconciling with the headline. Chain is bound at query
# time so the same clause serves both chains without SQL rewriting.
_FILMS_ONLY = (
    f"JOIN movies m ON m.id = s.movie_id AND {_NOT_A_FILM} AND m.chain = ?"
)

# Kept as `DASHBOARD_CHAIN` for the Pi FastAPI's default when nobody passes
# a chain explicitly. All new callers should pass one.
DASHBOARD_CHAIN = "cinepolis"

# Cinepolis VIP is a separate complex brand, not a hall type inside a regular
# complex (that's `experience`, e.g. Sala Platino). 78 theaters are slugged
# `cinepolis-vip-*`, but `vip-city-center-leon` is a real VIP complex that a
# single-prefix filter silently drops into the regular bucket.
IS_VIP_SQL = "(t.external_id LIKE 'cinepolis-vip-%' OR t.external_id LIKE 'vip-%')"

# A national auditorium count has to key on (theater, screen): `screen` is
# only ever "1".."19", so COUNT(DISTINCT screen) alone collapses to 19.
_AUDITORIUMS = "COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))"

# Sala Junior is a children's hall at a lower ticket price, not an upsell.
# Every other non-null experience is one. Phrased as "not SJ" rather than an
# allow-list so a new Cinepolis premium brand counts from the day it appears --
# FINA and FINB are already in the data unidentified. Counting SJ as premium
# would put Toy Story at 11.8% premium when the honest figure is 0.2%.
IS_PREMIUM_SQL = "(s.experience IS NOT NULL AND s.experience <> 'SJ')"


def headline(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> sqlite3.Row:
    """Totals for one day, excluding non-films."""
    return db.conn.execute(
        f"""
        SELECT COUNT(DISTINCT s.movie_id)   AS movies,
               COUNT(*)                     AS screenings,
               COUNT(DISTINCT s.theater_id) AS theaters,
               {_AUDITORIUMS}               AS auditoriums
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.show_date = ?
        """,
        (chain, show_date),
    ).fetchone()


def by_state(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
    return db.conn.execute(
        f"""
        SELECT t.state                AS state,
               COUNT(*)               AS screenings,
               COUNT(DISTINCT t.id)   AS theaters,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {_FILMS_ONLY}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ? AND t.state IS NOT NULL
        GROUP BY t.state
        ORDER BY screenings DESC, state ASC
        """,
        (chain, show_date),
    ).fetchall()


def unmapped_screenings(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> int:
    """Screenings at theaters with no state. Surfaced rather than dropped, so
    a theater added after the last state backfill shows up as a number."""
    return db.conn.execute(
        f"""
        SELECT COUNT(*) FROM showtimes s
        {_FILMS_ONLY}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ? AND t.state IS NULL
        """,
        (chain, show_date),
    ).fetchone()[0]


def by_theater(
    db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN, limit: int = 10
) -> list[sqlite3.Row]:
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
        {_FILMS_ONLY}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ?
        GROUP BY t.id
        ORDER BY auditoriums DESC, screenings DESC, t.name ASC
        LIMIT ?
        """,
        (chain, show_date, limit),
    ).fetchall()


def by_screen_type(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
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
        {_FILMS_ONLY}
        WHERE s.show_date = ?
        GROUP BY key
        ORDER BY count DESC, key ASC
        """,
        (chain, show_date),
    ).fetchall()


def by_language(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
    return db.conn.execute(
        f"""
        SELECT s.language AS key, COUNT(*) AS count,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.show_date = ?
        GROUP BY s.language
        ORDER BY count DESC, key ASC
        """,
        (chain, show_date),
    ).fetchall()


def by_complex_type(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
    return db.conn.execute(
        f"""
        SELECT CASE WHEN {IS_VIP_SQL} THEN 'vip' ELSE 'regular' END AS key,
               COUNT(*)             AS count,
               COUNT(DISTINCT t.id) AS theaters,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {_FILMS_ONLY}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ?
        GROUP BY key
        ORDER BY count DESC
        """,
        (chain, show_date),
    ).fetchall()


def genre_source(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
    """One row per film with its raw comma-joined genre string and screening
    count. SQLite has no split, and this is ~25 rows, so `build.split_genres`
    does the unnesting in Python where it can be unit tested."""
    return db.conn.execute(
        f"""
        SELECT m.id AS movie_id, m.title, m.genre, COUNT(*) AS count
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.show_date = ?
        GROUP BY m.id
        ORDER BY count DESC
        """,
        (chain, show_date),
    ).fetchall()


def history(
    db: Database, *, show_date: str, window_days: int, chain: str = DASHBOARD_CHAIN
) -> list[sqlite3.Row]:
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
        {_FILMS_ONLY}
        WHERE s.show_date <= ? AND s.show_date >= date(?, '-' || ? || ' days')
        GROUP BY s.show_date
        ORDER BY s.show_date
        """,
        (chain, show_date, show_date, window_days),
    ).fetchall()


def by_movie(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
    """One row per film showing today, ranked by screenings.

    `auditoriums / theaters` is the most legible "how wide is this" number on
    the page: Spider-Man runs 5.3 screens per complex, La Muerte De Robin Hood
    1.1 across nearly as many complexes.
    """
    return db.conn.execute(
        f"""
        SELECT m.id AS movie_id, m.title, m.rating, m.duration_min, m.genre,
               m.poster_url, m.release_date, m.distributor,
               COUNT(*)                     AS screenings,
               COUNT(DISTINCT s.theater_id) AS theaters,
               {_AUDITORIUMS}               AS auditoriums,
               SUM(CASE WHEN {IS_PREMIUM_SQL} THEN 1 ELSE 0 END) AS premium,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.show_date = ?
        GROUP BY m.id
        ORDER BY screenings DESC, m.title ASC
        """,
        (chain, show_date),
    ).fetchall()


def movie_screen_type(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
    """Per-film format mix, using the same experience-wins rule as the
    site-wide panel so the two reconcile."""
    return db.conn.execute(
        f"""
        SELECT s.movie_id,
               CASE WHEN s.experience IS NULL THEN s.format ELSE s.experience END AS key,
               COUNT(*) AS count
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.show_date = ?
        GROUP BY s.movie_id, key
        ORDER BY s.movie_id, count DESC, key
        """,
        (chain, show_date),
    ).fetchall()


def movie_language(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
    return db.conn.execute(
        f"""
        SELECT s.movie_id, s.language AS key, COUNT(*) AS count
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.show_date = ?
        GROUP BY s.movie_id, s.language
        ORDER BY s.movie_id, count DESC, key
        """,
        (chain, show_date),
    ).fetchall()


def movie_week_over_week(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
    """Today and the same weekday a week ago, in one pass over two dates.

    Same weekday rather than a rolling mean: billboard rotations land on
    Thursdays, so a 7-day average blends the weeks either side of one and
    reports a swing that is really just the calendar.
    """
    prev = "date(?, '-7 days')"
    return db.conn.execute(
        f"""
        SELECT s.movie_id,
               SUM(CASE WHEN s.show_date = ? THEN 1 ELSE 0 END)        AS screenings,
               SUM(CASE WHEN s.show_date = {prev} THEN 1 ELSE 0 END)   AS prev_screenings,
               COUNT(DISTINCT CASE WHEN s.show_date = ? THEN s.theater_id END)
                                                                       AS theaters,
               COUNT(DISTINCT CASE WHEN s.show_date = {prev} THEN s.theater_id END)
                                                                       AS prev_theaters
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.show_date IN (?, {prev})
        GROUP BY s.movie_id
        """,
        # SELECT-list placeholders (4x show_date) come before _FILMS_ONLY's
        # chain in text order; keep the tuple in text order or SQLite binds
        # `chain` into the first CASE and every count returns 0.
        (show_date, show_date, show_date, show_date, chain, show_date, show_date),
    ).fetchall()


def movie_debuts(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
    """First observed show_date per film currently playing, plus the earliest
    date in the whole table.

    That floor is what stops the "new this week" rule collapsing. Films already
    running when scraping began have a first observed date equal to the floor,
    which would otherwise read as a debut. `release_date` supersedes this when
    present; this is the fallback.
    """
    return db.conn.execute(
        f"""
        SELECT s.movie_id,
               MIN(s.show_date) AS debut_date,
               (SELECT MIN(x.show_date) FROM showtimes x
                  JOIN movies xm ON xm.id = x.movie_id
                 WHERE xm.chain = ?) AS data_floor
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.movie_id IN (SELECT movie_id FROM showtimes WHERE show_date = ?)
        GROUP BY s.movie_id
        """,
        (chain, chain, show_date),
    ).fetchall()


def departed_movies(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> list[sqlite3.Row]:
    """Films that played a week ago and play nothing today.

    `last_show_date` matters: a film can stop days before the comparison date,
    and saying it "left on the 7th" when it last played on the 5th is wrong.
    """
    return db.conn.execute(
        f"""
        SELECT m.id AS movie_id, m.title, m.poster_url,
               COUNT(*)                     AS prev_screenings,
               COUNT(DISTINCT s.theater_id) AS prev_theaters,
               (SELECT MAX(x.show_date) FROM showtimes x
                 WHERE x.movie_id = m.id AND x.show_date <= ?) AS last_show_date
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.show_date = date(?, '-7 days')
          AND NOT EXISTS (SELECT 1 FROM showtimes y
                           WHERE y.movie_id = s.movie_id AND y.show_date = ?)
        GROUP BY m.id
        ORDER BY prev_screenings DESC, m.title
        """,
        # last_show_date subquery in SELECT has one ? before _FILMS_ONLY;
        # keep the tuple in text order to bind correctly.
        (show_date, chain, show_date, show_date),
    ).fetchall()


def movie_series(
    db: Database, *, show_date: str, window_days: int, chain: str = DASHBOARD_CHAIN
) -> list[sqlite3.Row]:
    """Daily screenings per film for the sparklines. Ragged -- a film that
    opened yesterday has two points -- so `build.align_series` densifies it."""
    return db.conn.execute(
        f"""
        SELECT s.movie_id, s.show_date, COUNT(*) AS count
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.show_date <= ?
          AND s.show_date >= date(?, '-' || ? || ' days')
          AND s.movie_id IN (SELECT movie_id FROM showtimes WHERE show_date = ?)
        GROUP BY s.movie_id, s.show_date
        """,
        (chain, show_date, show_date, window_days, show_date),
    ).fetchall()


def coming_soon(
    db: Database, *, show_date: str, horizon_days: int, chain: str = DASHBOARD_CHAIN
) -> list[sqlite3.Row]:
    """Films with no showtime yet but a dated one ahead.

    Metrics are debut-day, not lifetime: PAW Patrol reaches 422 distinct
    complexes across its whole pre-sale run but opens in 393, and mixing the
    two overstates every title.
    """
    return db.conn.execute(
        f"""
        WITH debut AS (
            SELECT s.movie_id, MIN(s.show_date) AS debut_date
            FROM showtimes s
            {_FILMS_ONLY}
            GROUP BY s.movie_id
            HAVING MIN(s.show_date) > ?
        )
        SELECT m.id AS movie_id, m.title, m.rating, m.duration_min, m.genre,
               m.poster_url, m.distributor, d.debut_date,
               COUNT(*)                     AS debut_screenings,
               COUNT(DISTINCT s.theater_id) AS debut_theaters
        FROM debut d
        JOIN movies m    ON m.id = d.movie_id
        JOIN showtimes s ON s.movie_id = d.movie_id AND s.show_date = d.debut_date
        WHERE d.debut_date <= date(?, '+' || ? || ' days')
        GROUP BY d.movie_id
        ORDER BY d.debut_date, debut_screenings DESC
        """,
        (chain, show_date, show_date, horizon_days),
    ).fetchall()


def forward_billboard_depth(
    db: Database, *, show_date: str, horizon_days: int, chain: str = DASHBOARD_CHAIN
) -> list[sqlite3.Row]:
    """Films and screenings per future date.

    The forward billboard is only about a week deep; past that the rows are
    advance sales for one-off events, and the film count falls off a cliff.
    Publishing that boundary lets the page label its own limits.
    """
    return db.conn.execute(
        f"""
        SELECT s.show_date, COUNT(DISTINCT s.movie_id) AS movies, COUNT(*) AS screenings
        FROM showtimes s
        {_FILMS_ONLY}
        WHERE s.show_date > ? AND s.show_date <= date(?, '+' || ? || ' days')
        GROUP BY s.show_date
        ORDER BY s.show_date
        """,
        (chain, show_date, show_date, horizon_days),
    ).fetchall()


def latest_run(db: Database, *, chain: str = DASHBOARD_CHAIN) -> sqlite3.Row | None:
    """The most recent run *for this chain*.

    Without the filter the footer would credit the page to whichever chain
    scraped last, and the Cinemex cron is scheduled after the Cinepolis one.
    """
    return db.conn.execute(
        "SELECT id, started_at, finished_at, status FROM scrape_runs "
        "WHERE chain = ? ORDER BY id DESC LIMIT 1",
        (chain,),
    ).fetchone()


def last_scraped_at(db: Database, *, show_date: str, chain: str = DASHBOARD_CHAIN) -> str | None:
    row = db.conn.execute(
        """
        SELECT MAX(s.scraped_at)
          FROM showtimes s
          JOIN movies m ON m.id = s.movie_id AND m.chain = ?
         WHERE s.show_date = ?
        """,
        (chain, show_date),
    ).fetchone()
    return row[0] if row else None
