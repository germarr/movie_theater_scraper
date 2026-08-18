# Movie dashboard (Astro)

Hybrid Astro 7 app. Runs on the VM alongside the Python snapshot
builder; the Pi still scrapes and syncs to Postgres, untouched.

- `/` and `/cinemex` are **prerendered** daily from
  `../data/dashboard_snapshot_{chain}.json`. Astro reads the JSON at
  build time and embeds it into static HTML.
- `/day/[date]` and `/cinemex/day/[date]` are **SSR** — they query the
  Postgres mirror via `src/lib/queries.ts` and render the reduced view
  (headline totals, top films, state/theater tables, language
  breakdown; deliberately no baselines / sparklines / rotation).
- `/pick?chain=&date=` is a small SSR endpoint that 302s the date-picker
  submission to the right place (today → landing, else → historical).

See ADR-0001 for the architecture and the FastAPI retirement plan.

## Dev

```bash
npm ci
# Postgres creds required only for the SSR routes; the static landings
# read the snapshot JSONs on disk.
export $(grep -E '^PG' ../.env | xargs)
npm run dev              # http://localhost:8011
```

The AGENTS.md convention: `astro dev --background`; manage via
`astro dev status`, `astro dev logs`, `astro dev stop`.

## Test

```bash
npm test                              # unit (formatters + URL helpers)
RUN_PG_E2E=1 npm run test:e2e         # hits the live mirror; opt-in
```

## Production build

```bash
npm run build
node ./dist/server/entry.mjs          # standalone Node server
```

The systemd unit at `../deploy/movie-webapp.service` runs the second
command as `movie-webapp` on port 8011. See `../deploy/README.md` for
the fresh-VM runbook.

## Snapshots

The two landings are only as fresh as the JSON files on disk. Cron on
the VM writes them from the Postgres mirror:

```
15 11 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py --chain cinepolis --source postgres
16 11 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py --chain cinemex   --source postgres
20 11 * * * cd $REPO/movie_webapp && npm run build && sudo systemctl restart movie-webapp
```

The build step re-freezes the two landings against the fresh JSONs and
restarts the service so the SSR routes reload compiled code too.

## Snapshot missing

`npm run build` will fail loudly if a snapshot file is absent:

```
snapshot not found at .../data/dashboard_snapshot_cinemex.json.
Run the Python builder first:
  uv run python scripts/build_dashboard_snapshot.py --chain cinemex --source postgres
```

This is intentional — silently rendering "no data" would hide a broken
cron for a day. On a fresh checkout, run both builders before
`npm run build`.

## Environment

The Astro process reads:

- `PGHOST` / `PGPORT` / `PGUSER` / `PGPASSWORD` / `PGDATABASE` / `PGSSLMODE`
  (or `CINEPOLIS_PG_DSN`) — for the SSR routes only.
- `CINEPOLIS_SNAPSHOT_PATH_TEMPLATE` — optional override of the JSON path,
  default `../data/dashboard_snapshot_{chain}.json` relative to the process
  CWD (which is `movie_webapp/`).
- `HOST` / `PORT` — server bind, defaults `0.0.0.0` / `8011`.
