/**
 * Turn raw query rows into the snapshot the landings render.
 *
 * Port of `build_movies_section` and `build_snapshot` in
 * theater_scraper/dashboard/build.py. Output is diffed against that module's
 * JSON during the cutover, so key names, key order and rounding points all
 * follow the Python rather than TypeScript taste.
 *
 * Where build.py is data-source-agnostic (`source=queries` for SQLite,
 * `source=queries_pg` for Postgres) this is not: there is only Postgres now.
 * That indirection existed for the Pi's SQLite path, which no longer feeds
 * anything the app serves.
 */
import type { Chain } from '../types.ts';
import { dateLabelEs } from '../format.ts';
import {
  alignSeries, breakdown, concentration, formatHeadline, fullBillboardThrough,
  groupBy, isCompleteDay, metricBlock, movieStatus, normalizeGenre,
  splitGenres, wowDelta, SNAPSHOT_VERSION,
  type BreakdownItem, type MetricBlock,
} from './helpers.ts';
import { pyRound } from './num.ts';
import {
  getChainConfig, complexTypeLabel, languageLabel, screenTypeLabel, supports,
} from './chain-config.ts';
import type { DashboardConfig } from './config.ts';
import * as Q from './queries.ts';

/** Add N days to a YYYY-MM-DD date, staying in UTC. */
function addDays(iso: string, days: number): string {
  const [y, m, d] = iso.split('-').map(Number);
  const date = new Date(Date.UTC(y, m - 1, d));
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

/** Python's `date.weekday()`: Monday = 0. */
function pyWeekday(iso: string): number {
  const [y, m, d] = iso.split('-').map(Number);
  return (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7;
}

/**
 * The most recent billboard rotation on or before `showDate`, honouring a
 * configurable rotation weekday. `helpers.rotationDate` hardcodes Thursday
 * for the fixture tests; this threads cfg through the same arithmetic.
 */
function rotationFor(showDate: string, weekday: number): string {
  return addDays(showDate, -((pyWeekday(showDate) - weekday + 7) % 7));
}

export interface MoviesSection {
  basis: 'screenings';
  total_screenings: number;
  film_count: number;
  card_limit: number;
  series_dates: string[];
  concentration: ReturnType<typeof concentration>;
  films: Record<string, unknown>[];
  rotation?: Record<string, unknown>;
  week_over_week?: Record<string, unknown>;
  format_owners?: Record<string, unknown>[];
  coming_soon?: Record<string, unknown>;
  departed?: Record<string, unknown>[];
}

/**
 * The per-film section: what is playing, what moved, what is new, what is
 * coming.
 *
 * Optional panels (rotation, coming-soon, departed, format-owners,
 * week-over-week) are gated on the chain's supported panels. Cinemex ships
 * headline + film list only; those panels appear as absent keys.
 */
export async function buildMoviesSection(opts: {
  chain: Chain;
  showDate: string;
  cfg: DashboardConfig;
  seriesDates: readonly string[];
}): Promise<MoviesSection> {
  const { chain, showDate, cfg, seriesDates } = opts;
  const cfgChain = getChainConfig(chain);

  const rows = await Q.byMovie(chain, showDate);
  const total = rows.reduce((n, r) => n + r.screenings, 0);

  const formats = groupBy(await Q.movieScreenType(chain, showDate));
  const langs = groupBy(await Q.movieLanguage(chain, showDate));

  const wantsRotation = supports(cfgChain, 'rotation_and_new');

  const wow = new Map<number, Q.WowRow>();
  if (wantsRotation) {
    for (const r of await Q.movieWeekOverWeek(chain, showDate)) wow.set(r.movie_id, r);
  }

  const debuts = new Map<number, Q.DebutRow>();
  if (wantsRotation) {
    for (const r of await Q.movieDebuts(chain, showDate)) debuts.set(r.movie_id, r);
  }

  const series = new Map<number, Map<string, number>>();
  for (const r of await Q.movieSeries(chain, showDate, cfg.moviesSeriesDays)) {
    let bucket = series.get(r.movie_id);
    if (!bucket) { bucket = new Map(); series.set(r.movie_id, bucket); }
    bucket.set(r.show_date, r.count);
  }

  const dataFloor = debuts.size ? debuts.values().next().value!.data_floor : null;
  const rotation = rotationFor(showDate, cfg.billboardRotationWeekday);
  const compareDate = addDays(showDate, -7);
  // With under a week of history every film would look "departed" and every
  // comparison would be against nothing. Say so rather than publish noise.
  const hasPrior = wantsRotation && dataFloor !== null && compareDate >= dataFloor;

  const films: Record<string, unknown>[] = [];
  for (const r of rows) {
    const mid = r.movie_id;
    const d = debuts.get(mid);

    let status: string;
    let censored: boolean;
    if (wantsRotation) {
      [status, censored] = movieStatus({
        releaseDate: r.release_date,
        debutDate: d ? d.debut_date : null,
        rotation,
        dataFloor,
        previewLeadDays: cfg.billboardPreviewLeadDays,
      });
    } else {
      status = 'holdover';
      censored = false;
    }

    const n = r.screenings;
    // A percentage off a handful of screenings is not a fact about a film.
    const showPct = n >= cfg.moviesMinScreeningsForPct;

    const fmtItems = breakdown(
      (formats.get(mid) ?? []).map(
        (x) => [x.key, screenTypeLabel(cfgChain, x.key), x.count] as const,
      ),
    );
    const langItems = breakdown(
      (langs.get(mid) ?? []).map(
        (x) => [x.key, languageLabel(cfgChain, x.key), x.count] as const,
      ),
    );

    const w = wow.get(mid);
    const prev = w ? w.prev_screenings : 0;

    films.push({
      movie_id: mid,
      title: (r.title ?? '').trim(),
      rating: r.rating,
      duration_min: r.duration_min,
      genres: (r.genre ?? '').split(',').map(normalizeGenre).filter(Boolean),
      poster_url: r.poster_url,
      distributor: r.distributor,
      release_date: censored ? null : r.release_date,
      status,
      start_unknown: censored,
      screenings: n,
      pct: r.pct,
      theaters: r.theaters,
      auditoriums: r.auditoriums,
      screens_per_theater: r.theaters ? pyRound(r.auditoriums / r.theaters, 1) : null,
      premium: r.premium,
      premium_pct: showPct && n ? pyRound((100.0 * r.premium) / n, 1) : null,
      show_pct: showPct,
      week_over_week: !hasPrior ? null : {
        prev_screenings: prev,
        prev_theaters: w ? w.prev_theaters : 0,
        delta_pct: wowDelta(n, prev),
      },
      formats: {
        total: n, basis: 'screenings', items: fmtItems, ...formatHeadline(fmtItems),
      },
      languages: {
        total: n, basis: 'screenings', items: langItems, single: langItems.length === 1,
      },
      series: alignSeries(series.get(mid) ?? new Map(), seriesDates),
    });
  }

  const out: MoviesSection = {
    basis: 'screenings',
    total_screenings: total,
    film_count: films.length,
    card_limit: cfg.moviesCardLimit,
    series_dates: [...seriesDates],
    concentration: concentration(films.map((f) => f.pct as number)),
    films,
  };

  if (wantsRotation) {
    out.rotation = {
      date: rotation,
      label: dateLabelEs(rotation),
      preview_lead_days: cfg.billboardPreviewLeadDays,
      new_count: films.filter((f) => f.status === 'new').length,
      start_unknown_count: films.filter((f) => f.start_unknown).length,
      data_floor: dataFloor,
    };
    out.week_over_week = {
      compare_date: hasPrior ? compareDate : null,
      available: hasPrior,
    };

    // Per film, format is sparse -- most play only 2D. Per format, films are
    // concentrated, and that is the finding worth showing: the premium
    // circuit today is one blockbuster plus a single IMAX title.
    const owners = new Map<string, {
      key: string; label: string; count: number;
      films: Array<{ title: string | null; count: number }>;
    }>();
    for (const [mid, items] of formats) {
      const title =
        (films.find((f) => f.movie_id === mid)?.title as string | undefined) ?? null;
      for (const x of items) {
        if (x.key === '2D') continue;
        let o = owners.get(x.key);
        if (!o) {
          o = { key: x.key, label: screenTypeLabel(cfgChain, x.key), count: 0, films: [] };
          owners.set(x.key, o);
        }
        o.count += x.count;
        o.films.push({ title, count: x.count });
      }
    }
    // Python sorts with key=-count, which is stable; Array.sort is stable too.
    for (const o of owners.values()) o.films.sort((a, b) => b.count - a.count);
    out.format_owners = [...owners.values()].sort((a, b) => b.count - a.count);
  }

  if (supports(cfgChain, 'coming_soon')) {
    const depth = await Q.forwardBillboardDepth(chain, showDate, cfg.moviesComingSoonDays);
    const reliableThrough = fullBillboardThrough(depth, rows.length);
    const soon = (await Q.comingSoon(chain, showDate, cfg.moviesComingSoonDays)).map((r) => ({
      movie_id: r.movie_id,
      title: (r.title ?? '').trim(),
      poster_url: r.poster_url,
      distributor: r.distributor,
      rating: r.rating,
      debut_date: r.debut_date,
      debut_screenings: r.debut_screenings,
      debut_theaters: r.debut_theaters,
      presale_only: Boolean(reliableThrough && r.debut_date > reliableThrough),
    }));
    out.coming_soon = {
      horizon_days: cfg.moviesComingSoonDays,
      reliable_through: reliableThrough,
      rows: soon,
    };
  }

  if (supports(cfgChain, 'departed')) {
    out.departed = !hasPrior ? [] : (await Q.departedMovies(chain, showDate)).map((r) => ({
      movie_id: r.movie_id,
      title: (r.title ?? '').trim(),
      poster_url: r.poster_url,
      prev_screenings: r.prev_screenings,
      prev_theaters: r.prev_theaters,
      last_show_date: r.last_show_date,
    }));
  }

  return out;
}

export interface BuiltSnapshot {
  version: number;
  chain: Chain;
  generated_at: string;
  show_date: string;
  show_date_label: string;
  source: { latest_run_id: number | null; showtimes_last_scraped_at: string | null };
  headline: Record<string, MetricBlock>;
  history: Array<Record<string, unknown>>;
  breakdowns: Record<string, unknown>;
  tables: Record<string, unknown>;
  movies?: MoviesSection;
}

/** Assemble the whole snapshot for one day of one chain. */
export async function buildSnapshot(opts: {
  chain: Chain;
  showDate: string;
  cfg: DashboardConfig;
  topN?: number;
  /** Overrides `generated_at`. The diff harness pins it; builds leave it. */
  generatedAt?: string;
}): Promise<BuiltSnapshot> {
  const { chain, showDate, cfg, topN = 10 } = opts;
  const cfgChain = getChainConfig(chain);

  const head = await Q.headline(chain, showDate);
  const screeningsTotal = head.screenings;

  const rowsHistory = await Q.history(chain, showDate, cfg.baselineWindowDays);
  const history = rowsHistory.map((r) => ({
    show_date: r.show_date,
    dow: r.dow,
    screenings: r.screenings,
    movies: r.movies,
    theaters: r.theaters,
    auditoriums: r.auditoriums,
    complete: isCompleteDay(r.last_scraped_at, cfg.baselineScrapeCutoffUtc),
  }));

  const past = history.filter((d) => d.show_date < showDate);
  const complete = past.filter((d) => d.complete);
  const excluded = past.filter((d) => !d.complete).map((d) => d.show_date);
  // strftime('%w') is Sunday-based, so shift off Python's Monday-based weekday.
  const todayDow = (pyWeekday(showDate) + 1) % 7;

  const block = (
    metric: string,
    value: number,
    extra: { suppressVerdict?: boolean; note?: string | null } = {},
  ): MetricBlock =>
    metricBlock({
      value, metric,
      complete: complete as unknown as Array<Record<string, number>>,
      todayDow, bandPct: cfg.baselineBandPct, excludedDays: excluded,
      ...extra,
    });

  const stateRows = await Q.byState(chain, showDate);
  const theaterRows = await Q.byTheater(chain, showDate, topN);
  const latest = await Q.latestRun(chain);

  // Build the breakdowns from only the panels this chain supports.
  const breakdowns: Record<string, unknown> = {};

  if (supports(cfgChain, 'screen_type_breakdown')) {
    const rows = await Q.byScreenType(chain, showDate);
    breakdowns.screen_type = {
      total: screeningsTotal, basis: 'screenings',
      items: breakdown(
        rows.map((r) => [r.key, screenTypeLabel(cfgChain, r.key), r.count] as const),
      ),
    };
  }

  if (supports(cfgChain, 'language_breakdown')) {
    const rows = await Q.byLanguage(chain, showDate);
    breakdowns.language = {
      total: screeningsTotal, basis: 'screenings',
      items: breakdown(
        rows.map((r) => [r.key, languageLabel(cfgChain, r.key), r.count] as const),
      ),
    };
  }

  if (supports(cfgChain, 'genre_breakdown')) {
    const genreRows = await Q.genreSource(chain, showDate);
    const genreCounts = splitGenres(genreRows);
    const genreTotal = [...genreCounts.values()].reduce((n, v) => n + v, 0);
    const extra: Record<string, Record<string, unknown>> = {};
    for (const [k, v] of genreCounts) {
      extra[k] = {
        pct_of_screenings: screeningsTotal
          ? pyRound((100.0 * v) / screeningsTotal, 2)
          : 0.0,
      };
    }
    breakdowns.genre = {
      total: genreTotal, basis: 'genre_tags',
      note: 'Una función puede tener varios géneros; los porcentajes ' +
        'suman sobre etiquetas, no sobre funciones.',
      items: breakdown(
        [...genreCounts].map(([k, v]) => [k, k, v] as const),
        { total: genreTotal, extra },
      ),
    };
  }

  if (supports(cfgChain, 'complex_type_breakdown')) {
    const complexRows = await Q.byComplexType(chain, showDate);
    const extra: Record<string, Record<string, unknown>> = {};
    for (const r of complexRows) extra[r.key] = { theaters: r.theaters };
    breakdowns.complex_type = {
      total: screeningsTotal, basis: 'screenings',
      items: breakdown(
        complexRows.map((r) => [r.key, complexTypeLabel(cfgChain, r.key), r.count] as const),
        { extra },
      ),
    };
  }

  const snap: BuiltSnapshot = {
    version: SNAPSHOT_VERSION,
    chain,
    generated_at: opts.generatedAt ?? new Date().toISOString().replace(/\.\d{3}Z$/, '+00:00'),
    show_date: showDate,
    show_date_label: dateLabelEs(showDate),
    source: {
      latest_run_id: latest ? latest.id : null,
      showtimes_last_scraped_at: await Q.lastScrapedAt(chain, showDate),
    },
    headline: {
      // The movie count swings with the release calendar -- four titles opened
      // on 2026-08-04 and one-off event screenings come and go -- so a median
      // verdict would flag every Thursday as abnormal. Show the number and the
      // sparkline; withhold the judgement until same-weekday has enough
      // samples to make it meaningful.
      movies: block('movies', head.movies, { suppressVerdict: true, note: 'release_cycle' }),
      screenings: block('screenings', screeningsTotal),
      theaters: block('theaters', head.theaters),
      auditoriums: block('auditoriums', head.auditoriums),
    },
    history,
    breakdowns,
    tables: {
      states: {
        truncated_to: topN,
        total_states: stateRows.length,
        unmapped_screenings: await Q.unmappedScreenings(chain, showDate),
        rows: stateRows.slice(0, topN),
      },
      theaters: {
        truncated_to: topN,
        sort: 'auditoriums',
        // Names repeat across regular and VIP complexes (Perisur, Universidad,
        // Galerías Monterrey...), so city and the VIP flag are what keep the
        // table from looking like duplicate rows.
        rows: theaterRows.map((r) => ({ ...r, is_vip: Boolean(r.is_vip) })),
      },
    },
  };

  if (supports(cfgChain, 'movie_cards')) {
    snap.movies = await buildMoviesSection({
      chain, showDate, cfg,
      // Per-film series share the headline sparklines' date axis, so the two
      // read against each other and there is only one axis to reason about.
      seriesDates: history.map((d) => d.show_date),
    });
  }

  return snap;
}

export type { BreakdownItem };
