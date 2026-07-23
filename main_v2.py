"""Experimental "catalog-lite" runner.

Same as main.py, but:
- One country-wide `Movies` call instead of ~498 per-cinema catalog calls
- Data lands in `data/cinepolis_v2.db` and `logs/scraper_v2.log`
  so you can compare against the primary DB side by side.

The `showings` table exists but is left empty — see cinepolis_scraper/cli_v2.py
for the rationale.
"""
import os
os.environ.setdefault("CINEPOLIS_DB_PATH", "./data/cinepolis_v2.db")
os.environ.setdefault("CINEPOLIS_LOG_PATH", "./logs/scraper_v2.log")

from cinepolis_scraper.cli_v2 import main

if __name__ == "__main__":
    raise SystemExit(main())
