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

Tables: `theaters`, `movies`, `showings`, `scrape_runs`,
`theater_scrape_failures`. Each `showings` row is one (theater, movie,
date) listing with `formats` and `languages` as CSV strings — per-showing
times are not scraped (see the "Amendment 2026-07-20 — Times descoped"
section in `docs/superpowers/specs/2026-07-20-cinepolis-scraper-design.md`
for why).

## Tests

```bash
uv run pytest                # unit tests (parser + db)
uv run pytest -m e2e         # opt-in live smoke test
```
