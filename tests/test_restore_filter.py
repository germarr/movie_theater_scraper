"""Prove the restore filter reconstructs the as-of-latest-scrape view.

`scripts/sync_from_postgres.py` rebuilds SQLite from an append-only Postgres
mirror, so it has to drop the rows the mirror keeps but the scraper had
already deleted: cancelled screenings and superseded labels. `RESTORE_SQL`
does that, and getting its grain wrong is silently destructive — a
per-theater `MAX(scraped_at)` keeps only a third of the live database.

The filter is deliberately portable SQL, so every test here runs against
in-memory SQLite. None of them need Postgres.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from theater_scraper.db import SCHEMA, Database  # noqa: E402
from theater_scraper.models import Movie, Showtime, Theater  # noqa: E402
from scripts.sync_from_postgres import LIVE_ROWS_TEMPLATE, RESTORE_SQL  # noqa: E402
from scripts.sync_postgres import BY_NAME  # noqa: E402

# A row as the filter should identify it. `id` is excluded deliberately: the
# mirror renumbers, and identity is the natural key plus the scrape stamp.
IDENTITY = ("theater_id", "movie_id", "show_datetime", "format", "language",
            "screen", "scraped_at")


def _mirror(table: str = "showtimes") -> sqlite3.Connection:
    """An append-only mirror: the real schema, minus the natural-key UNIQUE.

    Postgres enforces uniqueness over COALESCE() expressions rather than the
    raw columns (SQLite treats NULLs as distinct, Postgres in a plain UNIQUE
    does too — `pg.SHOWTIMES_CONFLICT_TARGET` closes that hole). Dropping the
    constraint here lets a test insert exactly the rows the mirror would hold.
    """
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    conn.execute(f"DROP TABLE {table}")
    if table == "showtimes":
        conn.execute("""
            CREATE TABLE showtimes (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                theater_id      INTEGER NOT NULL,
                movie_id        INTEGER NOT NULL,
                show_date       TEXT    NOT NULL,
                show_time       TEXT    NOT NULL,
                show_datetime   TEXT    NOT NULL,
                format          TEXT,
                language        TEXT,
                screen          TEXT,
                session_id      TEXT,
                experience      TEXT,
                movie_vista_id  TEXT,
                cinema_vista_id TEXT,
                scraped_at      TEXT    NOT NULL,
                run_id          INTEGER NOT NULL
            )""")
    else:
        conn.execute("""
            CREATE TABLE showings (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                theater_id INTEGER NOT NULL,
                movie_id   INTEGER NOT NULL,
                show_date  TEXT    NOT NULL,
                formats    TEXT,
                languages  TEXT,
                scraped_at TEXT    NOT NULL,
                run_id     INTEGER NOT NULL
            )""")
    return conn


def _add(conn, *, theater=1, movie=1, date="2026-08-20", time_="18:00",
         scraped_at, run=1, fmt="2D", language="ESP", screen="1"):
    conn.execute(
        "INSERT INTO showtimes (theater_id, movie_id, show_date, show_time, "
        "show_datetime, format, language, screen, scraped_at, run_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (theater, movie, date, time_, f"{date}T{time_}:00", fmt, language,
         screen, scraped_at, run),
    )


def _add_showing(conn, *, theater=1, movie=1, date="2026-08-20", scraped_at, run=1):
    conn.execute(
        "INSERT INTO showings (theater_id, movie_id, show_date, formats, "
        "languages, scraped_at, run_id) VALUES (?,?,?,?,?,?,?)",
        (theater, movie, date, "2D", "ESP", scraped_at, run),
    )


def _live(conn, table: str = "showtimes") -> list[tuple]:
    """Rows the filter keeps, as identity tuples."""
    cols = ", ".join(f"s.{c}" for c in IDENTITY) if table == "showtimes" else \
           ", ".join(f"s.{c}" for c in ("theater_id", "movie_id", "show_date",
                                        "scraped_at"))
    sql = LIVE_ROWS_TEMPLATE.format(table=table).format(cols=cols)
    return conn.execute(sql).fetchall()


# --------------------------------------------------------------------------
# The behaviours the filter exists for
# --------------------------------------------------------------------------

def test_cancelled_screening_is_dropped():
    """Pulled from the billboard: present in an old scrape, absent from the
    newest one covering the same day."""
    c = _mirror()
    _add(c, time_="18:00", scraped_at="2026-08-16T14:00:00+00:00")
    _add(c, time_="21:00", scraped_at="2026-08-16T14:00:00+00:00")
    _add(c, time_="18:00", scraped_at="2026-08-17T14:00:00+00:00")  # 21:00 gone
    kept = _live(c)
    assert len(kept) == 1
    assert all(r[-1] == "2026-08-17T14:00:00+00:00" for r in kept)


def test_relabelled_screening_keeps_only_the_newest_label():
    """screen NULL -> '5' at the same show_datetime is two mirror rows,
    because session_id is not in the conflict key."""
    c = _mirror()
    _add(c, screen=None, scraped_at="2026-08-16T14:00:00+00:00")
    _add(c, screen="5", scraped_at="2026-08-17T14:00:00+00:00")
    kept = _live(c)
    assert len(kept) == 1
    assert kept[0][5] == "5"


def test_history_older_than_the_latest_scrape_survives():
    """The regression test for the grain.

    The scraper deletes `show_date >= today`, so past dates keep the stamp of
    the day they were last scraped. A per-theater MAX(scraped_at) would judge
    them stale and drop the dashboard's entire 28-day baseline — measured at
    146,186 of 437,918 rows on the live file.
    """
    c = _mirror()
    _add(c, date="2026-08-01", scraped_at="2026-08-01T14:00:00+00:00")
    _add(c, date="2026-08-08", scraped_at="2026-08-08T14:00:00+00:00")
    _add(c, date="2026-08-20", scraped_at="2026-08-17T14:00:00+00:00")
    kept = _live(c)
    assert len(kept) == 3, "aged history must survive a newer scrape"


def test_a_theater_that_failed_its_last_scrape_keeps_every_row():
    """Partial scrapes are normal (theater_scrape_failures exists). A theater
    absent from the newest run must not have its rows judged stale — the
    comparison is per-theater, never global."""
    c = _mirror()
    _add(c, theater=1, scraped_at="2026-08-17T14:00:00+00:00")
    _add(c, theater=2, time_="18:00", scraped_at="2026-08-16T14:00:00+00:00")
    _add(c, theater=2, time_="21:00", scraped_at="2026-08-16T14:00:00+00:00")
    kept = _live(c)
    assert sum(1 for r in kept if r[0] == 2) == 2, "stale theater keeps all rows"
    assert len(kept) == 3


def test_a_day_the_newest_scrape_covered_but_did_not_return_is_dropped():
    """Theater goes dark on a future date inside the replacement window. The
    per-day MAX alone would pin that day to the previous scrape and leak; the
    window_start guard is what catches it."""
    c = _mirror()
    _add(c, date="2026-08-20", scraped_at="2026-08-16T14:00:00+00:00")
    _add(c, date="2026-08-21", scraped_at="2026-08-16T14:00:00+00:00")
    # Newest scrape covers from 2026-08-20 on, but only returns the 20th.
    _add(c, date="2026-08-20", time_="19:00",
         scraped_at="2026-08-17T14:00:00+00:00")
    kept = _live(c)
    assert len(kept) == 1
    assert kept[0][2].startswith("2026-08-20")


def test_a_dark_day_in_the_past_leaks_through():
    """Known, accepted limitation — pinned so it stays a known quantity.

    A (theater, day) the scraper covered but got nothing back for keeps its
    pre-deletion rows in the mirror, and once the date falls behind the
    newest scrape's from_date the window guard stops applying. Measured on
    the live mirror this is 158 rows / 0.036%, all genuinely dark days.

    Accepted because the filter over-keeps rather than under-keeps. If this
    ever needs fixing, the discriminator is theater_scrape_failures — but
    that fails closed into data loss, which is strictly worse.
    """
    c = _mirror()
    _add(c, date="2026-08-10", scraped_at="2026-08-09T14:00:00+00:00")
    # 2026-08-10 was re-scraped and came back empty, so SQLite deleted it.
    # The mirror keeps the row, and the day is now in the past.
    _add(c, date="2026-08-20", scraped_at="2026-08-17T14:00:00+00:00")
    kept = _live(c)
    assert len(kept) == 2, "the dark past day leaks — see docstring"


def test_two_labels_from_the_same_scrape_are_both_kept():
    """2D and 3D at the same minute, or the same film in two halls. 468 such
    groups exist in the live database — deduping on screening identity would
    delete every one of them."""
    c = _mirror()
    _add(c, fmt="2D", screen="1", scraped_at="2026-08-17T14:00:00+00:00")
    _add(c, fmt="3D", screen="2", scraped_at="2026-08-17T14:00:00+00:00")
    assert len(_live(c)) == 2


def test_showings_follows_the_same_rule():
    c = _mirror("showings")
    _add_showing(c, movie=1, scraped_at="2026-08-16T14:00:00+00:00")
    _add_showing(c, movie=2, scraped_at="2026-08-16T14:00:00+00:00")
    _add_showing(c, movie=1, scraped_at="2026-08-17T14:00:00+00:00")
    kept = _live(c, "showings")
    assert len(kept) == 1
    assert kept[0][1] == 1


# --------------------------------------------------------------------------
# The oracle: filter(mirror) == what the scraper actually produced
# --------------------------------------------------------------------------

MIRROR_UPSERT = """
INSERT INTO showtimes (theater_id, movie_id, show_date, show_time,
                       show_datetime, format, language, screen, session_id,
                       experience, movie_vista_id, cinema_vista_id,
                       scraped_at, run_id)
SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?,?
WHERE true
ON CONFLICT (theater_id, movie_id, show_datetime, COALESCE(format,''),
             COALESCE(language,''), COALESCE(screen,''))
DO UPDATE SET show_date  = excluded.show_date,
              show_time  = excluded.show_time,
              session_id = excluded.session_id,
              scraped_at = excluded.scraped_at,
              run_id     = excluded.run_id
"""


def _scraper_db() -> Database:
    db = Database(":memory:")
    db.init_schema()
    db.upsert_theater(Theater(external_id="t1", name="T1"), "2026-08-16")
    for slug in ("m1", "m2"):
        db.upsert_movie(Movie(external_id=slug, title=slug.upper()), "2026-08-16")
    return db


def _mirror_for_oracle() -> sqlite3.Connection:
    """Mirror with Postgres' COALESCE-based uniqueness, so a relabel inserts
    a second row exactly as it would in `movies_prod`."""
    conn = _mirror()
    conn.execute("""
        CREATE UNIQUE INDEX ux_showtimes_natural ON showtimes
        (theater_id, movie_id, show_datetime, COALESCE(format,''),
         COALESCE(language,''), COALESCE(screen,''))""")
    return conn


def _st(movie, dt, *, fmt="2D", screen="1"):
    date, time_ = dt.split("T")
    return Showtime(theater_external_id="t1", movie_external_id=movie,
                    show_datetime=f"{dt}:00", show_date=date, show_time=time_,
                    format=fmt, language="ESP", screen=screen,
                    session_id=f"{movie}-{dt}")


def _sync(db: Database, mirror: sqlite3.Connection) -> None:
    """Append-only forward sync, mimicking sync_postgres.py's upsert."""
    cols = ("theater_id", "movie_id", "show_date", "show_time", "show_datetime",
            "format", "language", "screen", "session_id", "experience",
            "movie_vista_id", "cinema_vista_id", "scraped_at", "run_id")
    for row in db.conn.execute(f"SELECT {', '.join(cols)} FROM showtimes"):
        mirror.execute(MIRROR_UPSERT, tuple(row))


def test_the_filter_reconstructs_what_replace_showtimes_produced():
    """End-to-end proof: drive the real scraper write path across several
    days, accumulating an append-only mirror alongside, then assert the
    filtered mirror matches live SQLite row for row."""
    db, mirror = _scraper_db(), _mirror_for_oracle()

    def scrape(run_id, scraped_at, from_date, showtimes):
        db.conn.execute(
            "INSERT INTO scrape_runs (id, started_at, status) VALUES (?,?,?)",
            (run_id, scraped_at, "ok"),
        )
        db.replace_showtimes_for_theater(
            theater_external_id="t1", from_date=from_date,
            showtimes=showtimes, run_id=run_id, scraped_at=scraped_at,
        )
        _sync(db, mirror)

    # Day 1: two films.
    scrape(1, "2026-08-16T14:00:00+00:00", "2026-08-16", [
        _st("m1", "2026-08-20T18:00"), _st("m2", "2026-08-20T21:00"),
    ])
    # Day 2: m2 cancelled, m1 relabelled into another hall, m2 new date added.
    scrape(2, "2026-08-17T14:00:00+00:00", "2026-08-17", [
        _st("m1", "2026-08-20T18:00", screen="7"),
        _st("m2", "2026-08-22T20:00"),
    ])
    # Day 3: unchanged re-scrape.
    scrape(3, "2026-08-18T14:00:00+00:00", "2026-08-18", [
        _st("m1", "2026-08-20T18:00", screen="7"),
        _st("m2", "2026-08-22T20:00"),
    ])

    cols = ", ".join(IDENTITY)
    live = sorted(
        tuple(r) for r in db.conn.execute(f"SELECT {cols} FROM showtimes")
    )
    restored = sorted(_live(mirror))

    assert mirror.execute("SELECT count(*) FROM showtimes").fetchone()[0] > len(live), \
        "the mirror must actually have accumulated surplus, or this proves nothing"
    assert restored == live
    db.close()


def test_the_filter_is_the_identity_on_a_scraper_built_database():
    """The cheap half of the oracle: applied to an unmirrored file, the
    filter must return everything."""
    db = _scraper_db()
    db.conn.execute(
        "INSERT INTO scrape_runs (id, started_at, status) VALUES (1,?,'ok')",
        ("2026-08-17T14:00:00+00:00",),
    )
    db.replace_showtimes_for_theater(
        theater_external_id="t1", from_date="2026-08-17",
        showtimes=[_st("m1", "2026-08-20T18:00"), _st("m2", "2026-08-21T20:00")],
        run_id=1, scraped_at="2026-08-17T14:00:00+00:00",
    )
    total = db.conn.execute("SELECT count(*) FROM showtimes").fetchone()[0]
    cols = ", ".join(f"s.{c}" for c in IDENTITY)
    sql = RESTORE_SQL["showtimes"].format(cols=cols)
    assert len(db.conn.execute(sql).fetchall()) == total
    db.close()


def test_restore_sql_selects_the_columns_the_sync_spec_declares():
    """The SELECT list is built from Table.col_names; if that drifts the
    restore INSERT would silently misalign."""
    for name, sql_template in RESTORE_SQL.items():
        cols = BY_NAME[name].col_names
        sql = sql_template.format(cols=", ".join(f"s.{c}" for c in cols))
        for c in cols:
            assert f"s.{c}" in sql, f"{name}.{c} missing from restore SELECT"
