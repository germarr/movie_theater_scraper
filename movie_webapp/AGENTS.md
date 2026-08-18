# movie_webapp

Hybrid Astro app. See `README.md` for the full project doc.

## Development

Start the dev server in background mode so it doesn't tie up the
terminal:

```
astro dev --background
```

Manage with `astro dev status`, `astro dev logs`, `astro dev stop`.

## Data flow

- `/` and `/cinemex` are SSG (`export const prerender = true`) and read
  `../data/dashboard_snapshot_{chain}.json` via `src/lib/snapshot.ts`
  at build time.
- `/day/[date]`, `/cinemex/day/[date]`, `/pick` are SSR and reach the
  Postgres mirror via `src/lib/db.ts` and `src/lib/queries.ts`.

The `chain` toggle and `date` picker in `src/components/` cover the
two filter dimensions. Reduced-view semantics for both Cinemex and
historical dates are documented in ADR-0001.

## Testing

- `npm test` — unit tests (URL helpers, formatters). Fast, no network.
- `npm run test:e2e` — hits the live Postgres mirror. Opt-in.

## Astro docs

Full documentation: https://docs.astro.build

Consult these when working on related tasks:

- [Adding pages, dynamic routes, or middleware](https://docs.astro.build/en/guides/routing/)
- [Working with Astro components](https://docs.astro.build/en/basics/astro-components/)
- [Adding styles or using Tailwind](https://docs.astro.build/en/guides/styling/)
