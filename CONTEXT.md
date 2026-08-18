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
The precomputed JSON aggregate for one chain on one day (today), rebuilt by
cron and served as the static landing. Written to
`data/dashboard_snapshot_{chain}.json`. Unrelated to `seat_snapshots`, which
is the per-screening seat-occupancy table.
_Avoid_: Dump, cache.

**Reduced view**:
The subset of the dashboard rendered for historical dates (via the date
picker) and for Cinemex on any date. Contains headline totals, movies list,
state and theater tables; omits verdicts, sparklines, rotation, coming-soon
and departed. Named because those omitted panels have "as of now" semantics
that don't survive a date shift or a vocab shift.
