"""FastAPI app serving the daily dashboard.

Reads only the precomputed JSON snapshot — no database, no query at request
time. See `store.SnapshotStore` for the caching and failure behaviour.

Run it:
    uv run python -m uvicorn cinepolis_scraper.web.app:app --port 8010
"""
from __future__ import annotations
import datetime as dt
from pathlib import Path
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..config import Config
from .store import SnapshotStore, age_days

log = structlog.get_logger(__name__)

_ROOT = Path(__file__).resolve().parents[2]
_TEMPLATES = Path(__file__).resolve().parent / "templates"

# Beyond this the cron that rebuilds the snapshot has almost certainly failed,
# and /healthz should say so rather than quietly serving old numbers.
STALE_AFTER_HOURS = 36


def _resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else _ROOT / p


def create_app(*, snapshot_path: str | None = None, static_dir: str | None = None) -> FastAPI:
    cfg = Config.from_env()
    store = SnapshotStore(_resolve(snapshot_path or cfg.snapshot_path))
    static_path = _resolve(static_dir or cfg.static_dir)

    app = FastAPI(title="Cartelera Cinépolis", docs_url=None, redoc_url=None)
    app.state.store = store

    # Mount the directory rather than output.css itself: the stylesheet is
    # gitignored and only exists after `npm run buildcss`, and a missing file
    # should be a 404 on an unstyled page, not a crash at import time.
    static_path.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=static_path), name="static")

    templates = Jinja2Templates(directory=str(_TEMPLATES))
    templates.env.filters["thousands"] = lambda n: f"{n:,}".replace(",", " ")

    css = static_path / "output.css"
    if not css.exists():
        log.warning("dashboard.css_missing", path=str(css), hint="cd frontend && npm run buildcss")
    # Cache-bust on the built stylesheet's mtime, otherwise a browser keeps
    # serving the previous build after every `npm run buildcss`.
    css_version = str(int(css.stat().st_mtime)) if css.exists() else "0"

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request) -> Any:
        snap = store.get()
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "snap": snap,
                "css_version": css_version,
                "stale_days": age_days(snap["show_date"]) if snap else None,
                "snapshot_path": str(store.path),
            },
        )

    @app.get("/api/snapshot")
    def api_snapshot() -> Any:
        snap = store.get()
        if snap is None:
            return JSONResponse({"error": "no snapshot"}, status_code=503)
        return JSONResponse(snap)

    @app.get("/healthz")
    def healthz() -> Any:
        snap = store.get()
        if snap is None:
            return JSONResponse(
                {"ok": False, "snapshot_present": False, "path": str(store.path)},
                status_code=503,
            )
        generated = dt.datetime.fromisoformat(snap["generated_at"])
        now = dt.datetime.now(generated.tzinfo)
        age_hours = round((now - generated).total_seconds() / 3600, 1)
        ok = age_hours <= STALE_AFTER_HOURS
        return JSONResponse(
            {
                "ok": ok,
                "snapshot_present": True,
                "version": snap["version"],
                "show_date": snap["show_date"],
                "generated_at": snap["generated_at"],
                "age_hours": age_hours,
                "stale_days": age_days(snap["show_date"]),
            },
            status_code=200 if ok else 503,
        )

    return app


app = create_app()
