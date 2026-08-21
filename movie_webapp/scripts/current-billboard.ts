/**
 * Print the Current billboard date for a chain, as YYYY-MM-DD.
 *
 * The publish workflow feeds this to the Python snapshot builder's `--date`.
 * Without it the builder falls back to `dt.date.today()`, which on a UTC CI
 * runner is a different day from the one the data is about -- the exact
 * ambient-clock bug lib/billboard.ts exists to remove. See ADR-0002.
 *
 * Run with plain node (>=22.18 strips types natively):
 *   node scripts/current-billboard.ts cinepolis
 */
import { currentBillboard } from '../src/lib/billboard.ts';
import { sql } from '../src/lib/db.ts';
import type { Chain } from '../src/lib/types.ts';

const CHAINS: Chain[] = ['cinepolis', 'cinemex'];

const chain = process.argv[2] as Chain | undefined;
if (!chain || !CHAINS.includes(chain)) {
  console.error(`usage: node scripts/current-billboard.ts <${CHAINS.join('|')}>`);
  process.exit(2);
}

try {
  // stdout carries only the date, so callers can use it directly in a shell
  // substitution. Anything diagnostic goes to stderr.
  process.stdout.write(await currentBillboard(chain));
} catch (err) {
  console.error(`could not resolve the current billboard: ${(err as Error).message}`);
  process.exitCode = 1;
} finally {
  await sql().end({ timeout: 5 });
}
