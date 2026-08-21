/**
 * Fail if the Current billboard has stopped advancing.
 *
 * A stale static site looks exactly like a fresh one -- same layout, same
 * confident numbers, just an older date nobody reads closely. The publish
 * pipeline has no way to notice: no scrape means no sync, no sync means no
 * dispatch, no dispatch means no publish, and nothing anywhere goes red. This
 * is the check that closes that loop (ADR-0002).
 *
 *   npm run check:staleness                 default tolerance
 *   npm run check:staleness -- --max-age 48
 *
 * Tolerance is in hours against the wall clock, and this is the one place a
 * wall clock is the right instrument: the question is literally "how long has
 * it been since reality moved?".
 *
 * The default of 36h spans one missed daily run without crying wolf, while
 * still catching two.
 */
import { currentBillboard } from '../src/lib/billboard.ts';
import { sql } from '../src/lib/db.ts';
import type { Chain } from '../src/lib/types.ts';
import { DEFAULT_MAX_AGE_HOURS, billboardAgeHours } from '../src/lib/staleness.ts';

const CHAINS: Chain[] = ['cinepolis', 'cinemex'];

function argOf(name: string): string | undefined {
  const i = process.argv.indexOf(`--${name}`);
  return i === -1 ? undefined : process.argv[i + 1];
}

const maxAgeHours = Number(argOf('max-age') ?? DEFAULT_MAX_AGE_HOURS);
if (!Number.isFinite(maxAgeHours) || maxAgeHours <= 0) {
  console.error(`--max-age must be a positive number of hours`);
  process.exit(2);
}

let stale = false;
try {
  const now = Date.now();
  for (const chain of CHAINS) {
    let day: string;
    try {
      day = await currentBillboard(chain);
    } catch (err) {
      stale = true;
      console.log(`✗ ${chain}: ${(err as Error).message}`);
      continue;
    }

    const age = billboardAgeHours(day, now);

    if (age > maxAgeHours) {
      stale = true;
      console.log(
        `✗ ${chain}: current billboard is ${day}, ${age.toFixed(1)}h old ` +
          `(limit ${maxAgeHours}h). The scrape, the sync or the publish trigger ` +
          `has stopped; the site is serving an old day and looks fine doing it.`,
      );
    } else {
      console.log(`✓ ${chain}: current billboard ${day}, ${age.toFixed(1)}h old`);
    }
  }
} catch (err) {
  stale = true;
  console.error(`staleness check failed: ${(err as Error).message}`);
} finally {
  await sql().end({ timeout: 5 });
}

process.exit(stale ? 1 : 0);
