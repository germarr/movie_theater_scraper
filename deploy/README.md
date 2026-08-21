# Deployment

One machine and one pipeline:

- **Pi** — scrapes both chains into local SQLite, syncs to Postgres, and tells
  GitHub the mirror moved. Still runs the legacy FastAPI at `:8010`. Deploy
  artefacts here that concern the Pi: `cinepolis-dashboard.service` plus three
  timer/service pairs — `cinemex-scrape.*` (10:30),
  `cinepolis-dashboard-snapshot.*` (10:45) and `cinepolis-sync-postgres.*`
  (11:00). Each `.service` carries its own install commands in a header
  comment. The 10:00 Cinépolis scrape is the one job still on cron; see the
  root README for the full chain.
- **Dashboard** — no machine. GitHub Actions renders the whole site from the
  Postgres mirror and uploads it to Azure Static Web Apps. See ADR-0002.

`movie-webapp.service` is retained only for the duration of the cutover; the
VM it describes no longer serves anything. See *Retiring the VM* below.

## Dashboard deployment

There is nothing to install. `.github/workflows/publish.yml` runs on:

- `repository_dispatch` (`mirror-updated`) — fired by `sync_postgres.py` when
  the Pi finishes mirroring. This is the normal path, and it ties publishing
  to data arriving rather than to a clock.
- a push to `main`
- manual `workflow_dispatch`

**`repository_dispatch` and `workflow_dispatch` only run workflows that exist
on the default branch.** GitHub accepts the API call with `204 No Content`
either way, so a dispatch aimed at a workflow living only on a feature branch
succeeds and silently does nothing. If the Pi reports `publish triggered ...
(204)` and no run appears, check that `publish.yml` is on `main`.

Secrets it needs, already set on the repository:

| Secret | What |
|---|---|
| `CINEPOLIS_PG_DSN` | libpq URL for the mirror, `?sslmode=require` |
| `AZURE_SWA_DEPLOYMENT_TOKEN` | from `az staticwebapp secrets list` |

The build reaches Postgres with that credential and nothing else — no Azure
login, no firewall rule. GitHub's hosted runners execute on Azure and the
server admits Azure traffic, which was measured rather than assumed. Rerun
`.github/workflows/db-reachability.yml` if a publish ever fails to connect; it
distinguishes a firewall drop from a rejected credential.

### The Pi's publish trigger

Add to the Pi's `.env`:

```
GITHUB_DISPATCH_TOKEN=github_pat_...   # fine-grained PAT, contents: write
```

Absent token means the sync runs and skips the trigger, which is the right
behaviour on a laptop. `--no-dispatch` forces that off explicitly. A failed
dispatch is logged, never fatal: the mirror succeeded either way, and a
trigger that stops working is caught by the staleness workflow rather than by
failing the sync.

### Site access

The site is public. `movie_webapp/public/staticwebapp.config.json` declares no
routes and no roles, so every URL is served to anyone who asks.

It was briefly gated behind an invited `reader` role. Worth knowing why that
came out, in case anyone reaches for it again: a custom role is granted only
by an accepted invitation, never by signing in. So an authenticated visitor
without one still 401s -- and if the 401 is mapped to a login redirect, they
bounce to a login that is already satisfied and loop forever. Gating that
works needs the 401 to serve a page explaining the situation, not a redirect.

### Monitoring

`.github/workflows/staleness.yml` runs daily at 18:00 UTC and fails if the
Current billboard has not advanced within 36 hours. That is the only thing
that turns a broken scrape, sync or dispatch into a visible failure — a stale
static site is indistinguishable from a fresh one apart from its date.

## Retiring the VM

The VM's Python builder is still the reference the TypeScript port is diffed
against on every publish. Once those have agreed for several consecutive days:

1. Delete the interim steps in `.github/workflows/publish.yml` (marked
   `---- interim ----`) and `movie_webapp/scripts/diff-snapshot.ts`.
2. Delete `theater_scraper/dashboard/build.py`, `queries_pg.py`,
   `chain_config.py` and `scripts/build_dashboard_snapshot.py`.
3. Delete `scripts/gen_dashboard_fixtures.py` and the fixtures under
   `movie_webapp/src/lib/build/__fixtures__/` — they capture the behaviour of
   code that no longer exists.
4. On the Pi: `sudo systemctl disable --now cinepolis-dashboard-snapshot.timer`.
5. Delete `deploy/movie-webapp.service` and decommission the VM.

## Cutover from the Pi FastAPI

See ADR-0001 Task 18. Summary:

1. Dashboard live and rendering correct data.
2. Public DNS points at the Static Web App.
3. Watch for a week.
4. On the Pi: `sudo systemctl disable --now cinepolis-dashboard`.
5. Two weeks later: delete `theater_scraper/web/`, `frontend/`,
   `deploy/cinepolis-dashboard.service`, `tests/test_web_isolation.py`,
   `tests/test_web_app.py`, and the FastAPI-related rows in `pyproject.toml` /
   `uv.lock`. Also `theater_scraper/dashboard/queries.py` — its only consumer
   was the Pi's cron path, which no longer runs.
