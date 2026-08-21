/**
 * Compare the TypeScript snapshot builder against the Python one.
 *
 * This is the gate on the port (ADR-0002). The failure mode being guarded is
 * not a crash -- it is a wrong percentile rendering as a confident verdict,
 * which looks entirely plausible on the page. Nothing about the port should be
 * trusted on the strength of the dashboard "looking right".
 *
 *   npm run diff:snapshot                    both chains, current billboard
 *   npm run diff:snapshot -- --chain cinemex --date 2026-08-20
 *   npm run diff:snapshot -- --python data/dashboard_snapshot_{chain}.json
 *
 * By default it invokes the Python builder itself, so the comparison is
 * against freshly computed output rather than whatever JSON happens to be on
 * disk. Pass --python to compare against existing files instead (that is the
 * mode the VM uses during the parallel run).
 *
 * Exit code is 0 only when every compared value matches.
 */
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { currentBillboard } from '../src/lib/billboard.ts';
import { sql } from '../src/lib/db.ts';
import type { Chain } from '../src/lib/types.ts';
import { configFromEnv } from '../src/lib/build/config.ts';
import { buildSnapshot } from '../src/lib/build/snapshot.ts';

const CHAINS: Chain[] = ['cinepolis', 'cinemex'];
const REPO_ROOT = resolve(process.cwd(), '..');

/**
 * Fields that cannot match by construction and are excluded deliberately.
 * `generated_at` is wall-clock at build time -- two builders cannot produce
 * the same instant, and the value carries no information about correctness.
 */
const IGNORED = new Set(['generated_at']);

interface Diff { path: string; ts: unknown; py: unknown }

/**
 * Structural comparison that reports every difference rather than stopping at
 * the first, so one run tells you the whole story.
 *
 * Numbers compare by value: Python writes an int median as `5` and a float one
 * as `5.0`, and JSON.parse collapses both to 5. That is a real equivalence,
 * not a leniency -- the rendered page cannot tell them apart either.
 */
function compare(ts: unknown, py: unknown, path = '', out: Diff[] = []): Diff[] {
  const leaf = path.split('.').pop() ?? '';
  if (IGNORED.has(leaf)) return out;

  if (ts === py) return out;

  if (typeof ts === 'number' && typeof py === 'number') {
    if (Object.is(ts, py)) return out;
    out.push({ path, ts, py });
    return out;
  }

  if (Array.isArray(ts) && Array.isArray(py)) {
    if (ts.length !== py.length) {
      out.push({ path: `${path}.length`, ts: ts.length, py: py.length });
    }
    for (let i = 0; i < Math.max(ts.length, py.length); i++) {
      compare(ts[i], py[i], `${path}[${i}]`, out);
    }
    return out;
  }

  const bothObjects =
    ts && py && typeof ts === 'object' && typeof py === 'object' &&
    !Array.isArray(ts) && !Array.isArray(py);
  if (bothObjects) {
    const keys = new Set([
      ...Object.keys(ts as object),
      ...Object.keys(py as object),
    ]);
    for (const k of keys) {
      const a = (ts as Record<string, unknown>)[k];
      const b = (py as Record<string, unknown>)[k];
      const child = path ? `${path}.${k}` : k;
      if (!(k in (ts as object))) { out.push({ path: child, ts: '<missing>', py: b }); continue; }
      if (!(k in (py as object))) { out.push({ path: child, ts: a, py: '<missing>' }); continue; }
      compare(a, b, child, out);
    }
    return out;
  }

  out.push({ path, ts, py });
  return out;
}

function argOf(name: string): string | undefined {
  const i = process.argv.indexOf(`--${name}`);
  return i === -1 ? undefined : process.argv[i + 1];
}

/**
 * Refuse to compare against a Python older than 3.11.
 *
 * `is_complete_day` parses the timestamp Postgres renders as
 * "2026-08-21 14:23:25+00". Before 3.11 `datetime.fromisoformat` rejects a
 * two-digit offset, and the function's `except ValueError: return False`
 * swallows it -- so every day reads as incomplete, every baseline empties,
 * and the diff blames the port for a difference the interpreter invented.
 * pyproject requires >=3.13; this catches a stray `python3` on PATH.
 */
function assertPythonVersion(python: string): void {
  const raw = execFileSync(python, ['-c', 'import sys; print("%d.%d" % sys.version_info[:2])'],
    { encoding: 'utf-8' }).trim();
  const [major, minor] = raw.split('.').map(Number);
  if (major < 3 || (major === 3 && minor < 11)) {
    throw new Error(
      `${python} is Python ${raw}; this comparison needs >=3.11 (the project ` +
        `requires >=3.13). On older versions is_complete_day silently reports ` +
        `every day incomplete and the diff is meaningless. Set PYTHON= to a ` +
        `newer interpreter, e.g. PYTHON=../.venv/bin/python.`,
    );
  }
}

function pythonSnapshot(chain: Chain, date: string, template?: string): unknown {
  if (template) {
    return JSON.parse(
      readFileSync(resolve(REPO_ROOT, template.replace('{chain}', chain)), 'utf-8'),
    );
  }
  assertPythonVersion(process.env.PYTHON ?? 'python3');
  const stdout = execFileSync(
    process.env.PYTHON ?? 'python3',
    ['scripts/build_dashboard_snapshot.py',
      '--chain', chain, '--source', 'postgres', '--date', date, '--stdout'],
    { cwd: REPO_ROOT, encoding: 'utf-8', maxBuffer: 64 * 1024 * 1024,
      env: { ...process.env, PYTHONPATH: REPO_ROOT } },
  );
  return JSON.parse(stdout);
}

const only = argOf('chain') as Chain | undefined;
const pinnedDate = argOf('date');
const template = argOf('python');
const chains = only ? [only] : CHAINS;

let failed = false;
try {
  const cfg = configFromEnv();
  for (const chain of chains) {
    const date = pinnedDate ?? (await currentBillboard(chain));
    const ts = JSON.parse(JSON.stringify(
      await buildSnapshot({ chain, showDate: date, cfg }),
    ));
    const py = pythonSnapshot(chain, date, template);

    const diffs = compare(ts, py);
    if (diffs.length === 0) {
      console.log(`✓ ${chain} ${date}: identical`);
      continue;
    }
    failed = true;
    console.log(`✗ ${chain} ${date}: ${diffs.length} difference(s)`);
    for (const d of diffs.slice(0, 40)) {
      console.log(`    ${d.path}`);
      console.log(`      ts     ${JSON.stringify(d.ts)?.slice(0, 200)}`);
      console.log(`      python ${JSON.stringify(d.py)?.slice(0, 200)}`);
    }
    if (diffs.length > 40) console.log(`    ... and ${diffs.length - 40} more`);
  }
} catch (err) {
  failed = true;
  console.error(`diff failed: ${(err as Error).message}`);
} finally {
  await sql().end({ timeout: 5 });
}

process.exit(failed ? 1 : 0);
