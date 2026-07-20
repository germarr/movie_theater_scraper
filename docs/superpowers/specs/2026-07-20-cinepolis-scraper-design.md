# Cinépolis MX Scraper — Design

**Date:** 2026-07-20
**Status:** Approved for implementation planning

## Purpose

Scrape every Cinépolis theater in Mexico once per day and persist the day's
showings — theater, movie, time, format, language, room, booking URL — into
a local SQLite database for later analysis over time.

## Scope

- **Target site:** `https://cinepolis.com/mx`
- **Coverage:** all Cinépolis theaters in Mexico (~400+ locations).
- **Horizon per run:** today's showtimes only.
- **Frequency:** once per day via local `cron` (macOS/Linux).
- **History model:** one row per showing per day; re-running the same day
  replaces that day's rows for each theater as it is re-scraped.

## Technical context

Investigation of `cinepolis.com/mx` established the following constraints:

- The site is a Next.js SPA that uses module federation across microfrontend
  subdomains (`schedules-mf`, `locations-filter-mf`, `movie-detail-mf`, etc.).
- Every URL served by the root returns the same ~2.5 KB HTML shell —
  content is 100% client-rendered.
- Microfrontend subdomains are behind Cloudflare bot protection; direct
  HTTP calls receive a challenge page.
- An official OAuth2 partner API exists (MuleSoft-hosted) but requires
  credentials only issued to Cinépolis partners.
- Consequence: **a real browser is required** to obtain content.

## Chosen approach

**Playwright (headless Chromium) with DOM scraping.**

Rejected alternatives:

- *Playwright + network response interception* — faster, but couples us to
  internal API shapes with no visible failure signal when they change.
- *Playwright bootstrap + `httpx` with captured cookies* — fastest, but
  Cloudflare cookies expire mid-run and the fragility isn't worth it for a
  once-per-day job.

The chosen approach trades run-time (~10-15 min per run) for reliability.

## Architecture

### Modules

All code lives under a single `cinepolis_scraper/` package.

| Module          | Responsibility                                          |
|-----------------|---------------------------------------------------------|
| `browser.py`    | Playwright lifecycle, browser context pool              |
| `discovery.py`  | Enumerate all Cinépolis MX theaters (once per run)      |
| `theater.py`    | Fetch and parse a single theater's today-showtimes page |
| `parse.py`      | Pure DOM → dict extractors (I/O-free, unit-testable)    |
| `db.py`         | SQLite connection, schema init, upserts/writes          |
| `models.py`     | Dataclasses: `Theater`, `Movie`, `Showing`, `ScrapeRun` |
| `config.py`     | Settings from env with sane defaults                    |
| `cli.py`        | `argparse` entrypoint (`main.py` is a thin wrapper)     |

Parsing is deliberately isolated in `parse.py` so tests run against saved
HTML fixtures without launching a browser.

### Run data flow

1. Create a `scrape_runs` row with `status='running'`.
2. **Discovery:** load the site's locations page, extract every theater
   (external ID / slug, name, city, state, address, coordinates, URL).
   Upsert into `theaters`; bump `last_seen_date`.
3. **Fan out** across theaters with concurrency = 3 (one `asyncio.Semaphore`
   over three Playwright contexts). For each theater:
   - Navigate to its showtimes page, wait for content.
   - Extract movies (title, duration, rating, poster, synopsis, genre) and
     showings (time, format, language, room, booking URL).
   - Upsert `movies`; bump `last_seen_date`.
   - `DELETE FROM showings WHERE theater_id=? AND show_date=?`, then insert
     the freshly-scraped rows for that theater.
   - On failure: record in `theater_scrape_failures`, continue.
4. **End-of-run retry pass:** all failed theaters get one more shot,
   sequentially, with a 5 s delay between each.
5. Update `scrape_runs` with `status`, counts, duration, and any top-level
   error.

## Data model

```sql
-- Master data
CREATE TABLE theaters (
    id              INTEGER PRIMARY KEY,
    external_id     TEXT UNIQUE,               -- Cinepolis stable identifier (numeric ID if exposed, else URL slug)
    name            TEXT NOT NULL,
    city            TEXT,
    state           TEXT,
    address         TEXT,
    latitude        REAL,
    longitude       REAL,
    url             TEXT,
    first_seen_date TEXT NOT NULL,             -- YYYY-MM-DD
    last_seen_date  TEXT NOT NULL
);

CREATE TABLE movies (
    id              INTEGER PRIMARY KEY,
    external_id     TEXT UNIQUE,               -- Cinepolis movie ID/slug
    title           TEXT NOT NULL,
    duration_min    INTEGER,
    rating          TEXT,                      -- MX classification: A, B, B15, C, D
    genre           TEXT,
    synopsis        TEXT,
    poster_url      TEXT,
    first_seen_date TEXT NOT NULL,
    last_seen_date  TEXT NOT NULL
);

-- Transactional: the main analysis table
CREATE TABLE showings (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    theater_id   INTEGER NOT NULL REFERENCES theaters(id),
    movie_id     INTEGER NOT NULL REFERENCES movies(id),
    show_date    TEXT NOT NULL,                -- YYYY-MM-DD
    show_time    TEXT NOT NULL,                -- HH:MM (24h)
    format       TEXT,                         -- 2D, 3D, IMAX, 4DX, JUNIOR, MACROXE, VIP, ...
    language     TEXT,                         -- SUB, DOB, NAT
    room         TEXT,
    booking_url  TEXT,
    scraped_at   TEXT NOT NULL,                -- ISO timestamp
    run_id       INTEGER NOT NULL REFERENCES scrape_runs(id),
    UNIQUE(theater_id, movie_id, show_date, show_time, format, language, room)
);
CREATE INDEX ix_showings_date          ON showings(show_date);
CREATE INDEX ix_showings_theater_date  ON showings(theater_id, show_date);
CREATE INDEX ix_showings_movie_date    ON showings(movie_id, show_date);

-- Run bookkeeping
CREATE TABLE scrape_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    status            TEXT NOT NULL,           -- running, ok, error
    theaters_total    INTEGER,
    theaters_scraped  INTEGER,
    theaters_failed   INTEGER,
    showings_written  INTEGER,
    error             TEXT
);

CREATE TABLE theater_scrape_failures (
    run_id       INTEGER NOT NULL REFERENCES scrape_runs(id),
    theater_ref  TEXT    NOT NULL,             -- external_id/slug (may lack theater_id if discovery failed)
    error        TEXT    NOT NULL,
    attempt      INTEGER NOT NULL,             -- 1 = first pass, 2 = end-of-run retry
    PRIMARY KEY (run_id, theater_ref, attempt)
);
```

Design notes on the schema:

- `external_id` is the natural key for both theaters and movies; the
  internal `INTEGER` PK exists purely for foreign-key ergonomics.
- The composite `UNIQUE` on `showings` includes `format`, `language`, and
  `room` because a 7 pm 2D showing and a 7 pm IMAX showing of the same
  movie in the same theater are legitimately distinct rows.
- `run_id` on `showings` supports "which run last populated this row"
  debugging without moving to a full snapshot model.
- `first_seen_date` / `last_seen_date` on theaters and movies answer
  "when did Cinépolis start/stop listing X" cheaply without an extra table.

## Concurrency and politeness

- Single Chromium instance; **3 concurrent browser contexts**, gated by an
  `asyncio.Semaphore(3)`.
- Discovery runs once, single-threaded, before fan-out.
- **500 ms jittered delay** between theater navigations per worker
  (~6 req/s peak).
- Default Playwright Chrome user-agent and viewport — no fingerprint
  spoofing.
- `robots.txt` is fetched at run start and logged; not a hard block for
  now (once/day cadence is well within courteous use).

## Error handling

**Per-theater retries (in-worker):** up to 3 attempts total (initial + 2
retries) with 1 s and 3 s backoffs between them. Triggers: navigation
timeout, Cloudflare challenge marker, empty content after wait, parse
error.

**End-of-run retry pass:** every theater still in the failure list gets
one more attempt, sequentially, with 5 s spacing. Successes drop off the
failure log; still-failed rows persist with `attempt=2`.

**Cloudflare challenge:** detected by page title (`Attention Required`,
`Just a moment`) or known selector. On hit: close the context, wait 10 s,
open a new one, retry once. If it re-hits, log and count as failed. The
scraper does not attempt to solve challenges.

**Discovery failure = run failure.** If the theater list cannot be
obtained, the run ends immediately with `status='error'`. This is the
only hard stop; every other failure is best-effort.

**Timeouts:**
- Page navigation: 30 s
- Wait-for-content selector: 15 s after `networkidle`
- Whole-run soft limit: 45 min (default via `CINEPOLIS_MAX_RUN_MINUTES`)

## Configuration

Environment variables (defaults defined in `config.py`):

| Variable                       | Default                | Purpose                            |
|--------------------------------|------------------------|------------------------------------|
| `CINEPOLIS_DB_PATH`            | `./data/cinepolis.db`  | SQLite file location               |
| `CINEPOLIS_CONCURRENCY`        | `3`                    | Concurrent browser contexts        |
| `CINEPOLIS_HEADLESS`           | `true`                 | Run Chromium headless              |
| `CINEPOLIS_LOG_PATH`           | `./logs/scraper.log`   | JSON log destination               |
| `CINEPOLIS_LOG_LEVEL`          | `INFO`                 | structlog level                    |
| `CINEPOLIS_MAX_RUN_MINUTES`    | `45`                   | Whole-run soft limit               |

An optional `.env` file can override these locally.

## Logging

- `structlog` → JSON lines at `CINEPOLIS_LOG_PATH`.
- Size-based rotation: 10 MB × 5 files (stdlib `RotatingFileHandler`).
- Human-readable format additionally to stderr when run interactively.
- Every log line carries `run_id` so
  `grep '"run_id": 42' logs/scraper.log` reconstructs a full run.

## Dependencies

Added to `pyproject.toml`:

- `playwright` — browser driver
- `structlog` — JSON logging
- `pytest`, `pytest-asyncio` — tests

Standard library covers SQLite, argparse, logging, os.environ, and
asyncio. `httpx` is not needed — the browser performs all fetching.

Post-install step: `playwright install chromium`.

## Testing

- **Parser tests** — HTML fixtures under `tests/fixtures/` fed to
  `parse.py`; assert exact dict output. No browser required.
- **DB tests** — in-memory SQLite; verify upserts, replace-today
  semantics, uniqueness constraints, run bookkeeping.
- **End-to-end smoke** — opt-in via `pytest -m e2e`; launches Playwright
  against 2 known theaters. Not run in CI or cron; local sanity only.

## Project layout

```
cinepolis_scrapper/
├── pyproject.toml
├── main.py                    # thin wrapper → cli.main()
├── cinepolis_scraper/
│   ├── __init__.py
│   ├── cli.py
│   ├── config.py
│   ├── models.py
│   ├── browser.py
│   ├── discovery.py
│   ├── theater.py
│   ├── parse.py
│   └── db.py
├── tests/
│   ├── fixtures/
│   ├── test_parse.py
│   └── test_db.py
├── data/                      # gitignored — cinepolis.db lives here
├── logs/                      # gitignored
└── docs/superpowers/specs/
```

## Cron

Not installed automatically. README documents a sample entry:

```
0 6 * * * cd ~/Documents/cinepolis_scrapper && .venv/bin/python main.py >> logs/cron.log 2>&1
```

## Non-goals

- No historical snapshot table (mid-day schedule changes are not preserved).
- No horizon beyond today (multi-day scraping is a future extension).
- No non-Mexico Cinépolis countries.
- No automatic Cloudflare-challenge solving.
- No public/exported API — the DB is the interface.
- No dashboard or reporting UI — analysis is done externally (SQL, notebooks).

## Amendment 2026-07-20 — Times descoped

Reconnaissance during implementation showed that per-showing times
(`HH:MM`) are not accessible via the site's publicly-fetchable HTML or
GraphQL. The `api-g.cinepolis.com/v2/billboards/graphql` `movies` query
returns per-cinema movie listings with `formats`, `languages`, `length`,
`genre`, `rating`, `synopsis` — but a `showtimes: []` array that is
always empty. Actual showtimes live in the Cloudflare-protected
`schedules-mf.cinepolis.com` microfrontend, which only fetches after a
user interaction (cinema selection) that could not be reliably automated
from Playwright: direct `fetch()` from the browser context is CF-blocked
even non-headless, and the required PubSub trigger doesn't fire without
an authenticated session.

**Revised scope:** per (theater, movie, date), we record `formats` and
`languages` as CSV lists — but no `show_time`, `room`, or `booking_url`.

**Data source:** two Next.js SSR-hydrated `<script>` blocks embedded in
the rendered HTML:

- `<script id="__CINEPOLIS_LOCATIONS_DATA__">` on `https://cinepolis.com/mx`
  — GraphQL response with 154 cities × 499 cinemas, each with `id`,
  `name`, `cityId`, `lat`, `lng`, `vistaId`, `type`, `businessType`.
- `<script id="__CINEPOLIS_BILLBOARD_DATA__">` on
  `https://cinepolis.com/mx/complejo/<slug>` — movie catalog for that
  cinema with fields: `id`, `name`, `originalName`, `distributor`,
  `rating`, `ratingDescription`, `genre`, `synopsis`, `length`,
  `languages`, `formats`, `releaseDate`, `categories`, `experiences`.

**Schema changes (versus original spec):**

- `showings.show_time` — dropped
- `showings.room` — dropped
- `showings.booking_url` — dropped
- `showings.formats` (TEXT, CSV) — added
- `showings.languages` (TEXT, CSV) — added
- UNIQUE constraint becomes `(theater_id, movie_id, show_date)`
- Table name unchanged (`showings`); semantics: "one row per movie
  playing at a theater on a date, with the formats and languages that
  cinema offers for that movie."

**Approach change:** parsers extract embedded JSON (via regex on `<script>`
tag) rather than walking the DOM.

**Future work:** if the schedules-mf microfrontend becomes automatable
(mobile-app API sniffing, session cookies, MX-geolocated proxy), we can
add a `showings_detail` table with time-level rows without invalidating
this design.
