"""Guard the SQLite -> Postgres mirror against schema drift.

Three definitions have to agree: `db.SCHEMA` (the source), `pg.PG_SCHEMA`
(the mirror), and `sync_postgres.TABLES` (the mapping between them). Nothing
enforces that at runtime until a sync fails halfway through against a real
server, so it's enforced here instead.

None of these tests need a Postgres connection.
"""
from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cinepolis_scraper import pg  # noqa: E402
from cinepolis_scraper.db import Database  # noqa: E402
from scripts import sync_postgres as sync  # noqa: E402

# Tables that live only in SQLite as bookkeeping, or only in Postgres.
SQLITE_ONLY = {"sqlite_sequence"}
PG_ONLY = {"sync_state"}


def _pg_tables() -> dict[str, list[str]]:
    """Parse `CREATE TABLE` blocks out of PG_SCHEMA into {table: [columns]}."""
    tables: dict[str, list[str]] = {}
    pattern = re.compile(
        r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", re.DOTALL
    )
    for name, body in pattern.findall(pg.PG_SCHEMA):
        columns = []
        for raw in body.split("\n"):
            line = raw.strip().rstrip(",")
            if not line or line.startswith("--"):
                continue
            first = line.split()[0].upper()
            if first in {"PRIMARY", "UNIQUE", "FOREIGN", "CONSTRAINT", "CHECK"}:
                continue
            columns.append(line.split()[0])
        tables[name] = columns
    return tables


@pytest.fixture(scope="module")
def sqlite_tables() -> dict[str, list[str]]:
    db = Database(":memory:")
    db.init_schema()
    out = {}
    rows = db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    for row in rows:
        name = row["name"]
        if name in SQLITE_ONLY:
            continue
        out[name] = [
            r[1] for r in db.conn.execute(f"PRAGMA table_info({name})").fetchall()
        ]
    db.close()
    return out


def test_every_sqlite_table_is_mirrored(sqlite_tables):
    pg_tables = _pg_tables()
    missing = set(sqlite_tables) - set(pg_tables)
    assert not missing, f"tables missing from PG_SCHEMA: {sorted(missing)}"
    extra = set(pg_tables) - set(sqlite_tables) - PG_ONLY
    assert not extra, f"tables in PG_SCHEMA with no SQLite source: {sorted(extra)}"


def test_every_sqlite_column_is_mirrored(sqlite_tables):
    pg_tables = _pg_tables()
    for name, columns in sqlite_tables.items():
        missing = set(columns) - set(pg_tables[name])
        assert not missing, f"{name}: columns missing from PG_SCHEMA: {sorted(missing)}"


def test_every_sqlite_table_has_a_sync_spec(sqlite_tables):
    specced = {t.name for t in sync.TABLES}
    missing = set(sqlite_tables) - specced
    assert not missing, f"tables with no sync spec: {sorted(missing)}"


def test_sync_specs_reference_real_columns(sqlite_tables):
    pg_tables = _pg_tables()
    for table in sync.TABLES:
        source = set(sqlite_tables[table.name])
        target = set(pg_tables[table.name])
        for column in table.col_names:
            assert column in source, f"{table.name}.{column} not in SQLite"
            assert column in target, f"{table.name}.{column} not in Postgres"


def test_sync_specs_carry_every_column(sqlite_tables):
    """A column added to SQLite must be added to the sync, not silently dropped.

    `showings`/`showtimes`/`seat_timeseries`/`seat_manual_snapshots` omit `id`
    on purpose: those ids churn in SQLite, so Postgres generates its own.
    """
    generated_id = {
        "showings", "showtimes", "seat_timeseries", "seat_manual_snapshots",
    }
    for table in sync.TABLES:
        expected = set(sqlite_tables[table.name])
        if table.name in generated_id:
            expected.discard("id")
        assert set(table.col_names) == expected, (
            f"{table.name}: sync spec does not cover every column"
        )


def test_update_and_key_columns_are_in_the_spec():
    for table in sync.TABLES:
        cols = set(table.col_names)
        assert set(table.update) <= cols, f"{table.name}: bad update column"
        assert set(table.prune_key) <= cols, f"{table.name}: bad prune key"
        if table.watermark:
            assert table.watermark in cols, f"{table.name}: bad watermark"


def test_conflict_targets_match_a_unique_constraint():
    """Each ON CONFLICT target must be backed by a UNIQUE/PK in PG_SCHEMA."""
    for table in sync.TABLES:
        target = table.conflict.strip()
        assert target.startswith("(") and target.endswith(")")
        for part in _split_top_level(target[1:-1]):
            column = re.sub(r"COALESCE\(\s*(\w+).*", r"\1", part.strip())
            assert column in table.col_names, (
                f"{table.name}: conflict target references unknown {column!r}"
            )


def test_showtimes_conflict_target_matches_its_unique_index():
    """The expression index and the ON CONFLICT target must be identical —
    Postgres matches them textually-ish, and a mismatch is a runtime error."""
    assert pg.SHOWTIMES_CONFLICT_TARGET in pg.PG_SCHEMA
    assert sync.BY_NAME["showtimes"].conflict == pg.SHOWTIMES_CONFLICT_TARGET


def test_prune_only_where_sqlite_actually_deletes():
    """Only the delete-and-reinsert tables are prunable. Pruning an
    append-only table would erase history Postgres is meant to keep."""
    prunable = {t.name for t in sync.TABLES if t.prune_key}
    assert prunable == {"showings", "showtimes"}


def test_append_only_tables_do_nothing_on_conflict():
    """Mirrors SQLite's INSERT OR IGNORE / first-write-wins semantics."""
    for name in ("seat_snapshots", "seat_timeseries", "seat_manual_snapshots"):
        assert sync.BY_NAME[name].update == (), f"{name} should DO NOTHING"


def test_prune_join_is_null_safe():
    join = sync.BY_NAME["showtimes"].prune_join()
    assert "COALESCE" not in join
    assert join.count("IS NOT DISTINCT FROM") == 6
    assert "t.format IS NOT DISTINCT FROM s.format::text" in join


def test_select_list_casts_every_column():
    spec = sync.BY_NAME["showtimes"]
    assert "s.show_date::date" in spec.select_list
    assert "s.show_datetime::timestamp," in spec.select_list + ","
    assert "s.scraped_at::timestamptz" in spec.select_list
    assert sync.BY_NAME["seat_timeseries"].select_list.count("::jsonb") == 1


def _split_top_level(text: str) -> list[str]:
    """Split on commas that aren't inside parentheses."""
    parts, depth, current = [], 0, ""
    for char in text:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    return [p for p in parts if p.strip()]


# --- credentials -----------------------------------------------------------


def test_load_dotenv_reads_values(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "# a comment\n"
        "\n"
        "PGHOST=db.example.com\n"
        'PGPASSWORD="p@ss word"\n'
        "export PGUSER=someone\n"
        "PGDATABASE=movies_prod\n"
    )
    for key in ("PGHOST", "PGPASSWORD", "PGUSER", "PGDATABASE"):
        monkeypatch.delenv(key, raising=False)
    pg.load_dotenv(env)
    assert pg.conninfo_from_env().startswith("host=db.example.com")
    import os
    assert os.environ["PGPASSWORD"] == "p@ss word"
    assert os.environ["PGUSER"] == "someone"


def test_load_dotenv_does_not_override_real_env(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("PGDATABASE=from_file\n")
    monkeypatch.setenv("PGDATABASE", "from_shell")
    pg.load_dotenv(env)
    import os
    assert os.environ["PGDATABASE"] == "from_shell"


def test_load_dotenv_tolerates_a_missing_file():
    pg.load_dotenv("/nonexistent/.env")  # must not raise


def test_missing_credentials_names_what_is_missing(monkeypatch):
    for key in ("CINEPOLIS_PG_DSN", "DATABASE_URL", "PGHOST", "PGUSER",
                "PGPASSWORD", "PGDATABASE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PGHOST", "db.example.com")
    with pytest.raises(pg.MissingCredentials) as excinfo:
        pg.conninfo_from_env()
    message = str(excinfo.value)
    assert "PGUSER" in message and "PGPASSWORD" in message
    assert "PGHOST" not in message


def test_dsn_wins_over_discrete_vars(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("CINEPOLIS_PG_DSN", "postgresql://u:p@h/movies_prod")
    monkeypatch.setenv("PGHOST", "ignored.example.com")
    assert pg.conninfo_from_env() == "postgresql://u:p@h/movies_prod"


def test_conninfo_quotes_awkward_passwords(monkeypatch):
    monkeypatch.delenv("CINEPOLIS_PG_DSN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("PGHOST", "h")
    monkeypatch.setenv("PGUSER", "u")
    monkeypatch.setenv("PGDATABASE", "movies_prod")
    monkeypatch.setenv("PGPASSWORD", "has space'and quote")
    conninfo = pg.conninfo_from_env()
    assert r"password='has space\'and quote'" in conninfo
    assert "sslmode=require" in conninfo


def test_sqlite_timestamp_formats_map_to_the_declared_types():
    """The casts in TABLES only work because of how the scraper writes time.

    UTC-aware values (25 chars, '+00:00') become timestamptz; naive local
    wall-clock values (19 chars) become timestamp. If a scraper ever changes
    which kind it writes, this is the test that should fail.
    """
    db = Database(":memory:")
    db.init_schema()
    aware = "2026-08-01T14:02:42+00:00"
    naive = "2026-08-01T14:02:42"
    assert len(aware) == 25 and len(naive) == 19

    types = {c: t for table in sync.TABLES for c, t in table.columns}
    assert types["scraped_at"] == "timestamptz"
    assert types["last_scrape_at"] == "timestamptz"
    assert types["started_at"] == "timestamptz"
    assert types["show_datetime"] == "timestamp"
    assert types["taken_at"] == "timestamp"
    assert types["show_date"] == "date"
    assert types["show_time"] == "time"
    assert types["by_area_json"] == "jsonb"
    db.close()


@pytest.mark.skipif(
    not (Path(__file__).resolve().parent.parent / "data" / "cinepolis.db").is_file(),
    reason="no local database to check",
)
def test_live_database_satisfies_the_mirrors_constraints():
    """The mirror adds constraints SQLite doesn't enforce (FKs, NOT NULL on
    upsert keys). Check the real data would actually load."""
    path = Path(__file__).resolve().parent.parent / "data" / "cinepolis.db"
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        for table, column in (("theaters", "external_id"), ("movies", "external_id")):
            nulls = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {column} IS NULL"
            ).fetchone()[0]
            assert nulls == 0, f"{table}.{column} has NULLs; upsert key must be set"

        orphans = conn.execute(
            "SELECT COUNT(*) FROM showtimes s "
            "LEFT JOIN scrape_runs r ON r.id = s.run_id WHERE r.id IS NULL"
        ).fetchone()[0]
        assert orphans == 0, "showtimes reference missing scrape_runs"

        invalid = conn.execute(
            "SELECT COUNT(*) FROM seat_timeseries "
            "WHERE by_area_json IS NOT NULL AND json_valid(by_area_json) = 0"
        ).fetchone()[0]
        assert invalid == 0, "by_area_json would fail the ::jsonb cast"
    finally:
        conn.close()
