// @ts-check
import { defineConfig } from 'astro/config';
import node from '@astrojs/node';
import tailwindcss from '@tailwindcss/vite';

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
