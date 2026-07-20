# Cinépolis MX Scraper Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a Python scraper that once per day collects every Cinépolis Mexico theater, movie, and showtime and stores them in local SQLite.

**Architecture:** A cron-invoked async Python program that uses Playwright (headless Chromium) to DOM-scrape `cinepolis.com/mx`, fans out across theaters with concurrency 3, and persists to SQLite. Pure parsers are unit-tested against HTML fixtures; DB writers against in-memory SQLite; end-to-end is an opt-in smoke test.

**Tech Stack:** Python 3.13, Playwright (async), stdlib `sqlite3`, `structlog`, `pytest` + `pytest-asyncio`. Managed with `uv`.

**Reference spec:** `docs/superpowers/specs/2026-07-20-cinepolis-scraper-design.md`

---

## File Structure

Files created by this plan:

```
pyproject.toml                              # updated: add deps
.gitignore                                  # updated: add data/, logs/
main.py                                     # updated: thin wrapper around cli.main()
README.md                                   # updated: install/run/cron instructions
cinepolis_scraper/
├── __init__.py
├── config.py                               # env-driven settings
├── models.py                               # dataclasses
├── db.py                                   # schema + writers
├── parse.py                                # pure DOM → dict extractors
├── browser.py                              # Playwright lifecycle + context pool
├── discovery.py                            # enumerate theaters
├── theater.py                              # scrape one theater
└── cli.py                                  # argparse + run orchestration
tests/
├── __init__.py
├── conftest.py
├── fixtures/
│   ├── locations_page.html                 # captured live via Playwright
│   └── theater_page.html                   # captured live via Playwright
├── test_config.py
├── test_models.py
├── test_db.py
└── test_parse.py
data/                                       # gitignored — cinepolis.db
logs/                                       # gitignored
```

Design intent: parsers pure, browser-facing modules narrow, tests hit each layer independently. `cli.py` is the only place that composes everything.

---

## Task 1: Project bootstrap (deps, gitignore, dirs)

**Files:**
- Modify: `pyproject.toml`
- Modify: `.gitignore`
- Create: `cinepolis_scraper/__init__.py`
- Create: `tests/__init__.py`
- Create: `tests/conftest.py`
- Create: `tests/fixtures/.gitkeep`

- [ ] **Step 1: Update `pyproject.toml`**

Replace the current content with:

```toml
[project]
name = "cinepolis-scrapper"
version = "0.1.0"
description = "Daily scraper for Cinépolis Mexico theaters and showtimes"
readme = "README.md"
requires-python = ">=3.13"
dependencies = [
    "playwright>=1.47",
    "structlog>=24.4",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.3",
    "pytest-asyncio>=0.24",
]

[tool.pytest.ini_options]
asyncio_mode = "auto"
markers = [
    "e2e: end-to-end test that hits cinepolis.com (opt-in; not run by default)",
]
addopts = "-m 'not e2e'"

[tool.uv]
package = false
```

- [ ] **Step 2: Update `.gitignore`**

Append to existing `.gitignore`:

```
# Runtime data
data/
logs/

# IDE / OS
.DS_Store
.idea/
.vscode/
```

- [ ] **Step 3: Create empty package + test init files**

```bash
mkdir -p cinepolis_scraper tests/fixtures data logs
: > cinepolis_scraper/__init__.py
: > tests/__init__.py
: > tests/fixtures/.gitkeep
```

- [ ] **Step 4: Create `tests/conftest.py`**

```python
"""Shared pytest fixtures."""
from pathlib import Path
import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES_DIR


@pytest.fixture
def load_fixture(fixtures_dir):
    def _load(name: str) -> str:
        return (fixtures_dir / name).read_text(encoding="utf-8")
    return _load
```

- [ ] **Step 5: Install deps and verify**

```bash
uv sync --extra dev
uv run pytest --collect-only
```

Expected: pytest reports 0 tests collected, no import errors.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml .gitignore cinepolis_scraper/__init__.py tests/__init__.py tests/conftest.py tests/fixtures/.gitkeep
git commit -m "chore: bootstrap scraper package + deps"
```

---

## Task 2: Config module

**Files:**
- Create: `cinepolis_scraper/config.py`
- Create: `tests/test_config.py`

- [ ] **Step 1: Write failing test**

Create `tests/test_config.py`:

```python
import os

import pytest

from cinepolis_scraper.config import Config


def test_defaults(monkeypatch):
    for k in list(os.environ):
        if k.startswith("CINEPOLIS_"):
            monkeypatch.delenv(k)

    cfg = Config.from_env()

    assert cfg.db_path == "./data/cinepolis.db"
    assert cfg.concurrency == 3
    assert cfg.headless is True
    assert cfg.log_path == "./logs/scraper.log"
    assert cfg.log_level == "INFO"
    assert cfg.max_run_minutes == 45


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("CINEPOLIS_DB_PATH", "/tmp/x.db")
    monkeypatch.setenv("CINEPOLIS_CONCURRENCY", "7")
    monkeypatch.setenv("CINEPOLIS_HEADLESS", "false")
    monkeypatch.setenv("CINEPOLIS_MAX_RUN_MINUTES", "10")

    cfg = Config.from_env()

    assert cfg.db_path == "/tmp/x.db"
    assert cfg.concurrency == 7
    assert cfg.headless is False
    assert cfg.max_run_minutes == 10


@pytest.mark.parametrize("val,expected", [
    ("true", True), ("True", True), ("1", True), ("yes", True),
    ("false", False), ("False", False), ("0", False), ("no", False),
])
def test_headless_parsing(monkeypatch, val, expected):
    monkeypatch.setenv("CINEPOLIS_HEADLESS", val)
    assert Config.from_env().headless is expected
```

- [ ] **Step 2: Run tests, verify failure**

```bash
uv run pytest tests/test_config.py -v
```

Expected: `ModuleNotFoundError: No module named 'cinepolis_scraper.config'`.

- [ ] **Step 3: Implement `cinepolis_scraper/config.py`**

```python
"""Runtime configuration loaded from environment."""
from __future__ import annotations
from dataclasses import dataclass
import os


def _bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


@dataclass(frozen=True)
class Config:
    db_path: str = "./data/cinepolis.db"
    concurrency: int = 3
    headless: bool = True
    log_path: str = "./logs/scraper.log"
    log_level: str = "INFO"
    max_run_minutes: int = 45

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            db_path=os.environ.get("CINEPOLIS_DB_PATH", cls.db_path),
            concurrency=int(os.environ.get("CINEPOLIS_CONCURRENCY", cls.concurrency)),
            headless=_bool(os.environ.get("CINEPOLIS_HEADLESS", "true")),
            log_path=os.environ.get("CINEPOLIS_LOG_PATH", cls.log_path),
            log_level=os.environ.get("CINEPOLIS_LOG_LEVEL", cls.log_level),
            max_run_minutes=int(os.environ.get("CINEPOLIS_MAX_RUN_MINUTES", cls.max_run_minutes)),
        )
```

- [ ] **Step 4: Run tests, verify pass**

```bash
uv run pytest tests/test_config.py -v
```

Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add cinepolis_scraper/config.py tests/test_config.py
git commit -m "feat(config): env-driven Config dataclass"
```

---

## Task 3: Models (dataclasses)

**Files:**
- Create: `cinepolis_scraper/models.py`
- Create: `tests/test_models.py`

- [ ] **Step 1: Write failing test**

Create `tests/test_models.py`:

```python
from cinepolis_scraper.models import Movie, ScrapeRun, Showing, Theater


def test_theater_defaults():
    t = Theater(external_id="cnp-001", name="Plaza Universidad")
    assert t.external_id == "cnp-001"
    assert t.name == "Plaza Universidad"
    assert t.city is None
    assert t.state is None
    assert t.latitude is None
    assert t.longitude is None


def test_movie_defaults():
    m = Movie(external_id="mov-123", title="Dune Part Three")
    assert m.title == "Dune Part Three"
    assert m.duration_min is None
    assert m.rating is None


def test_showing_required_fields():
    s = Showing(
        theater_external_id="cnp-001",
        movie_external_id="mov-123",
        show_date="2026-07-20",
        show_time="19:30",
    )
    assert s.theater_external_id == "cnp-001"
    assert s.show_time == "19:30"
    assert s.format is None


def test_scrape_run_has_status():
    r = ScrapeRun(id=1, started_at="2026-07-20T06:00:00", status="running")
    assert r.status == "running"
    assert r.finished_at is None
```

- [ ] **Step 2: Run tests, verify failure**

```bash
uv run pytest tests/test_models.py -v
```

Expected: import error.

- [ ] **Step 3: Implement `cinepolis_scraper/models.py`**

```python
"""Dataclasses representing scraped entities."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass
class Theater:
    external_id: str
    name: str
    city: str | None = None
    state: str | None = None
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    url: str | None = None


@dataclass
class Movie:
    external_id: str
    title: str
    duration_min: int | None = None
    rating: str | None = None
    genre: str | None = None
    synopsis: str | None = None
    poster_url: str | None = None


@dataclass
class Showing:
    theater_external_id: str
    movie_external_id: str
    show_date: str  # YYYY-MM-DD
    show_time: str  # HH:MM
    format: str | None = None
    language: str | None = None
    room: str | None = None
    booking_url: str | None = None


@dataclass
class ScrapeRun:
    id: int
    started_at: str
    status: str
    finished_at: str | None = None
    theaters_total: int | None = None
    theaters_scraped: int | None = None
    theaters_failed: int | None = None
    showings_written: int | None = None
    error: str | None = None
```

- [ ] **Step 4: Run tests, verify pass**

```bash
uv run pytest tests/test_models.py -v
```

Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add cinepolis_scraper/models.py tests/test_models.py
git commit -m "feat(models): Theater/Movie/Showing/ScrapeRun dataclasses"
```

---

## Task 4: Database — schema + connection

**Files:**
- Create: `cinepolis_scraper/db.py`
- Create: `tests/test_db.py`

- [ ] **Step 1: Write failing test**

Create `tests/test_db.py`:

```python
import sqlite3

from cinepolis_scraper.db import Database


def test_init_creates_all_tables():
    db = Database(":memory:")
    db.init_schema()

    rows = db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    names = {r[0] for r in rows}

    assert names == {
        "theaters", "movies", "showings",
        "scrape_runs", "theater_scrape_failures",
    }


def test_init_is_idempotent():
    db = Database(":memory:")
    db.init_schema()
    db.init_schema()  # must not raise


def test_showings_composite_unique():
    db = Database(":memory:")
    db.init_schema()
    # seed theater, movie, run
    db.conn.execute(
        "INSERT INTO theaters(id, external_id, name, first_seen_date, last_seen_date) "
        "VALUES (1, 't1', 'T1', '2026-07-20', '2026-07-20')"
    )
    db.conn.execute(
        "INSERT INTO movies(id, external_id, title, first_seen_date, last_seen_date) "
        "VALUES (1, 'm1', 'M1', '2026-07-20', '2026-07-20')"
    )
    db.conn.execute(
        "INSERT INTO scrape_runs(id, started_at, status) VALUES (1, '2026-07-20T06:00:00', 'running')"
    )
    insert = (
        "INSERT INTO showings(theater_id, movie_id, show_date, show_time, "
        "format, language, room, booking_url, scraped_at, run_id) "
        "VALUES (1, 1, '2026-07-20', '19:00', '2D', 'SUB', 'S1', NULL, '2026-07-20T06:00:00', 1)"
    )
    db.conn.execute(insert)
    try:
        db.conn.execute(insert)
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("expected UNIQUE constraint violation")
```

- [ ] **Step 2: Run test, verify failure**

```bash
uv run pytest tests/test_db.py -v
```

Expected: import error.

- [ ] **Step 3: Implement `cinepolis_scraper/db.py`**

```python
"""SQLite schema and connection wrapper."""
from __future__ import annotations
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS theaters (
    id              INTEGER PRIMARY KEY,
    external_id     TEXT UNIQUE,
    name            TEXT NOT NULL,
    city            TEXT,
    state           TEXT,
    address         TEXT,
    latitude        REAL,
    longitude       REAL,
    url             TEXT,
    first_seen_date TEXT NOT NULL,
    last_seen_date  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS movies (
    id              INTEGER PRIMARY KEY,
    external_id     TEXT UNIQUE,
    title           TEXT NOT NULL,
    duration_min    INTEGER,
    rating          TEXT,
    genre           TEXT,
    synopsis        TEXT,
    poster_url      TEXT,
    first_seen_date TEXT NOT NULL,
    last_seen_date  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    status            TEXT NOT NULL,
    theaters_total    INTEGER,
    theaters_scraped  INTEGER,
    theaters_failed   INTEGER,
    showings_written  INTEGER,
    error             TEXT
);

CREATE TABLE IF NOT EXISTS showings (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    theater_id   INTEGER NOT NULL REFERENCES theaters(id),
    movie_id     INTEGER NOT NULL REFERENCES movies(id),
    show_date    TEXT NOT NULL,
    show_time    TEXT NOT NULL,
    format       TEXT,
    language     TEXT,
    room         TEXT,
    booking_url  TEXT,
    scraped_at   TEXT NOT NULL,
    run_id       INTEGER NOT NULL REFERENCES scrape_runs(id),
    UNIQUE(theater_id, movie_id, show_date, show_time, format, language, room)
);

CREATE INDEX IF NOT EXISTS ix_showings_date         ON showings(show_date);
CREATE INDEX IF NOT EXISTS ix_showings_theater_date ON showings(theater_id, show_date);
CREATE INDEX IF NOT EXISTS ix_showings_movie_date   ON showings(movie_id, show_date);

CREATE TABLE IF NOT EXISTS theater_scrape_failures (
    run_id       INTEGER NOT NULL REFERENCES scrape_runs(id),
    theater_ref  TEXT    NOT NULL,
    error        TEXT    NOT NULL,
    attempt      INTEGER NOT NULL,
    PRIMARY KEY (run_id, theater_ref, attempt)
);
"""


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.row_factory = sqlite3.Row

    def init_schema(self) -> None:
        with self.conn:
            self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()
```

- [ ] **Step 4: Run tests, verify pass**

```bash
uv run pytest tests/test_db.py -v
```

Expected: 3 passing.

- [ ] **Step 5: Commit**

```bash
git add cinepolis_scraper/db.py tests/test_db.py
git commit -m "feat(db): schema init + connection wrapper"
```

---

## Task 5: Database writers — theaters and movies

**Files:**
- Modify: `cinepolis_scraper/db.py`
- Modify: `tests/test_db.py`

- [ ] **Step 1: Add failing tests to `tests/test_db.py`**

Append:

```python
from cinepolis_scraper.models import Movie, Theater


def _fresh_db():
    db = Database(":memory:")
    db.init_schema()
    return db


def test_upsert_theater_inserts():
    db = _fresh_db()
    t = Theater(external_id="cnp-001", name="Plaza U", city="CDMX", state="CDMX")
    tid = db.upsert_theater(t, today="2026-07-20")

    row = db.conn.execute("SELECT * FROM theaters WHERE id=?", (tid,)).fetchone()
    assert row["external_id"] == "cnp-001"
    assert row["name"] == "Plaza U"
    assert row["first_seen_date"] == "2026-07-20"
    assert row["last_seen_date"] == "2026-07-20"


def test_upsert_theater_updates_last_seen():
    db = _fresh_db()
    t = Theater(external_id="cnp-001", name="Plaza U")
    db.upsert_theater(t, today="2026-07-19")
    db.upsert_theater(t, today="2026-07-20")

    row = db.conn.execute(
        "SELECT first_seen_date, last_seen_date FROM theaters WHERE external_id='cnp-001'"
    ).fetchone()
    assert row["first_seen_date"] == "2026-07-19"
    assert row["last_seen_date"] == "2026-07-20"


def test_upsert_movie_inserts_and_updates():
    db = _fresh_db()
    m = Movie(external_id="mv-1", title="Dune", duration_min=160)
    mid = db.upsert_movie(m, today="2026-07-20")

    db.upsert_movie(Movie(external_id="mv-1", title="Dune (updated)", duration_min=165), today="2026-07-21")

    row = db.conn.execute("SELECT * FROM movies WHERE id=?", (mid,)).fetchone()
    assert row["title"] == "Dune (updated)"
    assert row["duration_min"] == 165
    assert row["first_seen_date"] == "2026-07-20"
    assert row["last_seen_date"] == "2026-07-21"
```

- [ ] **Step 2: Run tests, verify failure**

```bash
uv run pytest tests/test_db.py -v
```

Expected: `AttributeError: 'Database' object has no attribute 'upsert_theater'`.

- [ ] **Step 3: Add methods to `cinepolis_scraper/db.py`**

Append to the `Database` class:

```python
    def upsert_theater(self, t, today: str) -> int:
        with self.conn:
            cur = self.conn.execute(
                """
                INSERT INTO theaters (external_id, name, city, state, address,
                                      latitude, longitude, url,
                                      first_seen_date, last_seen_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(external_id) DO UPDATE SET
                    name           = excluded.name,
                    city           = excluded.city,
                    state          = excluded.state,
                    address        = excluded.address,
                    latitude       = excluded.latitude,
                    longitude      = excluded.longitude,
                    url            = excluded.url,
                    last_seen_date = excluded.last_seen_date
                """,
                (t.external_id, t.name, t.city, t.state, t.address,
                 t.latitude, t.longitude, t.url, today, today),
            )
            if cur.lastrowid and cur.rowcount == 1:
                return cur.lastrowid
            row = self.conn.execute(
                "SELECT id FROM theaters WHERE external_id=?", (t.external_id,)
            ).fetchone()
            return row["id"]

    def upsert_movie(self, m, today: str) -> int:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO movies (external_id, title, duration_min, rating,
                                    genre, synopsis, poster_url,
                                    first_seen_date, last_seen_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(external_id) DO UPDATE SET
                    title          = excluded.title,
                    duration_min   = excluded.duration_min,
                    rating         = excluded.rating,
                    genre          = excluded.genre,
                    synopsis       = excluded.synopsis,
                    poster_url     = excluded.poster_url,
                    last_seen_date = excluded.last_seen_date
                """,
                (m.external_id, m.title, m.duration_min, m.rating,
                 m.genre, m.synopsis, m.poster_url, today, today),
            )
            row = self.conn.execute(
                "SELECT id FROM movies WHERE external_id=?", (m.external_id,)
            ).fetchone()
            return row["id"]
```

- [ ] **Step 4: Run tests, verify pass**

```bash
uv run pytest tests/test_db.py -v
```

Expected: all passing.

- [ ] **Step 5: Commit**

```bash
git add cinepolis_scraper/db.py tests/test_db.py
git commit -m "feat(db): upsert theaters + movies with first/last seen tracking"
```

---

## Task 6: Database writers — scrape runs, showings, failures

**Files:**
- Modify: `cinepolis_scraper/db.py`
- Modify: `tests/test_db.py`

- [ ] **Step 1: Add failing tests**

Append to `tests/test_db.py`:

```python
from cinepolis_scraper.models import Showing


def test_start_and_finish_run():
    db = _fresh_db()
    run_id = db.start_run(started_at="2026-07-20T06:00:00")
    row = db.conn.execute("SELECT * FROM scrape_runs WHERE id=?", (run_id,)).fetchone()
    assert row["status"] == "running"

    db.finish_run(run_id, finished_at="2026-07-20T06:10:00", status="ok",
                  theaters_total=100, theaters_scraped=98, theaters_failed=2,
                  showings_written=1234)
    row = db.conn.execute("SELECT * FROM scrape_runs WHERE id=?", (run_id,)).fetchone()
    assert row["status"] == "ok"
    assert row["theaters_scraped"] == 98
    assert row["showings_written"] == 1234


def _seed_run_theater_movie(db):
    db.conn.execute(
        "INSERT INTO theaters(id, external_id, name, first_seen_date, last_seen_date) "
        "VALUES (1, 't1', 'T1', '2026-07-20', '2026-07-20')"
    )
    db.conn.execute(
        "INSERT INTO movies(id, external_id, title, first_seen_date, last_seen_date) "
        "VALUES (1, 'm1', 'M1', '2026-07-20', '2026-07-20')"
    )
    return db.start_run(started_at="2026-07-20T06:00:00")


def test_replace_showings_for_theater_day():
    db = _fresh_db()
    run_id = _seed_run_theater_movie(db)

    first = [
        Showing("t1", "m1", "2026-07-20", "19:00", "2D", "SUB", "S1"),
        Showing("t1", "m1", "2026-07-20", "22:00", "2D", "SUB", "S1"),
    ]
    n = db.replace_showings_for_theater_day(
        theater_external_id="t1", show_date="2026-07-20",
        showings=first, run_id=run_id, scraped_at="2026-07-20T06:00:00",
    )
    assert n == 2

    # rerun same day with different set → old ones gone
    second = [Showing("t1", "m1", "2026-07-20", "20:30", "IMAX", "SUB", "S3")]
    n = db.replace_showings_for_theater_day(
        theater_external_id="t1", show_date="2026-07-20",
        showings=second, run_id=run_id, scraped_at="2026-07-20T06:05:00",
    )
    assert n == 1

    rows = db.conn.execute(
        "SELECT show_time, format FROM showings WHERE theater_id=1 AND show_date='2026-07-20' ORDER BY show_time"
    ).fetchall()
    assert [(r["show_time"], r["format"]) for r in rows] == [("20:30", "IMAX")]


def test_record_failure():
    db = _fresh_db()
    run_id = db.start_run(started_at="2026-07-20T06:00:00")
    db.record_failure(run_id=run_id, theater_ref="cnp-999", error="timeout", attempt=1)
    db.record_failure(run_id=run_id, theater_ref="cnp-999", error="challenge", attempt=2)

    rows = db.conn.execute(
        "SELECT attempt, error FROM theater_scrape_failures WHERE theater_ref='cnp-999' ORDER BY attempt"
    ).fetchall()
    assert [(r["attempt"], r["error"]) for r in rows] == [(1, "timeout"), (2, "challenge")]
```

- [ ] **Step 2: Run tests, verify failure**

```bash
uv run pytest tests/test_db.py -v
```

Expected: AttributeError on missing methods.

- [ ] **Step 3: Add methods to `Database` in `cinepolis_scraper/db.py`**

Append:

```python
    def start_run(self, started_at: str) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO scrape_runs (started_at, status) VALUES (?, 'running')",
                (started_at,),
            )
            return cur.lastrowid

    def finish_run(
        self,
        run_id: int,
        *,
        finished_at: str,
        status: str,
        theaters_total: int | None = None,
        theaters_scraped: int | None = None,
        theaters_failed: int | None = None,
        showings_written: int | None = None,
        error: str | None = None,
    ) -> None:
        with self.conn:
            self.conn.execute(
                """
                UPDATE scrape_runs
                   SET finished_at=?, status=?, theaters_total=?,
                       theaters_scraped=?, theaters_failed=?,
                       showings_written=?, error=?
                 WHERE id=?
                """,
                (finished_at, status, theaters_total, theaters_scraped,
                 theaters_failed, showings_written, error, run_id),
            )

    def replace_showings_for_theater_day(
        self,
        *,
        theater_external_id: str,
        show_date: str,
        showings,
        run_id: int,
        scraped_at: str,
    ) -> int:
        theater_row = self.conn.execute(
            "SELECT id FROM theaters WHERE external_id=?", (theater_external_id,)
        ).fetchone()
        if not theater_row:
            raise ValueError(f"unknown theater external_id={theater_external_id!r}")
        theater_id = theater_row["id"]

        with self.conn:
            self.conn.execute(
                "DELETE FROM showings WHERE theater_id=? AND show_date=?",
                (theater_id, show_date),
            )
            written = 0
            for s in showings:
                mrow = self.conn.execute(
                    "SELECT id FROM movies WHERE external_id=?", (s.movie_external_id,)
                ).fetchone()
                if not mrow:
                    raise ValueError(f"unknown movie external_id={s.movie_external_id!r}")
                self.conn.execute(
                    """
                    INSERT INTO showings (theater_id, movie_id, show_date, show_time,
                                          format, language, room, booking_url,
                                          scraped_at, run_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (theater_id, mrow["id"], s.show_date, s.show_time,
                     s.format, s.language, s.room, s.booking_url,
                     scraped_at, run_id),
                )
                written += 1
            return written

    def record_failure(self, *, run_id: int, theater_ref: str, error: str, attempt: int) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO theater_scrape_failures
                    (run_id, theater_ref, error, attempt)
                VALUES (?, ?, ?, ?)
                """,
                (run_id, theater_ref, error, attempt),
            )
```

- [ ] **Step 4: Run tests, verify pass**

```bash
uv run pytest tests/test_db.py -v
```

Expected: all passing.

- [ ] **Step 5: Commit**

```bash
git add cinepolis_scraper/db.py tests/test_db.py
git commit -m "feat(db): scrape runs, showings replace-per-day, failure log"
```

---

## Task 7: Browser lifecycle module

Playwright wrapper — a small class with `start()`, `stop()`, and `context()` helper. No parsing here.

**Files:**
- Create: `cinepolis_scraper/browser.py`

- [ ] **Step 1: Ensure Playwright browser binary is installed**

```bash
uv run playwright install chromium
```

Expected: Chromium downloads (~150 MB), no errors.

- [ ] **Step 2: Implement `cinepolis_scraper/browser.py`**

```python
"""Playwright headless-Chromium lifecycle."""
from __future__ import annotations
from contextlib import asynccontextmanager

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright


class BrowserPool:
    """Owns a single Chromium instance; hands out fresh contexts."""

    def __init__(self, *, headless: bool = True) -> None:
        self.headless = headless
        self._pw: Playwright | None = None
        self._browser: Browser | None = None

    async def start(self) -> None:
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=self.headless)

    async def stop(self) -> None:
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()
        self._browser = None
        self._pw = None

    @asynccontextmanager
    async def context(self):
        if not self._browser:
            raise RuntimeError("BrowserPool not started")
        ctx: BrowserContext = await self._browser.new_context(
            viewport={"width": 1366, "height": 900},
            locale="es-MX",
        )
        try:
            yield ctx
        finally:
            await ctx.close()
```

- [ ] **Step 3: Smoke-check browser boots**

```bash
uv run python -c "
import asyncio
from cinepolis_scraper.browser import BrowserPool

async def main():
    bp = BrowserPool(headless=True)
    await bp.start()
    async with bp.context() as ctx:
        page = await ctx.new_page()
        await page.goto('https://example.com')
        print(await page.title())
    await bp.stop()

asyncio.run(main())
"
```

Expected: prints `Example Domain`.

- [ ] **Step 4: Commit**

```bash
git add cinepolis_scraper/browser.py
git commit -m "feat(browser): Playwright BrowserPool wrapper"
```

---

## Task 8: Reconnaissance — capture live HTML fixtures

We cannot know the DOM shape until we look. This task captures real HTML from the site to power fixture-based parser tests.

**Files:**
- Create: `scripts/capture_fixtures.py`
- Create: `tests/fixtures/locations_page.html` (via script)
- Create: `tests/fixtures/theater_page.html` (via script)
- Create: `tests/fixtures/locations_page.url.txt` (record the URL used)
- Create: `tests/fixtures/theater_page.url.txt`

- [ ] **Step 1: Create capture script**

Create `scripts/capture_fixtures.py`:

```python
"""Manual reconnaissance: capture live Cinépolis pages as fixtures.

Usage:
    uv run python scripts/capture_fixtures.py
"""
import asyncio
from pathlib import Path

from cinepolis_scraper.browser import BrowserPool

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


async def capture(page, url: str, name: str, wait_selector: str | None = None) -> None:
    print(f"[capture] GET {url}")
    await page.goto(url, wait_until="networkidle", timeout=45_000)
    if wait_selector:
        await page.wait_for_selector(wait_selector, timeout=15_000)
    html = await page.content()
    (FIXTURES / f"{name}.html").write_text(html, encoding="utf-8")
    (FIXTURES / f"{name}.url.txt").write_text(url + "\n", encoding="utf-8")
    print(f"[capture] wrote {name}.html ({len(html)} bytes)")


async def main() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    bp = BrowserPool(headless=True)
    await bp.start()
    try:
        async with bp.context() as ctx:
            page = await ctx.new_page()
            # 1) locations landing — the list of all Mexico theaters
            await capture(page, "https://cinepolis.com/mx/cines", "locations_page")
            # 2) a specific theater page — pick a Mexico City complex
            #    URL discovered during recon; adjust the slug as needed
            await capture(page, "https://cinepolis.com/mx/complejo/plaza-universidad-cinepolis", "theater_page")
    finally:
        await bp.stop()


if __name__ == "__main__":
    asyncio.run(main())
```

- [ ] **Step 2: Run recon**

```bash
mkdir -p scripts
uv run python scripts/capture_fixtures.py
```

Expected: two `*.html` files (each >20 KB, containing rendered content — not the empty 3 KB shell) written under `tests/fixtures/`. If a page has <10 KB, the wait selector didn't match; iterate on the URL/selector until real content loads.

- [ ] **Step 3: Manually confirm the fixtures have real content**

```bash
wc -c tests/fixtures/locations_page.html tests/fixtures/theater_page.html
grep -o 'Cinépolis[^<]*' tests/fixtures/theater_page.html | head -3
```

Expected: file sizes >20 KB; grep returns theater/showings text.

- [ ] **Step 4: Commit fixtures + script**

```bash
git add scripts/capture_fixtures.py tests/fixtures/locations_page.html tests/fixtures/theater_page.html tests/fixtures/locations_page.url.txt tests/fixtures/theater_page.url.txt
git commit -m "chore(fixtures): capture live locations + theater HTML for parser tests"
```

---

## Task 9: Parser — locations (theater discovery)

Write pure functions that turn the captured locations HTML into a list of `Theater` dataclasses.

**Files:**
- Create: `cinepolis_scraper/parse.py`
- Create: `tests/test_parse.py`

- [ ] **Step 1: Inspect the captured HTML to determine selectors**

```bash
grep -oE 'class="[^"]{1,60}"' tests/fixtures/locations_page.html | sort -u | head -40
grep -oE 'href="[^"]{1,80}/complejo[^"]{0,80}"' tests/fixtures/locations_page.html | head -20
```

Use the output to identify the DOM attribute or `<a href>` pattern that links each theater card. Note the URL prefix (likely `/mx/complejo/<slug>`), and the parent container class.

- [ ] **Step 2: Write failing test**

Create `tests/test_parse.py`. Fill in the expected list from what you see in the fixture — pick 2-3 real theater slugs/names from the file:

```python
from cinepolis_scraper.parse import parse_locations_page


def test_parse_locations_returns_theaters(load_fixture):
    html = load_fixture("locations_page.html")
    theaters = parse_locations_page(html)

    assert len(theaters) >= 50, f"expected many theaters, got {len(theaters)}"

    # every theater has minimum required fields
    for t in theaters:
        assert t.external_id
        assert t.name
        assert t.url and t.url.startswith("https://cinepolis.com/mx/complejo/")

    # external_ids are unique
    ids = [t.external_id for t in theaters]
    assert len(ids) == len(set(ids)), "duplicate external_ids"
```

- [ ] **Step 3: Run, verify failure**

```bash
uv run pytest tests/test_parse.py -v
```

Expected: `ModuleNotFoundError`.

- [ ] **Step 4: Implement `cinepolis_scraper/parse.py`**

The exact selector strategy depends on what Step 1 showed. This scaffold uses stdlib `html.parser` so no new deps. Adapt the anchor-scanning logic if the site uses a different structure:

```python
"""Pure DOM → dataclass extractors. No I/O."""
from __future__ import annotations
import re
from html.parser import HTMLParser
from typing import List

from .models import Movie, Showing, Theater


_THEATER_URL_RE = re.compile(r"^/mx/complejo/([a-z0-9-]+)/?$", re.IGNORECASE)
_BASE = "https://cinepolis.com"


class _AnchorCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._current_href: str | None = None
        self._buf: list[str] = []
        self.results: list[tuple[str, str]] = []  # (href, text)

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href and _THEATER_URL_RE.match(href):
                self._current_href = href
                self._buf = []

    def handle_data(self, data):
        if self._current_href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._current_href is not None:
            text = " ".join("".join(self._buf).split()).strip()
            self.results.append((self._current_href, text))
            self._current_href = None
            self._buf = []


def parse_locations_page(html: str) -> List[Theater]:
    p = _AnchorCollector()
    p.feed(html)

    seen: dict[str, Theater] = {}
    for href, name in p.results:
        m = _THEATER_URL_RE.match(href)
        if not m:
            continue
        slug = m.group(1)
        if slug in seen:
            # Prefer entries that have a name
            if not seen[slug].name and name:
                seen[slug] = Theater(external_id=slug, name=name, url=f"{_BASE}{href}")
            continue
        seen[slug] = Theater(
            external_id=slug,
            name=name or slug.replace("-", " ").title(),
            url=f"{_BASE}{href}",
        )
    return list(seen.values())


def parse_theater_page(html: str, *, show_date: str) -> tuple[list[Movie], list[Showing]]:
    """Parse a theater's showtimes page (to be implemented in Task 10)."""
    raise NotImplementedError
```

- [ ] **Step 5: Run, verify pass**

```bash
uv run pytest tests/test_parse.py -v
```

Expected: test passes. If the fixture layout doesn't match the anchor regex, adapt `_THEATER_URL_RE` and re-run.

- [ ] **Step 6: Commit**

```bash
git add cinepolis_scraper/parse.py tests/test_parse.py
git commit -m "feat(parse): locations page → Theater list"
```

---

## Task 10: Parser — theater showings

Turn the captured theater HTML into `(list[Movie], list[Showing])`.

**Files:**
- Modify: `cinepolis_scraper/parse.py`
- Modify: `tests/test_parse.py`

- [ ] **Step 1: Inspect the captured theater HTML**

```bash
grep -oE 'class="[^"]{1,60}"' tests/fixtures/theater_page.html | sort | uniq -c | sort -rn | head -30
grep -oE '(SUB|DOB|IMAX|4DX|2D|3D|MACROXE|JUNIOR|VIP)' tests/fixtures/theater_page.html | sort -u | head
grep -oE '[0-9]{1,2}:[0-9]{2}' tests/fixtures/theater_page.html | sort -u | head -20
grep -oE 'href="[^"]*ticket[^"]*"' tests/fixtures/theater_page.html | head -3
```

Identify: (a) how each movie block is delimited (repeating class/data-attr), (b) title extraction, (c) format+language flags, (d) `HH:MM` times, (e) booking URL pattern.

- [ ] **Step 2: Write failing test**

Append to `tests/test_parse.py`. Fill in expectations from what you see — pick 1-2 real movie titles and a couple of times from the fixture:

```python
from cinepolis_scraper.parse import parse_theater_page


def test_parse_theater_produces_movies_and_showings(load_fixture):
    html = load_fixture("theater_page.html")
    movies, showings = parse_theater_page(html, show_date="2026-07-20")

    assert len(movies) >= 1
    assert len(showings) >= len(movies)  # each movie has ≥1 showing

    # every movie has id + title
    for m in movies:
        assert m.external_id
        assert m.title

    # every showing has required fields
    for s in showings:
        assert s.theater_external_id == ""  # parser doesn't know theater id yet
        assert s.movie_external_id
        assert s.show_date == "2026-07-20"
        assert len(s.show_time) == 5 and s.show_time[2] == ":"

    # showings movie_external_ids all belong to the parsed movies set
    known = {m.external_id for m in movies}
    for s in showings:
        assert s.movie_external_id in known
```

- [ ] **Step 3: Run, verify failure**

```bash
uv run pytest tests/test_parse.py::test_parse_theater_produces_movies_and_showings -v
```

Expected: `NotImplementedError`.

- [ ] **Step 4: Implement `parse_theater_page` in `cinepolis_scraper/parse.py`**

Replace the `NotImplementedError` stub with an implementation. Strategy: walk the DOM once looking for movie-anchor patterns (`/mx/pelicula/<slug>`) which delimit movie blocks; inside each block collect times, formats, languages, booking links. Adapt selectors to what Step 1 revealed.

```python
_MOVIE_URL_RE = re.compile(r"^/mx/pelicula/([a-z0-9-]+)/?", re.IGNORECASE)
_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_FORMAT_TOKENS = ("IMAX", "4DX", "MACROXE", "JUNIOR", "VIP", "3D", "2D")
_LANG_TOKENS = ("SUB", "DOB", "NAT")


class _TheaterParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.movies: dict[str, Movie] = {}
        self.showings: list[Showing] = []
        self._movie_slug: str | None = None
        self._movie_title_buf: list[str] = []
        self._in_movie_link = False
        self._text_buf: list[str] = []
        # Track most-recent format/language token seen near the current time cluster.
        self._current_format: str | None = None
        self._current_language: str | None = None
        self._current_booking_href: str | None = None

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        href = d.get("href", "")
        if tag == "a":
            m = _MOVIE_URL_RE.match(href)
            if m:
                self._movie_slug = m.group(1)
                self._in_movie_link = True
                self._movie_title_buf = []
                return
            # Anchor to ticketing → treat next time as a showing
            if "ticket" in href or "compra" in href or "boleto" in href:
                self._current_booking_href = href

    def handle_endtag(self, tag):
        if tag == "a" and self._in_movie_link and self._movie_slug:
            title = " ".join("".join(self._movie_title_buf).split()).strip()
            if self._movie_slug not in self.movies and title:
                self.movies[self._movie_slug] = Movie(
                    external_id=self._movie_slug, title=title
                )
            self._in_movie_link = False
            self._movie_title_buf = []

    def handle_data(self, data):
        if self._in_movie_link:
            self._movie_title_buf.append(data)
            return

        text = data.strip()
        if not text:
            return

        # Latch format/language tokens as we walk
        for tok in _FORMAT_TOKENS:
            if tok in text.upper():
                self._current_format = tok
                break
        for tok in _LANG_TOKENS:
            # Language codes appear as short standalone tokens.
            if re.search(rf"\b{tok}\b", text.upper()):
                self._current_language = tok
                break

        for m in _TIME_RE.finditer(text):
            hhmm = f"{int(m.group(1)):02d}:{m.group(2)}"
            if self.movies:
                # Attach to the most recently seen movie slug.
                last_slug = next(reversed(self.movies))
                self.showings.append(
                    Showing(
                        theater_external_id="",
                        movie_external_id=last_slug,
                        show_date="",  # filled by caller
                        show_time=hhmm,
                        format=self._current_format,
                        language=self._current_language,
                        booking_url=self._current_booking_href,
                    )
                )
                self._current_booking_href = None


def parse_theater_page(html: str, *, show_date: str) -> tuple[list[Movie], list[Showing]]:
    p = _TheaterParser()
    p.feed(html)
    for s in p.showings:
        s.show_date = show_date
    # Deduplicate showings by (movie, time, format, language, room)
    seen: set[tuple] = set()
    unique: list[Showing] = []
    for s in p.showings:
        key = (s.movie_external_id, s.show_time, s.format, s.language, s.room)
        if key in seen:
            continue
        seen.add(key)
        unique.append(s)
    return list(p.movies.values()), unique
```

- [ ] **Step 5: Run, verify pass**

```bash
uv run pytest tests/test_parse.py -v
```

Expected: both parser tests pass. If any assertion fails, adjust the parser and/or the test expectations against what the fixture actually contains — don't chase phantoms.

- [ ] **Step 6: Commit**

```bash
git add cinepolis_scraper/parse.py tests/test_parse.py
git commit -m "feat(parse): theater page → movies + showings"
```

---

## Task 11: Discovery module

Wire together browser + parser to produce a live list of theaters. Small module; single public async function.

**Files:**
- Create: `cinepolis_scraper/discovery.py`

- [ ] **Step 1: Implement `cinepolis_scraper/discovery.py`**

```python
"""Discover the full list of Cinépolis MX theaters."""
from __future__ import annotations
import structlog

from .browser import BrowserPool
from .models import Theater
from .parse import parse_locations_page

LOCATIONS_URL = "https://cinepolis.com/mx/cines"

log = structlog.get_logger(__name__)


async def discover_theaters(pool: BrowserPool) -> list[Theater]:
    async with pool.context() as ctx:
        page = await ctx.new_page()
        log.info("discovery.navigate", url=LOCATIONS_URL)
        await page.goto(LOCATIONS_URL, wait_until="networkidle", timeout=45_000)
        # Give the JS-rendered list time to appear.
        try:
            await page.wait_for_selector("a[href^='/mx/complejo/']", timeout=15_000)
        except Exception:  # noqa: BLE001
            log.warning("discovery.selector_missing")
        html = await page.content()
    theaters = parse_locations_page(html)
    log.info("discovery.complete", count=len(theaters))
    if not theaters:
        raise RuntimeError("discovery produced 0 theaters — aborting run")
    return theaters
```

- [ ] **Step 2: Smoke-run against live site**

```bash
uv run python -c "
import asyncio
from cinepolis_scraper.browser import BrowserPool
from cinepolis_scraper.discovery import discover_theaters

async def main():
    bp = BrowserPool(headless=True)
    await bp.start()
    try:
        theaters = await discover_theaters(bp)
        print(f'discovered {len(theaters)} theaters')
        for t in theaters[:5]:
            print(f'  {t.external_id}: {t.name}')
    finally:
        await bp.stop()

asyncio.run(main())
"
```

Expected: prints ~100+ theaters (Mexico has 400+, but the JS render may paginate; that's an issue to fix if it appears — investigate pagination controls in the fixture HTML).

- [ ] **Step 3: Commit**

```bash
git add cinepolis_scraper/discovery.py
git commit -m "feat(discovery): enumerate Cinépolis MX theaters"
```

---

## Task 12: Theater fetch module

Load one theater's page and produce `(list[Movie], list[Showing])` with a small retry loop. Cloudflare-challenge detection lives here.

**Files:**
- Create: `cinepolis_scraper/theater.py`

- [ ] **Step 1: Implement `cinepolis_scraper/theater.py`**

```python
"""Scrape one theater's showtimes."""
from __future__ import annotations
import asyncio
import random

import structlog
from playwright.async_api import TimeoutError as PWTimeout

from .browser import BrowserPool
from .models import Movie, Showing, Theater
from .parse import parse_theater_page

log = structlog.get_logger(__name__)

_CHALLENGE_MARKERS = ("Attention Required", "Just a moment", "Cloudflare")
_BACKOFFS = (1.0, 3.0)  # 3 attempts total: initial, +1s, +3s


def _looks_like_challenge(html: str) -> bool:
    head = html[:2000]
    return any(m in head for m in _CHALLENGE_MARKERS)


async def scrape_theater(
    pool: BrowserPool,
    theater: Theater,
    *,
    show_date: str,
) -> tuple[list[Movie], list[Showing]]:
    if not theater.url:
        raise ValueError(f"theater {theater.external_id!r} has no url")

    last_err: Exception | None = None
    for attempt in range(len(_BACKOFFS) + 1):
        if attempt > 0:
            await asyncio.sleep(_BACKOFFS[attempt - 1])
        try:
            async with pool.context() as ctx:
                page = await ctx.new_page()
                await page.goto(theater.url, wait_until="networkidle", timeout=30_000)
                await page.wait_for_selector(
                    "a[href^='/mx/pelicula/']", timeout=15_000
                )
                html = await page.content()

            if _looks_like_challenge(html):
                raise RuntimeError("cloudflare challenge detected")

            movies, showings = parse_theater_page(html, show_date=show_date)
            for s in showings:
                s.theater_external_id = theater.external_id
            log.info(
                "theater.scraped",
                external_id=theater.external_id,
                movies=len(movies),
                showings=len(showings),
                attempt=attempt + 1,
            )
            # Politeness jitter after success too.
            await asyncio.sleep(0.5 + random.random() * 0.5)
            return movies, showings

        except (PWTimeout, RuntimeError) as e:
            last_err = e
            log.warning(
                "theater.retry",
                external_id=theater.external_id,
                attempt=attempt + 1,
                error=str(e),
            )
    assert last_err is not None
    raise last_err
```

- [ ] **Step 2: Smoke-run against one theater**

```bash
uv run python -c "
import asyncio
from cinepolis_scraper.browser import BrowserPool
from cinepolis_scraper.discovery import discover_theaters
from cinepolis_scraper.theater import scrape_theater

async def main():
    bp = BrowserPool(headless=True)
    await bp.start()
    try:
        theaters = await discover_theaters(bp)
        movies, showings = await scrape_theater(bp, theaters[0], show_date='2026-07-20')
        print(f'{theaters[0].name}: {len(movies)} movies, {len(showings)} showings')
        for s in showings[:5]:
            print(f'  {s.show_time} {s.format or \"\"} {s.language or \"\"} → {s.movie_external_id}')
    finally:
        await bp.stop()

asyncio.run(main())
"
```

Expected: prints a handful of movies and showings for the first theater.

- [ ] **Step 3: Commit**

```bash
git add cinepolis_scraper/theater.py
git commit -m "feat(theater): scrape one theater w/ retry + challenge detection"
```

---

## Task 13: CLI orchestrator

Ties everything together: opens DB, records a run, discovers, fans out with concurrency 3, retries once at end, writes to DB, finalizes the run.

**Files:**
- Create: `cinepolis_scraper/cli.py`
- Modify: `main.py`

- [ ] **Step 1: Implement `cinepolis_scraper/cli.py`**

```python
"""Orchestrate a full scrape run."""
from __future__ import annotations
import argparse
import asyncio
import datetime as dt
import logging
import logging.handlers
import sys
from pathlib import Path

import structlog

from .browser import BrowserPool
from .config import Config
from .db import Database
from .discovery import discover_theaters
from .models import Theater
from .theater import scrape_theater


def _configure_logging(cfg: Config) -> None:
    Path(cfg.log_path).parent.mkdir(parents=True, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
        cfg.log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    stream_handler = logging.StreamHandler(sys.stderr)
    logging.basicConfig(
        level=cfg.log_level,
        format="%(message)s",
        handlers=[file_handler, stream_handler],
    )
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelName(cfg.log_level)
        ),
    )


log = structlog.get_logger(__name__)


async def _process_theater(
    pool: BrowserPool,
    db: Database,
    theater: Theater,
    *,
    show_date: str,
    run_id: int,
    scraped_at: str,
    today: str,
    sem: asyncio.Semaphore,
    attempt: int,
) -> tuple[bool, int]:
    """Returns (success, showings_written). Records failure to DB on error."""
    async with sem:
        try:
            movies, showings = await scrape_theater(pool, theater, show_date=show_date)
            for m in movies:
                db.upsert_movie(m, today=today)
            written = db.replace_showings_for_theater_day(
                theater_external_id=theater.external_id,
                show_date=show_date,
                showings=showings,
                run_id=run_id,
                scraped_at=scraped_at,
            )
            return True, written
        except Exception as e:  # noqa: BLE001
            db.record_failure(
                run_id=run_id,
                theater_ref=theater.external_id,
                error=str(e)[:500],
                attempt=attempt,
            )
            log.warning(
                "theater.failed",
                external_id=theater.external_id,
                attempt=attempt,
                error=str(e),
            )
            return False, 0


async def run(cfg: Config) -> int:
    _configure_logging(cfg)
    started_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    today = dt.date.today().isoformat()

    db = Database(cfg.db_path)
    db.init_schema()
    run_id = db.start_run(started_at=started_at)
    log.info("run.start", run_id=run_id, today=today)

    pool = BrowserPool(headless=cfg.headless)
    await pool.start()
    total = 0
    scraped_ok = 0
    showings_written = 0
    try:
        theaters = await discover_theaters(pool)
        # Persist theater rows before fan-out so FK lookups succeed
        for t in theaters:
            db.upsert_theater(t, today=today)
        total = len(theaters)

        sem = asyncio.Semaphore(cfg.concurrency)
        scraped_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

        # Pass 1 — concurrent
        results = await asyncio.gather(
            *[
                _process_theater(
                    pool, db, t,
                    show_date=today, run_id=run_id, scraped_at=scraped_at,
                    today=today, sem=sem, attempt=1,
                )
                for t in theaters
            ],
            return_exceptions=False,
        )
        failed = [t for t, (ok, _) in zip(theaters, results) if not ok]
        for ok, n in results:
            if ok:
                scraped_ok += 1
                showings_written += n

        # Pass 2 — sequential retry of failures
        log.info("run.retry_pass", count=len(failed))
        for t in failed:
            await asyncio.sleep(5)
            ok, n = await _process_theater(
                pool, db, t,
                show_date=today, run_id=run_id,
                scraped_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                today=today, sem=asyncio.Semaphore(1), attempt=2,
            )
            if ok:
                scraped_ok += 1
                showings_written += n

        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status="ok",
            theaters_total=total,
            theaters_scraped=scraped_ok,
            theaters_failed=total - scraped_ok,
            showings_written=showings_written,
        )
        log.info(
            "run.done",
            run_id=run_id,
            total=total,
            scraped=scraped_ok,
            failed=total - scraped_ok,
            showings=showings_written,
        )
        return 0
    except Exception as e:  # noqa: BLE001
        finished_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        db.finish_run(
            run_id,
            finished_at=finished_at,
            status="error",
            theaters_total=total,
            theaters_scraped=scraped_ok,
            theaters_failed=(total - scraped_ok) if total else None,
            showings_written=showings_written,
            error=str(e)[:1000],
        )
        log.error("run.error", run_id=run_id, error=str(e))
        return 1
    finally:
        await pool.stop()
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(prog="cinepolis-scraper")
    parser.add_argument("--headed", action="store_true", help="run browser headed")
    args = parser.parse_args()
    cfg = Config.from_env()
    if args.headed:
        cfg = Config(**{**cfg.__dict__, "headless": False})
    return asyncio.run(run(cfg))


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 2: Replace `main.py`**

Replace the contents of `main.py` with:

```python
from cinepolis_scraper.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 3: Dry-run against 1-2 theaters to sanity-check the loop**

Temporarily patch `discovery.py` to return only 2 theaters via env var (or hard-code) — but easier: just run and interrupt with Ctrl-C after ~30s once you see success logs. Verify the DB was populated:

```bash
uv run python main.py 2>&1 | head -30
# Ctrl-C once you see 'theater.scraped' lines for a couple theaters
sqlite3 data/cinepolis.db "SELECT COUNT(*) FROM theaters; SELECT COUNT(*) FROM showings;"
```

Expected: some rows in both tables, no schema errors.

- [ ] **Step 4: Commit**

```bash
git add cinepolis_scraper/cli.py main.py
git commit -m "feat(cli): orchestrator wiring browser+discovery+db"
```

---

## Task 14: README with install + cron instructions

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Write README**

Replace the empty `README.md` with:

````markdown
# Cinépolis MX Scraper

Daily scraper for Cinépolis Mexico. Uses Playwright to visit every theater
page and record today's showtimes into a local SQLite database for later
analysis.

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
`theater_scrape_failures`. See
`docs/superpowers/specs/2026-07-20-cinepolis-scraper-design.md` for the
full schema and rationale.

## Tests

```bash
uv run pytest                # unit tests (parser + db)
uv run pytest -m e2e         # opt-in live smoke test
```
````

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "docs(readme): install, run, config, cron"
```

---

## Task 15: End-to-end smoke test (opt-in)

Live network test — not run by default. Sanity check that the whole stack still speaks to `cinepolis.com/mx`.

**Files:**
- Create: `tests/test_e2e.py`

- [ ] **Step 1: Write the test**

```python
"""End-to-end smoke test (opt-in, hits the live site).

Run with:
    uv run pytest -m e2e tests/test_e2e.py -v
"""
import pytest

from cinepolis_scraper.browser import BrowserPool
from cinepolis_scraper.discovery import discover_theaters
from cinepolis_scraper.theater import scrape_theater


@pytest.mark.e2e
async def test_discover_and_scrape_one_theater():
    pool = BrowserPool(headless=True)
    await pool.start()
    try:
        theaters = await discover_theaters(pool)
        assert len(theaters) >= 20

        target = theaters[0]
        movies, showings = await scrape_theater(pool, target, show_date="2026-07-20")
        # A closed theater or off-day may return zero — allow but log
        assert isinstance(movies, list)
        assert isinstance(showings, list)
    finally:
        await pool.stop()
```

- [ ] **Step 2: Run it manually (not part of default suite)**

```bash
uv run pytest -m e2e tests/test_e2e.py -v
```

Expected: passes (may take 10-30 s).

- [ ] **Step 3: Confirm default suite still excludes it**

```bash
uv run pytest -v
```

Expected: e2e test is deselected; only unit tests run.

- [ ] **Step 4: Commit**

```bash
git add tests/test_e2e.py
git commit -m "test(e2e): opt-in live smoke test"
```

---

## Self-review notes

Spec-coverage cross-check performed after writing:

- Modules (`browser`, `discovery`, `theater`, `parse`, `db`, `models`, `config`, `cli`) — covered by Tasks 2, 3, 4, 5, 6, 7, 9, 10, 11, 12, 13.
- Schema (theaters, movies, showings, scrape_runs, theater_scrape_failures) — Task 4.
- Replace-today semantics for showings — Task 6.
- Concurrency 3 with `asyncio.Semaphore` — Task 13.
- Per-theater retry (3 attempts, 1s/3s backoff) — Task 12.
- End-of-run retry pass sequential, 5 s spacing — Task 13.
- Cloudflare-challenge detection — Task 12.
- Discovery failure = run failure (`RuntimeError` in discovery, `run.error` path in cli) — Tasks 11 + 13.
- structlog JSON logging with rotation — Task 13.
- Cron sample — Task 14.
- Opt-in e2e smoke test — Task 15.

Known unknowns baked into the plan:
- Task 8 requires human inspection of live HTML to pick selectors — parsers are drafted with adjustable regexes. If real HTML diverges, adjust `_THEATER_URL_RE`, `_MOVIE_URL_RE`, and the format/language token latching logic. This is a legitimate discovery step, not a placeholder.
- If the JS-rendered locations page paginates (Task 11 smoke shows <400 theaters), extend `discovery.py` with a click-to-load-more loop; add this as a follow-up task only if observed.

---

# Revision 2026-07-20 — Option A (times descoped)

Reconnaissance in Task 8 revealed that per-showing times cannot be
reliably scraped from the site (details in
`docs/superpowers/specs/2026-07-20-cinepolis-scraper-design.md`
"Amendment 2026-07-20 — Times descoped"). Tasks 9-15 below are
**superseded** by the revised tasks in this section. Task 8's captured
fixtures (`locations_page.html`, `theater_page.html`) remain valid and
are the parsing input.

**What changed:**
- Parsers now extract the embedded `<script id="__CINEPOLIS_*_DATA__">`
  JSON blobs, not DOM elements.
- `showings` table drops `show_time`, `room`, `booking_url`. Adds
  `formats` (CSV) and `languages` (CSV). UNIQUE key becomes
  `(theater_id, movie_id, show_date)`.
- `Showing` dataclass reflects the same changes.
- `replace_showings_for_theater_day` signature reflects the same changes.
- Theater fetch loops once per theater (not per movie/time).

**What stays:**
- Tasks 1-7 committed code and tests remain intact.
- Task 8 fixtures remain valid.
- `Theater`, `Movie`, `ScrapeRun` dataclasses unchanged.
- `theaters`, `movies`, `scrape_runs`, `theater_scrape_failures` tables
  unchanged.
- Config, browser, CLI orchestration shape all unchanged.

---

## Task 8b: Amend schema, Showing model, and replace_showings writer

**Files:**
- Modify: `cinepolis_scraper/db.py` (SCHEMA + `replace_showings_for_theater_day`)
- Modify: `cinepolis_scraper/models.py` (`Showing`)
- Modify: `tests/test_db.py` (update existing showings tests)

- [ ] **Step 1: Update the `showings` table in `cinepolis_scraper/db.py`**

Replace the `CREATE TABLE IF NOT EXISTS showings (...)` block and the
three `CREATE INDEX IF NOT EXISTS ix_showings_*` statements with:

```sql
CREATE TABLE IF NOT EXISTS showings (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    theater_id   INTEGER NOT NULL REFERENCES theaters(id),
    movie_id     INTEGER NOT NULL REFERENCES movies(id),
    show_date    TEXT NOT NULL,
    formats      TEXT,            -- CSV: "2D,IMAX"
    languages    TEXT,            -- CSV: "es,en"
    scraped_at   TEXT NOT NULL,
    run_id       INTEGER NOT NULL REFERENCES scrape_runs(id),
    UNIQUE(theater_id, movie_id, show_date)
);

CREATE INDEX IF NOT EXISTS ix_showings_date         ON showings(show_date);
CREATE INDEX IF NOT EXISTS ix_showings_theater_date ON showings(theater_id, show_date);
CREATE INDEX IF NOT EXISTS ix_showings_movie_date   ON showings(movie_id, show_date);
```

- [ ] **Step 2: Update `Showing` in `cinepolis_scraper/models.py`**

Replace the `Showing` dataclass with:

```python
@dataclass
class Showing:
    theater_external_id: str
    movie_external_id: str
    show_date: str          # YYYY-MM-DD
    formats: str | None = None      # CSV, e.g. "2D,IMAX"
    languages: str | None = None    # CSV, e.g. "es,en"
```

- [ ] **Step 3: Update `replace_showings_for_theater_day` in `cinepolis_scraper/db.py`**

Replace the method body with (signature stays the same — but INSERT columns change):

```python
    def replace_showings_for_theater_day(
        self,
        *,
        theater_external_id: str,
        show_date: str,
        showings,
        run_id: int,
        scraped_at: str,
    ) -> int:
        theater_row = self.conn.execute(
            "SELECT id FROM theaters WHERE external_id=?", (theater_external_id,)
        ).fetchone()
        if not theater_row:
            raise ValueError(f"unknown theater external_id={theater_external_id!r}")
        theater_id = theater_row["id"]

        with self.conn:
            self.conn.execute(
                "DELETE FROM showings WHERE theater_id=? AND show_date=?",
                (theater_id, show_date),
            )
            written = 0
            for s in showings:
                mrow = self.conn.execute(
                    "SELECT id FROM movies WHERE external_id=?", (s.movie_external_id,)
                ).fetchone()
                if not mrow:
                    raise ValueError(f"unknown movie external_id={s.movie_external_id!r}")
                self.conn.execute(
                    """
                    INSERT INTO showings (theater_id, movie_id, show_date,
                                          formats, languages, scraped_at, run_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (theater_id, mrow["id"], s.show_date,
                     s.formats, s.languages, scraped_at, run_id),
                )
                written += 1
            return written
```

- [ ] **Step 4: Update test_db.py**

Two changes in `tests/test_db.py`:

**4a.** In `test_showings_composite_unique`, adjust the INSERT literal:

```python
    insert = (
        "INSERT INTO showings(theater_id, movie_id, show_date, "
        "formats, languages, scraped_at, run_id) "
        "VALUES (1, 1, '2026-07-20', '2D', 'es', '2026-07-20T06:00:00', 1)"
    )
```

**4b.** Replace `test_replace_showings_for_theater_day` with:

```python
def test_replace_showings_for_theater_day():
    db = _fresh_db()
    run_id = _seed_run_theater_movie(db)

    first = [
        Showing("t1", "m1", "2026-07-20", "2D", "es"),
        Showing("t1", "m1", "2026-07-20", "IMAX", "en"),  # same day, same movie — different formats but same UNIQUE key by (t,m,d) → second overwrites first
    ]
    # NOTE: the UNIQUE(theater_id, movie_id, show_date) means only ONE row per (t,m,d) — the parser must aggregate formats/languages BEFORE calling this writer.
    # We test single-listing per (t,m,d) to reflect intended usage.
    listings = [Showing("t1", "m1", "2026-07-20", "2D,IMAX", "es,en")]
    n = db.replace_showings_for_theater_day(
        theater_external_id="t1", show_date="2026-07-20",
        showings=listings, run_id=run_id, scraped_at="2026-07-20T06:00:00",
    )
    assert n == 1

    # rerun same day with different data → old gone, new in place
    n = db.replace_showings_for_theater_day(
        theater_external_id="t1", show_date="2026-07-20",
        showings=[Showing("t1", "m1", "2026-07-20", "4DX", "es")],
        run_id=run_id, scraped_at="2026-07-20T06:05:00",
    )
    assert n == 1

    rows = db.conn.execute(
        "SELECT formats, languages FROM showings WHERE theater_id=1 AND show_date='2026-07-20'"
    ).fetchall()
    assert [(r["formats"], r["languages"]) for r in rows] == [("4DX", "es")]
```

- [ ] **Step 5: Delete the existing `data/cinepolis.db` if present**

The old schema is incompatible.

```bash
rm -f data/cinepolis.db
```

- [ ] **Step 6: Run all tests**

```bash
uv run pytest -v
```

Expected: all pass (test_config, test_models with unchanged models, test_db with revised showings tests).

- [ ] **Step 7: Commit**

```bash
git add cinepolis_scraper/db.py cinepolis_scraper/models.py tests/test_db.py
git commit -m "refactor(scope): drop show_time/room/booking_url; add formats/languages"
```

---

## Task 9 (revised): Parser — locations JSON → theaters

**Files:**
- Create: `cinepolis_scraper/parse.py`
- Create: `tests/test_parse.py`

- [ ] **Step 1: Write failing test**

Create `tests/test_parse.py`:

```python
from cinepolis_scraper.parse import parse_locations_page


def test_parse_locations_returns_theaters(load_fixture):
    html = load_fixture("locations_page.html")
    theaters = parse_locations_page(html)

    # Recon showed 499 cinemas across 154 cities
    assert len(theaters) >= 400, f"expected >=400 theaters, got {len(theaters)}"

    for t in theaters:
        assert t.external_id           # cinema slug
        assert t.name
        assert t.city                  # city name populated
        # latitude/longitude may be None for some entries — allow both

    ids = [t.external_id for t in theaters]
    assert len(ids) == len(set(ids)), "duplicate external_ids"


def test_parse_locations_shape_of_first(load_fixture):
    """Sanity check: first theater has expected shape."""
    html = load_fixture("locations_page.html")
    theaters = parse_locations_page(html)
    t = theaters[0]
    # Fixture has 'plaza-acambaro' as first city's first cinema
    assert isinstance(t.external_id, str)
    assert t.url and t.url.startswith("https://cinepolis.com/mx/complejo/")
```

- [ ] **Step 2: Run, verify failure**

```bash
uv run pytest tests/test_parse.py -v
```

Expected: `ModuleNotFoundError: No module named 'cinepolis_scraper.parse'`.

- [ ] **Step 3: Implement `cinepolis_scraper/parse.py` — locations only**

```python
"""Extract theaters, movies, and listings from Cinépolis SSR-hydrated JSON."""
from __future__ import annotations
import json
import re
from typing import List

from .models import Movie, Showing, Theater

_BASE = "https://cinepolis.com"

_LOCATIONS_RE = re.compile(
    r'<script[^>]*id="__CINEPOLIS_LOCATIONS_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL,
)
_BILLBOARD_RE = re.compile(
    r'<script[^>]*id="__CINEPOLIS_BILLBOARD_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL,
)


def _parse_float(v) -> float | None:
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_locations_page(html: str) -> List[Theater]:
    m = _LOCATIONS_RE.search(html)
    if not m:
        raise ValueError("locations JSON not found in page")
    data = json.loads(m.group(1).strip())

    theaters: list[Theater] = []
    edges = data["data"]["cities"]["edges"]
    for edge in edges:
        city = edge["node"]
        city_name = city.get("name") or city.get("id")
        for cinema in city.get("cinemas") or []:
            slug = cinema.get("id")
            if not slug:
                continue
            theaters.append(
                Theater(
                    external_id=slug,
                    name=cinema.get("name") or slug,
                    city=city_name,
                    state=None,             # not present in this JSON
                    address=None,           # not present
                    latitude=_parse_float(cinema.get("lat")),
                    longitude=_parse_float(cinema.get("lng")),
                    url=f"{_BASE}/mx/complejo/{slug}",
                )
            )
    return theaters


def parse_theater_page(html: str, *, show_date: str) -> tuple[list[Movie], list[Showing]]:
    """Parse a theater's page (implemented in Task 10)."""
    raise NotImplementedError
```

- [ ] **Step 4: Run, verify pass**

```bash
uv run pytest tests/test_parse.py -v
```

Expected: both locations tests pass.

- [ ] **Step 5: Commit**

```bash
git add cinepolis_scraper/parse.py tests/test_parse.py
git commit -m "feat(parse): locations JSON → Theater list"
```

---

## Task 10 (revised): Parser — theater billboard JSON → movies + listings

**Files:**
- Modify: `cinepolis_scraper/parse.py`
- Modify: `tests/test_parse.py`

- [ ] **Step 1: Add failing test**

Append to `tests/test_parse.py`:

```python
from cinepolis_scraper.parse import parse_theater_page


def test_parse_theater_produces_movies_and_listings(load_fixture):
    html = load_fixture("theater_page.html")
    movies, listings = parse_theater_page(html, show_date="2026-07-20")

    # Fixture theater (Ajusco) has 8 movies in __CINEPOLIS_BILLBOARD_DATA__
    assert len(movies) == len(listings), "one listing per movie"
    assert len(movies) >= 1

    for m in movies:
        assert m.external_id
        assert m.title
        # duration_min derived from strings like '172 min'
        if m.duration_min is not None:
            assert m.duration_min > 0

    for l in listings:
        assert l.theater_external_id == ""  # parser doesn't know theater id yet
        assert l.movie_external_id
        assert l.show_date == "2026-07-20"
        # formats & languages are CSV strings when present
        if l.formats is not None:
            assert "," in l.formats or len(l.formats) >= 2
        if l.languages is not None:
            assert "," in l.languages or len(l.languages) >= 2

    known = {m.external_id for m in movies}
    for l in listings:
        assert l.movie_external_id in known
```

- [ ] **Step 2: Run, verify failure**

```bash
uv run pytest tests/test_parse.py::test_parse_theater_produces_movies_and_listings -v
```

Expected: `NotImplementedError`.

- [ ] **Step 3: Implement `parse_theater_page`**

Replace the `NotImplementedError` stub in `cinepolis_scraper/parse.py` with:

```python
_LENGTH_RE = re.compile(r"(\d+)\s*min", re.IGNORECASE)


def _duration_min(length: str | None) -> int | None:
    if not length:
        return None
    m = _LENGTH_RE.search(length)
    return int(m.group(1)) if m else None


def _csv(seq) -> str | None:
    if not seq:
        return None
    return ",".join(str(x) for x in seq)


def parse_theater_page(html: str, *, show_date: str) -> tuple[list[Movie], list[Showing]]:
    m = _BILLBOARD_RE.search(html)
    if not m:
        raise ValueError("billboard JSON not found in page")
    data = json.loads(m.group(1).strip())

    edges = data["data"]["movies"]["edges"]
    movies: list[Movie] = []
    listings: list[Showing] = []
    for edge in edges:
        node = edge["node"]
        slug = node.get("id")
        if not slug:
            continue
        movies.append(
            Movie(
                external_id=slug,
                title=node.get("name") or slug,
                duration_min=_duration_min(node.get("length")),
                rating=node.get("rating"),
                genre=_csv(node.get("genre")),
                synopsis=node.get("synopsis"),
                poster_url=None,   # not in this JSON
            )
        )
        listings.append(
            Showing(
                theater_external_id="",   # filled by caller
                movie_external_id=slug,
                show_date=show_date,
                formats=_csv(node.get("formats")),
                languages=_csv(node.get("languages")),
            )
        )
    return movies, listings
```

- [ ] **Step 4: Run, verify pass**

```bash
uv run pytest tests/test_parse.py -v
```

Expected: all parser tests pass.

- [ ] **Step 5: Commit**

```bash
git add cinepolis_scraper/parse.py tests/test_parse.py
git commit -m "feat(parse): billboard JSON → movies + per-theater listings"
```

---

## Task 11 (revised): Discovery module

Same shape as original Task 11, but the wait selector reflects the new
data source (JSON-in-script-tag) and the fallback error message.

**Files:**
- Create: `cinepolis_scraper/discovery.py`

- [ ] **Step 1: Implement `cinepolis_scraper/discovery.py`**

```python
"""Discover the full list of Cinépolis MX theaters."""
from __future__ import annotations
import structlog

from .browser import BrowserPool
from .models import Theater
from .parse import parse_locations_page

LOCATIONS_URL = "https://cinepolis.com/mx"

log = structlog.get_logger(__name__)


async def discover_theaters(pool: BrowserPool) -> list[Theater]:
    async with pool.context() as ctx:
        page = await ctx.new_page()
        log.info("discovery.navigate", url=LOCATIONS_URL)
        await page.goto(LOCATIONS_URL, wait_until="networkidle", timeout=45_000)
        # Wait for the SSR-hydrated locations JSON to be present.
        try:
            await page.wait_for_selector(
                "script#__CINEPOLIS_LOCATIONS_DATA__", timeout=15_000, state="attached"
            )
        except Exception:  # noqa: BLE001
            log.warning("discovery.selector_missing")
        html = await page.content()
    theaters = parse_locations_page(html)
    log.info("discovery.complete", count=len(theaters))
    if not theaters:
        raise RuntimeError("discovery produced 0 theaters — aborting run")
    return theaters
```

- [ ] **Step 2: Smoke-run against live site**

```bash
uv run python -c "
import asyncio
from cinepolis_scraper.browser import BrowserPool
from cinepolis_scraper.discovery import discover_theaters

async def main():
    bp = BrowserPool(headless=True)
    await bp.start()
    try:
        theaters = await discover_theaters(bp)
        print(f'discovered {len(theaters)} theaters')
        for t in theaters[:5]:
            print(f'  {t.external_id}: {t.name} ({t.city})')
    finally:
        await bp.stop()

asyncio.run(main())
"
```

Expected: prints ~400+ theaters. If it prints 0 or errors on the selector, try `headless=False` — Cloudflare may reject headless.

- [ ] **Step 3: Commit**

```bash
git add cinepolis_scraper/discovery.py
git commit -m "feat(discovery): enumerate theaters via locations JSON"
```

---

## Task 12 (revised): Theater fetch module

Same shape and retry policy as original Task 12, but wait selector and
parser call updated. No time processing.

**Files:**
- Create: `cinepolis_scraper/theater.py`

- [ ] **Step 1: Implement `cinepolis_scraper/theater.py`**

```python
"""Scrape one theater's movie catalog for a given date."""
from __future__ import annotations
import asyncio
import random

import structlog
from playwright.async_api import TimeoutError as PWTimeout

from .browser import BrowserPool
from .models import Movie, Showing, Theater
from .parse import parse_theater_page

log = structlog.get_logger(__name__)

_CHALLENGE_MARKERS = ("Attention Required", "Just a moment", "Cloudflare")
_BACKOFFS = (1.0, 3.0)  # up to 3 attempts: initial + 2 retries


def _looks_like_challenge(html: str) -> bool:
    head = html[:2000]
    return any(m in head for m in _CHALLENGE_MARKERS)


async def scrape_theater(
    pool: BrowserPool,
    theater: Theater,
    *,
    show_date: str,
) -> tuple[list[Movie], list[Showing]]:
    if not theater.url:
        raise ValueError(f"theater {theater.external_id!r} has no url")

    last_err: Exception | None = None
    for attempt in range(len(_BACKOFFS) + 1):
        if attempt > 0:
            await asyncio.sleep(_BACKOFFS[attempt - 1])
        try:
            async with pool.context() as ctx:
                page = await ctx.new_page()
                await page.goto(theater.url, wait_until="networkidle", timeout=30_000)
                await page.wait_for_selector(
                    "script#__CINEPOLIS_BILLBOARD_DATA__",
                    timeout=15_000, state="attached",
                )
                html = await page.content()

            if _looks_like_challenge(html):
                raise RuntimeError("cloudflare challenge detected")

            movies, listings = parse_theater_page(html, show_date=show_date)
            for l in listings:
                l.theater_external_id = theater.external_id
            log.info(
                "theater.scraped",
                external_id=theater.external_id,
                movies=len(movies),
                listings=len(listings),
                attempt=attempt + 1,
            )
            await asyncio.sleep(0.5 + random.random() * 0.5)
            return movies, listings

        except (PWTimeout, RuntimeError) as e:
            last_err = e
            log.warning(
                "theater.retry",
                external_id=theater.external_id,
                attempt=attempt + 1,
                error=str(e),
            )
    assert last_err is not None
    raise last_err
```

- [ ] **Step 2: Smoke-run against one theater**

```bash
uv run python -c "
import asyncio
from cinepolis_scraper.browser import BrowserPool
from cinepolis_scraper.discovery import discover_theaters
from cinepolis_scraper.theater import scrape_theater

async def main():
    bp = BrowserPool(headless=True)
    await bp.start()
    try:
        theaters = await discover_theaters(bp)
        movies, listings = await scrape_theater(bp, theaters[0], show_date='2026-07-20')
        print(f'{theaters[0].name}: {len(movies)} movies, {len(listings)} listings')
        for m, l in zip(movies[:5], listings[:5]):
            print(f'  {m.title} — formats={l.formats} langs={l.languages}')
    finally:
        await bp.stop()

asyncio.run(main())
"
```

Expected: prints movies/listings for the first theater. If HTTP 500 or challenge on this specific theater, try `theaters[1]` etc.

- [ ] **Step 3: Commit**

```bash
git add cinepolis_scraper/theater.py
git commit -m "feat(theater): scrape catalog for one theater w/ retry"
```

---

## Task 13 (revised): CLI orchestrator

Identical to original Task 13 EXCEPT:
- The log field for the second value returned by `scrape_theater` is `listings` (not `showings`).
- `_process_theater` still calls `db.replace_showings_for_theater_day(...)`; parameter names are unchanged.

Use the code from Task 13 in the original section above **verbatim** — no other changes needed. The only difference is that `movies, listings = await scrape_theater(...)` (rename the local var if you prefer clarity) and the passed `showings=listings` reflects the semantic change without changing DB-side names.

Optionally: pass `headless=cfg.headless` and support a `--headed` CLI flag exactly as in the original.

- [ ] **Step 1-4:** Follow Task 13 above verbatim, replacing:

```python
movies, showings = await scrape_theater(pool, theater, show_date=show_date)
```

with:

```python
movies, listings = await scrape_theater(pool, theater, show_date=show_date)
```

and in the DB call:

```python
written = db.replace_showings_for_theater_day(
    theater_external_id=theater.external_id,
    show_date=show_date,
    showings=listings,           # rename local var above; DB kwarg stays the same
    run_id=run_id,
    scraped_at=scraped_at,
)
```

- [ ] **Step 5: Commit**

```bash
git add cinepolis_scraper/cli.py main.py
git commit -m "feat(cli): orchestrator wiring browser+discovery+db"
```

---

## Task 14 (revised): README

Identical to original Task 14 EXCEPT the "Data model" note should
mention "per (theater, movie, date) listings — no per-showing times;
see spec Amendment 2026-07-20 for background."

Use the original Task 14 README content, with the "Data model" paragraph
replaced by:

```markdown
## Data model

Tables: `theaters`, `movies`, `showings`, `scrape_runs`,
`theater_scrape_failures`. Each `showings` row is one (theater, movie,
date) listing with `formats` and `languages` as CSV strings — per-showing
times are not scraped (see the "Amendment 2026-07-20 — Times descoped"
section in `docs/superpowers/specs/2026-07-20-cinepolis-scraper-design.md`
for why).
```

- [ ] **Step 1-2:** Write README with the revised data-model note, commit.

---

## Task 15 (revised): End-to-end smoke test

Identical to original Task 15 EXCEPT the assertions do not check for
`show_time`. Use the original Task 15 test code — since it only asserts
`isinstance(movies, list)` and `isinstance(showings, list)`, no change
is strictly required. But rename the local var for clarity:

```python
movies, listings = await scrape_theater(pool, target, show_date="2026-07-20")
assert isinstance(movies, list)
assert isinstance(listings, list)
```

- [ ] **Step 1-4:** Follow original Task 15 with the rename above.

---

## Revised self-review notes

- Tasks 1-7 committed code unchanged — still valid.
- Task 8 fixtures unchanged — used by revised Tasks 9-10.
- Task 8b (new) reconciles schema/model/writer with the descoped scope.
- Revised Tasks 9-15 replace the corresponding originals. Do not execute
  the original Task 9-15 blocks.
- Concurrency, retries, Cloudflare detection, run bookkeeping, logging,
  cron sample — all unchanged conceptually; the code snippets in the
  revised tasks reflect the same policies.
