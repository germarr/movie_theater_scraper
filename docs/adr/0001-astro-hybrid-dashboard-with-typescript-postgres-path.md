# Astro hybrid dashboard, TypeScript for the SSR/Postgres path

The FastAPI dashboard at `theater_scraper/web/` serves one page from a
precomputed JSON snapshot. We want to add a date picker and a chain toggle
without giving up the "cheap static file rebuilt daily" model — so the
FastAPI service is being replaced by a hybrid Astro app in `movie_webapp/`
running on the same Pi, alongside the existing Python cron and scrape stack.

## Decision

- **Rendering: hybrid Astro.** `/` and `/cinemex` are SSG, prerendered daily
  from the two snapshot JSONs. `/day/[date]` and `/cinemex/day/[date]` are
  SSR — `export const prerender = false`. A "today" pick from the date UI
  302s to the corresponding static landing rather than running the SSR path
  for a date the snapshot already covers.
- **Snapshot files: one per chain.** `data/dashboard_snapshot_cinepolis.json`
  and `data/dashboard_snapshot_cinemex.json`, written by two invocations of
  the same builder. Independent failure and no cross-chain pollution in a
  single blob.
- **Chain rollout: β.** The chain toggle exists on day one. Cinépolis renders
  the full dashboard (headline + movies + rotation + coming-soon + departed +
  screen-type / language / genre / complex-type breakdowns + state and
  theater tables). Cinemex renders a **reduced** panel set: headline totals,
  movies list, state and theater tables. The panels that need Cinepolis-
  specific vocab (`SCREEN_TYPE_LABELS`, `IS_VIP_SQL`, non-film prefixes) are
  intentionally absent until the Cinemex-equivalent mappings are built.
- **Historical dates: reduced view only.** The date picker returns a subset —
  headline totals (four numbers, no verdicts, no sparklines), movies list,
  state / theater / breakdown tables. It drops everything that only makes
  sense for "now": baseline verdicts, sparklines, rotation banner,
  coming-soon, departed. Rewriting the "as of any historical date" versions
  of those would produce numbers that look meaningful and aren't.
- **SSR SQL lives in TypeScript**, in the Astro app, against Postgres,
  using Porsager's `postgres` driver. Not reused from Python — the reduced
  view is ~5–7 queries, and SQLite date functions in `queries.py` don't
  translate anyway. Split becomes clean: **Python owns batch/cron; TypeScript
  owns request/interactive.**
- **Hosting: same Pi.** New `movie-webapp.service` systemd unit next to
  `cinepolis-dashboard`, port :8011. Node 22 alongside Python. Reads snapshot
  JSONs from the shared filesystem; reads Postgres credentials from the same
  `.env` the sync scripts already use. Traefik/Coolify routes both.
- **Cutover: parallel then delete.** Both services run in parallel through
  the buildout. When Astro reaches parity, Traefik's `/` route flips to
  :8011. `theater_scraper/web/` and its Jinja templates get deleted two
  weeks after the flip. The `frontend/` Tailwind pipeline goes with it —
  Astro runs its own Tailwind via `@tailwindcss/vite` against Astro
  components.

## Rejected alternatives

- **Pure SSG with all historical days pre-rendered.** Explodes build time
  and silently caps the picker at N days.
- **Full SSR always.** Kills the cheap-static-daily-file benefit for zero
  new capability.
- **SSG plus separate small Python API.** Two runtimes to reason about
  instead of one, an extra systemd unit, an extra HTTP hop, and no
  meaningful code reuse from `queries.py` since the SQL dialect is different
  anyway.
- **Host the Astro app on Cloudflare/Vercel/Netlify.** Would require
  opening the Azure Postgres firewall to serverless egress ranges and pay
  latency on every SSR route. Data locality on the Pi is worth more than
  edge deployment for a dashboard with ~one user.
- **One combined snapshot JSON with `{cinepolis: ..., cinemex: ...}`
  branches.** A Cinemex data bug could take Cinépolis off the air. Two
  files keep the failures independent.
- **Ship Cinemex at full fidelity from day one (γ) or hide it entirely
  behind a "coming soon" toggle (α).** γ delays shipping over a mapping
  table we can grow incrementally; α lies about what the app does.

## Consequences

- The elaborate snapshot builder (`theater_scraper/dashboard/build.py` +
  `queries.py`) must grow a `--chain` parameter and stop hardcoding
  `DASHBOARD_CHAIN = "cinepolis"`. The Cinemex path emits the reduced JSON
  shape until its label/vocab maps exist.
- SQL knowledge lives in two languages — Python for the batch snapshot,
  TypeScript for the reduced historical view. Not identical logic, but
  overlapping: if the top-movies query shape changes, both files touch.
- The Pi grows a Node 22 runtime and a daily Astro build step in cron.
- Postgres credentials read from `.env` by three processes now
  (`sync_postgres.py`, `sync_from_postgres.py`, and the Astro Node process).
