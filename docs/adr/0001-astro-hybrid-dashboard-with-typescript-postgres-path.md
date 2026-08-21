# Astro hybrid dashboard, TypeScript for the SSR/Postgres path

> **Partly superseded by [ADR-0002](./0002-static-swa-publish-from-postgres.md).**
> The rendering model, the hosting target and the Python/TypeScript split are
> no longer current: the dashboard is fully prerendered onto Azure Static Web
> Apps and reads Postgres only at build time. The chain rollout (β) and the
> reduced-view semantics below still stand.


The FastAPI dashboard at `theater_scraper/web/` serves one page from a
precomputed JSON snapshot. We want to add a date picker and a chain toggle
without giving up the "cheap static file rebuilt daily" model — so the
FastAPI service is being replaced by a hybrid Astro app in `movie_webapp/`.
See the Hosting bullet and Amendment 1 — the app ships on a separate VM,
not on the Pi as originally decided.

## Decision

- **Rendering: hybrid Astro.** *(Superseded by ADR-0002 — now fully static.)* `/` and `/cinemex` are SSG, prerendered daily
  from the two snapshot JSONs. `/day/[date]` and `/cinemex/day/[date]` are
  SSR — `export const prerender = false`. A "today" pick from the date UI
  302s to the corresponding static landing rather than running the SSR path
  for a date the snapshot already covers.
- **Snapshot files: one per chain.** *(Superseded by ADR-0002 — no JSON artefact; aggregates are computed at build time.)* `data/dashboard_snapshot_cinepolis.json`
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
- **SSR SQL lives in TypeScript** *(Superseded by ADR-0002 — there is no SSR; TypeScript owns all reads.)*, in the Astro app, against Postgres,
  using Porsager's `postgres` driver. Not reused from Python — the reduced
  view is ~5–7 queries, and SQLite date functions in `queries.py` don't
  translate anyway. Split becomes clean: **Python owns batch/cron; TypeScript
  owns request/interactive.**
- **Hosting: a separate VM.** *(Superseded by ADR-0002 — Azure Static Web Apps.)* (Amended — originally "same Pi, port :8011".)
  `movie-webapp.service` runs the Node standalone build on the VM at
  **:8321**, as a peer of the Pi rather than a neighbour of
  `cinepolis-dashboard`. The Pi is untouched: it keeps scraping into SQLite,
  syncing to Postgres, and serving the legacy FastAPI at :8010 until Task 18
  retires it. The VM runs Node 22 plus the Python snapshot builders its cron
  invokes with `--source postgres`; it has no SQLite. Snapshot JSONs are baked
  into `dist/` at build time; Postgres credentials come from the repo-root
  `.env` via systemd `EnvironmentFile=`. The repo ships no reverse-proxy
  config — the VM's existing proxy fronts :8321.
- **Cutover: parallel then delete.** Both services run in parallel through
  the buildout. When Astro reaches parity, the public `/` route flips from
  the Pi's :8010 to the VM's :8321. `theater_scraper/web/` and its Jinja
  templates get deleted two weeks after the flip. The `frontend/` Tailwind
  pipeline goes with it — Astro runs its own Tailwind via
  `@tailwindcss/vite` against Astro components.

## Rejected alternatives

- **Pure SSG with all historical days pre-rendered.** *(Reversed by ADR-0002 — batched queries remove the build-cost objection.)* Explodes build time
  and silently caps the picker at N days.
- **Full SSR always.** Kills the cheap-static-daily-file benefit for zero
  new capability.
- **SSG plus separate small Python API.** Two runtimes to reason about
  instead of one, an extra systemd unit, an extra HTTP hop, and no
  meaningful code reuse from `queries.py` since the SQL dialect is different
  anyway.
- **Host the Astro app on Cloudflare/Vercel/Netlify.** *(Reversed by ADR-0002 — no request-time database access remains.)* Would require
  opening the Azure Postgres firewall to serverless egress ranges and pay
  latency on every SSR route. A long-lived VM with a warm connection pool is
  worth more than edge deployment for a dashboard with ~one user. (This
  argued for the Pi originally; it applies unchanged to the VM.)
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
- The VM grows a Node 22 runtime and a daily Astro build step in cron. The
  Pi's runtime is unchanged.
- Postgres credentials read from `.env` by three processes now
  (`sync_postgres.py`, `sync_from_postgres.py`, and the Astro Node process).

## Amendments

### 1. Hosting moved from the Pi to a separate VM, port :8011 → :8321

*2026-08-21.* The original decision put the Astro service on the Pi beside
the scraper. It ships on its own VM instead: the Pi keeps the scrape/sync
workload and its SQLite working store, while the VM reads only the Postgres
mirror. This is coherent — the mirror is already the system of record, so
the app needs nothing the Pi holds — but the move was made in `8fe46e7`
without a recorded rationale, and this amendment documents the topology
rather than reconstructing the reasoning behind it.

The port moved separately, in `c12cadf`: VS Code Helper binds :8011 (and
:4321) on macOS, silently stealing the traffic `npm run dev` expects, which
surfaced as a blank page in local development. 8321 is the default in
`astro.config.mjs`, the systemd unit, and the docs.

Superseded text is retained above with an "(Amended)" marker; the deploy
artefacts in `deploy/` are authoritative for current topology.
