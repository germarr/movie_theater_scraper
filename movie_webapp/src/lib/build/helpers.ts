/**
 * Pure functions over plain data: labelling, genre unnesting, baseline
 * verdicts. Port of everything above `build_snapshot` in
 * theater_scraper/dashboard/build.py.
 *
 * Kept deliberately faithful to the Python -- same names, same argument order,
 * same rounding points -- because the two run side by side during cutover and
 * their JSON is diffed. Where the Python does something surprising, the
 * surprise is preserved and its original reasoning kept in the comment.
 */
import { pyRound, median } from './num.ts';

export const SNAPSHOT_VERSION = 3;

export interface Baseline {
  samples: number;
  median: number | null;
  delta_pct: number | null;
  verdict: string | null;
  confidence: string;
  same_weekday?: Baseline;
  excluded_days?: string[];
  note?: string;
}

export interface BreakdownItem {
  key: string;
  label: string;
  count: number;
  pct: number;
  [extra: string]: unknown;
}

/**
 * Casing and whitespace only.
 *
 * Deliberately no synonym merging: TERROR and HORROR are separate tokens in
 * the source and each counts on its own, and nationality tags (MEXICANA, and
 * whatever shows up next) stay as genres. Which of those belong together is an
 * editorial call, not a data-cleaning one.
 */
export function normalizeGenre(token: string): string {
  // Python: " ".join(token.split()) collapses all whitespace runs.
  const cleaned = token.split(/\s+/).filter(Boolean).join(' ');
  if (!cleaned) return '';
  // Python's str.capitalize() also lowercases the tail: "ACCIÓN" -> "Acción".
  return cleaned
    .split(' ')
    .map((w) => (w ? w.charAt(0).toUpperCase() + w.slice(1).toLowerCase() : w))
    .join(' ');
}

/**
 * Accumulate each film's screening count into every genre it carries.
 *
 * A film tagged "DRAMA,SUSPENSO" with 100 screenings adds 100 to both, so the
 * totals count genre tags rather than screenings. Callers must say so.
 */
export function splitGenres(
  rows: Iterable<{ genre: string | null; count: number }>,
): Map<string, number> {
  const counts = new Map<string, number>();
  for (const row of rows) {
    const raw = row.genre ? row.genre : '';
    const n = row.count;
    for (const token of raw.split(',')) {
      const label = normalizeGenre(token);
      if (label) counts.set(label, (counts.get(label) ?? 0) + n);
    }
  }
  return counts;
}

/**
 * `(key, label, count)` triples -> ordered items with percentages.
 *
 * `total` defaults to the sum of counts; pass it explicitly when the
 * percentage base differs (the genre panel reports both).
 */
export function breakdown(
  pairs: ReadonlyArray<readonly [string, string, number]>,
  opts: {
    total?: number | null;
    extra?: Record<string, Record<string, unknown>>;
  } = {},
): BreakdownItem[] {
  const { total = null, extra } = opts;
  const base = total === null ? pairs.reduce((n, p) => n + p[2], 0) : total;
  // Python: sorted(pairs, key=lambda p: (-p[2], p[0])) -- count desc, key asc.
  const ordered = [...pairs].sort((a, b) => b[2] - a[2] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  return ordered.map(([key, label, count]) => {
    const item: BreakdownItem = {
      key,
      label,
      count,
      pct: base ? pyRound((100.0 * count) / base, 2) : 0.0,
    };
    if (extra && key in extra) Object.assign(item, extra[key]);
    return item;
  });
}

/**
 * Parse a Postgres timestamp string ("2026-08-21 14:23:25+00" or ISO-T form)
 * the way `datetime.fromisoformat` does, returning UTC milliseconds.
 * Returns null for anything unparseable, matching the Python's ValueError path.
 */
function parseTimestampUtc(value: string): number | null {
  const text = value.trim().replace(' ', 'T');
  // Normalise "+00" / "-0530" offsets that Date.parse rejects.
  const normalised = text
    .replace(/([+-]\d{2})$/, '$1:00')
    .replace(/([+-]\d{2})(\d{2})$/, '$1:$2');
  const ms = Date.parse(
    // A naive stamp (no offset, no Z) is treated as UTC, mirroring the Python
    // branch that only converts when tzinfo is present.
    /[+-]\d{2}:\d{2}$|Z$/.test(normalised) ? normalised : `${normalised}Z`,
  );
  return Number.isNaN(ms) ? null : ms;
}

/**
 * Did this day's scrape finish early enough to have seen a full billboard?
 *
 * The API stops returning showtimes that have already started, so a scrape
 * that runs late reports a short day rather than a slow one. 2026-07-25
 * finished at 20:06 UTC against a 14:14-18:13 norm and came in ~3,000
 * screenings light; excluding on scrape time catches that without a hardcoded
 * date list that would rot.
 *
 * Note this is the *baseline* completeness rule and is intentionally still the
 * row-timestamp one, unlike `lib/billboard.ts` which uses run evidence to pick
 * the Current billboard. The difference is deliberate: a historical day in the
 * mirror has been fully synced by later runs, so its row timestamps are
 * trustworthy. Only the newest day can be caught mid-sync, and that is exactly
 * the day the stronger rule guards.
 */
export function isCompleteDay(
  lastScrapedAt: string | null | undefined,
  cutoffUtc: string,
): boolean {
  if (!lastScrapedAt) return false;
  const ms = parseTimestampUtc(lastScrapedAt);
  if (ms === null) return false;

  const [hh, mm] = cutoffUtc.split(':');
  const cutoffSeconds = Number(hh) * 3600 + Number(mm || 0) * 60;

  const d = new Date(ms);
  const seconds =
    d.getUTCHours() * 3600 + d.getUTCMinutes() * 60 + d.getUTCSeconds();
  // Python compares time() <= cutoff, so sub-second precision matters only
  // when the stamp lands exactly on the cutoff second.
  return seconds < cutoffSeconds ||
    (seconds === cutoffSeconds && d.getUTCMilliseconds() === 0);
}

/**
 * The most recent billboard rotation on or before `showDate`.
 *
 * Cinépolis rotates on Thursdays, so a film opening on rotation day is new
 * that same day -- `(weekday - 3) % 7` is 0 on a Thursday.
 */
export function rotationDate(showDate: string, weekday = 3): string {
  const [y, m, d] = showDate.split('-').map(Number);
  const date = new Date(Date.UTC(y, m - 1, d));
  // Python's weekday(): Monday = 0. JS getUTCDay(): Sunday = 0.
  const pyWeekday = (date.getUTCDay() + 6) % 7;
  date.setUTCDate(date.getUTCDate() - ((pyWeekday - weekday + 7) % 7));
  return date.toISOString().slice(0, 10);
}

/**
 * Classify a film as `new` or `holdover`, plus whether its start is unknown.
 *
 * `releaseDate` is the real theatrical date and settles it outright. The
 * preview lead exists because tentpoles open the Wednesday before their
 * rotation; without it, the biggest opening in the dataset reads as a holdover
 * during its own first week.
 *
 * Only when there is no release date do we fall back to the first show_date we
 * happened to observe -- and then a film whose first observation equals the
 * earliest date in the database was already running before records began, so
 * it must never be called new. Without that guard, a database only a few days
 * old labels the *entire* billboard as new.
 */
export function movieStatus(opts: {
  releaseDate: string | null;
  debutDate: string | null;
  rotation: string;
  dataFloor: string | null;
  previewLeadDays?: number;
}): [status: 'new' | 'holdover', unknownStart: boolean] {
  const { releaseDate, debutDate, rotation, dataFloor, previewLeadDays = 1 } = opts;

  const [y, m, d] = rotation.split('-').map(Number);
  const start = new Date(Date.UTC(y, m - 1, d));
  start.setUTCDate(start.getUTCDate() - previewLeadDays);
  const windowStart = start.toISOString().slice(0, 10);

  if (releaseDate) return [releaseDate >= windowStart ? 'new' : 'holdover', false];
  if (debutDate === null) return ['holdover', true];
  if (dataFloor !== null && debutDate <= dataFloor) return ['holdover', true];
  return [debutDate >= windowStart ? 'new' : 'holdover', false];
}

/**
 * Densify ragged per-day counts onto a shared date axis.
 *
 * Zero rather than null for a missing day: a film absent from the billboard
 * genuinely ran nothing, and the zeros are what make the rotation breaks
 * legible in the bar strip.
 */
export function alignSeries(
  points: Map<string, number> | Record<string, number>,
  dates: readonly string[],
): number[] {
  const get = (d: string) =>
    points instanceof Map ? points.get(d) ?? 0 : points[d] ?? 0;
  return dates.map(get);
}

/**
 * Percent change against the same weekday a week ago.
 *
 * Null when the film did not play then -- a new release is not "+100%", it has
 * no prior week to compare against.
 */
export function wowDelta(today: number, prev: number): number | null {
  if (!prev) return null;
  return pyRound((100.0 * (today - prev)) / prev, 1);
}

export interface Concentration {
  top1_pct: number;
  top3_pct: number;
  top5_pct: number;
  tail_films: number;
  tail_pct: number;
}

/** How top-heavy the billboard is. One film is over half of it today. */
export function concentration(
  pcts: readonly number[],
  tailBelow = 2.0,
): Concentration {
  const ordered = [...pcts].sort((a, b) => b - a);
  const tail = ordered.filter((p) => p < tailBelow);
  const sum = (xs: number[]) => xs.reduce((n, x) => n + x, 0);
  return {
    top1_pct: ordered.length ? pyRound(ordered[0], 2) : 0.0,
    top3_pct: pyRound(sum(ordered.slice(0, 3)), 2),
    top5_pct: pyRound(sum(ordered.slice(0, 5)), 2),
    tail_films: tail.length,
    tail_pct: pyRound(sum(tail), 2),
  };
}

/**
 * Split a film's format mix into "is it only 2D" plus the notable rest.
 *
 * 2D is the baseline and is never worth drawing: most films are entirely 2D,
 * and a full-width bar labelled 2D says nothing. What is worth showing is what
 * else a film plays in.
 */
export function formatHeadline<T extends { key: string }>(
  items: readonly T[],
): { only_2d: boolean; extra: T[] } {
  const extra = items.filter((i) => i.key !== '2D');
  return { only_2d: extra.length === 0, extra };
}

/**
 * Last future date that still looks like a real billboard.
 *
 * Beyond roughly a week ahead the rows are advance sales for one-off events,
 * and the film count collapses -- 24 a day to 3. Anything past this date will
 * keep growing as those dates fill in, so it must not be compared with today.
 */
export function fullBillboardThrough(
  depthRows: ReadonlyArray<{ show_date: string; movies: number }>,
  todayMovies: number,
  ratio = 0.5,
): string | null {
  const cutoff = todayMovies * ratio;
  let last: string | null = null;
  for (const row of depthRows) {
    if (row.movies < cutoff) break;
    last = row.show_date;
  }
  return last;
}

function verdictFor(deltaPct: number, bandPct: number): string {
  if (Math.abs(deltaPct) <= bandPct) return 'typical';
  return deltaPct > 0 ? 'above' : 'below';
}

function confidenceFor(n: number): string {
  if (n < 14) return 'low';
  return n < 28 ? 'medium' : 'high';
}

/**
 * Compare today against the median of recent complete days.
 *
 * Median rather than mean so one odd day can't drag the reference. Below
 * `minSamples` the verdict is withheld instead of guessed.
 */
export function baseline(
  today: number,
  samples: readonly number[],
  opts: { bandPct: number; minSamples?: number },
): Baseline {
  const { bandPct, minSamples = 5 } = opts;
  const n = samples.length;
  if (n === 0) {
    return {
      samples: 0,
      median: null,
      delta_pct: null,
      verdict: 'unknown',
      confidence: 'low',
    };
  }
  const med = median(samples);
  const delta = med ? pyRound((100.0 * (today - med)) / med, 1) : null;
  const verdict =
    n < minSamples || delta === null ? 'unknown' : verdictFor(delta, bandPct);
  return {
    samples: n,
    median: med,
    delta_pct: delta,
    verdict,
    confidence: confidenceFor(n),
  };
}

/**
 * Same comparison against prior same-weekdays only.
 *
 * The right comparison for anything with a weekly rhythm, but it needs a month
 * of history to have four points. Until then it reports "insufficient" and the
 * UI keeps it as context, never as the verdict.
 */
export function sameWeekdayBaseline(
  today: number,
  samples: readonly number[],
  opts: { bandPct: number; minSamples?: number },
): Baseline {
  const minSamples = opts.minSamples ?? 4;
  const out = baseline(today, samples, { bandPct: opts.bandPct, minSamples });
  if (out.samples < minSamples) out.verdict = 'insufficient';
  return out;
}

export interface MetricBlock {
  value: number;
  baseline: Baseline;
}

export function metricBlock(opts: {
  value: number;
  metric: string;
  complete: ReadonlyArray<Record<string, number>>;
  todayDow: number;
  bandPct: number;
  excludedDays: string[];
  suppressVerdict?: boolean;
  note?: string | null;
}): MetricBlock {
  const {
    value, metric, complete, todayDow, bandPct, excludedDays,
    suppressVerdict = false, note = null,
  } = opts;

  const trailing = baseline(value, complete.map((d) => d[metric]), { bandPct });
  const weekday = sameWeekdayBaseline(
    value,
    complete.filter((d) => d.dow === todayDow).map((d) => d[metric]),
    { bandPct },
  );
  trailing.same_weekday = weekday;
  trailing.excluded_days = excludedDays;
  if (suppressVerdict) trailing.verdict = null;
  if (note) trailing.note = note;
  return { value, baseline: trailing };
}

/** Group rows by a numeric key, preserving encounter order within a group. */
export function groupBy<T extends Record<string, any>>(
  rows: Iterable<T>,
  key = 'movie_id',
): Map<number, T[]> {
  const out = new Map<number, T[]>();
  for (const r of rows) {
    const k = r[key] as number;
    const bucket = out.get(k);
    if (bucket) bucket.push(r);
    else out.set(k, [r]);
  }
  return out;
}
