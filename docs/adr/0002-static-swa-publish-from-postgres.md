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
- **The build connects with the existing credential, and nothing more.** No
  Azure login, no firewall automation, no separate database role. The mirror's
  firewall already admits GitHub-hosted runners, so a DSN in GitHub Secrets is
  the whole of it.

  This was measured, not assumed. `.github/workflows/db-reachability.yml`
  connected from a runner at `172.172.206.16` in under a second — an Azure
  address, because GitHub's hosted runners run on Azure and the server admits
  Azure traffic. The reachability is therefore incidental rather than
  guaranteed: GitHub could move runner capacity off Azure and the build would
  stop connecting. That is survivable, because the build fails rather than
  publishing a partial site, and SWA keeps serving the previous deploy. Rerun
  the probe if a publish ever starts failing to connect — it distinguishes a
  firewall drop from a rejected credential.

  Two things were considered and dropped once the measurement came in: an
  **ephemeral firewall rule** opened via an OIDC federated credential, and a
  **SELECT-only role** for CI. Both solve problems this setup does not have —
  and the first was not even available, since the server lives in a different
  Azure tenant from the one the SWA is in, so no principal here can manage its
  firewall. The accepted cost is that the CI credential can write to the
  mirror, and that the mirror is reachable from anywhere inside Azure.
- **The Current billboard is data-derived, from run evidence.** The newest day
  whose `scrape_runs` row for that chain has `status = 'ok'` and a
  `finished_at` at or before the cutoff, joined through `showtimes.run_id`.
  Never `date.today()` and never `CURRENT_DATE`.
- **The site is public.** No authentication, no roles, no login. Anyone with
  the URL reads it.

  This reverses an earlier decision to gate it behind an invited `reader`
  role. That configuration worked, but only for someone holding an
  invitation: signing in does not grant a custom role, so an authenticated
  visitor without one 401s, gets redirected to a login that is already
  satisfied, and loops. The choice was between explaining that to every
  reader and not having readers at all. Publishing the scraped billboards
  openly is a deliberate trade, not an oversight.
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
- **Entra ID tokens for the database**, minted from an OIDC identity, so no
  database credential is stored at all. Genuinely stronger, and moot here: the
  server is in a different tenant from the SWA, so there is no local identity
  to federate, and the build already connects without one. It remains the
  upgrade path if the credential story ever needs hardening.
- **Self-hosted GitHub runner on the VM.** Would have removed a firewall
  problem that turned out not to exist, at the price of keeping alive the
  machine this migration exists to retire.
- **Opening the firewall for GitHub's published IP ranges.** Hundreds of
  CIDRs, past the flexible-server rule limit, rotated on GitHub's schedule.
  Unnecessary in any case — the runners already get through.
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
- GitHub Secrets becomes a place a write-capable database credential lives,
  and it is the same credential the Pi and the VM use. Rotating it means
  rotating it in three places at once.
- `scrape_runs` stops being diagnostic-only and becomes load-bearing: if the
  scraper ever stops writing a finish row, or writes one with a status other
  than `ok`, the affected chain's landing quietly stops advancing.
- Nothing outside a build ever reads the mirror, so the only thing keeping the
  firewall as permissive as it is now is the build itself. If that permissive
  rule is ever tightened, the publish breaks — loudly, at build time, which is
  the right place for it to break.
