/**
 * Read-only aggregate queries against the Postgres mirror.
 *
 * Port of theater_scraper/dashboard/queries_pg.py. Function names, arguments
 * and returned field names match it exactly, because build.ts is a port of
 * build.py and the two are diffed against each other during the cutover.
 *
 * Two things to know if you're editing:
 *
 * 1. Every function takes `chain`. Non-film prefixes and the VIP predicate
 *    come from chain-config. Chain scopes the whole page: a showtime's movie
 *    belongs to exactly one chain, so filtering `movies` transitively
 *    constrains every screening-level aggregate.
 *
 * 2. Anything psycopg returned as a Python int must be cast `::int` here.
 *    Postgres `bigint` arrives as a *string* through postgres.js, so an
 *    uncast `m.id AS movie_id` would produce "1234" where the Python produced
 *    1234 -- identical on screen, different in JSON, and a silent key mismatch
 *    anywhere the value is used as a lookup. Every id and count below is cast.
 *    (The `%` -> `%%` escaping queries_pg.py needs has no analogue: postgres.js
 *    does not use %-style placeholders.)
 */
import type { Chain } from '../types.ts';
import { sql } from '../db.ts';
import { getChainConfig, type ChainDashboardConfig } from './chain-config.ts';

type Sql = ReturnType<typeof sql>;

const AUDITORIUMS = "COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))::int";

/**
 * Sala Junior is a children's hall at a lower price, not an upsell. Every
 * other non-null experience is one. Cinépolis-shape rule; Cinemex does not
 * populate `experience` at all yet, so the predicate is inert there but still
 * safe to include.
 */
const IS_PREMIUM_SQL = "(s.experience IS NOT NULL AND s.experience <> 'SJ')";

/**
 * The films-only JOIN for one chain, as a bound fragment.
 *
 * Non-film prefixes are compile-time constants but still bind as parameters,
 * so the SQL text is invariant across chains.
 */
function filmsOnlyJoin(cfg: ChainDashboardConfig, s: Sql) {
  return cfg.nonFilmPrefixes.reduce(
    (acc, prefix) => s`${acc} AND m.external_id NOT LIKE ${`${prefix}%`}`,
    s`JOIN movies m ON m.id = s.movie_id AND m.chain = ${cfg.chain}`,
  );
}

/**
 * SQL expression usable in SELECT/WHERE. `false` when the chain has no
 * VIP-brand concept mapped, which keeps the SELECT shape stable across chains.
 */
function isVip(cfg: ChainDashboardConfig, s: Sql) {
  return s.unsafe(cfg.isVipSql ?? 'false');
}

export interface HeadlineRow {
  movies: number;
  screenings: number;
  theaters: number;
  auditoriums: number;
}

export async function headline(chain: Chain, showDate: string): Promise<HeadlineRow> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  const [row] = await s<HeadlineRow[]>`
    SELECT COUNT(DISTINCT s.movie_id)::int   AS movies,
           COUNT(*)::int                     AS screenings,
           COUNT(DISTINCT s.theater_id)::int AS theaters,
           ${s.unsafe(AUDITORIUMS)}          AS auditoriums
      FROM showtimes s
      ${join}
     WHERE s.show_date = ${showDate}::date`;
  return row;
}

export interface StateRow {
  state: string;
  screenings: number;
  theaters: number;
  pct: number;
}

export async function byState(chain: Chain, showDate: string): Promise<StateRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<StateRow[]>`
    SELECT t.state                   AS state,
           COUNT(*)::int             AS screenings,
           COUNT(DISTINCT t.id)::int AS theaters,
           ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
      FROM showtimes s
      ${join}
      JOIN theaters t ON t.id = s.theater_id
     WHERE s.show_date = ${showDate}::date AND t.state IS NOT NULL
     GROUP BY t.state
     ORDER BY screenings DESC, state ASC`;
}

export async function unmappedScreenings(chain: Chain, showDate: string): Promise<number> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  const [row] = await s<Array<{ n: number }>>`
    SELECT COUNT(*)::int AS n
      FROM showtimes s
      ${join}
      JOIN theaters t ON t.id = s.theater_id
     WHERE s.show_date = ${showDate}::date AND t.state IS NULL`;
  return row ? Number(row.n) : 0;
}

export interface TheaterRow {
  name: string;
  city: string;
  state: string;
  is_vip: boolean;
  auditoriums: number;
  screenings: number;
  movies: number;
}

export async function byTheater(
  chain: Chain,
  showDate: string,
  limit = 10,
): Promise<TheaterRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<TheaterRow[]>`
    SELECT t.name, t.city, t.state,
           ${isVip(cfg, s)}                 AS is_vip,
           COUNT(DISTINCT s.screen)::int    AS auditoriums,
           COUNT(*)::int                    AS screenings,
           COUNT(DISTINCT s.movie_id)::int  AS movies
      FROM showtimes s
      ${join}
      JOIN theaters t ON t.id = s.theater_id
     WHERE s.show_date = ${showDate}::date
     GROUP BY t.id, t.name, t.city, t.state, t.external_id
     ORDER BY auditoriums DESC, screenings DESC, t.name ASC
     LIMIT ${limit}`;
}

export interface KeyCountRow {
  key: string;
  count: number;
  pct: number;
}

export async function byScreenType(chain: Chain, showDate: string): Promise<KeyCountRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<KeyCountRow[]>`
    SELECT CASE WHEN s.experience IS NULL THEN s.format ELSE s.experience END AS key,
           COUNT(*)::int AS count,
           ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
      FROM showtimes s
      ${join}
     WHERE s.show_date = ${showDate}::date
     GROUP BY key
     ORDER BY count DESC, key ASC`;
}

export async function byLanguage(chain: Chain, showDate: string): Promise<KeyCountRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<KeyCountRow[]>`
    SELECT s.language AS key,
           COUNT(*)::int AS count,
           ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
      FROM showtimes s
      ${join}
     WHERE s.show_date = ${showDate}::date
     GROUP BY s.language
     ORDER BY count DESC, key ASC`;
}

export interface ComplexTypeRow extends KeyCountRow {
  theaters: number;
}

export async function byComplexType(
  chain: Chain,
  showDate: string,
): Promise<ComplexTypeRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<ComplexTypeRow[]>`
    SELECT CASE WHEN ${isVip(cfg, s)} THEN 'vip' ELSE 'regular' END AS key,
           COUNT(*)::int             AS count,
           COUNT(DISTINCT t.id)::int AS theaters,
           ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
      FROM showtimes s
      ${join}
      JOIN theaters t ON t.id = s.theater_id
     WHERE s.show_date = ${showDate}::date
     GROUP BY key
     ORDER BY count DESC`;
}

export interface GenreSourceRow {
  movie_id: number;
  title: string;
  genre: string | null;
  count: number;
}

/**
 * One row per film with its raw comma-joined genre string. Postgres has
 * string_to_array but keeping the split in code matches the Python so
 * `splitGenres` stays the single implementation.
 */
export async function genreSource(
  chain: Chain,
  showDate: string,
): Promise<GenreSourceRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<GenreSourceRow[]>`
    SELECT m.id::int AS movie_id, m.title, m.genre, COUNT(*)::int AS count
      FROM showtimes s
      ${join}
     WHERE s.show_date = ${showDate}::date
     GROUP BY m.id, m.title, m.genre
     ORDER BY count DESC`;
}

export interface HistoryRow {
  show_date: string;
  dow: number;
  screenings: number;
  movies: number;
  theaters: number;
  auditoriums: number;
  last_scraped_at: string | null;
}

export async function history(
  chain: Chain,
  showDate: string,
  windowDays: number,
): Promise<HistoryRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<HistoryRow[]>`
    SELECT s.show_date::text                  AS show_date,
           extract(dow from s.show_date)::int AS dow,
           COUNT(*)::int                      AS screenings,
           COUNT(DISTINCT s.movie_id)::int    AS movies,
           COUNT(DISTINCT s.theater_id)::int  AS theaters,
           ${s.unsafe(AUDITORIUMS)}           AS auditoriums,
           MAX(s.scraped_at)::text            AS last_scraped_at
      FROM showtimes s
      ${join}
     WHERE s.show_date <= ${showDate}::date
       AND s.show_date >= ${showDate}::date - ${windowDays}::int
     GROUP BY s.show_date
     ORDER BY s.show_date`;
}

export interface MovieRow {
  movie_id: number;
  title: string;
  rating: string | null;
  duration_min: number | null;
  genre: string | null;
  poster_url: string | null;
  release_date: string | null;
  distributor: string | null;
  screenings: number;
  theaters: number;
  auditoriums: number;
  premium: number;
  pct: number;
}

export async function byMovie(chain: Chain, showDate: string): Promise<MovieRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<MovieRow[]>`
    SELECT m.id::int AS movie_id, m.title, m.rating, m.duration_min, m.genre,
           m.poster_url, m.release_date::text AS release_date, m.distributor,
           COUNT(*)::int                     AS screenings,
           COUNT(DISTINCT s.theater_id)::int AS theaters,
           ${s.unsafe(AUDITORIUMS)}          AS auditoriums,
           SUM(CASE WHEN ${s.unsafe(IS_PREMIUM_SQL)} THEN 1 ELSE 0 END)::int AS premium,
           ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
      FROM showtimes s
      ${join}
     WHERE s.show_date = ${showDate}::date
     GROUP BY m.id, m.title, m.rating, m.duration_min, m.genre,
              m.poster_url, m.release_date, m.distributor
     ORDER BY screenings DESC, m.title ASC`;
}

export interface MovieKeyRow {
  movie_id: number;
  key: string;
  count: number;
}

export async function movieScreenType(
  chain: Chain,
  showDate: string,
): Promise<MovieKeyRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<MovieKeyRow[]>`
    SELECT s.movie_id::int AS movie_id,
           CASE WHEN s.experience IS NULL THEN s.format ELSE s.experience END AS key,
           COUNT(*)::int AS count
      FROM showtimes s
      ${join}
     WHERE s.show_date = ${showDate}::date
     GROUP BY s.movie_id, key
     ORDER BY s.movie_id, count DESC, key`;
}

export async function movieLanguage(
  chain: Chain,
  showDate: string,
): Promise<MovieKeyRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<MovieKeyRow[]>`
    SELECT s.movie_id::int AS movie_id, s.language AS key, COUNT(*)::int AS count
      FROM showtimes s
      ${join}
     WHERE s.show_date = ${showDate}::date
     GROUP BY s.movie_id, s.language
     ORDER BY s.movie_id, count DESC, key`;
}

export interface WowRow {
  movie_id: number;
  screenings: number;
  prev_screenings: number;
  theaters: number;
  prev_theaters: number;
}

export async function movieWeekOverWeek(
  chain: Chain,
  showDate: string,
): Promise<WowRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  // Unlike psycopg, postgres.js binds by position in the template rather than
  // by textual order of markers, so the ordering hazard queries_pg.py warns
  // about here does not apply.
  return await s<WowRow[]>`
    SELECT s.movie_id::int AS movie_id,
           SUM(CASE WHEN s.show_date = ${showDate}::date THEN 1 ELSE 0 END)::int     AS screenings,
           SUM(CASE WHEN s.show_date = ${showDate}::date - 7 THEN 1 ELSE 0 END)::int AS prev_screenings,
           COUNT(DISTINCT CASE WHEN s.show_date = ${showDate}::date THEN s.theater_id END)::int
                                                                                    AS theaters,
           COUNT(DISTINCT CASE WHEN s.show_date = ${showDate}::date - 7 THEN s.theater_id END)::int
                                                                                    AS prev_theaters
      FROM showtimes s
      ${join}
     WHERE s.show_date IN (${showDate}::date, ${showDate}::date - 7)
     GROUP BY s.movie_id`;
}

export interface DebutRow {
  movie_id: number;
  debut_date: string | null;
  data_floor: string | null;
}

/**
 * `data_floor` is the earliest observed show_date for the whole chain (across
 * all films). Films whose first observation equals that floor were already
 * running when scraping started -- they must not be called new.
 */
export async function movieDebuts(chain: Chain, showDate: string): Promise<DebutRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<DebutRow[]>`
    SELECT s.movie_id::int AS movie_id,
           MIN(s.show_date)::text AS debut_date,
           (SELECT MIN(x.show_date)::text FROM showtimes x
              JOIN movies xm ON xm.id = x.movie_id
             WHERE xm.chain = ${chain}) AS data_floor
      FROM showtimes s
      ${join}
     WHERE s.movie_id IN (SELECT movie_id FROM showtimes WHERE show_date = ${showDate}::date)
     GROUP BY s.movie_id`;
}

export interface DepartedRow {
  movie_id: number;
  title: string;
  poster_url: string | null;
  prev_screenings: number;
  prev_theaters: number;
  last_show_date: string | null;
}

export async function departedMovies(
  chain: Chain,
  showDate: string,
): Promise<DepartedRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<DepartedRow[]>`
    SELECT m.id::int AS movie_id, m.title, m.poster_url,
           COUNT(*)::int                     AS prev_screenings,
           COUNT(DISTINCT s.theater_id)::int AS prev_theaters,
           (SELECT MAX(x.show_date)::text FROM showtimes x
             WHERE x.movie_id = m.id AND x.show_date <= ${showDate}::date) AS last_show_date
      FROM showtimes s
      ${join}
     WHERE s.show_date = ${showDate}::date - 7
       AND NOT EXISTS (SELECT 1 FROM showtimes y
                        WHERE y.movie_id = s.movie_id AND y.show_date = ${showDate}::date)
     GROUP BY m.id, m.title, m.poster_url
     ORDER BY prev_screenings DESC, m.title`;
}

export interface SeriesRow {
  movie_id: number;
  show_date: string;
  count: number;
}

export async function movieSeries(
  chain: Chain,
  showDate: string,
  windowDays: number,
): Promise<SeriesRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<SeriesRow[]>`
    SELECT s.movie_id::int AS movie_id, s.show_date::text AS show_date, COUNT(*)::int AS count
      FROM showtimes s
      ${join}
     WHERE s.show_date <= ${showDate}::date
       AND s.show_date >= ${showDate}::date - ${windowDays}::int
       AND s.movie_id IN (SELECT movie_id FROM showtimes WHERE show_date = ${showDate}::date)
     GROUP BY s.movie_id, s.show_date`;
}

export interface ComingSoonRow {
  movie_id: number;
  title: string;
  rating: string | null;
  duration_min: number | null;
  genre: string | null;
  poster_url: string | null;
  distributor: string | null;
  debut_date: string;
  debut_screenings: number;
  debut_theaters: number;
}

export async function comingSoon(
  chain: Chain,
  showDate: string,
  horizonDays: number,
): Promise<ComingSoonRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<ComingSoonRow[]>`
    WITH debut AS (
        SELECT s.movie_id, MIN(s.show_date) AS debut_date
          FROM showtimes s
          ${join}
         GROUP BY s.movie_id
        HAVING MIN(s.show_date) > ${showDate}::date
    )
    SELECT m.id::int AS movie_id, m.title, m.rating, m.duration_min, m.genre,
           m.poster_url, m.distributor, d.debut_date::text AS debut_date,
           COUNT(*)::int                     AS debut_screenings,
           COUNT(DISTINCT s.theater_id)::int AS debut_theaters
      FROM debut d
      JOIN movies m    ON m.id = d.movie_id
      JOIN showtimes s ON s.movie_id = d.movie_id AND s.show_date = d.debut_date
     WHERE d.debut_date <= ${showDate}::date + ${horizonDays}::int
     GROUP BY d.movie_id, m.id, m.title, m.rating, m.duration_min, m.genre,
              m.poster_url, m.distributor, d.debut_date
     ORDER BY d.debut_date, debut_screenings DESC`;
}

export interface DepthRow {
  show_date: string;
  movies: number;
  screenings: number;
}

export async function forwardBillboardDepth(
  chain: Chain,
  showDate: string,
  horizonDays: number,
): Promise<DepthRow[]> {
  const s = sql();
  const cfg = getChainConfig(chain);
  const join = filmsOnlyJoin(cfg, s);
  return await s<DepthRow[]>`
    SELECT s.show_date::text AS show_date,
           COUNT(DISTINCT s.movie_id)::int AS movies,
           COUNT(*)::int AS screenings
      FROM showtimes s
      ${join}
     WHERE s.show_date > ${showDate}::date
       AND s.show_date <= ${showDate}::date + ${horizonDays}::int
     GROUP BY s.show_date
     ORDER BY s.show_date`;
}

export interface LatestRunRow {
  id: number;
  started_at: string | null;
  finished_at: string | null;
  status: string;
}

export async function latestRun(chain: Chain): Promise<LatestRunRow | null> {
  const s = sql();
  const [row] = await s<LatestRunRow[]>`
    SELECT id::int AS id, started_at::text AS started_at,
           finished_at::text AS finished_at, status
      FROM scrape_runs
     WHERE chain = ${chain}
     ORDER BY id DESC
     LIMIT 1`;
  return row ?? null;
}

export async function lastScrapedAt(
  chain: Chain,
  showDate: string,
): Promise<string | null> {
  const s = sql();
  const [row] = await s<Array<{ last_scraped_at: string | null }>>`
    SELECT MAX(s.scraped_at)::text AS last_scraped_at
      FROM showtimes s
      JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain}
     WHERE s.show_date = ${showDate}::date`;
  return row ? row.last_scraped_at : null;
}
