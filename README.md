# Cinépolis MX Scraper

Daily scraper for Cinépolis Mexico. Uses Playwright to visit every theater
page and record today's movie catalog (with formats and languages) into a
local SQLite database for later analysis.

## Setup

```bash
uv sync --extra dev
uv run playwright install chromium
```

## Run once (ad-hoc)

```bash
uv run python main.py
```

Data lands in `data/cinepolis.db`. Logs stream to stderr and to
`logs/scraper.log` (10 MB × 5 rotated files).

## Configuration

All settings are optional environment variables:

| Variable                       | Default                | Purpose                          |
|--------------------------------|------------------------|----------------------------------|
| `CINEPOLIS_DB_PATH`            | `./data/cinepolis.db`  | SQLite file location             |
| `CINEPOLIS_CONCURRENCY`        | `3`                    | Concurrent browser contexts      |
| `CINEPOLIS_HEADLESS`           | `true`                 | Run Chromium headless            |
| `CINEPOLIS_LOG_PATH`           | `./logs/scraper.log`   | JSON log destination             |
| `CINEPOLIS_LOG_LEVEL`          | `INFO`                 | structlog level                  |
| `CINEPOLIS_MAX_RUN_MINUTES`    | `45`                   | Whole-run soft limit             |

## Cron (daily)

Add to `crontab -e` (adjust hour to taste — 6 AM local shown):

```
0 6 * * * cd $HOME/Documents/cinepolis_scrapper && .venv/bin/python main.py >> logs/cron.log 2>&1
```

## Data model

Tables:

- `theaters` — one row per Cinépolis theater
- `movies` — one row per movie currently in circulation
- `showings` — one (theater, movie, date) row with `formats` and `languages`
  as CSV; today only
- `showtimes` — **opt-in via `--showtimes` flag**; one row per actual
  showing (theater × movie × datetime × format × language × screen);
  ~16-25 days ahead per theater
- `scrape_runs` — one row per invocation, with counts and status
- `theater_scrape_failures` — per-run, per-theater failure log

## Targeting a subset of theaters

```bash
# By slug (inline or via file)
uv run python main.py --headed --theaters cinepolis-ajusco-cdmx,cinepolis-vip-mitikah-cdmx
uv run python main.py --headed --theaters-file theaters.csv

# By city (case-insensitive)
uv run python main.py --headed --city CDMX
uv run python main.py --headed --city CDMX,Monterrey,Guadalajara

# By state
uv run python main.py --headed --state "Ciudad de México,Jalisco"

# Also scrape per-showing times into the showtimes table
uv run python main.py --headed --city CDMX --showtimes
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

## Tests

```bash
uv run pytest                # unit tests (parser + db)
uv run pytest -m e2e         # opt-in live smoke test
```
