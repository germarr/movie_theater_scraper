/**
 * Reduced-view queries against the Postgres mirror.
 *
 * These power the historical day pages (/day/[date], /cinemex/day/[date]),
 * which are prerendered at build time.
 *
 * The view is deliberately reduced: headline totals + top movies +
 * state/theater tables + language breakdown. No baselines, no sparklines, no
 * rotation / coming-soon / departed. Those are "as of now" and stop being
 * meaningful once the date is not today; see ADR-0001.
 *
 * **Batched by design.** Every query groups by `show_date` and returns all
 * days at once, rather than taking one date as a parameter. That is what makes
 * prerendering the whole archive affordable: cost is ~5 statements per publish
 * regardless of how many days exist, instead of 5 per page. Per-day top-N cuts
 * use ROW_NUMBER over a show_date partition; the percentage windows partition
 * the same way, so each day's percentages still total 100 within that day.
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

/** Per-day cut sizes, matching the previous per-page LIMITs exactly. */
const TOP_FILMS = 50;
const TOP_STATES = 10;
const TOP_THEATERS = 10;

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

/** Group rows by their `show_date` field, preserving row order within a day. */
function byDay<T extends { show_date: string }>(rows: T[]): Map<string, T[]> {
  const out = new Map<string, T[]>();
  for (const r of rows) {
    const bucket = out.get(r.show_date);
    if (bucket) bucket.push(r);
    else out.set(r.show_date, [r]);
  }
  return out;
}

/**
 * Build the reduced snapshot for every day in `days`, in five statements.
 *
 * Returns a Map keyed by `YYYY-MM-DD`. Days in `days` with no rows still get
 * an entry, with zeroed headline and empty tables -- a prerendered page that
 * says "nothing here" is better than a 404 for a date the picker offered.
 */
export async function reducedSnapshots(
  chain: Chain,
  days: string[],
): Promise<Map<string, ReducedSnapshot>> {
  const out = new Map<string, ReducedSnapshot>();
  if (days.length === 0) return out;

  const s = sql();
  const nf = notFilmFragment(chain, s);
  const dayList = s`${days}::date[]`;

  type HeadRow = {
    show_date: string; movies: number; screenings: number;
    theaters: number; auditoriums: number;
  };
  type FilmRow = {
    show_date: string; movie_id: number; title: string; rating: string | null;
    duration_min: number | null; genre_raw: string | null;
    poster_url: string | null; release_date: string | null;
    screenings: number; theaters: number; auditoriums: number; pct: number;
  };
  // `rn` is the ranking column the per-day top-N cut is made on. It rides
  // along in the row and must be stripped before the row reaches a component.
  type StateRow = ReducedSnapshot['states'][number] & { show_date: string; rn: string };
  type TheaterRow = ReducedSnapshot['theaters'][number] & { show_date: string; rn: string };
  type LangRow = ReducedSnapshot['language_breakdown'][number] & { show_date: string };

  const [heads, films, states, theaters, langs] = await Promise.all([
    s<HeadRow[]>`
      SELECT
        s.show_date::text                 AS show_date,
        COUNT(DISTINCT s.movie_id)::int   AS movies,
        COUNT(*)::int                     AS screenings,
        COUNT(DISTINCT s.theater_id)::int AS theaters,
        COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))::int AS auditoriums
      FROM showtimes s
      JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
      WHERE s.show_date = ANY(${dayList})
      GROUP BY s.show_date`,

    s<FilmRow[]>`
      SELECT * FROM (
        SELECT
          s.show_date::text AS show_date,
          m.id::int AS movie_id, m.title, m.rating, m.duration_min::int,
          COALESCE(m.genre, '') AS genre_raw,
          m.poster_url, m.release_date::text AS release_date,
          COUNT(*)::int                     AS screenings,
          COUNT(DISTINCT s.theater_id)::int AS theaters,
          COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))::int AS auditoriums,
          ROUND((100.0 * COUNT(*)
                 / SUM(COUNT(*)) OVER (PARTITION BY s.show_date))::numeric, 2)::float8 AS pct,
          ROW_NUMBER() OVER (PARTITION BY s.show_date
                             ORDER BY COUNT(*) DESC, m.title ASC) AS rn
        FROM showtimes s
        JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
        WHERE s.show_date = ANY(${dayList})
        GROUP BY s.show_date, m.id
      ) ranked
      WHERE rn <= ${TOP_FILMS}
      ORDER BY show_date, rn`,

    s<StateRow[]>`
      SELECT * FROM (
        SELECT
          s.show_date::text AS show_date,
          t.state,
          COUNT(DISTINCT t.id)::int AS theaters,
          COUNT(*)::int             AS screenings,
          ROUND((100.0 * COUNT(*)
                 / SUM(COUNT(*)) OVER (PARTITION BY s.show_date))::numeric, 2)::float8 AS pct,
          ROW_NUMBER() OVER (PARTITION BY s.show_date
                             ORDER BY COUNT(*) DESC, t.state ASC) AS rn
        FROM showtimes s
        JOIN movies   m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ANY(${dayList}) AND t.state IS NOT NULL
        GROUP BY s.show_date, t.state
      ) ranked
      WHERE rn <= ${TOP_STATES}
      ORDER BY show_date, rn`,

    s<TheaterRow[]>`
      SELECT * FROM (
        SELECT
          s.show_date::text AS show_date,
          t.name, t.city, t.state,
          COUNT(DISTINCT s.screen)::int   AS auditoriums,
          COUNT(*)::int                   AS screenings,
          COUNT(DISTINCT s.movie_id)::int AS movies,
          ROW_NUMBER() OVER (PARTITION BY s.show_date
                             ORDER BY COUNT(DISTINCT s.screen) DESC,
                                      COUNT(*) DESC, t.name ASC) AS rn
        FROM showtimes s
        JOIN movies   m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ANY(${dayList})
        GROUP BY s.show_date, t.id, t.name, t.city, t.state
      ) ranked
      WHERE rn <= ${TOP_THEATERS}
      ORDER BY show_date, rn`,

    s<LangRow[]>`
      SELECT
        s.show_date::text AS show_date,
        s.language AS key,
        COUNT(*)::int AS count,
        ROUND((100.0 * COUNT(*)
               / SUM(COUNT(*)) OVER (PARTITION BY s.show_date))::numeric, 2)::float8 AS pct
      FROM showtimes s
      JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
      WHERE s.show_date = ANY(${dayList})
      GROUP BY s.show_date, s.language
      ORDER BY show_date, count DESC`,
  ]);

  const headByDay = new Map(heads.map((h) => [h.show_date, h]));
  const filmsByDay = byDay(films);
  const statesByDay = byDay(states);
  const theatersByDay = byDay(theaters);
  const langsByDay = byDay(langs);

  for (const day of days) {
    const head = headByDay.get(day);
    out.set(day, {
      chain,
      show_date: day,
      headline: {
        movies: head?.movies ?? 0,
        screenings: head?.screenings ?? 0,
        theaters: head?.theaters ?? 0,
        auditoriums: head?.auditoriums ?? 0,
      },
      films: (filmsByDay.get(day) ?? []).map((f) => ({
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
      states: (statesByDay.get(day) ?? []).map(
        ({ show_date: _d, rn: _rn, ...r }) => r,
      ),
      theaters: (theatersByDay.get(day) ?? []).map(
        ({ show_date: _d, rn: _rn, ...r }) => r,
      ),
      language_breakdown: (langsByDay.get(day) ?? []).map(
        ({ show_date: _d, ...r }) => r,
      ),
    });
  }

  return out;
}

/**
 * Single-day convenience, implemented on the batched path so there is only one
 * copy of this SQL to keep correct. Used by tests and the diff harness; the
 * build itself always goes through `reducedSnapshots`.
 */
export async function reducedSnapshot(
  chain: Chain,
  showDate: string,
): Promise<ReducedSnapshot> {
  const map = await reducedSnapshots(chain, [showDate]);
  return map.get(showDate)!;
}
