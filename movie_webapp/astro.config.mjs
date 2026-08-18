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
  server: { host: '0.0.0.0', port: 8011 },
  vite: { plugins: [tailwindcss()] },
});
