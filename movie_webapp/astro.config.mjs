// @ts-check
import { defineConfig } from 'astro/config';
import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import node from '@astrojs/node';
import tailwindcss from '@tailwindcss/vite';

/**
 * Minimal .env loader -- KEY=VALUE lines, `#` comments, optional
 * quotes. Existing env wins so an explicit `PGHOST=... npm run dev`
 * overrides the file. Mirrors theater_scraper.pg.load_dotenv exactly.
 *
 * Loads the repo-root .env (one directory up from movie_webapp/) so
 * `npm run dev` and `astro build` inherit the same PG credentials the
 * Python sync uses, without needing to export them manually every
 * session. The production Node process uses systemd's EnvironmentFile
 * instead and never runs this code path.
 */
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

// Hybrid mode: pages default to SSR unless they set
// `export const prerender = true`. That inverts the default from Astro's
// SSG-first mode; we set prerender=true explicitly on the two landings and
// leave the historical `[date]` pages as SSR.
export default defineConfig({
  output: 'server',
  adapter: node({ mode: 'standalone' }),
  // 8321 rather than Astro's default 4321 or the plan's original 8011:
  // both of those collide with VS Code Helper on some macOS installs and
  // silently steal `npm run dev` traffic.
  server: { host: '0.0.0.0', port: 8321 },
  vite: { plugins: [tailwindcss()] },
});
