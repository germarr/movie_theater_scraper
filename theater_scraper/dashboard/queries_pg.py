"""Read-only aggregate queries against the Postgres mirror.

Sibling to `queries.py` (SQLite). The two exist because the Pi still
builds snapshots from local SQLite for its own FastAPI while the new VM
reads Postgres directly -- see ADR-0001. The public function names,
kwargs and return shapes match `queries.py` exactly so `build.py` can be
data-source-agnostic: `source.headline(conn, show_date=..., chain=...)`
does the right thing regardless of which module is bound to `source`.

Two things to know if you're editing:

1. Every function takes `chain` as a bound parameter. Non-film prefixes
   and the VIP predicate come from `chain_config`. Chain scopes the
   whole page: a showtime's movie belongs to exactly one chain, so
   filtering `movies` transitively constrains every screening-level
   aggregate.

2. The SQL is Postgres-flavour, not SQLite. Notable translations:
   `date(?, '-N days')` -> `?::date - N`,
   `strftime('%w', d)` -> `extract(dow from d)::int`,
   `date(?, '+N days')` -> `?::date + N`.
   `COUNT(*) OVER ()` and `COUNT(DISTINCT ...)` work identically.
"""
from __future__ import annotations
from typing import Any

from .chain_config import ChainDashboardConfig, get_chain_config

_AUDITORIUMS = (
    "COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))::int"
)

# Sala Junior is a children's hall at a lower price, not an upsell.
# Every other non-null experience is one. Cinepolis-shape rule; Cinemex
# does not populate `experience` at all yet, so the predicate is inert
# there but still safe to include.
IS_PREMIUM_SQL = "(s.experience IS NOT NULL AND s.experience <> 'SJ')"


def _films_only_join(cfg: ChainDashboardConfig) -> tuple[str, list[Any]]:
    """Build the JOIN clause + the extra parameter values for one chain.

    Everything binds. Non-film prefixes are compile-time constants but
    contain literal ``%`` characters, which psycopg would try to parse as
    placeholders if inlined -- so the patterns come through the params
    tuple instead. Chain is also a bound value so the SQL text is
    invariant across chains.
    """
    clause = "JOIN movies m ON m.id = s.movie_id AND m.chain = %s"
    params: list[Any] = [cfg.chain]
    for prefix in cfg.non_film_prefixes:
        clause += " AND m.external_id NOT LIKE %s"
        params.append(f"{prefix}%")
    return clause, params


def _is_vip_sql(cfg: ChainDashboardConfig) -> str:
    """SQL expression usable in SELECT/WHERE. `false` when the chain has
    no VIP-brand concept mapped -- keeps the SELECT shape stable across
    chains.

    The chain_config predicate uses literal `%` inside LIKE patterns
    (shape shared with the SQLite adapter); psycopg would parse those as
    placeholder markers, so we escape them to `%%` before returning.
    """
    return (cfg.is_vip_sql or "false").replace("%", "%%")


def _fetch_one(conn, sql: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
    from psycopg.rows import dict_row  # lazy import to keep tests without psycopg happy
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def _fetch_all(conn, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    from psycopg.rows import dict_row
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def headline(conn, *, show_date: str, chain: str) -> dict[str, Any]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT COUNT(DISTINCT s.movie_id)::int   AS movies,
               COUNT(*)::int                     AS screenings,
               COUNT(DISTINCT s.theater_id)::int AS theaters,
               {_AUDITORIUMS}                    AS auditoriums
          FROM showtimes s
          {join}
         WHERE s.show_date = %s::date
    """
    return _fetch_one(conn, sql, (*params, show_date))


def by_state(conn, *, show_date: str, chain: str) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT t.state                AS state,
               COUNT(*)::int          AS screenings,
               COUNT(DISTINCT t.id)::int AS theaters,
               ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
          FROM showtimes s
          {join}
          JOIN theaters t ON t.id = s.theater_id
         WHERE s.show_date = %s::date AND t.state IS NOT NULL
         GROUP BY t.state
         ORDER BY screenings DESC, state ASC
    """
    return _fetch_all(conn, sql, (*params, show_date))


def unmapped_screenings(conn, *, show_date: str, chain: str) -> int:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT COUNT(*)::int AS n
          FROM showtimes s
          {join}
          JOIN theaters t ON t.id = s.theater_id
         WHERE s.show_date = %s::date AND t.state IS NULL
    """
    row = _fetch_one(conn, sql, (*params, show_date))
    return int(row["n"]) if row else 0


def by_theater(
    conn, *, show_date: str, chain: str, limit: int = 10
) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    vip = _is_vip_sql(cfg)
    sql = f"""
        SELECT t.name, t.city, t.state,
               {vip}                       AS is_vip,
               COUNT(DISTINCT s.screen)::int AS auditoriums,
               COUNT(*)::int               AS screenings,
               COUNT(DISTINCT s.movie_id)::int AS movies
          FROM showtimes s
          {join}
          JOIN theaters t ON t.id = s.theater_id
         WHERE s.show_date = %s::date
         GROUP BY t.id, t.name, t.city, t.state, t.external_id
         ORDER BY auditoriums DESC, screenings DESC, t.name ASC
         LIMIT %s
    """
    return _fetch_all(conn, sql, (*params, show_date, limit))


def by_screen_type(conn, *, show_date: str, chain: str) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT CASE WHEN s.experience IS NULL THEN s.format ELSE s.experience END AS key,
               COUNT(*)::int AS count,
               ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
          FROM showtimes s
          {join}
         WHERE s.show_date = %s::date
         GROUP BY key
         ORDER BY count DESC, key ASC
    """
    return _fetch_all(conn, sql, (*params, show_date))


def by_language(conn, *, show_date: str, chain: str) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT s.language AS key,
               COUNT(*)::int AS count,
               ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
          FROM showtimes s
          {join}
         WHERE s.show_date = %s::date
         GROUP BY s.language
         ORDER BY count DESC, key ASC
    """
    return _fetch_all(conn, sql, (*params, show_date))


def by_complex_type(conn, *, show_date: str, chain: str) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    vip = _is_vip_sql(cfg)
    sql = f"""
        SELECT CASE WHEN {vip} THEN 'vip' ELSE 'regular' END AS key,
               COUNT(*)::int         AS count,
               COUNT(DISTINCT t.id)::int AS theaters,
               ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
          FROM showtimes s
          {join}
          JOIN theaters t ON t.id = s.theater_id
         WHERE s.show_date = %s::date
         GROUP BY key
         ORDER BY count DESC
    """
    return _fetch_all(conn, sql, (*params, show_date))


def genre_source(conn, *, show_date: str, chain: str) -> list[dict[str, Any]]:
    """One row per film with its raw comma-joined genre string. Postgres
    has string_to_array but keeping the split in Python matches queries.py
    so `build.split_genres` stays the single implementation."""
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT m.id AS movie_id, m.title, m.genre, COUNT(*)::int AS count
          FROM showtimes s
          {join}
         WHERE s.show_date = %s::date
         GROUP BY m.id, m.title, m.genre
         ORDER BY count DESC
    """
    return _fetch_all(conn, sql, (*params, show_date))


def history(
    conn, *, show_date: str, chain: str, window_days: int
) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT s.show_date::text                 AS show_date,
               extract(dow from s.show_date)::int AS dow,
               COUNT(*)::int                     AS screenings,
               COUNT(DISTINCT s.movie_id)::int   AS movies,
               COUNT(DISTINCT s.theater_id)::int AS theaters,
               {_AUDITORIUMS}                    AS auditoriums,
               MAX(s.scraped_at)::text           AS last_scraped_at
          FROM showtimes s
          {join}
         WHERE s.show_date <= %s::date AND s.show_date >= %s::date - %s::int
         GROUP BY s.show_date
         ORDER BY s.show_date
    """
    return _fetch_all(conn, sql, (*params, show_date, show_date, window_days))


def by_movie(conn, *, show_date: str, chain: str) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT m.id AS movie_id, m.title, m.rating, m.duration_min, m.genre,
               m.poster_url, m.release_date::text AS release_date, m.distributor,
               COUNT(*)::int                      AS screenings,
               COUNT(DISTINCT s.theater_id)::int  AS theaters,
               {_AUDITORIUMS}                     AS auditoriums,
               SUM(CASE WHEN {IS_PREMIUM_SQL} THEN 1 ELSE 0 END)::int AS premium,
               ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
          FROM showtimes s
          {join}
         WHERE s.show_date = %s::date
         GROUP BY m.id, m.title, m.rating, m.duration_min, m.genre,
                  m.poster_url, m.release_date, m.distributor
         ORDER BY screenings DESC, m.title ASC
    """
    return _fetch_all(conn, sql, (*params, show_date))


def movie_screen_type(
    conn, *, show_date: str, chain: str
) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT s.movie_id,
               CASE WHEN s.experience IS NULL THEN s.format ELSE s.experience END AS key,
               COUNT(*)::int AS count
          FROM showtimes s
          {join}
         WHERE s.show_date = %s::date
         GROUP BY s.movie_id, key
         ORDER BY s.movie_id, count DESC, key
    """
    return _fetch_all(conn, sql, (*params, show_date))


def movie_language(conn, *, show_date: str, chain: str) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT s.movie_id, s.language AS key, COUNT(*)::int AS count
          FROM showtimes s
          {join}
         WHERE s.show_date = %s::date
         GROUP BY s.movie_id, s.language
         ORDER BY s.movie_id, count DESC, key
    """
    return _fetch_all(conn, sql, (*params, show_date))


def movie_week_over_week(
    conn, *, show_date: str, chain: str
) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT s.movie_id,
               SUM(CASE WHEN s.show_date = %s::date THEN 1 ELSE 0 END)::int         AS screenings,
               SUM(CASE WHEN s.show_date = %s::date - 7 THEN 1 ELSE 0 END)::int     AS prev_screenings,
               COUNT(DISTINCT CASE WHEN s.show_date = %s::date THEN s.theater_id END)::int
                                                                                    AS theaters,
               COUNT(DISTINCT CASE WHEN s.show_date = %s::date - 7 THEN s.theater_id END)::int
                                                                                    AS prev_theaters
          FROM showtimes s
          {join}
         WHERE s.show_date IN (%s::date, %s::date - 7)
         GROUP BY s.movie_id
    """
    # SELECT-list %s placeholders (4x show_date) come before _films_only_join's
    # chain+prefix params in text order. Keep the tuple in text order or
    # psycopg binds chain into the first CASE WHEN and every count returns 0.
    return _fetch_all(
        conn,
        sql,
        (show_date, show_date, show_date, show_date,
         *params, show_date, show_date),
    )


def movie_debuts(conn, *, show_date: str, chain: str) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    # `data_floor` is the earliest observed show_date for the whole chain
    # (across all films). Films whose first observation equals that floor
    # were already running when scraping started -- must not be called new.
    sql = f"""
        SELECT s.movie_id,
               MIN(s.show_date)::text AS debut_date,
               (SELECT MIN(x.show_date)::text FROM showtimes x
                  JOIN movies xm ON xm.id = x.movie_id
                 WHERE xm.chain = %s) AS data_floor
          FROM showtimes s
          {join}
         WHERE s.movie_id IN (SELECT movie_id FROM showtimes WHERE show_date = %s::date)
         GROUP BY s.movie_id
    """
    return _fetch_all(conn, sql, (chain, *params, show_date))


def departed_movies(
    conn, *, show_date: str, chain: str
) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT m.id AS movie_id, m.title, m.poster_url,
               COUNT(*)::int                     AS prev_screenings,
               COUNT(DISTINCT s.theater_id)::int AS prev_theaters,
               (SELECT MAX(x.show_date)::text FROM showtimes x
                 WHERE x.movie_id = m.id AND x.show_date <= %s::date) AS last_show_date
          FROM showtimes s
          {join}
         WHERE s.show_date = %s::date - 7
           AND NOT EXISTS (SELECT 1 FROM showtimes y
                            WHERE y.movie_id = s.movie_id AND y.show_date = %s::date)
         GROUP BY m.id, m.title, m.poster_url
         ORDER BY prev_screenings DESC, m.title
    """
    # last_show_date subquery in SELECT has one %s before _films_only_join;
    # keep the tuple in text order.
    return _fetch_all(conn, sql, (show_date, *params, show_date, show_date))


def movie_series(
    conn, *, show_date: str, chain: str, window_days: int
) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT s.movie_id, s.show_date::text AS show_date, COUNT(*)::int AS count
          FROM showtimes s
          {join}
         WHERE s.show_date <= %s::date
           AND s.show_date >= %s::date - %s::int
           AND s.movie_id IN (SELECT movie_id FROM showtimes WHERE show_date = %s::date)
         GROUP BY s.movie_id, s.show_date
    """
    return _fetch_all(
        conn, sql, (*params, show_date, show_date, window_days, show_date)
    )


def coming_soon(
    conn, *, show_date: str, chain: str, horizon_days: int
) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        WITH debut AS (
            SELECT s.movie_id, MIN(s.show_date) AS debut_date
              FROM showtimes s
              {join}
             GROUP BY s.movie_id
             HAVING MIN(s.show_date) > %s::date
        )
        SELECT m.id AS movie_id, m.title, m.rating, m.duration_min, m.genre,
               m.poster_url, m.distributor, d.debut_date::text AS debut_date,
               COUNT(*)::int                     AS debut_screenings,
               COUNT(DISTINCT s.theater_id)::int AS debut_theaters
          FROM debut d
          JOIN movies m    ON m.id = d.movie_id
          JOIN showtimes s ON s.movie_id = d.movie_id AND s.show_date = d.debut_date
         WHERE d.debut_date <= %s::date + %s::int
         GROUP BY d.movie_id, m.id, m.title, m.rating, m.duration_min, m.genre,
                  m.poster_url, m.distributor, d.debut_date
         ORDER BY d.debut_date, debut_screenings DESC
    """
    return _fetch_all(
        conn, sql, (*params, show_date, show_date, horizon_days)
    )


def forward_billboard_depth(
    conn, *, show_date: str, chain: str, horizon_days: int
) -> list[dict[str, Any]]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    sql = f"""
        SELECT s.show_date::text AS show_date,
               COUNT(DISTINCT s.movie_id)::int AS movies,
               COUNT(*)::int AS screenings
          FROM showtimes s
          {join}
         WHERE s.show_date > %s::date AND s.show_date <= %s::date + %s::int
         GROUP BY s.show_date
         ORDER BY s.show_date
    """
    return _fetch_all(
        conn, sql, (*params, show_date, show_date, horizon_days)
    )


def latest_run(conn, *, chain: str) -> dict[str, Any] | None:
    sql = """
        SELECT id, started_at::text AS started_at,
               finished_at::text AS finished_at, status
          FROM scrape_runs
         WHERE chain = %s
         ORDER BY id DESC
         LIMIT 1
    """
    return _fetch_one(conn, sql, (chain,))


def last_scraped_at(conn, *, show_date: str, chain: str) -> str | None:
    sql = """
        SELECT MAX(s.scraped_at)::text AS last_scraped_at
          FROM showtimes s
          JOIN movies m ON m.id = s.movie_id AND m.chain = %s
         WHERE s.show_date = %s::date
    """
    row = _fetch_one(conn, sql, (chain, show_date))
    return row["last_scraped_at"] if row else None
