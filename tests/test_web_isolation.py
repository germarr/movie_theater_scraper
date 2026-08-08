"""The web app must never open the 106 MB SQLite database.

This is the executable form of the whole reason the snapshot exists. It is
also the guarantee most likely to be broken later by someone adding "just one
live query" to a route — at which point the page starts opening a large file
handle from a request thread, on a connection created without
`check_same_thread=False`.

Run in a subprocess so the result cannot be polluted by another test in the
session having already imported `cinepolis_scraper.db`.
"""
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]

_PROBE = """
import sys
import cinepolis_scraper.web.app  # noqa: F401
leaked = [m for m in sys.modules if m in ('cinepolis_scraper.db', 'sqlite3')]
print(','.join(sorted(leaked)))
"""


def test_web_app_does_not_import_the_database_layer():
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=_ROOT, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    leaked = [m for m in proc.stdout.strip().split(",") if m]
    assert leaked == [], (
        f"cinepolis_scraper.web pulled in {leaked}. The dashboard serves a "
        f"precomputed JSON snapshot; it must not reach for the database."
    )
