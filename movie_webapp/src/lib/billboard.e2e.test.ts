/**
 * Opt-in e2e tests for the date predicates, against the live mirror.
 *
 * Run: `npm run test:e2e`. Requires PG* env vars in the shell.
 *
 * These assert *relationships* rather than fixed dates -- the mirror grows
 * daily and the archive backfills, so any hardcoded count rots within a day.
 */
import { afterAll, describe, expect, it } from 'vitest';
import { sql } from './db.ts';
import { archiveDays, asOf, completeDays, currentBillboard } from './billboard.ts';

const CHAINS = ['cinepolis', 'cinemex'] as const;

afterAll(async () => {
  await sql().end();
});

describe.each(CHAINS)('date predicates for %s', (chain) => {
  it('has an as-of date derived from a real ok run', async () => {
    const d = await asOf(chain);
    expect(d).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  });

  it('offers an archive bounded by as-of, ascending and unique', async () => {
    const days = await archiveDays(chain);
    const bound = await asOf(chain);

    expect(days.length).toBeGreaterThan(0);
    expect([...days].sort()).toEqual(days);
    expect(new Set(days).size).toBe(days.length);
    // The bound is the whole point: no forward billboard leaks into the picker.
    expect(days.at(-1)! <= bound!).toBe(true);
  });

  it('treats complete days as a subset of the archive', async () => {
    const [archive, complete] = await Promise.all([
      archiveDays(chain),
      completeDays(chain),
    ]);
    expect(complete.length).toBeGreaterThan(0);
    expect(complete.length).toBeLessThanOrEqual(archive.length);
    const inArchive = new Set(archive);
    for (const d of complete) expect(inArchive.has(d)).toBe(true);
  });

  it('picks the newest complete day as the current billboard', async () => {
    const [current, complete] = await Promise.all([
      currentBillboard(chain),
      completeDays(chain),
    ]);
    expect(current).toBe(complete.at(-1));
  });

  it('never returns a day whose scrape was aborted or ran late', async () => {
    const complete = await completeDays(chain);
    const s = sql();
    // Re-derive the rejects independently of billboard.ts, so a bug in the
    // predicate cannot make its own test pass.
    const bad = await s<Array<{ d: string }>>`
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
      SELECT show_date::text AS d
        FROM latest
       WHERE status <> 'ok'
          OR finished_at IS NULL
          OR (finished_at AT TIME ZONE 'UTC')::time > '19:00'::time`;
    const rejected = new Set(bad.map((r) => r.d));
    for (const d of complete) expect(rejected.has(d)).toBe(false);
  });
});
