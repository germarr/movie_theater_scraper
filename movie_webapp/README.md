# Movie dashboard (Astro)

Fully static Astro 7 site, published to Azure Static Web Apps by GitHub
Actions. Every page is rendered at build time from the Postgres mirror, so
nothing outside a build ever opens a database connection. The Pi still scrapes
and syncs to Postgres, untouched.

See ADR-0002 for the architecture; ADR-0001 for the hybrid era it replaced.

- `/` and `/cinemex` render the **Current billboard** — the newest day the
  scraper observed on the day itself, by a run that finished before the
  cutoff. Full panel set for Cinépolis; reduced for Cinemex.
- `/day/[date]` and `/cinemex/day/[date]` are prerendered for **every day in
  the archive**, showing the reduced view (headline totals, top films,
  state/theater tables, language breakdown; deliberately no baselines /
  sparklines / rotation — those are "as of now" and stop meaning anything once
  the date is not current).
- Unrouted dates 404 at the CDN. There is no `/pick` endpoint any more: the
  picker links directly to pages that exist.

## Dates come from data, never from a clock

`src/lib/billboard.ts` is the single source of date truth, and it reads no
clock at all. This matters because the app previously had three that
disagreed — `date.today()` on the builder's machine, `CURRENT_DATE` on the
Postgres server, and `new Date()` in the landing.

| | |
|---|---|
| `archiveDays()` | every day up to the last day a scrape actually ran — what the picker offers |
| `completeDays()` | days observed on the day itself, `status='ok'`, finished before the cutoff |
| `currentBillboard()` | the newest complete day — what the landings render |

The two predicates differ on purpose. A day whose data was only collected in
advance (the scraper ran on the 14th, captured the 15th, then never ran on the
15th) is stale but not *short*, so it stays browsable and never gets
headlined. Collapsing them would delete a third of the Cinemex archive.

## Dev

```bash
npm ci
npm run dev              # http://localhost:8321
```

Postgres credentials are required for every page now, including the landings.
`astro.config.mjs` auto-loads the repo-root `../.env`, so no manual export is
needed locally; CI supplies `CINEPOLIS_PG_DSN` instead.

Per AGENTS.md: `astro dev --background`, managed via `astro dev status`,
`astro dev logs`, `astro dev stop`.

## Test

```bash
npm test                              # unit; no network
RUN_PG_E2E=1 npm run test:e2e         # hits the live mirror; opt-in
npm run diff:snapshot                 # TS builder vs Python — the cutover gate
npm run check:staleness               # is the Current billboard advancing?
```

`diff:snapshot` needs Python **3.13** (`PYTHON=../.venv/bin/python`). Below
3.11, `datetime.fromisoformat` rejects the `+00` offset Postgres renders,
`is_complete_day` swallows the `ValueError`, and every baseline silently
empties — which looks exactly like a port bug. The harness refuses to run
there and explains why.

## Build

```bash
npm run build            # renders the whole site into dist/
```

`dist/` is a plain directory of static files; there is no server to run. The
publish workflow uploads it as-is.

Set `CINEPOLIS_PG_DEBUG=1` to log and count every statement. A publish should
cost a flat number of queries regardless of how many days the archive holds —
currently ~48. The way that silently stops holding is a query drifting out of
`getStaticPaths` into a page body, where it runs once per page.

## The snapshot builder

`src/lib/build/` is a port of `theater_scraper/dashboard`. Both still run:
every publish diffs them and blocks the deploy if they disagree, because the
failure being guarded is not a crash but a wrong percentile rendering as a
confident verdict.

`src/lib/build/num.ts` exists because Python rounds half-to-**even** and
JavaScript rounds half-away-from-zero. Percentages here are `100 * count /
base`, so exact binary midpoints appear whenever the base is a power of two.

Regenerate the helper fixtures after any change to the Python:

```bash
cd .. && PYTHONPATH=. uv run python scripts/gen_dashboard_fixtures.py
```

It is seeded, so unchanged Python produces an empty diff.

## Environment

- `PGHOST` / `PGPORT` / `PGUSER` / `PGPASSWORD` / `PGDATABASE` / `PGSSLMODE`,
  or `CINEPOLIS_PG_DSN` — required at build time.
- `CINEPOLIS_BASELINE_*`, `CINEPOLIS_MOVIES_*`, `CINEPOLIS_ROTATION_WEEKDAY`,
  `CINEPOLIS_PREVIEW_LEAD_DAYS` — dashboard tuning, shared with the Python
  builder so one override moves both. Note the last two carry no `BILLBOARD_`
  prefix, matching `theater_scraper/config.py`.
- `CINEPOLIS_PG_DEBUG=1` — log every statement.
