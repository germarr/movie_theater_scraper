# Mexican Cinema Scraper

Daily scraper for Mexico's two largest cinema chains (Cinépolis, Cinemex).
Data lands in SQLite on a Pi, is mirrored to Postgres on Azure as the system
of record, and is served through a dashboard.

## Language

**Chain**:
One of the two nationwide cinema brands the scraper collects from — Cinépolis
or Cinemex. The unit for the chain toggle in the dashboard.
_Avoid_: Cinema (ambiguous with theater), brand.

**Theater**:
One individual complex, e.g. "Cinépolis Perisur CDMX". Roughly 780 exist
across both chains. Keyed by `theaters.id` in every downstream table.
_Avoid_: Cinema, complex (used only in Spanish UI copy).

**Snapshot**:
The precomputed aggregate for one chain on one day, computed at publish time
and baked into that day's rendered page. Unrelated to `seat_snapshots`, which
is the per-screening seat-occupancy table.
_Avoid_: Dump, cache, "today's JSON" (the on-disk file is an artefact of one
past implementation, not the concept).

**Complete day**:
A show date whose scrape finished before the daily cutoff, and which therefore
saw the whole billboard. The chain's API stops returning showtimes that have
already started, so a late scrape yields a *short* day, not a slow one — one
that looks like a real collapse in screenings.
_Avoid_: Good day, full day, successful scrape (the scrape can succeed and
still be late).

**Current billboard**:
The newest complete day in the mirror — what `/` and `/cinemex` render. Defined
by the data, never by a clock, so it does not depend on which machine or
timezone published the site. It is not necessarily the wall clock's today: a
late scrape leaves the previous day standing.
_Avoid_: Today, latest (ambiguous with the newest future date the scraper has
already collected).

**Publish**:
One rebuild-and-deploy of the whole dashboard. Because every page is rendered
from the mirror at build time, a publish is the only moment data reaches
readers — shipping code and refreshing data are the same event.
_Avoid_: Deploy (hides the data half), release.

**Reduced view**:
The subset of the dashboard rendered for historical dates (via the date
picker) and for Cinemex on any date. Contains headline totals, movies list,
state and theater tables; omits verdicts, sparklines, rotation, coming-soon
and departed. Named because those omitted panels have "as of now" semantics
that don't survive a date shift or a vocab shift.
