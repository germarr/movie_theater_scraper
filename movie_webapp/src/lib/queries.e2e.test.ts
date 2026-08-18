/**
 * Opt-in e2e tests against the live Postgres mirror.
 *
 * Run: `npm run test:e2e` (which passes vitest.e2e.config.ts).
 * Requires PG* env vars in the shell.
 *
 * Excluded from the default `npm test` run because it needs network,
 * mirroring the Python side's `-m pg_live` marker.
 */
import { afterAll, describe, expect, it } from 'vitest';
import { sql } from './db.ts';
import { reducedSnapshot } from './queries.ts';

// The mirror grows daily; a hardcoded date rots. Look up the latest
// available date for the chain once and reuse it across tests.
async function latestDate(chain: 'cinepolis' | 'cinemex'): Promise<string> {
  const s = sql();
  const [row] = await s<Array<{ d: string }>>`
    SELECT MAX(s.show_date)::text AS d
      FROM showtimes s
      JOIN movies m ON m.id = s.movie_id
     WHERE m.chain = ${chain} AND s.show_date <= CURRENT_DATE`;
  if (!row?.d) throw new Error(`no showtimes for chain=${chain}`);
  return row.d;
}

afterAll(async () => {
  await sql().end();
});

describe('reducedSnapshot against the live mirror', () => {
  it('returns a non-empty page for a recent Cinepolis date', async () => {
    const date = await latestDate('cinepolis');
    const snap = await reducedSnapshot('cinepolis', date);
    expect(snap.chain).toBe('cinepolis');
    expect(snap.show_date).toBe(date);
    expect(snap.headline.screenings).toBeGreaterThan(0);
    expect(snap.headline.theaters).toBeGreaterThan(0);
    expect(snap.films.length).toBeGreaterThan(0);
    expect(snap.states.length).toBeGreaterThan(0);
    expect(snap.theaters.length).toBeGreaterThan(0);
  });

  it('scopes to chain (cinemex returns different theaters)', async () => {
    const date = await latestDate('cinepolis');
    const cine = await reducedSnapshot('cinepolis', date);
    const cmex = await reducedSnapshot('cinemex', date);
    const cineNames = new Set(cine.theaters.map((t) => t.name));
    for (const t of cmex.theaters) {
      expect(cineNames.has(t.name)).toBe(false);
    }
  });

  it('films pct sums to ~100 within rounding tolerance', async () => {
    const date = await latestDate('cinepolis');
    // The film query has LIMIT 50 which will cut off a long tail on
    // busy days, so widen the tolerance rather than expect exact 100.
    const snap = await reducedSnapshot('cinepolis', date);
    const total = snap.films.reduce((n, f) => n + f.pct, 0);
    expect(total).toBeGreaterThan(80);
    expect(total).toBeLessThanOrEqual(101);
  });

  it('states pct sums to ~100 within rounding tolerance', async () => {
    const date = await latestDate('cinepolis');
    const snap = await reducedSnapshot('cinepolis', date);
    const total = snap.states.reduce((n, r) => n + r.pct, 0);
    // Only top 10 shown; the tail can be nontrivial, so lower bound.
    expect(total).toBeGreaterThan(50);
    expect(total).toBeLessThanOrEqual(101);
  });

  it('cinemex returns valid language rows', async () => {
    const date = await latestDate('cinemex');
    const snap = await reducedSnapshot('cinemex', date);
    expect(snap.language_breakdown.length).toBeGreaterThan(0);
    for (const l of snap.language_breakdown) {
      expect(l.count).toBeGreaterThan(0);
      expect(l.pct).toBeGreaterThan(0);
    }
  });
});
