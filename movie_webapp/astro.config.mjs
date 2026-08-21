// @ts-check
import { defineConfig } from 'astro/config';
import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import tailwindcss from '@tailwindcss/vite';

/**
 * Minimal .env loader -- KEY=VALUE lines, `#` comments, optional
 * quotes. Existing env wins so an explicit `PGHOST=... npm run dev`
 * overrides the file. Mirrors theater_scraper.pg.load_dotenv exactly.
 *
 * Loads the repo-root .env (one directory up from movie_webapp/) so
 * `npm run dev` and `astro build` inherit the same PG credentials the
 * Python sync uses, without needing to export them manually every
 * session. CI supplies the read-only role's DSN through the workflow
 * environment instead and never finds a file here.
 */
/** @param {string} path */
function loadEnvFile(path) {
  if (!existsSync(path)) return;
  let contents;
  try {
    contents = readFileSync(path, 'utf-8');
  } catch {
    return;
  }
  for (const raw of contents.split('\n')) {
    const line = raw.trim();
    if (!line || line.startsWith('#')) continue;
    const eq = line.indexOf('=');
    if (eq === -1) continue;
    const key = line.slice(0, eq).trim();
    let value = line.slice(eq + 1).trim();
    if (
      value.length >= 2 &&
      value[0] === value[value.length - 1] &&
      (value[0] === '"' || value[0] === "'")
    ) {
      value = value.slice(1, -1);
    }
    if (!(key in process.env)) process.env[key] = value;
  }
}
loadEnvFile(resolve(process.cwd(), '..', '.env'));

// Fully static (ADR-0002). Every page -- both landings and every historical
// day for both chains -- is rendered at build time against the Postgres
// mirror and served from the CDN. There is no adapter and no server: nothing
// outside a build ever opens a database connection.
//
// This replaces the previous hybrid setup, which needed `output: 'server'`
// and @astrojs/node because the `[date]` routes rendered per request. Azure
// Static Web Apps has no Astro adapter, so SSR there would have meant
// hand-rolling one; static is both the supported path and the faster one.
export default defineConfig({
  output: 'static',
  // Only used by `astro dev` / `astro preview` now. 8321 rather than Astro's
  // default 4321 or the original 8011: both collide with VS Code Helper on
  // some macOS installs and silently steal the dev server's traffic.
  server: { host: '0.0.0.0', port: 8321 },
  vite: { plugins: [tailwindcss()] },
});
