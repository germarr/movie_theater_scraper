import { defineConfig } from 'vitest/config';

// Opt-in e2e config for tests that hit the live Postgres mirror.
// Run: `npm run test:e2e` (which also expects RUN_PG_E2E=1 in the env).
export default defineConfig({
  test: {
    include: ['src/**/*.e2e.test.ts'],
    exclude: ['node_modules/**'],
    testTimeout: 30_000,
  },
});
