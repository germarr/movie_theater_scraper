import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    include: ['src/**/*.test.ts'],
    // e2e tests hit the live Postgres mirror and live in *.e2e.test.ts,
    // guarded by RUN_PG_E2E=1 as well -- excluded from the default run
    // so `npm test` never needs network.
    exclude: ['src/**/*.e2e.test.ts', 'node_modules/**'],
  },
});
