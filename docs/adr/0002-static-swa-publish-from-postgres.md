# Static publish to Azure Static Web Apps, rendered from Postgres at build time

The dashboard stops being a hybrid Node service on a VM and becomes a fully
prerendered site on Azure Static Web Apps, built by GitHub Actions directly
against the Postgres mirror. Supersedes the rendering, hosting and
language-split decisions in
[ADR-0001](./0001-astro-hybrid-dashboard-with-typescript-postgres-path.md);
its chain-rollout and reduced-view decisions still stand.

## Decision

- **Rendering: fully static.** `output: 'static'`, no adapter, no server. Both
  landings and every historical day page for both chains are prerendered.
  There is no runtime database access from Azure at all.
- **Aggregates computed at build time in TypeScript.** `astro build` queries
  the mirror and renders. The snapshot JSON artefact and the filesystem read
  in `src/lib/snapshot.ts` go away; so does the Python builder's role in
  serving.
- **Queries are batched across dates, not issued per page.** One
  `GROUP BY show_date` per section returns every day at once, so Postgres
  cost is a flat ~5 queries per publish regardless of how many days exist.
- **Publish is triggered by data, not by the clock.** `sync_postgres.py` fires
  a `repository_dispatch` on the Pi after a successful mirror; that starts the
  build. Code pushes publish too — shipping code and refreshing data are the
  same event.
- **The build reaches Postgres through an ephemeral firewall rule.** The
  workflow authenticates to Azure with an OIDC federated credential, opens a
  rule for the runner's own IP, builds, and removes it in an `if: always()`
  step. No standing network exposure and no stored Azure credential.
- **The build authenticates as a read-only role.** Reaching the server and
  logging into it are separate problems, and OIDC solves only the first. A
  SELECT-only Postgres role exists for CI and its password lives in GitHub
  Secrets; CI never uses the full-privilege user from `.env`. The credential
  is long-lived, but it is useless without a build to run inside the firewall
  window, and read-only even then.
- **The Current billboard is data-derived, from run evidence.** The newest day
  whose `scrape_runs` row for that chain has `status = 'ok'` and a
  `finished_at` at or before the cutoff, joined through `showtimes.run_id`.
  Never `date.today()` and never `CURRENT_DATE`.
- **The site is gated.** `allowedRoles: ["authenticated"]` on `/*` via the
  built-in GitHub provider, on the Free tier.
- **Publishes are unattended; silence is what gets alerted.** GitHub is the
  audit trail, not the approval gate — every publish is a run that can be
  inspected, diffed and re-run. A separate scheduled workflow checks that the
  mirror's newest complete day has advanced within ~36h and fails loudly if it
  has not, so a quiet Pi surfaces as a red run rather than as a dashboard that
  looks fresh and is not.
- **Cutover: parallel then delete.** The VM's Python builder keeps running and
  its JSON is diffed against the TypeScript output until the numbers agree for
  several consecutive days. Only then do `build.py`, `queries_pg.py`,
  `movie-webapp.service` and the snapshot timer get deleted.

## Reversals of ADR-0001

- **"Pure SSG with all historical days pre-rendered — explodes build time and
  silently caps the picker at N days."** The build-time objection assumed one
  set of queries per page. Batched across dates it is ~5 queries total, so
  build cost tracks page *rendering*, not database work. The cap objection is
  answered by rendering every complete day rather than a window. At ~50 KB per
  page and two pages per day, SWA's 250 MB Free-tier ceiling is roughly six
  years out — bounded, but far.
- **"Host the Astro app on Cloudflare/Vercel/Netlify — would require opening
  the Postgres firewall to serverless egress ranges and pay latency on every
  SSR route."** Both halves dissolve when nothing renders at request time:
  the firewall opens for one runner IP for the length of one build, and pages
  are served from a CDN with no database in the path. The warm-connection-pool
  argument for a long-lived VM only has force if requests hit the database,
  and now none do.
- **"Python owns batch/cron; TypeScript owns request/interactive."** With no
  request-time rendering left, the line moves: **Python owns collection and
  mirroring; TypeScript owns everything read.** The cost is porting ~1,100
  lines of aggregation — baselines, verdicts, confidence bands, sparkline
  alignment, rotation, concentration — whose failure mode is numbers that look
  plausible and are wrong. That is what the JSON diff during the parallel
  period exists to catch.

## Rejected alternatives

- **SSR on SWA via Azure Functions.** No Astro adapter for Static Web Apps
  exists — official adapters are Node, Cloudflare, Vercel and Netlify; the
  SvelteKit equivalent has no Astro counterpart. Choosing SSR meant writing
  and maintaining a catch-all Function wrapping the Node handler, against
  SWA's managed-runtime version ceiling and Astro's `node >=22.12` floor. That
  is bespoke infrastructure bought for worse latency than the CDN.
- **Keeping the Python builder and shipping its JSON to CI** (committed, or
  via Blob Storage). No port, but a data artefact crossing machines again, and
  it only covers the landings — the day pages still need TypeScript queries.
- **Porting `is_complete_day` unchanged.** It infers completeness from
  `MAX(showtimes.scraped_at)`, which was sound when the only consumer was a
  baseline filter reading the Pi's own SQLite. Against the mirror it is not:
  when a Cinépolis scrape runs long, the 11:00 sync mirrors a *partial* day
  whose newest row timestamp looks early and therefore passes the cutoff —
  publishing a short day as the Current billboard, which is precisely what the
  rule was written to prevent. Promoting a heuristic from "excluded from
  baselines" to "what the landing shows" raised its blast radius enough to
  justify replacing inference with evidence: a run still in flight has no
  `finished_at`, so the day simply is not current yet.
- **Entra ID tokens for the database**, minted from the same OIDC identity, so
  no database credential is stored at all. Genuinely stronger, and rejected
  only on sequencing: it needs Entra auth enabled on the flexible server, the
  service principal granted a Postgres role, and a third auth branch in
  `db.ts` — front-loaded onto a migration that already carries a 1,100-line
  port. The read-only role is the cheaper 90%; this stays the upgrade path.
- **Self-hosted GitHub runner on the VM.** Removes the firewall problem
  entirely, but keeps alive the machine the migration exists to retire.
- **Allowing all Azure services through the firewall.** GitHub-hosted runners
  do execute on Azure, so it usually works — undocumented, breaks silently
  when GitHub moves capacity, and opens the server to every Azure tenant.
- **A rolling window of recent days.** Bounds output permanently but is
  exactly the silent picker cap ADR-0001 named.
- **Scheduled cron instead of `repository_dispatch`.** Guesses at a time
  rather than observing an event, so a slow scrape publishes a short day.

## Consequences

- The Pi's role is unchanged: scrape into SQLite, mirror to Postgres, and now
  also announce that it did. A Pi that goes quiet leaves the site stale on the
  last good day — visible only because the staleness workflow says so.
- Every publish re-renders all of history even though only one day is new.
  Cheap now, linear in the archive's age.
- A GitHub token on the Pi becomes a way to trigger production publishes.
- The mirror grows a second role, and GitHub Secrets becomes a place database
  credentials live. Both need to appear in whatever rotation habit exists.
- `scrape_runs` stops being diagnostic-only and becomes load-bearing: if the
  scraper ever stops writing a finish row, or writes one with a status other
  than `ok`, the affected chain's landing quietly stops advancing.
- Nothing outside the build ever reads the mirror, so the Postgres firewall
  can stay shut by default rather than allowing a standing application host.
