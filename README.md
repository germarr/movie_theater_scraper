# Mexican Cinema Scraper

Daily scraper for Mexico's two largest cinema chains, calling each site's own
API directly to collect:

- **Theaters** — every cinema with city, state, coordinates
- **Movie catalog** — movies playing at each theater with formats + languages
- **Showtimes (opt-in)** — per-showing datetime, format, language, screen

| | Cinépolis | Cinemex |
|---|---|---|
| Transport | GraphQL behind Cloudflare | plain REST JSON |
| Auth | `x-apikey`, auto-refreshed via headed Playwright on 401 | static `X-API-Consumer-Key` |
| Theaters | 501 | 279 |
| Forward window | ~16-25 days | ~6 weeks incl. pre-sales |
| Defences needed | TLS impersonation, batching, session recycling | keep concurrency ≲ 8 |

Both chains write to **one** SQLite database, distinguished by a `chain`
column on `theaters` / `movies` / `scrape_runs`. Everything downstream keys on
the integer `theater_id` / `movie_id`, which stay globally unique, so
`showings` and `showtimes` need no chain column of their own.

Data lands in local SQLite for later analysis (e.g. with the included
marimo notebook).

### Adding a third chain

Write a `ChainAdapter` (see `theater_scraper/chains/base.py`) exposing
`discover_theaters` / `scrape_catalog` / `scrape_showtimes`, drop it in
`theater_scraper/chains/<name>/`, and register it in `chains/__init__.py`.
The retry, circuit-breaker, session-recycling, batching and database layers
are chain-agnostic and need no changes.

## Setup

```bash
uv sync --extra dev
# Only needed if you expect the api-key to rotate (fallback path):
uv run playwright install chromium
```

## Run

```bash
# Full scrape — catalog only, all theaters (defaults to Cinépolis)
uv run python main.py

# Catalog + per-showing times (opt-in)
uv run python main.py --showtimes

# The other chain
uv run python main.py --chain cinemex --showtimes
```

`--chain` also picks that chain's tuned defaults for concurrency, batch size,
batch sleep and session recycling, since Cinépolis needs Cloudflare defences
that would only waste time against Cinemex. An explicit flag or `CINEPOLIS_*`
env var still overrides them.

No browser windows open under normal operation. Data lands in
`data/cinepolis.db` (both chains — the filename predates the second chain).
Logs stream to stderr and `logs/scraper.log`.

**Performance:** all runs use batching by default (30 theaters per batch,
45 s pause between batches) so sustained load stays below Cloudflare's
rolling rate limit. For ~500 theaters catalog + showtimes: expect ~15-25
minutes end-to-end. Tune with `--batch-size` / `--batch-sleep` (or the
`CINEPOLIS_BATCH_SIZE` / `CINEPOLIS_BATCH_SLEEP` env vars). Small runs
(anything under one batch size) skip the sleep entirely.

**Circuit breaker:** if the API returns 5 consecutive HTTP 429s
(configurable via `--max-consecutive-429` or `CINEPOLIS_MAX_CONSECUTIVE_429`),
the run aborts with `scrape_runs.status='aborted_rate_limited'` and
exit code 2. Any single 200 resets the counter. Prevents an already-
throttled run from grinding through hundreds of doomed requests.

**HTTP session recycling:** Cloudflare tracks per-connection request
budget of ~150 requests per (IP, TLS fingerprint) session. To keep
running past that wall without restarting the process, the client
recycles its underlying HTTP session between batches once the request
count exceeds `--recycle-after` (default 140, configurable via
`CINEPOLIS_RECYCLE_AFTER`). Sleeping alone does not extend capacity —
recycling the connection is what resets the budget. Set to `0` to
disable.

**Dark theaters:** theaters returning empty catalogs (no movies playing)
have a `consecutive_empty_scrapes` counter. After 3 consecutive empties,
they're skipped for the next 7 days so we don't burn calls on dark
locations. Any non-empty result resets the counter. Force a re-check
with `--force-recheck-dark`.

**Resume after an aborted run:** use `--skip-fresh` to skip theaters
whose `last_scrape_at` is on or after today's local date. Handy after
the circuit breaker fires — just re-run with `--skip-fresh` and it only
scrapes the theaters that hadn't been reached yet:

```bash
uv run python main.py --showtimes --skip-fresh
```

Combine with `--force-recheck-dark` if you also want the flagged empties
in the mix.

## API-key auto-refresh

The scraper reads Cinépolis's static `x-apikey` from `./data/apikey.txt`
(or falls back to a bundled default on first run). If Cinépolis rotates
the key, the next request will return HTTP 401 — the scraper then opens
Chromium via Playwright, sniffs the current key from a real request, and
saves it to disk. Subsequent runs use the refreshed key.

If refresh fails (Playwright not installed, browser can't launch, etc.),
the whole run fails with an informative error.

## Configuration

All settings are optional environment variables:

| Variable                       | Default                | Purpose                          |
|--------------------------------|------------------------|----------------------------------|
| `CINEPOLIS_DB_PATH`            | `./data/cinepolis.db`  | SQLite file location             |
| `CINEPOLIS_CONCURRENCY`        | `3`                    | Concurrent API request workers   |
| `CINEPOLIS_LOG_PATH`           | `./logs/scraper.log`   | JSON log destination             |
| `CINEPOLIS_LOG_LEVEL`          | `INFO`                 | structlog level                  |
| `CINEPOLIS_MAX_RUN_MINUTES`    | `45`                   | Whole-run soft limit             |
| `CINEPOLIS_BATCH_SIZE`         | `30`                   | Theaters per batch               |
| `CINEPOLIS_BATCH_SLEEP`        | `45`                   | Seconds to pause between batches |
| `CINEPOLIS_MAX_CONSECUTIVE_429`| `5`                    | Abort run after N consecutive 429s|
| `CINEPOLIS_RECYCLE_AFTER`      | `140`                  | Recycle HTTP session after N requests |
| `CINEPOLIS_SNAPSHOT_PATH`      | `./data/dashboard_snapshot.json` | Pi FastAPI's legacy unchained snapshot path |
| `CINEPOLIS_SNAPSHOT_PATH_TEMPLATE` | `./data/dashboard_snapshot_{chain}.json` | Template; VM writes per-chain files |
| `CINEPOLIS_DASHBOARD_SOURCE`   | `sqlite`               | Where the builder reads from (`sqlite` on Pi, `postgres` on VM) |
| `CINEPOLIS_STATIC_DIR`         | `./frontend/src`       | Directory served at `/static` by the legacy FastAPI |
| `CINEPOLIS_BASELINE_WINDOW_DAYS`| `28`                  | Days of history behind a baseline |
| `CINEPOLIS_BASELINE_BAND_PCT`  | `5.0`                  | Delta within this reads "typical" |
| `CINEPOLIS_BASELINE_SCRAPE_CUTOFF_UTC`| `19:00`         | Days scraped later than this are excluded from baselines |

(The `CINEPOLIS_HEADLESS` variable is unused now that the runtime path
doesn't open a browser; only the api-key refresh does, and it forces
headed because the site blocks headless.)

## Schedule (daily)

Two machines run this project (see the Dashboard section below for the
split). Each is scheduled differently:

### Pi (scraper + sync)

The daily chain runs 10:00 → 11:00, in dependency order:

| When  | What | Installed as |
|-------|------|--------------|
| 10:00 | Cinépolis catalog + showtimes (~15-25 min) | cron |
| 10:30 | Cinemex catalog + showtimes (~2 min) | `cinemex-scrape.timer` |
| 10:45 | SQLite-backed snapshot for the legacy FastAPI | `cinepolis-dashboard-snapshot.timer` |
| 11:00 | SQLite → Postgres mirror | `cinepolis-sync-postgres.timer` |

Everything except the Cinépolis scrape has moved off cron to systemd timers,
for `Persistent=true`: cron silently drops a slot the machine was down for
(that is what skipped the Postgres sync Aug 11-16), whereas a persistent timer
fires the missed run on the next boot.

The 10:45 snapshot rebuild is only useful while `theater_scraper/web/` is
still deployed here; drop the timer once ADR-0001 Task 18 retires it.

The units live in `deploy/`. Install one with:

```bash
sudo cp deploy/cinemex-scrape.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cinemex-scrape.timer
systemctl list-timers cinemex-scrape.timer     # confirm the next slot
```

The still-on-cron Cinépolis line. `$REPO` is
`/home/gerardomartinez/movie_theater_scraper` and `$UV` is
`/home/gerardomartinez/.local/bin/uv` — cron gets a minimal PATH, so both
need to be absolute:

```
0 10 * * * cd $REPO && $UV run python main.py --skip-fresh --batch-size 150 --showtimes >> logs/showtimes.log 2>&1
```

### Dashboard (GitHub Actions → Azure Static Web Apps)

Nothing is scheduled for the dashboard. The publish is triggered by data
arriving: `sync_postgres.py` fires a `repository_dispatch` on GitHub when the
mirror finishes, and `.github/workflows/publish.yml` renders every page from
the mirror and uploads the result. Pushing code publishes too — shipping code
and refreshing data are the same event here (ADR-0002).

That means a failed scrape produces no sync, no dispatch and no publish, so
the site keeps serving the last good day rather than publishing a hole. The
cost of that design is silence when something breaks, which is what
`.github/workflows/staleness.yml` exists to catch: it runs daily and fails
loudly if the Current billboard stops advancing.

The Pi needs one extra credential for the trigger — a fine-grained PAT with
`contents: write` — in its `.env`:

```
GITHUB_DISPATCH_TOKEN=github_pat_...
# Optional; defaults to germarr/movie_theater_scraper
GITHUB_DISPATCH_REPO=germarr/movie_theater_scraper
```

Without it the sync still runs and simply skips the trigger, which is what
you want on a laptop. `--no-dispatch` forces that off explicitly.

Back on the Pi, seat capture is not currently installed — enable if you
want automated seat data:

```
# Every-5-min seat snapshot during operating hours (CDMX only)
*/5 10-23 * * * cd $REPO && $UV run python scripts/snapshot_upcoming.py >> logs/snapshot_seats.log 2>&1

# Optional time-series capture for one specific theater (many rows per screening)
*/5 * * * * cd $REPO && $UV run python scripts/snapshot_ts.py --theater cinepolis-perisur-cdmx >> logs/seat_ts.log 2>&1
```

The `cd` matters: `sync_postgres.py` resolves both `./.env` and
`./data/cinepolis.db` relative to the working directory.

The **time-series script** (`snapshot_ts.py`) writes to the separate
`seat_timeseries` table — one row per (screening, tick), not one row
per screening ever. Use it when you want to plot occupancy building up
over time. Run it against a single theater at a time; run multiple
instances for different theaters if you want.

The seat-snapshot cron reads today's screenings from the DB, finds any
starting in the next ~10 min that haven't been snapshotted yet, and
writes one `seat_snapshots` row per screening. Idempotent — safe to
re-run any time. First-write-wins: each screening ever gets exactly one
row in `seat_snapshots`, taken as close to showtime as the cron window
allows.

**Laptop note:** cron only fires while the machine is awake. If you want
to catch late-evening shows even when the laptop lid is closed, wrap the
snapshot cron in `caffeinate` or leave the machine plugged in with
"Prevent automatic sleeping on power adapter" enabled in System Settings.

## Data model

Tables:

- `theaters` — one row per theater; `UNIQUE(chain, external_id)`
- `movies` — one row per movie currently in circulation, per chain;
  `UNIQUE(chain, external_id)`. The same film playing at both chains is two
  rows — there is no cross-chain film identity yet.
  `director` / `cast_list` / `country` / `year` are Cinemex-only (Cinépolis's
  API doesn't publish them); `release_date` is Cinépolis-only (Cinemex's
  `date_created` is a CMS stamp, not a release date).
- `showings` — one (theater, movie, date) row with `formats` and `languages`
  as CSV; today only
- `showtimes` — **opt-in via `--showtimes` flag**; one row per actual
  showing (theater × movie × datetime × format × language × screen);
  ~16-25 days ahead per theater
- `seat_snapshots` — **populated by `scripts/snapshot_upcoming.py`**;
  one row per screening ever (PRIMARY KEY on `(cinema_vista_id,
  session_id)`), taken close to showtime. Fields: `sold`, `total_seats`,
  `minutes_before`, per-area breakdown as JSON.
- `seat_timeseries` — **populated by `scripts/snapshot_ts.py`** (opt-in,
  per-theater); many rows per screening, one per cron tick, for
  time-series analysis of how occupancy builds up.
- `scrape_runs` — one row per invocation, with counts and status
- `theater_scrape_failures` — per-run, per-theater failure log

## Postgres mirror (`movies_prod`)

**Postgres is the system of record.** The SQLite file is the scraper's local
working store and is treated as disposable — it lives on an SD card in a
machine that loses power, and `scripts/sync_from_postgres.py` can rebuild it
from the mirror at any time.

`scripts/sync_postgres.py` pushes SQLite into Postgres out-of-band, so a
database outage can never fail a scrape — the next sync just catches up, and
the watermark makes an arbitrarily long gap a no-op to recover from.

Credentials come from `./.env` (gitignored; copy `.env.example`):

```bash
cp .env.example .env   # then fill in PGHOST / PGUSER / PGPASSWORD
```

```bash
# One-time, if the database doesn't exist yet
uv run python scripts/sync_postgres.py --create-database

# Incremental — the normal path. Resumes from the last watermark;
# the first run has none, so it copies everything.
uv run python scripts/sync_postgres.py

# Rescan every row (still idempotent, just slower)
uv run python scripts/sync_postgres.py --full

# Row counts on both sides
uv run python scripts/sync_postgres.py --verify
```

Every table goes through a TEMP staging table (fed by `COPY`) and merges with
a single `INSERT ... ON CONFLICT`, so re-running is a no-op and an interrupted
run is fixed by running it again. Each table commits separately, so a partial
run keeps the work it finished.

**Types.** The mirror uses native Postgres types rather than SQLite's TEXT:
`date` / `time` for `show_date` / `show_time`, `jsonb` for `by_area_json`,
and — matching how the scraper actually writes them — `timestamptz` for the
UTC columns (`scraped_at`, `started_at`, `finished_at`, `last_scrape_at`)
but plain `timestamp` for the naive local wall-clock ones (`show_datetime`
is cinema-local, `taken_at` is the scraping machine's clock). Keeping those
two naive preserves `minutes_before` arithmetic exactly as SQLite has it.

**Ids.** `theaters.id`, `movies.id` and `scrape_runs.id` are stable in SQLite
(rows are never deleted) and carry over verbatim, so every foreign key lines
up. `showings.id` and `showtimes.id` churn — those tables are
delete-and-reinsert per scrape — so Postgres generates its own and the sync
matches on the natural key instead.

**Deletions — there are none.** `sync_postgres.py` can never delete from the
mirror; the capability was removed deliberately, and
`test_the_sync_can_never_delete_from_the_mirror` keeps it that way. Postgres
is the durable copy and SQLite sits on an unreliable Pi, so a delete driven
by a stale or partially-scraped local file could silently destroy history.

Consequently **Postgres holding more rows than SQLite is the expected steady
state, not drift.** `showings` and `showtimes` are delete-and-reinsert per
scrape, so SQLite drops rows the mirror keeps. Two kinds:

- **cancellations** — a screening pulled from the billboard.
- **relabels** — the natural key excludes `session_id`, so a re-scrape that
  changes `screen` (NULL → `'5'`) or `format` (2D → 3D) at the same
  `show_datetime` *inserts a second row* rather than updating.

That surplus is reconciled at **restore** time instead. `RESTORE_SQL` in
`sync_from_postgres.py` reconstructs the as-of-latest-scrape view, keeping
one row per `(theater_id, show_date)` at that day's newest scrape stamp:

```bash
# Rebuild SQLite from the mirror (dashboard-safe: cancelled and superseded
# rows are filtered out)
uv run python scripts/sync_from_postgres.py
uv run python scripts/sync_from_postgres.py --dry-run    # build, don't swap

# Every mirrored row, surplus included. Analysis only — NOT dashboard-safe.
uv run python scripts/sync_from_postgres.py --full-history
```

Restore is non-destructive to the system of record: it only reads, and the
next forward sync is append-only, so it neither deletes the filtered-out rows
nor re-imports them.

The filter's grain matters and is easy to get wrong. It must be
`MAX(scraped_at)` per **`(theater_id, show_date)`**, never per theater: the
scraper only deletes `show_date >= today`, so past dates keep the stamp of
the day they were last scraped, and a per-theater maximum judges the whole
28-day dashboard baseline stale — measured, it keeps 146,186 of 437,918 rows.
`theaters.last_scrape_at` is likewise wrong for this: it is written only by
the catalog worker, never the showtimes worker.
`test_restore_filter_is_the_identity_on_the_live_database` pins both.

Schema drift between `db.SCHEMA`, `pg.PG_SCHEMA` and the sync's table specs
is caught by `tests/test_pg_sync.py` — no database connection needed. **Add a
column to `db.py` and those tests fail until you mirror it.**

## Targeting a subset of theaters

```bash
# By slug (inline or via file)
uv run python main.py --theaters cinepolis-ajusco-cdmx,cinepolis-vip-mitikah-cdmx
uv run python main.py --theaters-file theaters.csv

# By city (case-insensitive)
uv run python main.py --city CDMX
uv run python main.py --city CDMX,Monterrey,Guadalajara

# By state
uv run python main.py --state "Ciudad de México,Jalisco"

# Also scrape per-showing times
uv run python main.py --city CDMX --showtimes
```

## Regenerating theaters.csv

```bash
sqlite3 -header -csv data/cinepolis.db \
  "SELECT external_id, name, city, state, latitude, longitude, url
   FROM theaters ORDER BY state, city, name;" > theaters.csv
```

Or fill in the `state` column from lat/lng via Nominatim reverse geocoding:

```bash
uv run python scripts/backfill_state.py --csv theaters.csv
```

To go the other way — push the CSV's states back into a database whose
`theaters.state` is empty — use the CSV importer instead. It's a plain UPDATE
rather than 500 geocodes at 1/second, and `upsert_theater` merges with
`COALESCE(excluded.state, state)` so the values survive later scrapes:

```bash
uv run python scripts/backfill_state_from_csv.py --dry-run
uv run python scripts/backfill_state_from_csv.py
```

## Dashboard

Two services, one being replaced by the other. See ADR-0001
(`docs/adr/0001-astro-hybrid-dashboard-with-typescript-postgres-path.md`)
for the architecture and the retirement plan.

### The new dashboard (Azure Static Web Apps)

`movie_webapp/` is a fully static Astro site. Every page — both landings and
every historical day for both chains — is rendered at build time from the
Postgres mirror and served from a CDN. Nothing outside a build ever opens a
database connection. See ADR-0002
(`docs/adr/0002-static-swa-publish-from-postgres.md`).

A chain toggle switches between Cinépolis (full panel set) and Cinemex
(reduced view: headline + films + tables + language breakdown, no rotation /
coming-soon / departed / screen-type / genre / complex-type breakdowns until
Cinemex's vocab table lands). The date picker links straight to the
prerendered day pages; the Current billboard's cell links to the landing,
which is the richer view of the same day.

Dates come from scrape evidence, never from a clock (`src/lib/billboard.ts`).
The **archive** is every day up to the last day a scrape actually ran; the
**Current billboard** is the newest day observed on the day itself, by a run
that finished before the cutoff. A day whose data was only collected in
advance is browsable but never headlined.

```bash
cd movie_webapp
npm run dev                # local dev; needs PG creds (auto-loaded from ../.env)
npm run build              # renders the whole site from the mirror
npm test                   # unit tests, no network
npm run test:e2e           # hits the live mirror, opt-in
npm run diff:snapshot      # TS builder vs the Python one — the cutover gate
npm run check:staleness    # is the Current billboard still advancing?
```

The Python snapshot builder still exists and still runs, but only as the
reference the TypeScript port is diffed against on every publish. Deleting
`theater_scraper/dashboard/build.py`, `queries_pg.py`, the diff harness and
the two interim steps in `publish.yml` is the last act of the cutover.

`npm run diff:snapshot` needs Python **3.13**. On anything below 3.11,
`datetime.fromisoformat` rejects the `+00` offset Postgres renders,
`is_complete_day` swallows the `ValueError`, and every baseline silently
empties — which reads as a port bug. The harness refuses to run there and
says so.

### The legacy dashboard (Pi, FastAPI — being retired)

A single page summarising today's Cinépolis billboard: films playing,
screenings by state, the largest complexes, and the mix by screen type,
language, genre and regular-vs-VIP — each headline number next to a
baseline and a 14-day sparkline.

The page reads a precomputed JSON snapshot and never opens the 106 MB
SQLite file from a request thread. `tests/test_web_isolation.py`
enforces that by asserting `theater_scraper.web` doesn't import the
database layer at all.

```bash
# Build the snapshot by hand (cron already does this at 10:45)
uv run python scripts/build_dashboard_snapshot.py
uv run python scripts/build_dashboard_snapshot.py --date 2026-08-01 --stdout

# Build the stylesheet — output.css is gitignored, so a fresh checkout needs this
cd frontend && npm run buildcss && cd ..

# Serve (dev; the installed service already runs on 8010)
uv run python -m uvicorn theater_scraper.web.app:app --port 8010
```

Routes: `/` (the page), `/api/snapshot` (the raw JSON), `/healthz` (returns
503 when the snapshot is missing or more than 36 h old, so a silently failed
cron gets caught).

### Legacy service

Installed and enabled at boot as `cinepolis-dashboard`, listening on **8010**
(80, 443, 8000, 8080, 6001 and 6002 all belong to the Coolify/Traefik stack).
Scheduled for decommission once the Astro app has run solo for two weeks
(see ADR-0001 Task 18).

```bash
sudo systemctl status cinepolis-dashboard
sudo systemctl restart cinepolis-dashboard
sudo journalctl -u cinepolis-dashboard -f
```

The unit lives in `deploy/cinepolis-dashboard.service`; edits there need a
`sudo cp` to `/etc/systemd/system/` plus `systemctl daemon-reload`.

It binds `0.0.0.0` and this box has no host firewall, so the page is reachable
from anything that can route to the Pi. Nothing on it is secret — it is public
cinema listings — but there is no auth, so don't put anything sensitive on this
port later without adding some.

### Movie artwork and release dates

`scripts/backfill_movie_media.py` pulls the national catalog (one request per
category, not one per theater) and fills in `poster_url`, `release_date`,
`original_name` and `distributor`. The daily scrape learns these too, but only
for films it happens to see and only from the next run onward, so run this once
after a fresh checkout:

```bash
uv run python scripts/backfill_movie_media.py --dry-run
uv run python scripts/backfill_movie_media.py --check-urls 5
```

Posters live in Cinépolis's Pimcore DAM. The API returns a path and a filename
separately, and the path carries an instance prefix the CDN refuses to serve —
`parse.poster_url_from_media` handles the assembly. We store the medium
(107×160, ~15 KB) rather than the large (720×1022, ~350 KB); at twenty-odd
cards a page that is the difference between 350 KB and 8 MB.

Four things worth knowing about the numbers:

- **Baselines compare against the median of recent complete days.** A day only
  counts if its scrape finished before `CINEPOLIS_BASELINE_SCRAPE_CUTOFF_UTC`
  — the API stops returning showtimes that have already started, so a late
  scrape reports a short day rather than a slow one. 2026-07-25 finished at
  20:06 UTC and is excluded for exactly that reason.
- **The film count deliberately has no above/below verdict.** It swings with
  the release calendar (Thursday openings, one-off event screenings), so a
  median comparison would flag every Thursday as abnormal. The number and its
  sparkline are shown; the judgement is withheld until same-weekday history is
  deep enough to mean something.
- **Per-film movement is week-over-week, never a rolling average.** Cinépolis
  rotates the billboard on Thursdays, and a 7-day mean straddles a rotation and
  reports the calendar as if it were a trend. Each card compares against the
  same weekday a week earlier; a film that wasn't playing then shows no delta
  rather than "+100%".
- **"New this week" uses `movies.release_date`, never `first_seen_date`.**
  `first_seen_date` is when the title entered *our* catalog — for most rows
  that's just the day scraping began, and for pre-sale titles it can lead the
  first showtime by a month. `release_date` is the real theatrical date from
  the API. A film is new if it released on or after the most recent Thursday,
  less a day of lead for Wednesday previews (Spider-Man opened Wednesday
  2026-07-29, the day before its rotation). Where no release date is known the
  code falls back to the first showtime we observed and refuses to call a film
  new if that equals the earliest date in the database — otherwise a young
  database labels its entire billboard as new.

## Tests

```bash
uv run pytest                # unit tests (parser + db + models + config)
uv run pytest -m e2e         # opt-in live smoke test
```
