# movie_webapp

Fully static Astro site, published to Azure Static Web Apps. See `README.md`
for the full project doc and ADR-0002 for the architecture.

## Development

Start the dev server in background mode so it doesn't tie up the
terminal:

```
astro dev --background
```

Manage with `astro dev status`, `astro dev logs`, `astro dev stop`.

## Data flow

Every page is prerendered at build time against the Postgres mirror. There is
no server and no runtime database access.

- `/` and `/cinemex` render the Current billboard via
  `src/lib/build/snapshot.ts` (a port of `theater_scraper/dashboard`).
- `/day/[date]` and `/cinemex/day/[date]` prerender every archive day via
  `getStaticPaths`, using the reduced view in `src/lib/queries.ts`.

Two invariants worth not breaking:

- **Dates never come from a clock.** `src/lib/billboard.ts` derives them from
  scrape evidence. `archiveDays()` feeds the picker, `currentBillboard()`
  feeds the landings, and they are deliberately different predicates.
- **Query cost is flat in the size of the archive.** Data is fetched in
  `getStaticPaths`, which runs once, not in page bodies, which run per page.
  Check with `CINEPOLIS_PG_DEBUG=1 npm run build`.

The `chain` toggle and `date` picker in `src/components/` cover the two filter
dimensions. Reduced-view semantics for both Cinemex and historical dates are
documented in ADR-0001.

## Testing

- `npm test` — unit tests. Fast, no network.
- `npm run test:e2e` — hits the live Postgres mirror. Opt-in.
- `npm run diff:snapshot` — TypeScript builder vs the Python one. This is the
  cutover gate; needs Python 3.13.
- `npm run check:staleness` — is the Current billboard still advancing?

## Astro docs

Full documentation: https://docs.astro.build

Consult these when working on related tasks:

- [Adding pages, dynamic routes, or middleware](https://docs.astro.build/en/guides/routing/)
- [Working with Astro components](https://docs.astro.build/en/basics/astro-components/)
- [Adding styles or using Tailwind](https://docs.astro.build/en/guides/styling/)
