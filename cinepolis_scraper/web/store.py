"""Snapshot loading for the web app.

Deliberately imports nothing from `cinepolis_scraper.db`. The dashboard reads
a precomputed JSON file and never opens the 106 MB SQLite database from a
request thread — `tests/test_web_isolation.py` enforces that.
"""
from __future__ import annotations
import datetime as dt
import json
import threading
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger(__name__)

# What the builder writes today.
SNAPSHOT_VERSION = 2
# What this server still agrees to render. Kept wider than SNAPSHOT_VERSION on
# purpose: the snapshot on disk is only rebuilt by cron, so on the morning of a
# deploy the running code is always newer than the file it finds. Accepting the
# previous version means new code can start against an old snapshot and simply
# omit the sections it doesn't have, instead of showing "no data" until the next
# cron run. Drop a version from this set once every deployment has cycled past it.
SUPPORTED_VERSIONS = frozenset({1, 2})


class SnapshotStore:
    """Reads the snapshot, re-reading only when its mtime changes.

    The file is rebuilt by cron while this process is running, so loading once
    at startup would serve yesterday's numbers until someone restarted the
    service. A stat() per request is cheap enough to make that a non-issue.

    On a parse failure or an unrecognised version the last good payload keeps
    being served: a half-deployed snapshot should not take the page down.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._mtime: int | None = None
        self._data: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def get(self) -> dict[str, Any] | None:
        try:
            mtime = self.path.stat().st_mtime_ns
        except OSError:
            return self._data
        if mtime == self._mtime:
            return self._data
        with self._lock:
            if mtime == self._mtime:
                return self._data
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                log.warning("dashboard.snapshot_parse_failed", path=str(self.path), error=str(exc))
                self._mtime = mtime
                return self._data
            if data.get("version") not in SUPPORTED_VERSIONS:
                log.warning(
                    "dashboard.snapshot_version_unsupported",
                    path=str(self.path), found=data.get("version"),
                    supported=sorted(SUPPORTED_VERSIONS),
                )
                self._mtime = mtime
                return self._data
            self._data, self._mtime = data, mtime
            log.info("dashboard.snapshot_loaded", show_date=data.get("show_date"))
            return self._data

    def exists(self) -> bool:
        return self.path.exists()


def age_days(show_date: str, *, today: dt.date | None = None) -> int:
    """How many days behind the snapshot is.

    Measured from `show_date`, not `generated_at`: a rebuild that re-emits
    yesterday's billboard is still stale, however recently it ran.
    """
    today = today or dt.date.today()
    return (today - dt.date.fromisoformat(show_date)).days
