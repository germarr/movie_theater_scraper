/**
 * Which days exist, and which one is "current".
 *
 * This is the single source of date truth for the whole build. It exists
 * because the app previously had three clocks disagreeing with each other --
 * `date.today()` on the builder's machine, `CURRENT_DATE` on the Postgres
 * server, and `new Date()` on whatever rendered the landing. On one VM in one
 * timezone that was invisible; a build on a UTC CI runner makes it a bug.
 * Nothing in this file reads a clock.
 *
 * Two predicates, deliberately different (ADR-0002):
 *
 *   archiveDays()  -- what the date picker offers. Every day up to the last
 *                     day we actually ran a scrape.
 *   completeDays() -- days observed on the day itself, by a run that finished
 *                     in time. Only these can be the Current billboard.
 *
 * They differ because the chains' APIs stop returning showtimes that have
 * already started, so a same-day scrape that runs late reports a *short* day
 * rather than a slow one -- a day that looks like a real collapse in
 * screenings and isn't.
 */
import type { Chain } from './types.ts';
import { sql } from './db.ts';

/**
 * Scrapes finishing after this UTC time saw a partial billboard. Shared with
 * the Python baseline filter (`CINEPOLIS_BASELINE_SCRAPE_CUTOFF_UTC`) so both
 * sides of the parallel-run diff agree on which days count.
 */
export function scrapeCutoffUtc(): string {
  return process.env.CINEPOLIS_BASELINE_SCRAPE_CUTOFF_UTC ?? '19:00';
}

/**
 * The newest date on which a scrape actually ran for this chain -- the
 * data-derived replacement for `CURRENT_DATE`.
 *
 * This is what bounds the archive. The scraper collects roughly six weeks of
 * forward billboard, so without a bound the picker would offer dates that
 * haven't happened yet, rendered from schedules that are still forecasts.
 */
export async function asOf(chain: Chain): Promise<string | null> {
  const s = sql();
  const [row] = await s<Array<{ d: string | null }>>`
    SELECT MAX((started_at AT TIME ZONE 'UTC')::date)::text AS d
      FROM scrape_runs
     WHERE chain = ${chain} AND status = 'ok'`;
  return row?.d ?? null;
}

/**
 * Per-day scrape evidence for `chain`, oldest first, bounded at `asOf`.
 *
 * `pairs` collapses ~500k showtimes to one row per (day, run) before the join,
 * so the DISTINCT ON sorts dozens of rows rather than the whole fact table.
 */
interface DayEvidence {
  day: string;
  sameDay: boolean;
  ok: boolean;
  inTime: boolean;
}

/**
 * Memoised per chain for the life of the process.
 *
 * `archiveDays` and `completeDays` are both called while rendering, and each
 * page collection asks for both -- without this the same two statements run
 * four times per chain per build. A build reads a mirror that no one is
 * writing to, so there is nothing to invalidate.
 */
const _evidence = new Map<Chain, Promise<DayEvidence[]>>();

function dayEvidence(chain: Chain): Promise<DayEvidence[]> {
  let cached = _evidence.get(chain);
  if (!cached) {
    cached = fetchDayEvidence(chain);
    _evidence.set(chain, cached);
  }
  return cached;
}

async function fetchDayEvidence(chain: Chain): Promise<DayEvidence[]> {
  const bound = await asOf(chain);
  if (!bound) return [];

  const s = sql();
  const rows = await s<
    Array<{ day: string; same_day: boolean; ok: boolean; in_time: boolean }>
  >`
    WITH pairs AS (
      SELECT DISTINCT s.show_date, s.run_id
        FROM showtimes s
        JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain}
    ), latest AS (
      SELECT DISTINCT ON (p.show_date)
             p.show_date, r.status, r.started_at, r.finished_at
        FROM pairs p
        JOIN scrape_runs r ON r.id = p.run_id AND r.chain = ${chain}
       ORDER BY p.show_date, r.started_at DESC
    )
    SELECT show_date::text AS day,
           ((started_at AT TIME ZONE 'UTC')::date = show_date) AS same_day,
           (status = 'ok')                                     AS ok,
           (finished_at IS NOT NULL
            AND (finished_at AT TIME ZONE 'UTC')::time <= ${scrapeCutoffUtc()}::time)
                                                               AS in_time
      FROM latest
     WHERE show_date <= ${bound}::date
     ORDER BY day`;

  return rows.map((r) => ({
    day: r.day,
    sameDay: r.same_day,
    ok: r.ok,
    inTime: r.in_time,
  }));
}

/**
 * Every day the picker offers, oldest first, as `YYYY-MM-DD`.
 *
 * Intentionally permissive: a day whose data was collected in advance (the
 * scraper ran on the 14th and captured the 15th's schedule, then never ran on
 * the 15th) is still real, browsable data. It is not *short* -- forward
 * collection suffers no truncation, only staleness. Excluding such days would
 * silently delete a third of the Cinemex archive, which is not what the
 * completeness rule was ever for.
 */
export async function archiveDays(chain: Chain): Promise<string[]> {
  return (await dayEvidence(chain)).map((e) => e.day);
}

/**
 * Days that can stand as the Current billboard, oldest first.
 *
 * Three conditions, each ruling out a distinct way of being wrong:
 *
 *   sameDay -- the run happened *on* the day it reports, so this is an
 *              observation rather than a forecast collected days earlier.
 *   ok      -- the run reached the end. `aborted_rate_limited` rows are real
 *              and are exactly the truncated days we must not headline.
 *   inTime  -- it finished early enough to have seen the whole billboard.
 *
 * Stronger than the Python `is_complete_day`, which infers completeness from
 * `MAX(showtimes.scraped_at)`. That inference breaks against the mirror: when
 * a scrape runs long, the sync copies a partial day whose newest row timestamp
 * looks early and therefore passes the cutoff. A run still in flight has no
 * `finished_at`, so this form cannot make that mistake.
 */
export async function completeDays(chain: Chain): Promise<string[]> {
  return (await dayEvidence(chain))
    .filter((e) => e.sameDay && e.ok && e.inTime)
    .map((e) => e.day);
}

/**
 * The newest complete day -- what `/` and `/cinemex` render.
 *
 * Throws rather than returning null. A build with no complete day for a chain
 * has nothing honest to put on that chain's landing, and failing the build
 * leaves the previously deployed site standing, which is the right outcome.
 */
export async function currentBillboard(chain: Chain): Promise<string> {
  const days = await completeDays(chain);
  const latest = days.at(-1);
  if (!latest) {
    throw new Error(
      `no complete day found for chain='${chain}'. Every candidate was either ` +
        `collected in advance rather than observed, not status='ok', or ` +
        `finished after ${scrapeCutoffUtc()} UTC. Inspect scrape_runs for ` +
        `this chain before assuming the query is wrong.`,
    );
  }
  return latest;
}
