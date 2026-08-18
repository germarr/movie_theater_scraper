/**
 * Reduced-view queries against the Postgres mirror.
 *
 * These power the historical SSR pages (/day/[date],
 * /cinemex/day/[date]). The static landings do NOT use this file --
 * they read the pre-built snapshot JSON via lib/snapshot.ts.
 *
 * The view is deliberately reduced: headline totals + top movies +
 * state/theater tables + language breakdown. No baselines, no
 * sparklines, no rotation / coming-soon / departed. Those are "as of
 * now" and stop being meaningful once the date is not today; see
 * ADR-0001.
 */
import type { Chain } from './types.ts';
import { sql } from './db.ts';

// Mirror of theater_scraper/dashboard/chain_config.py. If the two ever
// drift, the Cinépolis historical page will count menu-tematico rows
// the batch snapshot filters out.
const NON_FILM_PREFIXES: Record<Chain, string[]> = {
  cinepolis: ['menu-tematico-', 'acreditaciones-'],
  cinemex: [],
};

export interface ReducedSnapshot {
  chain: Chain;
  show_date: string;
  headline: {
    screenings: number;
    movies: number;
    theaters: number;
    auditoriums: number;
  };
  films: Array<{
    movie_id: number;
    title: string;
    rating: string | null;
    duration_min: number | null;
    genres: string[];
    poster_url: string | null;
    release_date: string | null;
    screenings: number;
    theaters: number;
    auditoriums: number;
    pct: number;
  }>;
  states: Array<{
    state: string;
    theaters: number;
    screenings: number;
    pct: number;
  }>;
  theaters: Array<{
    name: string;
    city: string;
    state: string;
    auditoriums: number;
    screenings: number;
    movies: number;
  }>;
  language_breakdown: Array<{ key: string; count: number; pct: number }>;
}

/**
 * Compose the non-film-prefix filter as a sql fragment. Empty array
 * means "no filter" and returns an empty fragment that appends nothing.
 */
function notFilmFragment(chain: Chain, s: ReturnType<typeof sql>) {
  const prefixes = NON_FILM_PREFIXES[chain];
  if (prefixes.length === 0) return s``;
  // Build "AND m.external_id NOT LIKE 'p1%' AND ...".
  const patterns = prefixes.map((p) => `${p}%`);
  return patterns.reduce(
    (acc, pat) => s`${acc} AND m.external_id NOT LIKE ${pat}`,
    s``,
  );
}

/**
 * All dates for which this chain has any showtime, oldest first, as
 * `YYYY-MM-DD` strings. Powers the calendar picker: every returned
 * date is a clickable cell; every date not in this list is greyed.
 *
 * Currently ~2 months of data, so the whole list is a few dozen rows.
 * When the archive grows, consider adding a min/max window to the
 * signature to bound render size.
 */
export async function availableDates(chain: Chain): Promise<string[]> {
  const s = sql();
  const nf = notFilmFragment(chain, s);
  const rows = await s<Array<{ d: string }>>`
    SELECT DISTINCT s.show_date::text AS d
      FROM showtimes s
      JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
     WHERE s.show_date <= CURRENT_DATE
     ORDER BY d`;
  return rows.map((r) => r.d);
}

export async function reducedSnapshot(
  chain: Chain,
  showDate: string,
): Promise<ReducedSnapshot> {
  const s = sql();
  const nf = notFilmFragment(chain, s);

  const [headline] = await s<
    Array<{ movies: number; screenings: number; theaters: number; auditoriums: number }>
  >`
    SELECT
      COUNT(DISTINCT s.movie_id)::int   AS movies,
      COUNT(*)::int                     AS screenings,
      COUNT(DISTINCT s.theater_id)::int AS theaters,
      COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))::int AS auditoriums
    FROM showtimes s
    JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
    WHERE s.show_date = ${showDate}::date`;

  type FilmRow = {
    movie_id: number; title: string; rating: string | null;
    duration_min: number | null; genre_raw: string | null;
    poster_url: string | null; release_date: string | null;
    screenings: number; theaters: number; auditoriums: number; pct: number;
  };
  const films = await s<FilmRow[]>`
    SELECT
      m.id::int AS movie_id, m.title, m.rating, m.duration_min::int,
      COALESCE(m.genre, '') AS genre_raw,
      m.poster_url, m.release_date::text AS release_date,
      COUNT(*)::int                       AS screenings,
      COUNT(DISTINCT s.theater_id)::int   AS theaters,
      COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))::int AS auditoriums,
      ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
    FROM showtimes s
    JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
    WHERE s.show_date = ${showDate}::date
    GROUP BY m.id
    ORDER BY screenings DESC, m.title ASC
    LIMIT 50`;

  const states = await s<ReducedSnapshot['states']>`
    SELECT
      t.state,
      COUNT(DISTINCT t.id)::int AS theaters,
      COUNT(*)::int             AS screenings,
      ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
    FROM showtimes s
    JOIN movies   m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
    JOIN theaters t ON t.id = s.theater_id
    WHERE s.show_date = ${showDate}::date AND t.state IS NOT NULL
    GROUP BY t.state
    ORDER BY screenings DESC, t.state ASC
    LIMIT 10`;

  const theaters = await s<ReducedSnapshot['theaters']>`
    SELECT
      t.name, t.city, t.state,
      COUNT(DISTINCT s.screen)::int   AS auditoriums,
      COUNT(*)::int                   AS screenings,
      COUNT(DISTINCT s.movie_id)::int AS movies
    FROM showtimes s
    JOIN movies   m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
    JOIN theaters t ON t.id = s.theater_id
    WHERE s.show_date = ${showDate}::date
    GROUP BY t.id, t.name, t.city, t.state
    ORDER BY auditoriums DESC, screenings DESC, t.name ASC
    LIMIT 10`;

  const lang = await s<ReducedSnapshot['language_breakdown']>`
    SELECT
      s.language AS key,
      COUNT(*)::int AS count,
      ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
    FROM showtimes s
    JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
    WHERE s.show_date = ${showDate}::date
    GROUP BY s.language
    ORDER BY count DESC`;

  return {
    chain,
    show_date: showDate,
    headline: headline ?? { movies: 0, screenings: 0, theaters: 0, auditoriums: 0 },
    films: films.map((f) => ({
      movie_id: f.movie_id,
      title: f.title,
      rating: f.rating,
      duration_min: f.duration_min,
      genres: f.genre_raw
        ? f.genre_raw.split(',').map((g) => g.trim()).filter(Boolean)
        : [],
      poster_url: f.poster_url,
      release_date: f.release_date,
      screenings: f.screenings,
      theaters: f.theaters,
      auditoriums: f.auditoriums,
      pct: f.pct,
    })),
    states,
    theaters,
    language_breakdown: lang,
  };
}
