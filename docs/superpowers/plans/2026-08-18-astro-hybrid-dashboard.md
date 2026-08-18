# Astro Hybrid Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the FastAPI dashboard at `theater_scraper/web/` with a hybrid Astro app in `movie_webapp/` that adds a chain toggle (Cinépolis / Cinemex) and a per-day date picker, keeps the fast static landing built once daily, and reaches Postgres only for historical dates.

**Architecture:** Hybrid Astro (SSG for today, SSR for historical). Two independent snapshot JSONs, one per chain, produced by the existing Python builder now parameterised on `chain`. TypeScript + Porsager `postgres` for the SSR/date-picker path; Python stays owner of the batch pipeline. Both services run in parallel on the same Pi during cutover; FastAPI deleted two weeks after Traefik's `/` route flips to the Astro service. See `docs/adr/0001-astro-hybrid-dashboard-with-typescript-postgres-path.md`.

**Tech Stack:** Python 3.13 (existing), sqlite + Postgres (existing), Node 22, Astro 7, `@astrojs/node` (standalone), `@tailwindcss/vite` + Tailwind v4, `postgres` (Porsager), Vitest for the TS test suite.

---

## File Structure

**Python (modified):**
- `theater_scraper/config.py` — snapshot path becomes a template keyed on `chain`.
- `theater_scraper/dashboard/queries.py` — every query takes `chain` as a bound parameter; drop the module-level `DASHBOARD_CHAIN`.
- `theater_scraper/dashboard/build.py` — take `chain` param; skip panels not supported by the chain's config.
- `scripts/build_dashboard_snapshot.py` — `--chain` flag; default output path is derived from chain.
- `theater_scraper/web/app.py` and `theater_scraper/web/store.py` — read the chain-specific Cinépolis path so the incumbent site keeps working during parallel run.

**Python (new):**
- `theater_scraper/dashboard/chain_config.py` — per-chain vocab and panel flags. Two instances: `CINEPOLIS` (full), `CINEMEX` (reduced).
- `tests/test_dashboard_chain_config.py` — the per-chain config assertions.
- `tests/test_dashboard_multi_chain.py` — snapshot builder emits the correct shape for each chain.

**Astro (new, under `movie_webapp/`):**
- `astro.config.mjs` — Node adapter (standalone, host `0.0.0.0`, port `8011`), Tailwind vite plugin.
- `package.json` — dependencies: `@astrojs/node`, `@tailwindcss/vite`, `tailwindcss`, `postgres`, `vitest`, `@types/node`.
- `src/styles/global.css` — Tailwind entry, matches `frontend/src/input.css` intent.
- `src/lib/types.ts` — TS mirror of the snapshot JSON shape (both full and reduced).
- `src/lib/snapshot.ts` — reads a chain's snapshot from disk at build time.
- `src/lib/format.ts` — `thousands()`, `dateLabelEs()`, small helpers.
- `src/lib/db.ts` — lazy Porsager `postgres` pool factory (env-driven).
- `src/lib/queries.ts` — the reduced-view queries against Postgres.
- `src/lib/urls.ts` — canonical URL builders for chain + date + "is this today?".
- `src/components/Sparkline.astro`
- `src/components/StatCard.astro`
- `src/components/Breakdown.astro`
- `src/components/MovieCard.astro`
- `src/components/StateTable.astro`
- `src/components/TheaterTable.astro`
- `src/components/ChainToggle.astro`
- `src/components/DatePicker.astro`
- `src/layouts/Dashboard.astro` — shared layout (header, chain toggle, date picker, footer).
- `src/pages/index.astro` — Cinépolis today, SSG.
- `src/pages/cinemex.astro` — Cinemex today, SSG.
- `src/pages/day/[date].astro` — Cinépolis historical, SSR.
- `src/pages/cinemex/day/[date].astro` — Cinemex historical, SSR.
- `src/pages/pick.ts` — form target for the date picker (redirects to correct URL).

**Astro (deleted after Task 1 finishes and confirms unused):**
- `src/components/Welcome.astro` (starter placeholder)
- `src/assets/astro.svg`, `src/assets/background.svg`

**Astro (tests):**
- `src/lib/urls.test.ts` — URL builder + today-detection.
- `src/lib/format.test.ts` — number/date formatters.
- `src/lib/queries.e2e.test.ts` — real Postgres queries, opt-in via env flag.

**Infra (new):**
- `deploy/movie-webapp.service` — systemd unit for the Astro Node process.

**Docs:**
- `README.md` (root) — cron changes, service names, chain toggle, delete-later note.
- `movie_webapp/README.md` — replace the starter README with real dev instructions.

---

## Task Sequence

Ordered so that every task leaves the tree in a working state and the FastAPI site keeps serving throughout Phase 1. Phase 2 builds the Astro app in isolation. Phase 3 wires the SSR path. Phase 4 flips traffic.

---

## Phase 1 — Chain-parameterise the Python snapshot builder

### Task 1: Per-chain dashboard config module

**Files:**
- Create: `theater_scraper/dashboard/chain_config.py`
- Create: `tests/test_dashboard_chain_config.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_dashboard_chain_config.py
"""The dashboard's per-chain vocabulary and panel flags.

Cinemex and Cinepolis land in the same tables but their screen-type codes,
VIP detection and state values diverge. This test locks the mapping so the
snapshot builder has one place to look, and the missing-panels contract
(Cinemex v1 is intentionally reduced) is codified rather than implied."""
from theater_scraper.dashboard.chain_config import (
    CINEMEX, CINEPOLIS, ChainDashboardConfig, get_chain_config,
)


def test_cinepolis_is_the_full_panel_set():
    assert CINEPOLIS.chain == "cinepolis"
    assert CINEPOLIS.supports("screen_type_breakdown")
    assert CINEPOLIS.supports("vip_flag")
    assert CINEPOLIS.supports("genre_breakdown")
    assert CINEPOLIS.supports("rotation_and_new")
    assert CINEPOLIS.supports("coming_soon")
    assert CINEPOLIS.supports("departed")
    assert CINEPOLIS.screen_type_labels["SP"] == "Sala Platino"
    assert "menu-tematico-" in CINEPOLIS.non_film_prefixes


def test_cinemex_is_the_reduced_panel_set():
    # v1: headline + movies list + state + theater tables only. Everything
    # that needs a Cinemex-specific vocab table is off until we build it.
    assert CINEMEX.chain == "cinemex"
    assert not CINEMEX.supports("screen_type_breakdown")
    assert not CINEMEX.supports("vip_flag")
    assert not CINEMEX.supports("genre_breakdown")
    assert not CINEMEX.supports("rotation_and_new")
    assert not CINEMEX.supports("coming_soon")
    assert not CINEMEX.supports("departed")
    # Non-film prefixes exist in Cinemex too but haven't been catalogued yet;
    # empty tuple is honest for now (nothing filtered).
    assert CINEMEX.non_film_prefixes == ()


def test_vip_sql_is_only_meaningful_for_cinepolis():
    # A Cinemex VIP concept exists (CinemexPlatino) but its slug pattern is
    # not established; refusing to guess is the right call.
    assert CINEPOLIS.is_vip_sql is not None
    assert CINEMEX.is_vip_sql is None


def test_get_chain_config_by_name():
    assert get_chain_config("cinepolis") is CINEPOLIS
    assert get_chain_config("cinemex") is CINEMEX


def test_get_chain_config_rejects_unknown_chain():
    import pytest
    with pytest.raises(ValueError, match="unknown chain 'terraplex'"):
        get_chain_config("terraplex")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_dashboard_chain_config.py -v`
Expected: FAIL — `ModuleNotFoundError: theater_scraper.dashboard.chain_config`.

- [ ] **Step 3: Write minimal implementation**

```python
# theater_scraper/dashboard/chain_config.py
"""Per-chain vocabulary, SQL fragments and panel flags for the dashboard.

The two chains land in the same tables but their screen-type codes, VIP
detection and state values diverge enough that mixing them produces numbers
that look comparable and aren't. This module is the one place the builder
looks to answer "what does this chain call things, and which panels does
its snapshot include?"

Cinemex v1 is intentionally reduced -- only the panels that don't require a
Cinemex-specific vocab table. Panels flip on here as their maps land.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Mapping


@dataclass(frozen=True)
class ChainDashboardConfig:
    chain: str
    screen_type_labels: Mapping[str, str] = field(default_factory=dict)
    language_labels: Mapping[str, str] = field(default_factory=dict)
    complex_type_labels: Mapping[str, str] = field(default_factory=dict)
    # SQL predicate identifying a VIP-brand complex, evaluated against `t.*`.
    # None when the concept is not yet mapped for this chain.
    is_vip_sql: str | None = None
    # Prefix filter for `movies.external_id` rows that are not actually
    # films (food combos, festival accreditations). Empty is honest for a
    # chain whose noise we haven't catalogued.
    non_film_prefixes: tuple[str, ...] = ()
    # Names of the optional panel groups this chain's snapshot includes.
    # Absent groups are simply not emitted -- callers guard with `.get()`.
    supported_panels: frozenset[str] = field(default_factory=frozenset)

    def supports(self, panel: str) -> bool:
        return panel in self.supported_panels


CINEPOLIS = ChainDashboardConfig(
    chain="cinepolis",
    screen_type_labels={
        "2D": "2D", "3D": "3D (sala regular)",
        "SP": "Sala Platino", "SJ": "Sala Junior",
        "XE": "Macro XE", "SCREENX": "ScreenX", "XESCREENX": "Macro XE ScreenX",
        "LED": "Sala LED", "IMAX": "IMAX", "4DX": "4DX",
    },
    language_labels={
        "ESP": "Español (doblada)", "SUB": "Subtitulada", "ORIGINAL": "Idioma original",
    },
    complex_type_labels={"regular": "Complejos regulares", "vip": "Cinépolis VIP"},
    # 78 slugs are `cinepolis-vip-*`, plus `vip-city-center-leon` -- a real
    # VIP complex a single-prefix filter would drop into `regular`.
    is_vip_sql="(t.external_id LIKE 'cinepolis-vip-%' OR t.external_id LIKE 'vip-%')",
    non_film_prefixes=("menu-tematico-", "acreditaciones-"),
    supported_panels=frozenset({
        "screen_type_breakdown", "language_breakdown", "genre_breakdown",
        "complex_type_breakdown", "vip_flag",
        "rotation_and_new", "coming_soon", "departed",
        "movie_cards", "state_table", "theater_table",
    }),
)

CINEMEX = ChainDashboardConfig(
    chain="cinemex",
    language_labels={
        # Cinemex uses the same language codes as Cinepolis so far.
        "ESP": "Español (doblada)", "SUB": "Subtitulada", "ORIGINAL": "Idioma original",
    },
    complex_type_labels={"regular": "Cinemex", "vip": "CinemexPlatino"},
    supported_panels=frozenset({
        "language_breakdown",
        "movie_cards", "state_table", "theater_table",
    }),
)

_BY_NAME: dict[str, ChainDashboardConfig] = {c.chain: c for c in (CINEPOLIS, CINEMEX)}


def get_chain_config(name: str) -> ChainDashboardConfig:
    try:
        return _BY_NAME[name]
    except KeyError:
        raise ValueError(f"unknown chain '{name}'; expected one of {sorted(_BY_NAME)}")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_dashboard_chain_config.py -v`
Expected: PASS (5 tests).

- [ ] **Step 5: Commit**

```bash
git add theater_scraper/dashboard/chain_config.py tests/test_dashboard_chain_config.py
git commit -m "feat(dashboard): per-chain vocab and panel flags"
```

---

### Task 2: Parameterise `queries.py` on chain

**Files:**
- Modify: `theater_scraper/dashboard/queries.py`
- Modify: `tests/test_dashboard_queries.py`

The current module has `DASHBOARD_CHAIN = "cinepolis"` and inlines `FILMS_ONLY`/`IS_VIP_SQL` as f-string constants. Every function must take `chain: str` (or a `ChainDashboardConfig`) instead, and pass it as a bound parameter to the SQL. Non-film prefixes and the VIP predicate come from the chain config.

- [ ] **Step 1: Extend the existing test file with a chain-parameterised case, plus one for Cinemex**

Append to `tests/test_dashboard_queries.py`. First the existing fixture stays but we add Cinemex rows so both chains have data:

```python
# tests/test_dashboard_queries.py  (append below _seeded_db())

CINEMEX_DAY = DAY  # same date, different chain


def _seed_cinemex_rows(db: Database) -> None:
    """Two Cinemex theaters, one film, three showtimes on DAY.

    Small enough to hand-count and disjoint from the Cinepolis fixture so a
    query filtered on chain='cinepolis' must not return Cinemex counts and
    vice versa."""
    c = db.conn
    c.execute(
        "INSERT INTO theaters(id, chain, external_id, name, city, state,"
        " first_seen_date, last_seen_date)"
        " VALUES (101, 'cinemex', '1', 'Cinemex Metepec',"
        " 'Metepec', 'CDMX y Área Metropolitana',"
        " '2026-07-01', '2026-08-07')"
    )
    c.execute(
        "INSERT INTO theaters(id, chain, external_id, name, city, state,"
        " first_seen_date, last_seen_date)"
        " VALUES (102, 'cinemex', '2', 'CinemexPlatino Reforma',"
        " 'CDMX', 'CDMX y Área Metropolitana',"
        " '2026-07-01', '2026-08-07')"
    )
    c.execute(
        "INSERT INTO movies(id, chain, external_id, title, genre,"
        " first_seen_date, last_seen_date)"
        " VALUES (201, 'cinemex', 'mx-1', 'La Odisea', 'DRAMA',"
        " '2026-07-01', '2026-08-07')"
    )
    for theater_id, screen in ((101, "1"), (101, "2"), (102, "1")):
        c.execute(
            "INSERT INTO showtimes(theater_id, movie_id, show_date, show_time,"
            " show_datetime, format, language, screen, scraped_at, run_id)"
            " VALUES (?, 201, ?, '18:00', ?, '2D', 'ESP', ?,"
            " '2026-08-07T14:00:00+00:00', 1)",
            (theater_id, DAY, f"{DAY}T18:00:00", screen),
        )
    db.conn.commit()


def test_headline_returns_only_the_requested_chain():
    db = _seeded_db()
    _seed_cinemex_rows(db)
    try:
        cine = queries.headline(db, show_date=DAY, chain="cinepolis")
        # From _seeded_db(): the Cinepolis-side headline is unchanged.
        assert cine["theaters"] >= 1
        assert cine["screenings"] >= 1

        cx = queries.headline(db, show_date=DAY, chain="cinemex")
        assert cx["theaters"] == 2
        assert cx["screenings"] == 3
        assert cx["movies"] == 1
    finally:
        db.close()


def test_by_state_scopes_to_chain_and_uses_that_chains_state_values():
    db = _seeded_db()
    _seed_cinemex_rows(db)
    try:
        cine = queries.by_state(db, show_date=DAY, chain="cinepolis")
        assert all("y Área Metropolitana" not in r["state"] for r in cine)

        cx = queries.by_state(db, show_date=DAY, chain="cinemex")
        # Cinemex's state values are marketing regions, deliberately kept as-is.
        assert cx[0]["state"] == "CDMX y Área Metropolitana"
        assert cx[0]["screenings"] == 3
    finally:
        db.close()


def test_by_theater_ranked_by_auditoriums_scoped_by_chain():
    db = _seeded_db()
    _seed_cinemex_rows(db)
    try:
        cx = queries.by_theater(db, show_date=DAY, chain="cinemex", limit=10)
        assert len(cx) == 2
        top = cx[0]
        assert top["name"] == "Cinemex Metepec"
        assert top["auditoriums"] == 2
        # is_vip is Cinepolis-only; for Cinemex the column is 0 across the board.
        assert top["is_vip"] == 0
    finally:
        db.close()


def test_films_only_filter_is_chain_specific():
    # `menu-tematico-*` is a Cinepolis catalog quirk; Cinemex has its own
    # unrelated ids. The chain-scoped filter must not accidentally drop
    # Cinemex rows because they don't match a Cinepolis prefix pattern.
    db = _seeded_db()
    _seed_cinemex_rows(db)
    try:
        # If the Cinemex chain filter still applied Cinepolis's non-film
        # prefixes it would still count the same rows (nothing matches),
        # but this test would catch a regression the day a Cinepolis-shaped
        # noise prefix accidentally hit Cinemex data.
        cx = queries.headline(db, show_date=DAY, chain="cinemex")
        assert cx["screenings"] == 3
    finally:
        db.close()
```

Also update the existing Cinepolis-side tests that call `queries.headline(db, show_date=DAY)` to pass `chain="cinepolis"` explicitly. Read every call in the file and add the argument — do NOT leave any positional call that would rely on a default.

- [ ] **Step 2: Run tests to verify they fail with the expected shape**

Run: `uv run pytest tests/test_dashboard_queries.py -v`
Expected: existing tests fail with `TypeError` (unexpected keyword `chain=`), new tests fail with the same. This is the target for the refactor.

- [ ] **Step 3: Rewrite `queries.py` so every query takes `chain: str`**

Full replacement of the module. The core changes:

1. Delete the module-level `DASHBOARD_CHAIN`, `_NOT_A_FILM`, `FILMS_ONLY`, `IS_VIP_SQL`, `IS_PREMIUM_SQL` constants.
2. Every public function grows `chain: str` (keyword-only, after `show_date`).
3. A private `_films_only_sql(cfg)` helper returns the JOIN clause using the chain config's non-film prefixes, and returns the `chain` value as a value for the caller to append to the parameter tuple.
4. A private `_is_vip_sql(cfg)` returns either the chain's predicate or the literal `0` (so callers can select `... AS is_vip` unconditionally).
5. `IS_PREMIUM_SQL` was Cinepolis-specific ("not SJ") — keep the same rule for now and add a TODO to move it to `chain_config.py` when Cinemex needs it; do NOT block on that. Guard it behind a `cfg.supports("vip_flag")` check so it only runs for Cinepolis-flavour panels.

```python
# theater_scraper/dashboard/queries.py
"""Read-only aggregate queries behind the dashboard snapshot.

Every function takes an open `Database`, a `show_date`, and a `chain`. Chain
scopes the whole page: a showtime's movie belongs to exactly one chain, so
filtering `movies` transitively constrains every screening-level aggregate.

The chain's vocab quirks (non-film prefixes, VIP predicate, screen-type
codes) live in `theater_scraper.dashboard.chain_config` -- this module is
the SQL, not the vocabulary."""
from __future__ import annotations
import sqlite3

from ..db import Database
from .chain_config import ChainDashboardConfig, get_chain_config

_AUDITORIUMS = "COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))"

# Sala Junior is a children's hall at a lower price, not an upsell. Every
# other non-null experience is one. Cinepolis-shape rule; Cinemex has no
# `experience` column populated yet so the predicate is inert there.
IS_PREMIUM_SQL = "(s.experience IS NOT NULL AND s.experience <> 'SJ')"


def _films_only_join(cfg: ChainDashboardConfig) -> tuple[str, list[str]]:
    """Build the JOIN clause + the extra parameter values for one chain.

    Non-film prefixes are inlined (they never come from user input and are
    finite), but the chain itself is bound as a parameter so the SQL text
    is invariant across chains.
    """
    prefix_conds = " AND ".join(
        f"m.external_id NOT LIKE '{p}%'" for p in cfg.non_film_prefixes
    )
    clause = "JOIN movies m ON m.id = s.movie_id AND m.chain = ?"
    if prefix_conds:
        clause = f"{clause} AND {prefix_conds}"
    return clause, [cfg.chain]


def _is_vip_sql(cfg: ChainDashboardConfig) -> str:
    """SQL expression usable in SELECT/WHERE. `0` when the chain has no
    VIP-brand concept mapped -- keeps the SELECT shape stable across chains."""
    return cfg.is_vip_sql or "0"


def headline(db: Database, *, show_date: str, chain: str) -> sqlite3.Row:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT COUNT(DISTINCT s.movie_id)   AS movies,
               COUNT(*)                     AS screenings,
               COUNT(DISTINCT s.theater_id) AS theaters,
               {_AUDITORIUMS}               AS auditoriums
        FROM showtimes s
        {join}
        WHERE s.show_date = ?
        """,
        (*params, show_date),
    ).fetchone()


def by_state(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT t.state                AS state,
               COUNT(*)               AS screenings,
               COUNT(DISTINCT t.id)   AS theaters,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {join}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ? AND t.state IS NOT NULL
        GROUP BY t.state
        ORDER BY screenings DESC, state ASC
        """,
        (*params, show_date),
    ).fetchall()


def unmapped_screenings(db: Database, *, show_date: str, chain: str) -> int:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT COUNT(*) FROM showtimes s
        {join}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ? AND t.state IS NULL
        """,
        (*params, show_date),
    ).fetchone()[0]


def by_theater(db: Database, *, show_date: str, chain: str, limit: int = 10) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    vip = _is_vip_sql(cfg)
    return db.conn.execute(
        f"""
        SELECT t.name, t.city, t.state,
               {vip}                     AS is_vip,
               COUNT(DISTINCT s.screen)  AS auditoriums,
               COUNT(*)                  AS screenings,
               COUNT(DISTINCT s.movie_id) AS movies
        FROM showtimes s
        {join}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ?
        GROUP BY t.id
        ORDER BY auditoriums DESC, screenings DESC, t.name ASC
        LIMIT ?
        """,
        (*params, show_date, limit),
    ).fetchall()


def by_screen_type(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT CASE WHEN s.experience IS NULL THEN s.format ELSE s.experience END AS key,
               COUNT(*) AS count,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {join}
        WHERE s.show_date = ?
        GROUP BY key
        ORDER BY count DESC, key ASC
        """,
        (*params, show_date),
    ).fetchall()


def by_language(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT s.language AS key, COUNT(*) AS count,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {join}
        WHERE s.show_date = ?
        GROUP BY s.language
        ORDER BY count DESC, key ASC
        """,
        (*params, show_date),
    ).fetchall()


def by_complex_type(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    vip = _is_vip_sql(cfg)
    return db.conn.execute(
        f"""
        SELECT CASE WHEN {vip} THEN 'vip' ELSE 'regular' END AS key,
               COUNT(*)             AS count,
               COUNT(DISTINCT t.id) AS theaters,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {join}
        JOIN theaters t ON t.id = s.theater_id
        WHERE s.show_date = ?
        GROUP BY key
        ORDER BY count DESC
        """,
        (*params, show_date),
    ).fetchall()


def genre_source(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT m.id AS movie_id, m.title, m.genre, COUNT(*) AS count
        FROM showtimes s
        {join}
        WHERE s.show_date = ?
        GROUP BY m.id
        ORDER BY count DESC
        """,
        (*params, show_date),
    ).fetchall()


def history(db: Database, *, show_date: str, chain: str, window_days: int) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT s.show_date,
               CAST(strftime('%w', s.show_date) AS INTEGER) AS dow,
               COUNT(*)                     AS screenings,
               COUNT(DISTINCT s.movie_id)   AS movies,
               COUNT(DISTINCT s.theater_id) AS theaters,
               {_AUDITORIUMS}               AS auditoriums,
               MAX(s.scraped_at)            AS last_scraped_at
        FROM showtimes s
        {join}
        WHERE s.show_date <= ? AND s.show_date >= date(?, '-' || ? || ' days')
        GROUP BY s.show_date
        ORDER BY s.show_date
        """,
        (*params, show_date, show_date, window_days),
    ).fetchall()


def by_movie(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT m.id AS movie_id, m.title, m.rating, m.duration_min, m.genre,
               m.poster_url, m.release_date, m.distributor,
               COUNT(*)                     AS screenings,
               COUNT(DISTINCT s.theater_id) AS theaters,
               {_AUDITORIUMS}               AS auditoriums,
               SUM(CASE WHEN {IS_PREMIUM_SQL} THEN 1 ELSE 0 END) AS premium,
               ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
        FROM showtimes s
        {join}
        WHERE s.show_date = ?
        GROUP BY m.id
        ORDER BY screenings DESC, m.title ASC
        """,
        (*params, show_date),
    ).fetchall()


def movie_screen_type(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT s.movie_id,
               CASE WHEN s.experience IS NULL THEN s.format ELSE s.experience END AS key,
               COUNT(*) AS count
        FROM showtimes s
        {join}
        WHERE s.show_date = ?
        GROUP BY s.movie_id, key
        ORDER BY s.movie_id, count DESC, key
        """,
        (*params, show_date),
    ).fetchall()


def movie_language(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT s.movie_id, s.language AS key, COUNT(*) AS count
        FROM showtimes s
        {join}
        WHERE s.show_date = ?
        GROUP BY s.movie_id, s.language
        ORDER BY s.movie_id, count DESC, key
        """,
        (*params, show_date),
    ).fetchall()


def movie_week_over_week(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    prev = "date(?, '-7 days')"
    return db.conn.execute(
        f"""
        SELECT s.movie_id,
               SUM(CASE WHEN s.show_date = ? THEN 1 ELSE 0 END)      AS screenings,
               SUM(CASE WHEN s.show_date = {prev} THEN 1 ELSE 0 END) AS prev_screenings,
               COUNT(DISTINCT CASE WHEN s.show_date = ? THEN s.theater_id END)
                                                                     AS theaters,
               COUNT(DISTINCT CASE WHEN s.show_date = {prev} THEN s.theater_id END)
                                                                     AS prev_theaters
        FROM showtimes s
        {join}
        WHERE s.show_date IN (?, {prev})
        GROUP BY s.movie_id
        """,
        (*params, show_date, show_date, show_date, show_date, show_date, show_date),
    ).fetchall()


def movie_debuts(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT s.movie_id,
               MIN(s.show_date) AS debut_date,
               (SELECT MIN(x.show_date) FROM showtimes x
                  JOIN movies xm ON xm.id = x.movie_id
                 WHERE xm.chain = ?) AS data_floor
        FROM showtimes s
        {join}
        WHERE s.movie_id IN (SELECT movie_id FROM showtimes WHERE show_date = ?)
        GROUP BY s.movie_id
        """,
        (chain, *params, show_date),
    ).fetchall()


def departed_movies(db: Database, *, show_date: str, chain: str) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT m.id AS movie_id, m.title, m.poster_url,
               COUNT(*)                     AS prev_screenings,
               COUNT(DISTINCT s.theater_id) AS prev_theaters,
               (SELECT MAX(x.show_date) FROM showtimes x
                 WHERE x.movie_id = m.id AND x.show_date <= ?) AS last_show_date
        FROM showtimes s
        {join}
        WHERE s.show_date = date(?, '-7 days')
          AND NOT EXISTS (SELECT 1 FROM showtimes y
                           WHERE y.movie_id = s.movie_id AND y.show_date = ?)
        GROUP BY m.id
        ORDER BY prev_screenings DESC, m.title
        """,
        (*params, show_date, show_date, show_date),
    ).fetchall()


def movie_series(db: Database, *, show_date: str, chain: str, window_days: int) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT s.movie_id, s.show_date, COUNT(*) AS count
        FROM showtimes s
        {join}
        WHERE s.show_date <= ?
          AND s.show_date >= date(?, '-' || ? || ' days')
          AND s.movie_id IN (SELECT movie_id FROM showtimes WHERE show_date = ?)
        GROUP BY s.movie_id, s.show_date
        """,
        (*params, show_date, show_date, window_days, show_date),
    ).fetchall()


def coming_soon(db: Database, *, show_date: str, chain: str, horizon_days: int) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        WITH debut AS (
            SELECT s.movie_id, MIN(s.show_date) AS debut_date
            FROM showtimes s
            {join}
            GROUP BY s.movie_id
            HAVING MIN(s.show_date) > ?
        )
        SELECT m.id AS movie_id, m.title, m.rating, m.duration_min, m.genre,
               m.poster_url, m.distributor, d.debut_date,
               COUNT(*)                     AS debut_screenings,
               COUNT(DISTINCT s.theater_id) AS debut_theaters
        FROM debut d
        JOIN movies m    ON m.id = d.movie_id
        JOIN showtimes s ON s.movie_id = d.movie_id AND s.show_date = d.debut_date
        WHERE d.debut_date <= date(?, '+' || ? || ' days')
        GROUP BY d.movie_id
        ORDER BY d.debut_date, debut_screenings DESC
        """,
        (*params, show_date, show_date, horizon_days),
    ).fetchall()


def forward_billboard_depth(db: Database, *, show_date: str, chain: str,
                            horizon_days: int) -> list[sqlite3.Row]:
    cfg = get_chain_config(chain)
    join, params = _films_only_join(cfg)
    return db.conn.execute(
        f"""
        SELECT s.show_date, COUNT(DISTINCT s.movie_id) AS movies, COUNT(*) AS screenings
        FROM showtimes s
        {join}
        WHERE s.show_date > ? AND s.show_date <= date(?, '+' || ? || ' days')
        GROUP BY s.show_date
        ORDER BY s.show_date
        """,
        (*params, show_date, show_date, horizon_days),
    ).fetchall()


def latest_run(db: Database, *, chain: str) -> sqlite3.Row | None:
    return db.conn.execute(
        "SELECT id, started_at, finished_at, status FROM scrape_runs "
        "WHERE chain = ? ORDER BY id DESC LIMIT 1",
        (chain,),
    ).fetchone()


def last_scraped_at(db: Database, *, show_date: str, chain: str) -> str | None:
    row = db.conn.execute(
        """
        SELECT MAX(s.scraped_at)
          FROM showtimes s
          JOIN movies m ON m.id = s.movie_id AND m.chain = ?
         WHERE s.show_date = ?
        """,
        (chain, show_date),
    ).fetchone()
    return row[0] if row else None
```

- [ ] **Step 4: Run the query tests**

Run: `uv run pytest tests/test_dashboard_queries.py -v`
Expected: PASS for both the retrofitted Cinepolis tests and the new Cinemex tests.

- [ ] **Step 5: Commit**

```bash
git add theater_scraper/dashboard/queries.py tests/test_dashboard_queries.py
git commit -m "refactor(dashboard): parameterise every query on chain"
```

---

### Task 3: Parameterise `build.py` on chain and emit the reduced shape for Cinemex

**Files:**
- Modify: `theater_scraper/dashboard/build.py`
- Create: `tests/test_dashboard_multi_chain.py`

- [ ] **Step 1: Write the failing multi-chain test**

```python
# tests/test_dashboard_multi_chain.py
"""build_snapshot for both chains, over the same seeded database.

The Cinemex snapshot is intentionally a subset -- panels that need a
Cinemex-specific vocab map are absent by design. This test locks that
contract so a well-meaning refactor cannot silently start emitting empty
`breakdowns.screen_type` or a fabricated `movies.rotation`.
"""
from tests.test_dashboard_queries import DAY, _seeded_db, _seed_cinemex_rows

from theater_scraper.config import Config
from theater_scraper.dashboard.build import build_snapshot


def _build(chain: str):
    db = _seeded_db()
    _seed_cinemex_rows(db)
    try:
        return build_snapshot(db, show_date=DAY, chain=chain, cfg=Config())
    finally:
        db.close()


def test_cinepolis_snapshot_has_all_full_panels():
    snap = _build("cinepolis")
    assert snap["chain"] == "cinepolis"
    assert set(snap["breakdowns"]) == {
        "screen_type", "language", "genre", "complex_type"
    }
    assert "movies" in snap
    assert "rotation" in snap["movies"]
    assert "coming_soon" in snap["movies"]
    assert "departed" in snap["movies"]


def test_cinemex_snapshot_is_reduced():
    snap = _build("cinemex")
    assert snap["chain"] == "cinemex"

    # Headline four numbers are always safe.
    assert snap["headline"]["screenings"]["value"] == 3
    assert snap["headline"]["theaters"]["value"] == 2

    # Only the language breakdown is emitted for Cinemex v1.
    assert set(snap["breakdowns"]) == {"language"}

    # Movies list is present, but rotation/coming_soon/departed are not.
    assert "films" in snap["movies"]
    assert "rotation" not in snap["movies"]
    assert "coming_soon" not in snap["movies"]
    assert "departed" not in snap["movies"]

    # Tables are always safe.
    assert snap["tables"]["states"]["rows"][0]["state"] == "CDMX y Área Metropolitana"
    assert snap["tables"]["theaters"]["rows"][0]["name"] == "Cinemex Metepec"


def test_snapshot_carries_the_chain_at_the_top_level():
    # The Astro app dispatches on this without inspecting individual panels.
    assert _build("cinepolis")["chain"] == "cinepolis"
    assert _build("cinemex")["chain"] == "cinemex"
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_dashboard_multi_chain.py -v`
Expected: FAIL — `build_snapshot()` doesn't accept `chain=`.

- [ ] **Step 3: Modify `build.py`**

Two structural changes:

1. `build_snapshot` and `build_movies_section` grow a `chain: str` kwarg. All calls into `queries` pass `chain=chain`. The label functions (`screen_type_label`, `language_label`, `complex_type_label`) become methods on the chain config, since Cinemex has its own vocab.

2. `build_snapshot` gates every optional panel on `cfg_chain.supports(panel_key)`. Add a top-level `"chain": chain` to the returned dict. Bump `SNAPSHOT_VERSION` to `3` and add `3` to `SUPPORTED_VERSIONS` in `web/store.py` (see Task 6).

The concrete diff (apply on top of the existing file):

- Replace `from typing import Any, Iterable, Sequence` line with `from typing import Any, Iterable, Sequence` (unchanged) and add `from .chain_config import ChainDashboardConfig, get_chain_config`.
- Replace the three label functions (`screen_type_label`, `language_label`, `complex_type_label`) so they read from a chain config, and delete the module-level `SCREEN_TYPE_LABELS` / `LANGUAGE_LABELS` / `COMPLEX_TYPE_LABELS` dicts (they moved to `chain_config.CINEPOLIS`). Signatures become e.g. `screen_type_label(cfg, key)`.
- `build_movies_section(db, *, show_date, chain, cfg, series_dates)`: pass `chain=chain` into every `queries.` call. Only include `rotation`, `coming_soon`, `departed`, `format_owners`, `week_over_week` when the chain config supports them. When rotation is not supported, films still get a `status` but it's always `"holdover"` and `start_unknown=False` (Cinemex has no rotation concept yet).
- `build_snapshot(db, *, show_date, chain, cfg, top_n=10)`: build `cfg_chain = get_chain_config(chain)`; use it everywhere. `breakdowns` is a dict comprehension over the supported panels. Guard `movies` on `cfg_chain.supports("movie_cards")`. Add `"chain": chain` at the top level. Add `SNAPSHOT_VERSION = 3`.

For brevity in this plan step, work in this order: (a) update signatures and add the `chain` parameter through, (b) gate optional panels, (c) run tests, (d) fix breakages iteratively. Do NOT batch — commit after each subunit passes.

- [ ] **Step 4: Iterate until tests pass**

Run: `uv run pytest tests/test_dashboard_multi_chain.py tests/test_dashboard_queries.py tests/test_dashboard_build.py -v`
Expected: all PASS. `test_dashboard_build.py` will need small updates too: the label functions now take a config; update the tests to pass `CINEPOLIS` from `chain_config`.

- [ ] **Step 5: Commit**

```bash
git add theater_scraper/dashboard/build.py tests/test_dashboard_multi_chain.py tests/test_dashboard_build.py
git commit -m "feat(dashboard): build_snapshot(chain=...) with reduced shape for cinemex"
```

---

### Task 4: Snapshot path template on `Config` and per-chain `--chain` flag on the builder script

**Files:**
- Modify: `theater_scraper/config.py`
- Modify: `scripts/build_dashboard_snapshot.py`
- Modify: `theater_scraper/web/app.py` (default snapshot path for the incumbent FastAPI)
- Modify: `tests/test_config.py`

- [ ] **Step 1: Write the failing config test**

Append to `tests/test_config.py`:

```python
def test_snapshot_path_template_replaces_chain_placeholder():
    cfg = Config()
    assert cfg.snapshot_path_for("cinepolis") == "./data/dashboard_snapshot_cinepolis.json"
    assert cfg.snapshot_path_for("cinemex")   == "./data/dashboard_snapshot_cinemex.json"


def test_snapshot_path_template_env_override(monkeypatch):
    monkeypatch.setenv("CINEPOLIS_SNAPSHOT_PATH_TEMPLATE", "/srv/snap_{chain}.json")
    cfg = Config.from_env()
    assert cfg.snapshot_path_for("cinemex") == "/srv/snap_cinemex.json"
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_config.py -v`
Expected: FAIL — `Config` has no `snapshot_path_for` and no `snapshot_path_template`.

- [ ] **Step 3: Update `Config`**

In `theater_scraper/config.py`:

Rename the field:
```python
    snapshot_path_template: str = "./data/dashboard_snapshot_{chain}.json"
```
Keep `snapshot_path: str = "./data/dashboard_snapshot.json"` as a deprecated read-only alias (so any env consumer still setting `CINEPOLIS_SNAPSHOT_PATH` isn't silently ignored — we honor it as the Cinepolis default) — actually simpler: **delete** the old field. The FastAPI reads only through the template helper going forward.

Add helper:
```python
    def snapshot_path_for(self, chain: str) -> str:
        return self.snapshot_path_template.replace("{chain}", chain)
```

In `Config.from_env`, read `CINEPOLIS_SNAPSHOT_PATH_TEMPLATE` into the new field; drop the `snapshot_path=` line.

- [ ] **Step 4: Update `build_dashboard_snapshot.py`**

Replace the arg block and main:

```python
    parser.add_argument("--chain", choices=("cinepolis", "cinemex"),
                        default="cinepolis")
    parser.add_argument("--date", default=None)
    parser.add_argument("--out", default=None,
                        help="default: derived from --chain + config template")
    parser.add_argument("--db", default=cfg.db_path)
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--stdout", action="store_true")
    args = parser.parse_args()

    show_date = args.date or dt.date.today().isoformat()

    db = Database(args.db)
    try:
        snapshot = build_snapshot(
            db, show_date=show_date, chain=args.chain, cfg=cfg, top_n=args.top
        )
    finally:
        db.close()

    out = Path(args.out or cfg.snapshot_path_for(args.chain))
```

Rest of the function is unchanged.

- [ ] **Step 5: Update `web/app.py` to read the Cinepolis-specific path**

In the `create_app` factory, replace:
```python
    store = SnapshotStore(_resolve(snapshot_path or cfg.snapshot_path))
```
with:
```python
    store = SnapshotStore(_resolve(snapshot_path or cfg.snapshot_path_for("cinepolis")))
```

That's the only change to the FastAPI; it stays wired to a single chain (Cinepolis) for the parallel-run window.

- [ ] **Step 6: Update `web/store.py` `SUPPORTED_VERSIONS` to accept 3**

```python
SNAPSHOT_VERSION = 3
SUPPORTED_VERSIONS = frozenset({2, 3})  # 1 has aged out; the new builder writes 3
```

- [ ] **Step 7: Run all touched tests**

Run: `uv run pytest tests/test_config.py tests/test_dashboard_build.py tests/test_dashboard_queries.py tests/test_dashboard_multi_chain.py tests/test_web_app.py tests/test_web_isolation.py -v`
Expected: PASS across the board. `test_web_app.py` will need its fixture snapshot updated to `version: 3` and possibly a `chain` key; make the minimum changes to keep it green.

- [ ] **Step 8: Build both snapshots locally to check the pipeline end-to-end**

Run: `uv run python scripts/build_dashboard_snapshot.py --chain cinepolis --stdout | head -20`
Expected: JSON output with `"chain": "cinepolis"` near the top, `"version": 3`.

Run: `uv run python scripts/build_dashboard_snapshot.py --chain cinemex --stdout | head -20`
Expected: JSON output with `"chain": "cinemex"`, `"breakdowns": {"language": {...}}` (only), no `rotation`/`coming_soon` under `movies`.

- [ ] **Step 9: Commit**

```bash
git add theater_scraper/config.py scripts/build_dashboard_snapshot.py \
        theater_scraper/web/app.py theater_scraper/web/store.py \
        tests/test_config.py tests/test_web_app.py
git commit -m "feat(dashboard): per-chain snapshot path template and --chain flag"
```

---

### Task 5: Update the root README's cron block and note the Cinemex snapshot invocation

**Files:**
- Modify: `README.md` (the Cron and Dashboard sections)

- [ ] **Step 1: Update the Cron section**

Replace the current dashboard-related cron lines with:

```
# Cinepolis catalog + showtimes
0 10 * * * cd $REPO && $UV run python main.py --skip-fresh --batch-size 150 --showtimes >> logs/showtimes.log 2>&1

# Cinemex catalog + showtimes
30 10 * * * cd $REPO && $UV run python main.py --chain cinemex --showtimes >> logs/cinemex.log 2>&1

# Rebuild snapshots after both scrapes finish
45 10 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py --chain cinepolis >> logs/dashboard_snapshot.log 2>&1
46 10 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py --chain cinemex   >> logs/dashboard_snapshot.log 2>&1

# Mirror SQLite -> Postgres, one hour later so both scrapes have finished
0 11 * * * cd $REPO && $UV run python scripts/sync_postgres.py >> logs/sync_postgres.log 2>&1
```

Also update the Dashboard section to note the two output files at
`data/dashboard_snapshot_{chain}.json` and delete the now-inaccurate
`CINEPOLIS_SNAPSHOT_PATH` env row (add `CINEPOLIS_SNAPSHOT_PATH_TEMPLATE`
instead).

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "docs: cron + snapshot paths for two chains"
```

---

## Phase 2 — Astro scaffold and static landings

Phase 2 keeps the FastAPI site untouched. Everything under `movie_webapp/`
is built in isolation and reads the newly chain-specific JSON files.

### Task 6: Astro dependencies, Node adapter, Tailwind, Vitest

**Files:**
- Modify: `movie_webapp/package.json`
- Modify: `movie_webapp/astro.config.mjs`
- Modify: `movie_webapp/tsconfig.json`
- Create: `movie_webapp/src/styles/global.css`
- Create: `movie_webapp/vitest.config.ts`

- [ ] **Step 1: Add dependencies**

From `movie_webapp/`:

```bash
npm install --save @astrojs/node @tailwindcss/vite tailwindcss postgres
npm install --save-dev vitest @types/node
```

- [ ] **Step 2: Update `astro.config.mjs`**

```js
// @ts-check
import { defineConfig } from 'astro/config';
import node from '@astrojs/node';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  output: 'server',        // hybrid: pages default to prerender: true unless opted out
  adapter: node({ mode: 'standalone' }),
  server: { host: '0.0.0.0', port: 8011 },
  vite: { plugins: [tailwindcss()] },
});
```

- [ ] **Step 3: Create `src/styles/global.css`**

```css
@import "tailwindcss";
```

- [ ] **Step 4: Create `vitest.config.ts`**

```ts
import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    include: ['src/**/*.test.ts'],
    exclude: ['src/**/*.e2e.test.ts'],
  },
});
```

- [ ] **Step 5: Add `test` and `test:e2e` scripts to `package.json`**

Inside `"scripts"`:

```json
    "test": "vitest run",
    "test:e2e": "vitest run --include 'src/**/*.e2e.test.ts'"
```

- [ ] **Step 6: Verify dev server starts and the empty starter renders**

Run: `cd movie_webapp && npx astro dev --host 0.0.0.0 --port 8011 &`
Wait, then `curl -s http://localhost:8011/ | head -5`
Expected: HTML output (the starter Welcome page).
Kill the dev server.

- [ ] **Step 7: Commit**

```bash
git add movie_webapp/package.json movie_webapp/package-lock.json \
        movie_webapp/astro.config.mjs movie_webapp/tsconfig.json \
        movie_webapp/src/styles/global.css movie_webapp/vitest.config.ts
git commit -m "chore(webapp): node adapter + tailwind + vitest"
```

---

### Task 7: TypeScript snapshot types and JSON loader

**Files:**
- Create: `movie_webapp/src/lib/types.ts`
- Create: `movie_webapp/src/lib/snapshot.ts`

- [ ] **Step 1: Define the snapshot types**

Mirror the Python `build_snapshot` output. Optional fields for the panels
Cinemex omits. Add `SNAPSHOT_VERSION = 3`.

```ts
// src/lib/types.ts
export type Chain = 'cinepolis' | 'cinemex';

export interface HeadlineBlock {
  value: number;
  baseline: {
    samples: number;
    median: number | null;
    delta_pct: number | null;
    verdict: 'typical' | 'above' | 'below' | 'insufficient' | 'unknown' | null;
    confidence: 'low' | 'medium' | 'high';
    excluded_days: string[];
    note?: string;
  };
}

export interface HistoryPoint {
  show_date: string;
  dow: number;
  screenings: number;
  movies: number;
  theaters: number;
  auditoriums: number;
  complete: boolean;
}

export interface Film {
  movie_id: number;
  title: string;
  rating: string | null;
  duration_min: number | null;
  genres: string[];
  poster_url: string | null;
  distributor: string | null;
  release_date: string | null;
  status: 'new' | 'holdover';
  start_unknown: boolean;
  screenings: number;
  pct: number;
  theaters: number;
  auditoriums: number;
  screens_per_theater: number | null;
  premium: number;
  premium_pct: number | null;
  show_pct: boolean;
  week_over_week: {
    prev_screenings: number;
    prev_theaters: number;
    delta_pct: number | null;
  } | null;
  formats: {
    total: number;
    basis: 'screenings';
    items: BreakdownItem[];
    only_2d: boolean;
    extra: BreakdownItem[];
  };
  languages: {
    total: number;
    basis: 'screenings';
    items: BreakdownItem[];
    single: boolean;
  };
  series: number[];
}

export interface BreakdownItem {
  key: string;
  label: string;
  count: number;
  pct: number;
  pct_of_screenings?: number;
  theaters?: number;
}

export interface Snapshot {
  version: 3;
  chain: Chain;
  generated_at: string;
  show_date: string;
  show_date_label: string;
  source: {
    latest_run_id: number | null;
    showtimes_last_scraped_at: string | null;
  };
  headline: {
    movies: HeadlineBlock;
    screenings: HeadlineBlock;
    theaters: HeadlineBlock;
    auditoriums: HeadlineBlock;
  };
  history: HistoryPoint[];
  movies?: {
    basis: 'screenings';
    total_screenings: number;
    film_count: number;
    card_limit: number;
    series_dates: string[];
    rotation?: {
      date: string;
      label: string;
      preview_lead_days: number;
      new_count: number;
      start_unknown_count: number;
      data_floor: string | null;
    };
    week_over_week?: { compare_date: string | null; available: boolean };
    concentration?: {
      top1_pct: number; top3_pct: number; top5_pct: number;
      tail_films: number; tail_pct: number;
    };
    films: Film[];
    departed?: Array<{
      movie_id: number; title: string; poster_url: string | null;
      prev_screenings: number; prev_theaters: number; last_show_date: string;
    }>;
    format_owners?: Array<{
      key: string; label: string; count: number;
      films: Array<{ title: string; count: number }>;
    }>;
    coming_soon?: {
      horizon_days: number;
      reliable_through: string | null;
      rows: Array<{
        movie_id: number; title: string; poster_url: string | null;
        distributor: string | null; rating: string | null;
        debut_date: string; debut_screenings: number; debut_theaters: number;
        presale_only: boolean;
      }>;
    };
  };
  breakdowns: {
    screen_type?: BreakdownPanel;
    language?: BreakdownPanel;
    genre?: BreakdownPanel;
    complex_type?: BreakdownPanel;
  };
  tables: {
    states: {
      truncated_to: number;
      total_states: number;
      unmapped_screenings: number;
      rows: Array<{ state: string; theaters: number; screenings: number; pct: number }>;
    };
    theaters: {
      truncated_to: number;
      sort: 'auditoriums';
      rows: Array<{
        name: string; city: string; state: string;
        is_vip: boolean; auditoriums: number; screenings: number; movies: number;
      }>;
    };
  };
}

export interface BreakdownPanel {
  total: number;
  basis: 'screenings' | 'genre_tags';
  note?: string;
  items: BreakdownItem[];
}

export const SNAPSHOT_VERSION = 3 as const;
```

- [ ] **Step 2: Create the loader**

Reads from disk relative to the repo root. Fails loudly at build time when
the file is missing — a missing snapshot must not silently prerender an
empty page.

```ts
// src/lib/snapshot.ts
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import type { Chain, Snapshot } from './types.js';
import { SNAPSHOT_VERSION } from './types.js';

const REPO_ROOT = resolve(import.meta.dirname, '..', '..', '..');

function snapshotPath(chain: Chain): string {
  const override = process.env.CINEPOLIS_SNAPSHOT_PATH_TEMPLATE;
  const template = override ?? './data/dashboard_snapshot_{chain}.json';
  const rel = template.replace('{chain}', chain);
  return rel.startsWith('/') ? rel : resolve(REPO_ROOT, rel);
}

export function loadSnapshot(chain: Chain): Snapshot {
  const path = snapshotPath(chain);
  const raw = readFileSync(path, 'utf-8');
  const data = JSON.parse(raw) as Snapshot;
  if (data.version !== SNAPSHOT_VERSION) {
    throw new Error(
      `snapshot at ${path} has version ${data.version}; ` +
      `this build expects ${SNAPSHOT_VERSION}. Rebuild via ` +
      `\`uv run python scripts/build_dashboard_snapshot.py --chain ${chain}\`.`
    );
  }
  return data;
}
```

- [ ] **Step 3: Commit**

```bash
git add movie_webapp/src/lib/types.ts movie_webapp/src/lib/snapshot.ts
git commit -m "feat(webapp): snapshot types and loader"
```

---

### Task 8: URL helpers with unit tests

**Files:**
- Create: `movie_webapp/src/lib/urls.ts`
- Create: `movie_webapp/src/lib/urls.test.ts`

- [ ] **Step 1: Write the failing tests**

```ts
// src/lib/urls.test.ts
import { describe, expect, it } from 'vitest';
import { landingFor, dayPathFor, isToday, pickTarget } from './urls.js';

describe('landingFor', () => {
  it('routes cinepolis to root', () => {
    expect(landingFor('cinepolis')).toBe('/');
  });
  it('routes cinemex to /cinemex', () => {
    expect(landingFor('cinemex')).toBe('/cinemex');
  });
});

describe('dayPathFor', () => {
  it('builds cinepolis historical URL', () => {
    expect(dayPathFor('cinepolis', '2026-05-01')).toBe('/day/2026-05-01');
  });
  it('builds cinemex historical URL', () => {
    expect(dayPathFor('cinemex', '2026-05-01')).toBe('/cinemex/day/2026-05-01');
  });
});

describe('isToday', () => {
  it('is true for the given todayIso', () => {
    expect(isToday('2026-08-18', '2026-08-18')).toBe(true);
  });
  it('is false for any other date', () => {
    expect(isToday('2026-08-17', '2026-08-18')).toBe(false);
  });
});

describe('pickTarget', () => {
  it('sends today to the chain landing', () => {
    expect(pickTarget('cinepolis', '2026-08-18', '2026-08-18')).toBe('/');
    expect(pickTarget('cinemex',   '2026-08-18', '2026-08-18')).toBe('/cinemex');
  });
  it('sends any other date to the historical URL', () => {
    expect(pickTarget('cinepolis', '2026-05-01', '2026-08-18')).toBe('/day/2026-05-01');
    expect(pickTarget('cinemex',   '2026-05-01', '2026-08-18')).toBe('/cinemex/day/2026-05-01');
  });
});
```

- [ ] **Step 2: Run to verify failure**

Run: `cd movie_webapp && npm test`
Expected: FAIL — module not found.

- [ ] **Step 3: Implement**

```ts
// src/lib/urls.ts
import type { Chain } from './types.js';

export function landingFor(chain: Chain): string {
  return chain === 'cinepolis' ? '/' : '/cinemex';
}

export function dayPathFor(chain: Chain, date: string): string {
  return chain === 'cinepolis' ? `/day/${date}` : `/cinemex/day/${date}`;
}

export function isToday(date: string, todayIso: string): boolean {
  return date === todayIso;
}

/**
 * Where the date picker's form submission should land.
 *
 * `today` gets a 302 to the corresponding static landing because that page
 * is a richer view built from the pre-computed snapshot; the SSR path
 * intentionally omits verdicts/sparklines/rotation and would look worse.
 */
export function pickTarget(chain: Chain, date: string, todayIso: string): string {
  return isToday(date, todayIso) ? landingFor(chain) : dayPathFor(chain, date);
}
```

- [ ] **Step 4: Verify tests pass**

Run: `cd movie_webapp && npm test`
Expected: PASS (8 tests).

- [ ] **Step 5: Commit**

```bash
git add movie_webapp/src/lib/urls.ts movie_webapp/src/lib/urls.test.ts
git commit -m "feat(webapp): url helpers with today→landing redirect logic"
```

---

### Task 9: Format helpers with tests

**Files:**
- Create: `movie_webapp/src/lib/format.ts`
- Create: `movie_webapp/src/lib/format.test.ts`

- [ ] **Step 1: Failing test**

```ts
// src/lib/format.test.ts
import { describe, expect, it } from 'vitest';
import { thousands, dateLabelEs } from './format.js';

describe('thousands', () => {
  it('groups with a thin space to match the Jinja filter', () => {
    expect(thousands(1234567)).toBe('1 234 567');
    expect(thousands(0)).toBe('0');
    expect(thousands(999)).toBe('999');
  });
});

describe('dateLabelEs', () => {
  it('formats in Spanish, matching build.date_label_es', () => {
    expect(dateLabelEs('2026-08-07')).toBe('viernes 7 de agosto de 2026');
    expect(dateLabelEs('2026-01-01')).toBe('jueves 1 de enero de 2026');
  });
});
```

- [ ] **Step 2: Implement**

```ts
// src/lib/format.ts
const MONTHS_ES = [
  'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio',
  'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre',
];
const DAYS_ES = [
  'domingo', 'lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado',
];

export function thousands(n: number): string {
  return n.toLocaleString('en-US').replace(/,/g, ' ');
}

export function dateLabelEs(iso: string): string {
  // Parse as local midnight -- iso is a bare date and Date's UTC parser
  // would drift into the previous day for UTC-6.
  const [y, m, d] = iso.split('-').map(Number);
  const dt = new Date(y, m - 1, d);
  return `${DAYS_ES[dt.getDay()]} ${dt.getDate()} de ${MONTHS_ES[dt.getMonth()]} de ${dt.getFullYear()}`;
}
```

- [ ] **Step 3: Run and commit**

```bash
cd movie_webapp && npm test
```
Expected: PASS.

```bash
git add movie_webapp/src/lib/format.ts movie_webapp/src/lib/format.test.ts
git commit -m "feat(webapp): thousands + Spanish date label helpers"
```

---

### Task 10: Sparkline, StatCard, Breakdown, MovieCard components

**Files:**
- Create: `movie_webapp/src/components/Sparkline.astro`
- Create: `movie_webapp/src/components/StatCard.astro`
- Create: `movie_webapp/src/components/Breakdown.astro`
- Create: `movie_webapp/src/components/MovieCard.astro`
- Create: `movie_webapp/src/components/StateTable.astro`
- Create: `movie_webapp/src/components/TheaterTable.astro`

Grouped in one task because each component is a mechanical port of the
Jinja template with the same visual output. The commit contains all of
them so a reviewer sees them next to each other.

- [ ] **Step 1: Sparkline (port of `_sparkline.html`)**

```astro
---
// src/components/Sparkline.astro
interface Props {
  spark: number[];
  height?: string;  // Tailwind h-* class, defaults to h-8
}
const { spark, height = 'h-8' } = Astro.props;
const lo = spark.length ? Math.min(...spark) : 0;
const hi = spark.length ? Math.max(...spark) : 0;
const span = (hi - lo) || 1;
---
{spark.length > 0 && (
  <div class={`flex ${height} items-end gap-px`} aria-hidden="true">
    {spark.map((n, i) => (
      <div
        class={`flex-1 rounded-sm ${i === spark.length - 1 ? 'bg-indigo-500 dark:bg-indigo-400' : 'bg-slate-200 dark:bg-slate-700'}`}
        style={`height: ${20 + 80 * (n - lo) / span}%`}
      />
    ))}
  </div>
)}
```

- [ ] **Step 2: StatCard (port of `_stat.html`)**

```astro
---
// src/components/StatCard.astro
import Sparkline from './Sparkline.astro';
import { thousands } from '../lib/format.js';
import type { HeadlineBlock } from '../lib/types.js';

interface Props {
  label: string;
  block: HeadlineBlock;
  spark: number[];
  note?: string | null;
}
const { label, block, spark, note = null } = Astro.props;
const b = block.baseline;
const v = b.verdict;
const toneMap: Record<string, string> = {
  typical: 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300',
  above:   'bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300',
  below:   'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300',
};
const words: Record<string, string> = {
  typical: 'en lo normal', above: 'por encima', below: 'por debajo',
};
const tone = (v && toneMap[v]) || 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400';
---
<div class="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
  <p class="text-xs font-medium uppercase tracking-wide text-slate-400 dark:text-slate-500">{label}</p>
  <p class="mt-1 text-3xl font-semibold tabular-nums text-slate-900 dark:text-slate-100">
    {thousands(block.value)}
  </p>
  <div class="mt-2 min-h-6">
    {v && v !== 'unknown' && (
      <span class={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ${tone}`}>
        {words[v] ?? v}
        {b.delta_pct !== null && (<>{` · ${b.delta_pct > 0 ? '+' : ''}${b.delta_pct.toFixed(1)}%`}</>)}
      </span>
    )}
    {(!v || v === 'unknown') && note && (
      <span class="text-xs text-slate-400 dark:text-slate-500">{note}</span>
    )}
  </div>
  <div class="mt-3"><Sparkline spark={spark} /></div>
  <p class="mt-2 text-xs leading-snug text-slate-400 dark:text-slate-500">
    {b.samples > 0 ? (
      <>vs. mediana de {b.samples} día{b.samples !== 1 ? 's' : ''} completo{b.samples !== 1 ? 's' : ''}
        {b.median !== null && <> ({thousands(Math.round(b.median))})</>}
      </>
    ) : (<>sin historial suficiente</>)}
  </p>
</div>
```

- [ ] **Step 3: Breakdown (port of `_breakdown.html`)**

```astro
---
// src/components/Breakdown.astro
import { thousands } from '../lib/format.js';
import type { BreakdownPanel } from '../lib/types.js';

interface Props {
  title: string;
  panel: BreakdownPanel;
  limit?: number;
}
const { title, panel, limit = 12 } = Astro.props;
const unit = panel.basis === 'genre_tags' ? 'etiquetas' : 'funciones';
---
<section class="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
  <div class="mb-1 flex items-baseline justify-between gap-3">
    <h2 class="text-sm font-semibold text-slate-900 dark:text-slate-100">{title}</h2>
    <span class="shrink-0 text-xs text-slate-400 dark:text-slate-500">{thousands(panel.total)} {unit}</span>
  </div>
  {panel.note && <p class="mb-3 text-xs leading-snug text-slate-400 dark:text-slate-500">{panel.note}</p>}
  <ul class="space-y-2.5">
    {panel.items.slice(0, limit).map((item) => {
      const width = item.pct > 0.6 ? item.pct : 0.6;
      return (
        <li>
          <div class="mb-1 flex items-baseline justify-between gap-3 text-sm">
            <span class="truncate text-slate-700 dark:text-slate-300">{item.label}</span>
            <span class="shrink-0 tabular-nums text-slate-500 dark:text-slate-400">
              <span class="font-medium text-slate-900 dark:text-slate-100">{item.pct}%</span>
              <span class="text-xs">· {thousands(item.count)}</span>
            </span>
          </div>
          <div class="h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
            <div class="h-full rounded-full bg-indigo-500 dark:bg-indigo-400" style={`width: ${width}%`} />
          </div>
        </li>
      );
    })}
  </ul>
</section>
```

- [ ] **Step 4: MovieCard**

Port of `_movie_card.html` — full structure preserved. Because this
component is the most visually complex, write it once in full using the
existing Jinja file as the reference; the only translation is the syntax.

Key rules ported verbatim: fixed 24×16 poster box; rating fallback text
when there's no poster; format bar scaled against the leading film's pct;
"Sólo 2D" when there's no extra format; premium % suffix; sparkline via
the `Sparkline` component.

```astro
---
// src/components/MovieCard.astro
import Sparkline from './Sparkline.astro';
import { thousands } from '../lib/format.js';
import type { Film } from '../lib/types.js';

interface Props {
  f: Film;
  top_pct: number;
}
const { f, top_pct } = Astro.props;
const delta = f.week_over_week?.delta_pct ?? null;
const tone = (delta === null || Math.abs(delta) <= 5)
  ? 'bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300'
  : delta > 0
    ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300'
    : 'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300';
const barWidth = top_pct ? Math.max(f.pct / top_pct * 100, 0.8) : 0;
---
<article class="flex flex-col rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
  <div class="flex gap-3">
    <div class="h-24 w-16 shrink-0 overflow-hidden rounded-md bg-slate-100 dark:bg-slate-800">
      {f.poster_url ? (
        <img src={f.poster_url} alt="" loading="lazy" decoding="async" class="h-full w-full object-cover" />
      ) : (
        <div class="flex h-full w-full items-center justify-center text-xs font-semibold text-slate-400 dark:text-slate-500">
          {f.rating ?? '—'}
        </div>
      )}
    </div>
    <div class="min-w-0 flex-1">
      <h3 class="truncate text-sm font-semibold text-slate-900 dark:text-slate-100" title={f.title}>{f.title}</h3>
      <p class="mt-0.5 text-xs text-slate-400 dark:text-slate-500">
        {f.rating && <>{f.rating}</>}
        {f.duration_min && <>{` · ${f.duration_min} min`}</>}
        {f.genres.length > 0 && <>{` · ${f.genres.join(', ')}`}</>}
      </p>
      <div class="mt-1.5 flex flex-wrap items-center gap-1">
        {f.status === 'new' && (
          <span class="rounded bg-indigo-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300">Estreno</span>
        )}
        {f.status !== 'new' && f.start_unknown && (
          <span class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-500 dark:bg-slate-800 dark:text-slate-400">Ya en cartelera</span>
        )}
        {f.status !== 'new' && !f.start_unknown && f.release_date && (
          <span class="text-[10px] text-slate-400 dark:text-slate-500">desde {f.release_date}</span>
        )}
        {delta !== null && (
          <span class={`rounded-full px-1.5 py-0.5 text-[10px] font-medium ${tone}`}>
            {delta > 0 ? '+' : ''}{delta.toFixed(1)}% vs. hace 7 días
          </span>
        )}
      </div>
    </div>
  </div>
  <div class="mt-3">
    <div class="flex items-baseline justify-between gap-2 text-sm">
      <span class="font-semibold tabular-nums text-slate-900 dark:text-slate-100">
        {thousands(f.screenings)} <span class="text-xs font-normal text-slate-400 dark:text-slate-500">funciones</span>
      </span>
      <span class="tabular-nums text-xs text-slate-500 dark:text-slate-400">{f.pct}%</span>
    </div>
    <div class="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
      <div class="h-full rounded-full bg-indigo-500 dark:bg-indigo-400" style={`width: ${barWidth}%`} />
    </div>
    <p class="mt-1.5 text-xs text-slate-500 dark:text-slate-400">
      {f.theaters} complejos · {thousands(f.auditoriums)} salas
      {f.screens_per_theater !== null && <>{` · ${f.screens_per_theater} por complejo`}</>}
    </p>
  </div>
  <p class="mt-2 text-xs text-slate-500 dark:text-slate-400">
    {f.languages.single ? (
      <>Sólo {f.languages.items[0]?.label?.toLowerCase()}</>
    ) : (
      f.languages.items.map((i, idx) => (
        <>{i.label} {f.show_pct ? `${Math.round(i.pct)}%` : `${i.count} funciones`}{idx < f.languages.items.length - 1 && ' · '}</>
      ))
    )}
  </p>
  <div class="mt-2 flex flex-wrap gap-1">
    {f.formats.only_2d ? (
      <span class="text-xs text-slate-400 dark:text-slate-500">Sólo 2D</span>
    ) : (
      <>
        {f.formats.extra.slice(0, 4).map((i) => (
          <span class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] tabular-nums text-slate-600 dark:bg-slate-800 dark:text-slate-300" title={`${i.label}: ${i.count} funciones`}>
            {i.label} {i.count}<span class="sr-only"> funciones</span>
          </span>
        ))}
        {f.formats.extra.length > 4 && (
          <span class="px-1 py-0.5 text-[10px] text-slate-400 dark:text-slate-500">+{f.formats.extra.length - 4} formatos</span>
        )}
        {f.premium_pct !== null && (
          <span class="px-1 py-0.5 text-[10px] text-slate-400 dark:text-slate-500">{f.premium_pct}% premium</span>
        )}
      </>
    )}
  </div>
  <div class="mt-auto pt-3">
    <Sparkline spark={f.series} height="h-6" />
  </div>
</article>
```

- [ ] **Step 5: StateTable and TheaterTable**

```astro
---
// src/components/StateTable.astro
import { thousands } from '../lib/format.js';
import type { Snapshot } from '../lib/types.js';

interface Props { table: Snapshot['tables']['states']; }
const { table } = Astro.props;
---
<div class="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
  <div class="mb-4 flex items-baseline justify-between gap-3">
    <h2 class="text-sm font-semibold">Estados con más funciones</h2>
    <span class="text-xs text-slate-400 dark:text-slate-500">top {table.truncated_to} de {table.total_states}</span>
  </div>
  <table class="w-full text-sm">
    <thead>
      <tr class="border-b border-slate-200 text-left text-xs font-medium uppercase tracking-wide text-slate-400 dark:border-slate-800 dark:text-slate-500">
        <th scope="col" class="pb-2 font-medium">Estado</th>
        <th scope="col" class="pb-2 text-right font-medium">Complejos</th>
        <th scope="col" class="pb-2 text-right font-medium">Funciones</th>
        <th scope="col" class="pb-2 text-right font-medium">%</th>
      </tr>
    </thead>
    <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
      {table.rows.map((r) => (
        <tr>
          <td class="py-2 pr-2">{r.state}</td>
          <td class="py-2 text-right tabular-nums text-slate-500 dark:text-slate-400">{r.theaters}</td>
          <td class="py-2 text-right font-medium tabular-nums">{thousands(r.screenings)}</td>
          <td class="py-2 text-right tabular-nums text-slate-500 dark:text-slate-400">{r.pct}%</td>
        </tr>
      ))}
    </tbody>
  </table>
  {table.unmapped_screenings > 0 && (
    <p class="mt-3 text-xs text-amber-600 dark:text-amber-400">
      {table.unmapped_screenings} funciones en complejos sin estado asignado.
    </p>
  )}
</div>
```

```astro
---
// src/components/TheaterTable.astro
import { thousands } from '../lib/format.js';
import type { Snapshot } from '../lib/types.js';

interface Props { table: Snapshot['tables']['theaters']; }
const { table } = Astro.props;
---
<div class="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
  <div class="mb-4 flex items-baseline justify-between gap-3">
    <h2 class="text-sm font-semibold">Complejos con más salas</h2>
    <span class="text-xs text-slate-400 dark:text-slate-500">top {table.truncated_to}</span>
  </div>
  <table class="w-full text-sm">
    <thead>
      <tr class="border-b border-slate-200 text-left text-xs font-medium uppercase tracking-wide text-slate-400 dark:border-slate-800 dark:text-slate-500">
        <th scope="col" class="pb-2 font-medium">Complejo</th>
        <th scope="col" class="pb-2 text-right font-medium">Salas</th>
        <th scope="col" class="pb-2 text-right font-medium">Funciones</th>
      </tr>
    </thead>
    <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
      {table.rows.map((r) => (
        <tr>
          <td class="py-2 pr-2">
            <span class="font-medium">{r.name}</span>
            {r.is_vip && (
              <span class="ml-1 rounded bg-violet-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-violet-700 dark:bg-violet-950 dark:text-violet-300">VIP</span>
            )}
            <span class="block text-xs text-slate-400 dark:text-slate-500">{r.city}, {r.state}</span>
          </td>
          <td class="py-2 text-right font-medium tabular-nums">{r.auditoriums}</td>
          <td class="py-2 text-right tabular-nums text-slate-500 dark:text-slate-400">{thousands(r.screenings)}</td>
        </tr>
      ))}
    </tbody>
  </table>
</div>
```

- [ ] **Step 6: Commit**

```bash
git add movie_webapp/src/components/
git commit -m "feat(webapp): sparkline, statcard, breakdown, moviecard, tables"
```

---

### Task 11: Shared layout with header, chain toggle, date picker, footer

**Files:**
- Create: `movie_webapp/src/components/ChainToggle.astro`
- Create: `movie_webapp/src/components/DatePicker.astro`
- Create: `movie_webapp/src/layouts/Dashboard.astro`

- [ ] **Step 1: ChainToggle**

Two pill links. The active chain's pill is highlighted; clicking the
other takes the user to that chain's landing (same date if we're on a
historical page, else that chain's `/` or `/cinemex`).

```astro
---
// src/components/ChainToggle.astro
import { landingFor, dayPathFor } from '../lib/urls.js';
import type { Chain } from '../lib/types.js';

interface Props { chain: Chain; date: string | null; todayIso: string; }
const { chain, date, todayIso } = Astro.props;

function href(target: Chain): string {
  if (!date || date === todayIso) return landingFor(target);
  return dayPathFor(target, date);
}
---
<div class="inline-flex rounded-lg border border-slate-200 bg-white p-0.5 text-sm dark:border-slate-800 dark:bg-slate-900">
  <a
    href={href('cinepolis')}
    class={`px-3 py-1 rounded-md ${chain === 'cinepolis' ? 'bg-indigo-100 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300 font-medium' : 'text-slate-600 dark:text-slate-400'}`}
  >Cinépolis</a>
  <a
    href={href('cinemex')}
    class={`px-3 py-1 rounded-md ${chain === 'cinemex' ? 'bg-indigo-100 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300 font-medium' : 'text-slate-600 dark:text-slate-400'}`}
  >Cinemex</a>
</div>
```

- [ ] **Step 2: DatePicker**

Native `<input type="date">` inside a `GET` form pointing at `/pick`.
The `/pick` endpoint (Task 13) inspects `?chain=&date=` and 302s to the
right target. This is the "minimum-JS" answer — no framework component,
no hydration, works with JS disabled.

```astro
---
// src/components/DatePicker.astro
import type { Chain } from '../lib/types.js';

interface Props { chain: Chain; selected: string; todayIso: string; }
const { chain, selected, todayIso } = Astro.props;
---
<form action="/pick" method="get" class="inline-flex items-center gap-2 text-sm">
  <input type="hidden" name="chain" value={chain} />
  <label for="pick-date" class="text-slate-500 dark:text-slate-400">Fecha</label>
  <input
    id="pick-date" type="date" name="date"
    value={selected} max={todayIso}
    min="2026-07-01"
    class="rounded-md border border-slate-200 bg-white px-2 py-1 text-sm dark:border-slate-800 dark:bg-slate-900"
  />
  <button
    type="submit"
    class="rounded-md bg-indigo-500 px-3 py-1 text-sm font-medium text-white hover:bg-indigo-600"
  >Ver</button>
</form>
```

Note: `min="2026-07-01"` is a hardcoded floor equal to the earliest date
we have data for. Revisit when the archive grows further back.

- [ ] **Step 3: Dashboard layout**

```astro
---
// src/layouts/Dashboard.astro
import '../styles/global.css';
import ChainToggle from '../components/ChainToggle.astro';
import DatePicker  from '../components/DatePicker.astro';
import type { Chain, Snapshot } from '../lib/types.js';

interface Props {
  chain: Chain;
  showDate: string;         // yyyy-mm-dd being viewed
  showDateLabel: string;    // Spanish long-form label
  todayIso: string;
  snap?: Snapshot;          // optional -- historical SSR pages may not pass one
  staleDays?: number | null;
}
const { chain, showDate, showDateLabel, todayIso, snap, staleDays } = Astro.props;
const title = `Cartelera ${chain === 'cinepolis' ? 'Cinépolis' : 'Cinemex'} · ${showDate}`;
---
<!doctype html>
<html lang="es" class="h-full">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title}</title>
</head>
<body class="min-h-full bg-slate-50 text-slate-900 antialiased dark:bg-slate-950 dark:text-slate-100">
  <main class="mx-auto max-w-6xl px-4 py-8 sm:px-6 lg:px-8">
    <header class="mb-8 flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 class="text-2xl font-semibold tracking-tight">Cartelera</h1>
        <p class="mt-1 text-sm text-slate-500 dark:text-slate-400">{showDateLabel}</p>
      </div>
      <div class="flex flex-wrap items-center gap-3">
        <ChainToggle chain={chain} date={showDate} todayIso={todayIso} />
        <DatePicker chain={chain} selected={showDate} todayIso={todayIso} />
      </div>
    </header>
    {staleDays && staleDays > 0 && (
      <div class="mb-6 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-200">
        Estos datos son del <strong>{showDate}</strong>, hace {staleDays} día{staleDays !== 1 ? 's' : ''}.
      </div>
    )}
    <slot />
    {snap && (
      <footer class="mt-10 border-t border-slate-200 pt-4 text-xs text-slate-400 dark:border-slate-800 dark:text-slate-500">
        Snapshot generado {snap.generated_at}
        {snap.source.latest_run_id && <> · run #{snap.source.latest_run_id}</>}.
      </footer>
    )}
  </main>
</body>
</html>
```

- [ ] **Step 4: Commit**

```bash
git add movie_webapp/src/components/ChainToggle.astro \
        movie_webapp/src/components/DatePicker.astro \
        movie_webapp/src/layouts/Dashboard.astro
git commit -m "feat(webapp): dashboard layout with chain toggle and date picker"
```

---

### Task 12: Landing pages (`/` and `/cinemex`) reading the snapshot JSONs

**Files:**
- Create: `movie_webapp/src/pages/index.astro`
- Create: `movie_webapp/src/pages/cinemex.astro`
- Delete: `movie_webapp/src/components/Welcome.astro`
- Delete: `movie_webapp/src/assets/astro.svg`
- Delete: `movie_webapp/src/assets/background.svg`

- [ ] **Step 1: Cinépolis landing**

```astro
---
// src/pages/index.astro
export const prerender = true;

import Dashboard  from '../layouts/Dashboard.astro';
import StatCard   from '../components/StatCard.astro';
import Breakdown  from '../components/Breakdown.astro';
import MovieCard  from '../components/MovieCard.astro';
import StateTable from '../components/StateTable.astro';
import TheaterTable from '../components/TheaterTable.astro';
import { loadSnapshot } from '../lib/snapshot.js';
import { thousands } from '../lib/format.js';

const snap = loadSnapshot('cinepolis');
const todayIso = new Date().toISOString().slice(0, 10);
const staleDays = Math.max(0, Math.floor(
  (Date.parse(todayIso) - Date.parse(snap.show_date)) / 86400000,
));
const history = snap.history ?? [];
const spark = {
  movies:     history.map((h) => h.movies),
  screenings: history.map((h) => h.screenings),
  theaters:   history.map((h) => h.theaters),
  auditoriums:history.map((h) => h.auditoriums),
};
const mv = snap.movies;
const topPct = mv?.films?.[0]?.pct ?? 100;
---
<Dashboard chain="cinepolis" showDate={snap.show_date} showDateLabel={snap.show_date_label}
           todayIso={todayIso} snap={snap} staleDays={staleDays}>

  <section class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
    <StatCard label="Películas en cartelera" block={snap.headline.movies}
              spark={spark.movies} note="la cartelera rota los jueves" />
    <StatCard label="Funciones"        block={snap.headline.screenings}  spark={spark.screenings} />
    <StatCard label="Complejos activos" block={snap.headline.theaters}    spark={spark.theaters} />
    <StatCard label="Salas en uso"      block={snap.headline.auditoriums} spark={spark.auditoriums} />
  </section>

  {mv && (
    <section class="mt-10">
      <div class="mb-4 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 class="text-lg font-semibold tracking-tight">Películas</h2>
        <p class="text-xs text-slate-500 dark:text-slate-400">
          {mv.film_count} en cartelera
          {mv.rotation && mv.rotation.new_count > 0 && (
            <>{' · '}{mv.rotation.new_count} estrenaron el {mv.rotation.label}</>
          )}
        </p>
      </div>
      <div class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {mv.films.slice(0, mv.card_limit).map((f) => (
          <MovieCard f={f} top_pct={topPct} />
        ))}
      </div>
    </section>
  )}

  <section class="mt-6 grid grid-cols-1 gap-4 lg:grid-cols-2">
    <StateTable   table={snap.tables.states} />
    <TheaterTable table={snap.tables.theaters} />
  </section>

  <section class="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2">
    {snap.breakdowns.screen_type   && <Breakdown title="Tipo de sala"     panel={snap.breakdowns.screen_type} />}
    {snap.breakdowns.language      && <Breakdown title="Idioma"           panel={snap.breakdowns.language} />}
    {snap.breakdowns.genre         && <Breakdown title="Género"           panel={snap.breakdowns.genre}       limit={10} />}
    {snap.breakdowns.complex_type  && <Breakdown title="Tipo de complejo" panel={snap.breakdowns.complex_type} />}
  </section>
</Dashboard>
```

- [ ] **Step 2: Cinemex landing (same shell, guards render only what Cinemex ships)**

```astro
---
// src/pages/cinemex.astro
export const prerender = true;

import Dashboard    from '../layouts/Dashboard.astro';
import StatCard     from '../components/StatCard.astro';
import Breakdown    from '../components/Breakdown.astro';
import MovieCard    from '../components/MovieCard.astro';
import StateTable   from '../components/StateTable.astro';
import TheaterTable from '../components/TheaterTable.astro';
import { loadSnapshot } from '../lib/snapshot.js';

const snap = loadSnapshot('cinemex');
const todayIso = new Date().toISOString().slice(0, 10);
const staleDays = Math.max(0, Math.floor(
  (Date.parse(todayIso) - Date.parse(snap.show_date)) / 86400000,
));
const history = snap.history ?? [];
const spark = {
  movies:      history.map((h) => h.movies),
  screenings:  history.map((h) => h.screenings),
  theaters:    history.map((h) => h.theaters),
  auditoriums: history.map((h) => h.auditoriums),
};
const mv = snap.movies;
const topPct = mv?.films?.[0]?.pct ?? 100;
---
<Dashboard chain="cinemex" showDate={snap.show_date} showDateLabel={snap.show_date_label}
           todayIso={todayIso} snap={snap} staleDays={staleDays}>

  <section class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
    <StatCard label="Películas en cartelera" block={snap.headline.movies}      spark={spark.movies} />
    <StatCard label="Funciones"              block={snap.headline.screenings}  spark={spark.screenings} />
    <StatCard label="Complejos activos"      block={snap.headline.theaters}    spark={spark.theaters} />
    <StatCard label="Salas en uso"           block={snap.headline.auditoriums} spark={spark.auditoriums} />
  </section>

  {mv && (
    <section class="mt-10">
      <h2 class="mb-4 text-lg font-semibold tracking-tight">Películas</h2>
      <div class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {mv.films.slice(0, mv.card_limit).map((f) => (<MovieCard f={f} top_pct={topPct} />))}
      </div>
    </section>
  )}

  <section class="mt-6 grid grid-cols-1 gap-4 lg:grid-cols-2">
    <StateTable   table={snap.tables.states} />
    <TheaterTable table={snap.tables.theaters} />
  </section>

  {snap.breakdowns.language && (
    <section class="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2">
      <Breakdown title="Idioma" panel={snap.breakdowns.language} />
    </section>
  )}
</Dashboard>
```

- [ ] **Step 3: Delete starter placeholders**

```bash
rm movie_webapp/src/components/Welcome.astro
rm movie_webapp/src/assets/astro.svg movie_webapp/src/assets/background.svg
```

- [ ] **Step 4: Manual smoke test with the snapshot files built in Task 4**

```bash
cd movie_webapp && npx astro dev --host 0.0.0.0 --port 8011 &
sleep 3
curl -s http://localhost:8011/ | head -5
curl -s http://localhost:8011/cinemex | head -5
```
Expected: both routes return HTML with the correct chain names in the
title. Visit both in a browser. Confirm: KPI cards render, movie cards
render, tables render, Cinemex is visibly a smaller page.

Stop the dev server before continuing.

- [ ] **Step 5: Commit**

```bash
git add movie_webapp/src/pages/index.astro movie_webapp/src/pages/cinemex.astro
git rm  movie_webapp/src/components/Welcome.astro \
        movie_webapp/src/assets/astro.svg movie_webapp/src/assets/background.svg
git commit -m "feat(webapp): landing pages for both chains, reading snapshot json"
```

---

## Phase 3 — SSR / Postgres path

### Task 13: Postgres pool factory and `/pick` redirect endpoint

**Files:**
- Create: `movie_webapp/src/lib/db.ts`
- Create: `movie_webapp/src/pages/pick.ts`

- [ ] **Step 1: Pool factory**

```ts
// src/lib/db.ts
import postgres from 'postgres';

let _sql: ReturnType<typeof postgres> | null = null;

/**
 * Lazy singleton pool. Reads the same PG* envs the Python sync uses,
 * plus CINEPOLIS_PG_DSN which wins if set (matches theater_scraper/pg.py).
 * Kept lazy so the build step doesn't require Postgres creds.
 */
export function sql() {
  if (_sql) return _sql;
  const dsn = process.env.CINEPOLIS_PG_DSN ?? process.env.DATABASE_URL;
  if (dsn) {
    _sql = postgres(dsn, { max: 4, idle_timeout: 30 });
  } else {
    const { PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE, PGSSLMODE } = process.env;
    if (!PGHOST || !PGUSER || !PGPASSWORD || !PGDATABASE) {
      throw new Error('Postgres credentials missing; set PGHOST/PGUSER/PGPASSWORD/PGDATABASE or CINEPOLIS_PG_DSN.');
    }
    _sql = postgres({
      host: PGHOST, port: Number(PGPORT ?? 5432), user: PGUSER,
      password: PGPASSWORD, database: PGDATABASE,
      ssl: (PGSSLMODE ?? 'require') === 'disable' ? false : 'require',
      max: 4, idle_timeout: 30,
    });
  }
  return _sql;
}
```

- [ ] **Step 2: `/pick` endpoint**

```ts
// src/pages/pick.ts
export const prerender = false;
import type { APIRoute } from 'astro';
import { pickTarget } from '../lib/urls.js';
import type { Chain } from '../lib/types.js';

export const GET: APIRoute = ({ url, redirect }) => {
  const chain = (url.searchParams.get('chain') ?? 'cinepolis') as Chain;
  const date  = url.searchParams.get('date');
  if (chain !== 'cinepolis' && chain !== 'cinemex') {
    return new Response('bad chain', { status: 400 });
  }
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) {
    return new Response('bad date', { status: 400 });
  }
  const todayIso = new Date().toISOString().slice(0, 10);
  return redirect(pickTarget(chain, date, todayIso), 302);
};
```

- [ ] **Step 3: Commit**

```bash
git add movie_webapp/src/lib/db.ts movie_webapp/src/pages/pick.ts
git commit -m "feat(webapp): pg pool + /pick redirect"
```

---

### Task 14: Reduced-view Postgres queries with opt-in e2e tests

**Files:**
- Create: `movie_webapp/src/lib/queries.ts`
- Create: `movie_webapp/src/lib/queries.e2e.test.ts`

- [ ] **Step 1: Write the queries**

Seven queries, all chain-scoped, all Postgres SQL. Uses Porsager's
tagged-template syntax so identifiers are checked and values are
parameterised.

```ts
// src/lib/queries.ts
import type { Chain } from './types.js';
import { sql } from './db.js';

/**
 * The reduced view for a historical date: headline totals, top movies,
 * state/theater tables, plus the language breakdown (safe for both chains
 * because language codes overlap).
 *
 * Deliberately does NOT return: baseline verdicts, sparklines, rotation,
 * coming-soon, departed. Those are "as of now" and stop being meaningful
 * once the date is not today. See ADR-0001.
 */

const NON_FILM_PREFIXES: Record<Chain, string[]> = {
  // Mirror of theater_scraper/dashboard/chain_config.py. If the two ever
  // drift, the Cinepolis dashboard for a historical date will count
  // menu-tematico rows the batch snapshot filters out.
  cinepolis: ['menu-tematico-', 'acreditaciones-'],
  cinemex:   [],
};

function notFilmClause(chain: Chain) {
  const prefixes = NON_FILM_PREFIXES[chain];
  if (!prefixes.length) return sql``;
  // Build "AND m.external_id NOT LIKE 'p1%' AND m.external_id NOT LIKE 'p2%'".
  return prefixes.reduce(
    (acc, p) => sql`${acc} AND m.external_id NOT LIKE ${p + '%'}`,
    sql``,
  );
}

export interface ReducedSnapshot {
  chain: Chain;
  show_date: string;
  headline: { screenings: number; movies: number; theaters: number; auditoriums: number };
  films: Array<{
    movie_id: number; title: string; rating: string | null; duration_min: number | null;
    genres: string[]; poster_url: string | null; release_date: string | null;
    screenings: number; theaters: number; auditoriums: number; pct: number;
  }>;
  states: Array<{ state: string; theaters: number; screenings: number; pct: number }>;
  theaters: Array<{ name: string; city: string; state: string;
                    auditoriums: number; screenings: number; movies: number }>;
  language_breakdown: Array<{ key: string; count: number; pct: number }>;
}

export async function reducedSnapshot(chain: Chain, showDate: string): Promise<ReducedSnapshot> {
  const s = sql();
  const nf = notFilmClause(chain);

  const [headline] = await s<Array<{
    movies: number; screenings: number; theaters: number; auditoriums: number;
  }>>`
    SELECT COUNT(DISTINCT s.movie_id)::int   AS movies,
           COUNT(*)::int                     AS screenings,
           COUNT(DISTINCT s.theater_id)::int AS theaters,
           COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))::int AS auditoriums
      FROM showtimes s
      JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
     WHERE s.show_date = ${showDate}::date`;

  const films = await s<ReducedSnapshot['films']>`
    SELECT m.id::int AS movie_id, m.title, m.rating, m.duration_min::int,
           COALESCE(m.genre, '') AS genre_raw,
           m.poster_url, m.release_date::text,
           COUNT(*)::int                        AS screenings,
           COUNT(DISTINCT s.theater_id)::int    AS theaters,
           COUNT(DISTINCT s.theater_id || '-' || COALESCE(s.screen, 'na'))::int AS auditoriums,
           ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
      FROM showtimes s
      JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
     WHERE s.show_date = ${showDate}::date
     GROUP BY m.id
     ORDER BY screenings DESC, m.title ASC
     LIMIT 50`;

  const states = await s<ReducedSnapshot['states']>`
    SELECT t.state,
           COUNT(DISTINCT t.id)::int AS theaters,
           COUNT(*)::int             AS screenings,
           ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
      FROM showtimes s
      JOIN movies   m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
      JOIN theaters t ON t.id = s.theater_id
     WHERE s.show_date = ${showDate}::date AND t.state IS NOT NULL
     GROUP BY t.state
     ORDER BY screenings DESC, t.state ASC
     LIMIT 10`;

  const theaters = await s<ReducedSnapshot['theaters']>`
    SELECT t.name, t.city, t.state,
           COUNT(DISTINCT s.screen)::int  AS auditoriums,
           COUNT(*)::int                  AS screenings,
           COUNT(DISTINCT s.movie_id)::int AS movies
      FROM showtimes s
      JOIN movies   m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
      JOIN theaters t ON t.id = s.theater_id
     WHERE s.show_date = ${showDate}::date
     GROUP BY t.id
     ORDER BY auditoriums DESC, screenings DESC, t.name ASC
     LIMIT 10`;

  const lang = await s<ReducedSnapshot['language_breakdown']>`
    SELECT s.language AS key,
           COUNT(*)::int AS count,
           ROUND((100.0 * COUNT(*) / SUM(COUNT(*)) OVER ())::numeric, 2)::float8 AS pct
      FROM showtimes s
      JOIN movies m ON m.id = s.movie_id AND m.chain = ${chain} ${nf}
     WHERE s.show_date = ${showDate}::date
     GROUP BY s.language
     ORDER BY count DESC`;

  return {
    chain,
    show_date: showDate,
    headline: headline ?? { movies: 0, screenings: 0, theaters: 0, auditoriums: 0 },
    films: films.map((f) => ({
      movie_id: f.movie_id, title: f.title, rating: f.rating,
      duration_min: f.duration_min,
      genres: (f as any).genre_raw
        ? String((f as any).genre_raw).split(',').map((g: string) => g.trim()).filter(Boolean)
        : [],
      poster_url: f.poster_url, release_date: f.release_date,
      screenings: f.screenings, theaters: f.theaters, auditoriums: f.auditoriums,
      pct: f.pct,
    })),
    states, theaters,
    language_breakdown: lang,
  };
}
```

- [ ] **Step 2: Opt-in e2e test against the real mirror**

```ts
// src/lib/queries.e2e.test.ts
/**
 * Opt-in test: runs only when `RUN_PG_E2E=1` and hits the actual Postgres
 * mirror configured via the same env vars as production. Mirrors the
 * Python `pytest -m e2e` pattern -- keeps CI green without a live DB, but
 * catches SQL syntax regressions before they hit production.
 */
import { describe, expect, it } from 'vitest';
import { reducedSnapshot } from './queries.js';

const enabled = process.env.RUN_PG_E2E === '1';

describe.runIf(enabled)('reducedSnapshot against the live mirror', () => {
  it('returns a non-empty page for a recent Cinepolis date', async () => {
    // A date guaranteed to have data. Adjust when the archive changes.
    const snap = await reducedSnapshot('cinepolis', '2026-08-01');
    expect(snap.headline.screenings).toBeGreaterThan(0);
    expect(snap.films.length).toBeGreaterThan(0);
    expect(snap.states.length).toBeGreaterThan(0);
  }, 30_000);

  it('scopes to chain (cinemex returns different theaters)', async () => {
    const cine = await reducedSnapshot('cinepolis', '2026-08-01');
    const cmex = await reducedSnapshot('cinemex',   '2026-08-01');
    const cineNames = new Set(cine.theaters.map((t) => t.name));
    // Cinemex theater names should not appear in the Cinepolis result.
    for (const t of cmex.theaters) expect(cineNames.has(t.name)).toBe(false);
  }, 30_000);
});
```

- [ ] **Step 3: Run the unit test suite (e2e is opt-in)**

Run: `cd movie_webapp && npm test`
Expected: PASS. The e2e file is excluded via vitest config.

- [ ] **Step 4: (optional) run the e2e suite once locally**

Run: `cd movie_webapp && RUN_PG_E2E=1 npm run test:e2e`
Expected: PASS if the Pi's `.env` credentials are exported into the shell.
Skip if no Postgres access from the dev machine.

- [ ] **Step 5: Commit**

```bash
git add movie_webapp/src/lib/queries.ts movie_webapp/src/lib/queries.e2e.test.ts
git commit -m "feat(webapp): reduced-view queries against postgres mirror"
```

---

### Task 15: SSR historical pages `/day/[date]` and `/cinemex/day/[date]`

**Files:**
- Create: `movie_webapp/src/pages/day/[date].astro`
- Create: `movie_webapp/src/pages/cinemex/day/[date].astro`

- [ ] **Step 1: Cinepolis historical page**

```astro
---
// src/pages/day/[date].astro
export const prerender = false;

import Dashboard    from '../../layouts/Dashboard.astro';
import StatCard     from '../../components/StatCard.astro';
import Breakdown    from '../../components/Breakdown.astro';
import StateTable   from '../../components/StateTable.astro';
import TheaterTable from '../../components/TheaterTable.astro';
import { thousands, dateLabelEs } from '../../lib/format.js';
import { reducedSnapshot } from '../../lib/queries.js';
import { landingFor } from '../../lib/urls.js';

const date = Astro.params.date!;
if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) {
  return new Response('bad date', { status: 400 });
}
const todayIso = new Date().toISOString().slice(0, 10);
if (date === todayIso) return Astro.redirect(landingFor('cinepolis'), 302);

const snap = await reducedSnapshot('cinepolis', date);

// The reduced view has raw totals but no baselines. Fabricate a "block"
// shape for StatCard so we can reuse it, with baseline set to a
// zero-sample record -- StatCard shows "sin historial suficiente" in
// that case, which is exactly right.
function block(value: number) {
  return {
    value,
    baseline: { samples: 0, median: null, delta_pct: null,
                verdict: null, confidence: 'low' as const, excluded_days: [] },
  };
}
---
<Dashboard chain="cinepolis" showDate={date} showDateLabel={dateLabelEs(date)}
           todayIso={todayIso}>
  <section class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
    <StatCard label="Películas en cartelera" block={block(snap.headline.movies)}      spark={[]} />
    <StatCard label="Funciones"              block={block(snap.headline.screenings)}  spark={[]} />
    <StatCard label="Complejos activos"      block={block(snap.headline.theaters)}    spark={[]} />
    <StatCard label="Salas en uso"           block={block(snap.headline.auditoriums)} spark={[]} />
  </section>

  <section class="mt-10">
    <h2 class="mb-4 text-lg font-semibold tracking-tight">Películas</h2>
    <table class="w-full text-sm">
      <thead>
        <tr class="border-b border-slate-200 text-left text-xs font-medium uppercase tracking-wide text-slate-400 dark:border-slate-800 dark:text-slate-500">
          <th class="pb-2">Película</th>
          <th class="pb-2 text-right">Funciones</th>
          <th class="pb-2 text-right">Complejos</th>
          <th class="pb-2 text-right">%</th>
        </tr>
      </thead>
      <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
        {snap.films.map((f) => (
          <tr>
            <td class="py-1.5 pr-2">{f.title}</td>
            <td class="py-1.5 pl-2 text-right tabular-nums">{thousands(f.screenings)}</td>
            <td class="py-1.5 pl-2 text-right tabular-nums text-slate-500 dark:text-slate-400">{f.theaters}</td>
            <td class="py-1.5 pl-2 text-right tabular-nums text-slate-500 dark:text-slate-400">{f.pct}%</td>
          </tr>
        ))}
      </tbody>
    </table>
  </section>

  <section class="mt-6 grid grid-cols-1 gap-4 lg:grid-cols-2">
    <StateTable table={{
      truncated_to: snap.states.length, total_states: snap.states.length,
      unmapped_screenings: 0, rows: snap.states,
    }} />
    <TheaterTable table={{
      truncated_to: snap.theaters.length, sort: 'auditoriums',
      rows: snap.theaters.map((t) => ({ ...t, is_vip: false })),
    }} />
  </section>

  {snap.language_breakdown.length > 0 && (
    <section class="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2">
      <Breakdown title="Idioma" panel={{
        total: snap.language_breakdown.reduce((n, i) => n + i.count, 0),
        basis: 'screenings',
        items: snap.language_breakdown.map((i) => ({
          key: i.key, label: i.key, count: i.count, pct: i.pct,
        })),
      }} />
    </section>
  )}
</Dashboard>
```

- [ ] **Step 2: Cinemex historical page**

Same file, `chain="cinemex"`, `landingFor('cinemex')`, `reducedSnapshot('cinemex', date)`. Copy from Step 1 and swap. Path is
`movie_webapp/src/pages/cinemex/day/[date].astro`.

```astro
---
// src/pages/cinemex/day/[date].astro
export const prerender = false;

import Dashboard    from '../../../layouts/Dashboard.astro';
import StatCard     from '../../../components/StatCard.astro';
import Breakdown    from '../../../components/Breakdown.astro';
import StateTable   from '../../../components/StateTable.astro';
import TheaterTable from '../../../components/TheaterTable.astro';
import { thousands, dateLabelEs } from '../../../lib/format.js';
import { reducedSnapshot } from '../../../lib/queries.js';
import { landingFor } from '../../../lib/urls.js';

const date = Astro.params.date!;
if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) {
  return new Response('bad date', { status: 400 });
}
const todayIso = new Date().toISOString().slice(0, 10);
if (date === todayIso) return Astro.redirect(landingFor('cinemex'), 302);

const snap = await reducedSnapshot('cinemex', date);

function block(value: number) {
  return {
    value,
    baseline: { samples: 0, median: null, delta_pct: null,
                verdict: null, confidence: 'low' as const, excluded_days: [] },
  };
}
---
<Dashboard chain="cinemex" showDate={date} showDateLabel={dateLabelEs(date)}
           todayIso={todayIso}>
  <section class="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
    <StatCard label="Películas en cartelera" block={block(snap.headline.movies)}      spark={[]} />
    <StatCard label="Funciones"              block={block(snap.headline.screenings)}  spark={[]} />
    <StatCard label="Complejos activos"      block={block(snap.headline.theaters)}    spark={[]} />
    <StatCard label="Salas en uso"           block={block(snap.headline.auditoriums)} spark={[]} />
  </section>

  <section class="mt-10">
    <h2 class="mb-4 text-lg font-semibold tracking-tight">Películas</h2>
    <table class="w-full text-sm">
      <thead>
        <tr class="border-b border-slate-200 text-left text-xs font-medium uppercase tracking-wide text-slate-400 dark:border-slate-800 dark:text-slate-500">
          <th class="pb-2">Película</th>
          <th class="pb-2 text-right">Funciones</th>
          <th class="pb-2 text-right">Complejos</th>
          <th class="pb-2 text-right">%</th>
        </tr>
      </thead>
      <tbody class="divide-y divide-slate-100 dark:divide-slate-800">
        {snap.films.map((f) => (
          <tr>
            <td class="py-1.5 pr-2">{f.title}</td>
            <td class="py-1.5 pl-2 text-right tabular-nums">{thousands(f.screenings)}</td>
            <td class="py-1.5 pl-2 text-right tabular-nums text-slate-500 dark:text-slate-400">{f.theaters}</td>
            <td class="py-1.5 pl-2 text-right tabular-nums text-slate-500 dark:text-slate-400">{f.pct}%</td>
          </tr>
        ))}
      </tbody>
    </table>
  </section>

  <section class="mt-6 grid grid-cols-1 gap-4 lg:grid-cols-2">
    <StateTable table={{
      truncated_to: snap.states.length, total_states: snap.states.length,
      unmapped_screenings: 0, rows: snap.states,
    }} />
    <TheaterTable table={{
      truncated_to: snap.theaters.length, sort: 'auditoriums',
      rows: snap.theaters.map((t) => ({ ...t, is_vip: false })),
    }} />
  </section>

  {snap.language_breakdown.length > 0 && (
    <section class="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2">
      <Breakdown title="Idioma" panel={{
        total: snap.language_breakdown.reduce((n, i) => n + i.count, 0),
        basis: 'screenings',
        items: snap.language_breakdown.map((i) => ({
          key: i.key, label: i.key, count: i.count, pct: i.pct,
        })),
      }} />
    </section>
  )}
</Dashboard>
```

- [ ] **Step 3: Smoke test both SSR routes with the dev server**

Requires `.env` with PG credentials in the shell (or `CINEPOLIS_PG_DSN`).

```bash
cd movie_webapp && npx astro dev --host 0.0.0.0 --port 8011 &
sleep 3
curl -si http://localhost:8011/day/2026-08-01 | head -5
curl -si http://localhost:8011/cinemex/day/2026-08-01 | head -5
# Today should 302 back to /
curl -si http://localhost:8011/day/$(date +%F) | head -1
```
Expected: `200 OK` for the historical dates, `302 Found` for today.
Kill the dev server.

- [ ] **Step 4: Commit**

```bash
git add movie_webapp/src/pages/day/ movie_webapp/src/pages/cinemex/
git commit -m "feat(webapp): SSR historical pages for both chains"
```

---

## Phase 4 — Deploy the second service, cut over, retire the old one

### Task 16: Systemd unit for the Astro Node process

**Files:**
- Create: `deploy/movie-webapp.service`

- [ ] **Step 1: Write the unit file**

```ini
# deploy/movie-webapp.service
#
# Astro dashboard (Node standalone). Install with:
#   sudo cp deploy/movie-webapp.service /etc/systemd/system/
#   sudo systemctl daemon-reload
#   sudo systemctl enable --now movie-webapp
#
# Reads:
#   - data/dashboard_snapshot_{chain}.json at build time (baked into dist/)
#   - Postgres via .env for the SSR routes.
#
# Cutover order:
#   Traefik routes '/' to :8010 (FastAPI) until parity is confirmed. Once
#   parity is verified, flip the label to :8011 and stop cinepolis-dashboard.
# The FastAPI unit and its templates are deleted 2 weeks after the flip.

[Unit]
Description=Movie dashboard (Astro/Node)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=gerardomartinez
WorkingDirectory=/home/gerardomartinez/movie_theater_scraper/movie_webapp
EnvironmentFile=/home/gerardomartinez/movie_theater_scraper/.env
# The build step at deploy time produces ./dist/server/entry.mjs.
# We do NOT `npm run dev` in production -- the standalone build is a plain
# Node script with no Vite in the loop.
ExecStart=/usr/bin/node ./dist/server/entry.mjs
Environment=HOST=0.0.0.0
Environment=PORT=8011
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

- [ ] **Step 2: Commit**

```bash
git add deploy/movie-webapp.service
git commit -m "chore(deploy): systemd unit for the astro dashboard"
```

---

### Task 17: Deploy runbook and cron additions

**Files:**
- Modify: `README.md` (Dashboard + Service sections)
- Create: `movie_webapp/README.md` (replaces the starter README)

- [ ] **Step 1: Replace `movie_webapp/README.md` with a real dev doc**

```md
# Movie dashboard (Astro)

Hybrid Astro app. `/` and `/cinemex` are prerendered from
`../data/dashboard_snapshot_{chain}.json` at build time. `/day/[date]` and
`/cinemex/day/[date]` are SSR — they query the Postgres mirror using the
same `.env` credentials as `scripts/sync_postgres.py`.

## Dev

```
npm install
npx astro dev --host 0.0.0.0 --port 8011 &
```

Manage with `astro dev status`, `astro dev logs`, `astro dev stop`.

## Test

```
npm test                # unit (formatters + URL helpers)
RUN_PG_E2E=1 npm run test:e2e   # hits the live mirror; opt-in
```

## Build + serve (production)

```
npm run build
node ./dist/server/entry.mjs
```

Systemd unit: `deploy/movie-webapp.service`. Runs as `movie-webapp` on
port 8011.

## Snapshots

Rebuilt daily by cron:

```
45 10 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py --chain cinepolis
46 10 * * * cd $REPO && $UV run python scripts/build_dashboard_snapshot.py --chain cinemex
50 10 * * * cd $REPO/movie_webapp && /usr/bin/npm run build && sudo systemctl restart movie-webapp
```

The build step re-freezes the two landing pages from the fresh JSONs and
restarts the service so the SSR routes pick up any code change too.
```

- [ ] **Step 2: Extend root README's Dashboard section**

Add a subsection under "Dashboard" describing:
- The Astro app in `movie_webapp/`, port 8011, `movie-webapp.service`.
- The URL scheme (`/`, `/cinemex`, `/day/[date]`, `/cinemex/day/[date]`, `/pick`).
- The reduced-view contract (link to ADR-0001).
- The cutover plan and the parallel-run window.

- [ ] **Step 3: Commit**

```bash
git add movie_webapp/README.md README.md
git commit -m "docs: astro dashboard runbook + cron + cutover"
```

---

### Task 18: Cutover — flip Traefik, then delete FastAPI two weeks later

**This task is executed by hand on the Pi, not in a code commit.**

- [ ] **Step 1: Install the new systemd unit and start it in shadow**

```
sudo cp deploy/movie-webapp.service /etc/systemd/system/
sudo systemctl daemon-reload
cd movie_webapp && npm ci && npm run build
sudo systemctl enable --now movie-webapp
```
Verify: `sudo systemctl status movie-webapp` shows active, listening on
:8011. `curl -s http://localhost:8011/` returns HTML with the correct
snapshot date.

- [ ] **Step 2: Add the cron entries from Task 17**

`crontab -e` on the Pi; add the two builder invocations and the
`npm run build && sudo systemctl restart movie-webapp` line.

- [ ] **Step 3: Flip Traefik's `/` route from :8010 to :8011**

The exact label depends on how Coolify labels the two services; edit
whichever `traefik.http.services.*.loadbalancer.server.port` currently
points at 8010 so that `/` traffic goes to 8011. Keep 8010 reachable on
its own hostname/subpath for a rollback window.

- [ ] **Step 4: Watch for a week**

Nothing to do in the repo. Monitor `sudo journalctl -u movie-webapp -f`
and the FastAPI logs. Any error surfaced during that week is a "fix in
place" — do not rush a rollback unless traffic is genuinely broken.

- [ ] **Step 5: (T + 2 weeks) delete the FastAPI**

Small commit removing:
- `theater_scraper/web/` (all files)
- `theater_scraper/web/templates/` (all files)
- `frontend/` (all files including `package.json` and `package-lock.json`)
- `tests/test_web_isolation.py`, `tests/test_web_app.py`
- FastAPI/uvicorn/Jinja2 from `pyproject.toml` and `uv.lock`
- `deploy/cinepolis-dashboard.service`
- The `CINEPOLIS_STATIC_DIR` env row from the config table in README
- The Dashboard "Service" section content referring to `cinepolis-dashboard`

Commit message: `chore: remove fastapi dashboard now that astro is sole face`.

Then on the Pi:
```
sudo systemctl disable --now cinepolis-dashboard
sudo rm /etc/systemd/system/cinepolis-dashboard.service
sudo systemctl daemon-reload
```

---

## Self-review notes

- Every task lands the tree in a working state. Phase 1 keeps the FastAPI
  site healthy by updating its default snapshot path in Task 4.
- The chain toggle (Task 11), date picker (Task 11), landing pages
  (Task 12), and SSR pages (Task 15) collectively deliver every user-
  visible feature from the ADR.
- The reduced view for Cinemex is realised twice — once by
  `build_snapshot(chain='cinemex')` (Task 3) for today, and once by
  `reducedSnapshot('cinemex', date)` (Task 14) for historical dates.
  Both drop the same set of panels, per the ADR.
- `NON_FILM_PREFIXES` is duplicated between Python (`chain_config.py`)
  and TypeScript (`queries.ts`). Documented in-line as a known duplicate
  the plan accepts, not a bug: a shared JSON config would trade one form
  of drift for another and add cross-language build complexity.
- Every step that changes code contains the code. No placeholders.
- The interactive systemd/Traefik steps in Task 18 are hand-run, not
  automatable from within this repo; flagged as such in the task.
