/**
 * Snapshot loader for the two static landings.
 *
 * The Python builder writes `data/dashboard_snapshot_{chain}.json` on
 * the same VM; the Astro build reads those files at build time via
 * this loader. The landings then embed the snapshot into their
 * prerendered HTML.
 *
 * Fails loudly on missing / bad-version files. A fresh checkout with
 * no snapshot must run the Python builder first -- the landing page
 * silently rendering "no data" would hide a broken cron for a day.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import type { Chain, Snapshot } from './types.ts';
import { SNAPSHOT_VERSION } from './types.ts';

// The compiled dist/ file lives multiple layers deep, so resolve up
// from this file's location to the repo root rather than assuming CWD.
const HERE = fileURLToPath(new URL('.', import.meta.url));
const REPO_ROOT = resolve(HERE, '..', '..', '..');

function snapshotPath(chain: Chain): string {
  const template =
    process.env.CINEPOLIS_SNAPSHOT_PATH_TEMPLATE ??
    './data/dashboard_snapshot_{chain}.json';
  const rel = template.replace('{chain}', chain);
  return rel.startsWith('/') ? rel : resolve(REPO_ROOT, rel);
}

export function loadSnapshot(chain: Chain): Snapshot {
  const path = snapshotPath(chain);
  let raw: string;
  try {
    raw = readFileSync(path, 'utf-8');
  } catch (err) {
    const hint = `uv run python scripts/build_dashboard_snapshot.py --chain ${chain} --source postgres`;
    throw new Error(
      `snapshot not found at ${path}. Run the Python builder first:\n  ${hint}\n(original error: ${(err as Error).message})`,
    );
  }
  const data = JSON.parse(raw) as Snapshot;
  if (data.version !== SNAPSHOT_VERSION) {
    throw new Error(
      `snapshot at ${path} has version ${data.version}; ` +
        `this build expects ${SNAPSHOT_VERSION}. Rebuild via ` +
        `\`uv run python scripts/build_dashboard_snapshot.py --chain ${chain} --source postgres\`.`,
    );
  }
  if (data.chain !== chain) {
    throw new Error(
      `snapshot at ${path} carries chain='${data.chain}' but was loaded ` +
        `as '${chain}'. Did the builder write to the wrong file?`,
    );
  }
  return data;
}
