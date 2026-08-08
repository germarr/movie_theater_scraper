"""Turn raw query rows into the snapshot the web app serves.

Everything above `build_snapshot` is a pure function over plain data, so the
interesting logic — labelling, genre unnesting, baseline verdicts — is
testable without touching SQLite.
"""
from __future__ import annotations
import datetime as dt
import statistics
from collections import Counter
from typing import Any, Iterable, Sequence

import structlog

from ..config import Config
from ..db import Database
from . import queries

log = structlog.get_logger(__name__)

SNAPSHOT_VERSION = 1

# Display names for the combined format/experience dimension. Unknown codes
# fall through unchanged: a new Cinepolis brand should render as its raw code,
# not crash a 10:45 cron job.
SCREEN_TYPE_LABELS = {
    "2D": "2D",
    # 4DX and IMAX screenings in 3D are counted under their experience, so
    # what lands here is 3D in an otherwise ordinary hall.
    "3D": "3D (sala regular)",
    "SP": "Sala Platino",
    "SJ": "Sala Junior",
    "XE": "Macro XE",
    "SCREENX": "ScreenX",
    "XESCREENX": "Macro XE ScreenX",
    "LED": "Sala LED",
    "IMAX": "IMAX",
    "4DX": "4DX",
}

LANGUAGE_LABELS = {
    "ESP": "Español (doblada)",
    "SUB": "Subtitulada",
    "ORIGINAL": "Idioma original",
}

COMPLEX_TYPE_LABELS = {
    "regular": "Complejos regulares",
    "vip": "Cinépolis VIP",
}

_MONTHS_ES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)
_DAYS_ES = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def screen_type_label(key: str) -> str:
    return SCREEN_TYPE_LABELS.get(key, key)


def language_label(key: str) -> str:
    return LANGUAGE_LABELS.get(key, key)


def complex_type_label(key: str) -> str:
    return COMPLEX_TYPE_LABELS.get(key, key)


def date_label_es(show_date: str) -> str:
    d = dt.date.fromisoformat(show_date)
    return f"{_DAYS_ES[d.weekday()]} {d.day} de {_MONTHS_ES[d.month - 1]} de {d.year}"


def normalize_genre(token: str) -> str:
    """Casing and whitespace only.

    Deliberately no synonym merging: TERROR and HORROR are separate tokens in
    the source and each counts on its own, and nationality tags (MEXICANA, and
    whatever shows up next) stay as genres. Which of those belong together is
    an editorial call, not a data-cleaning one.
    """
    cleaned = " ".join(token.split())
    return " ".join(w.capitalize() for w in cleaned.split(" ")) if cleaned else ""


def split_genres(rows: Iterable[Any]) -> Counter:
    """Accumulate each film's screening count into every genre it carries.

    A film tagged "DRAMA,SUSPENSO" with 100 screenings adds 100 to both, so
    the totals count genre tags rather than screenings. Callers must say so.
    """
    counts: Counter = Counter()
    for row in rows:
        raw = row["genre"] if row["genre"] else ""
        n = row["count"]
        for token in raw.split(","):
            label = normalize_genre(token)
            if label:
                counts[label] += n
    return counts


def breakdown(
    pairs: Sequence[tuple[str, str, int]],
    *,
    total: int | None = None,
    extra: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """`(key, label, count)` triples -> ordered items with percentages.

    `total` defaults to the sum of counts; pass it explicitly when the
    percentage base differs (the genre panel reports both).
    """
    base = sum(c for _, _, c in pairs) if total is None else total
    items: list[dict[str, Any]] = []
    for key, label, count in sorted(pairs, key=lambda p: (-p[2], p[0])):
        item = {
            "key": key,
            "label": label,
            "count": count,
            "pct": round(100.0 * count / base, 2) if base else 0.0,
        }
        if extra and key in extra:
            item.update(extra[key])
        items.append(item)
    return items


def is_complete_day(last_scraped_at: str | None, *, cutoff_utc: str) -> bool:
    """Did this day's scrape finish early enough to have seen a full billboard?

    The API stops returning showtimes that have already started, so a scrape
    that runs late reports a short day rather than a slow one. 2026-07-25
    finished at 20:06 UTC against a 14:14-18:13 norm and came in ~3,000
    screenings light; excluding on scrape time catches that without a
    hardcoded date list that would rot.
    """
    if not last_scraped_at:
        return False
    try:
        stamp = dt.datetime.fromisoformat(last_scraped_at)
    except ValueError:
        return False
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(dt.timezone.utc)
    hh, _, mm = cutoff_utc.partition(":")
    cutoff = dt.time(int(hh), int(mm or 0))
    return stamp.time() <= cutoff


def _verdict(delta_pct: float, *, band_pct: float) -> str:
    if abs(delta_pct) <= band_pct:
        return "typical"
    return "above" if delta_pct > 0 else "below"


def _confidence(n: int) -> str:
    if n < 14:
        return "low"
    return "medium" if n < 28 else "high"


def baseline(
    today: int,
    samples: Sequence[int],
    *,
    band_pct: float,
    min_samples: int = 5,
) -> dict[str, Any]:
    """Compare today against the median of recent complete days.

    Median rather than mean so one odd day can't drag the reference. Below
    `min_samples` the verdict is withheld instead of guessed.
    """
    n = len(samples)
    if n == 0:
        return {"samples": 0, "median": None, "delta_pct": None, "verdict": "unknown",
                "confidence": "low"}
    median = statistics.median(samples)
    delta = round(100.0 * (today - median) / median, 1) if median else None
    verdict = "unknown" if (n < min_samples or delta is None) else _verdict(delta, band_pct=band_pct)
    return {
        "samples": n,
        "median": median,
        "delta_pct": delta,
        "verdict": verdict,
        "confidence": _confidence(n),
    }


def same_weekday_baseline(
    today: int,
    samples: Sequence[int],
    *,
    band_pct: float,
    min_samples: int = 4,
) -> dict[str, Any]:
    """Same comparison against prior same-weekdays only.

    The right comparison for anything with a weekly rhythm, but it needs a
    month of history to have four points. Until then it reports
    "insufficient" and the UI keeps it as context, never as the verdict.
    """
    out = baseline(today, samples, band_pct=band_pct, min_samples=min_samples)
    if out["samples"] < min_samples:
        out["verdict"] = "insufficient"
    return out


def _metric_block(
    *,
    value: int,
    metric: str,
    complete: list[dict[str, Any]],
    today_dow: int,
    band_pct: float,
    excluded_days: list[str],
    suppress_verdict: bool = False,
    note: str | None = None,
) -> dict[str, Any]:
    trailing = baseline(value, [d[metric] for d in complete], band_pct=band_pct)
    weekday = same_weekday_baseline(
        value, [d[metric] for d in complete if d["dow"] == today_dow], band_pct=band_pct
    )
    trailing["same_weekday"] = weekday
    trailing["excluded_days"] = excluded_days
    if suppress_verdict:
        trailing["verdict"] = None
    if note:
        trailing["note"] = note
    return {"value": value, "baseline": trailing}


def build_snapshot(db: Database, *, show_date: str, cfg: Config, top_n: int = 10) -> dict[str, Any]:
    """Assemble the whole snapshot for one day."""
    head = queries.headline(db, show_date=show_date)
    screenings_total = head["screenings"]

    rows_history = queries.history(
        db, show_date=show_date, window_days=cfg.baseline_window_days
    )
    history: list[dict[str, Any]] = []
    for r in rows_history:
        history.append({
            "show_date": r["show_date"],
            "dow": r["dow"],
            "screenings": r["screenings"],
            "movies": r["movies"],
            "theaters": r["theaters"],
            "auditoriums": r["auditoriums"],
            "complete": is_complete_day(
                r["last_scraped_at"], cutoff_utc=cfg.baseline_scrape_cutoff_utc
            ),
        })

    past = [d for d in history if d["show_date"] < show_date]
    complete = [d for d in past if d["complete"]]
    excluded = [d["show_date"] for d in past if not d["complete"]]
    today_dow = dt.date.fromisoformat(show_date).weekday()
    today_dow = (today_dow + 1) % 7  # strftime('%w') is Sunday-based

    def block(metric: str, value: int, **kw: Any) -> dict[str, Any]:
        return _metric_block(
            value=value, metric=metric, complete=complete, today_dow=today_dow,
            band_pct=cfg.baseline_band_pct, excluded_days=excluded, **kw,
        )

    genre_rows = queries.genre_source(db, show_date=show_date)
    genre_counts = split_genres(genre_rows)
    genre_total = sum(genre_counts.values())
    genre_items = breakdown(
        [(k, k, v) for k, v in genre_counts.items()],
        total=genre_total,
        extra={
            k: {"pct_of_screenings": round(100.0 * v / screenings_total, 2)
                if screenings_total else 0.0}
            for k, v in genre_counts.items()
        },
    )

    state_rows = queries.by_state(db, show_date=show_date)
    theater_rows = queries.by_theater(db, show_date=show_date, limit=top_n)
    complex_rows = queries.by_complex_type(db, show_date=show_date)
    latest = queries.latest_run(db)

    return {
        "version": SNAPSHOT_VERSION,
        "generated_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds"),
        "show_date": show_date,
        "show_date_label": date_label_es(show_date),
        "source": {
            "latest_run_id": latest["id"] if latest else None,
            "showtimes_last_scraped_at": queries.last_scraped_at(db, show_date=show_date),
        },
        "headline": {
            # The movie count swings with the release calendar - four titles
            # opened on 2026-08-04 and one-off event screenings come and go -
            # so a median verdict would flag every Thursday as abnormal.
            # Show the number and the sparkline; withhold the judgement until
            # same-weekday has enough samples to make it meaningful.
            "movies": block("movies", head["movies"], suppress_verdict=True,
                            note="release_cycle"),
            "screenings": block("screenings", screenings_total),
            "theaters": block("theaters", head["theaters"]),
            "auditoriums": block("auditoriums", head["auditoriums"]),
        },
        "history": history,
        "breakdowns": {
            "screen_type": {
                "total": screenings_total, "basis": "screenings",
                "items": breakdown([(r["key"], screen_type_label(r["key"]), r["count"])
                                    for r in queries.by_screen_type(db, show_date=show_date)]),
            },
            "language": {
                "total": screenings_total, "basis": "screenings",
                "items": breakdown([(r["key"], language_label(r["key"]), r["count"])
                                    for r in queries.by_language(db, show_date=show_date)]),
            },
            "genre": {
                "total": genre_total, "basis": "genre_tags",
                "note": "Una función puede tener varios géneros; los porcentajes "
                        "suman sobre etiquetas, no sobre funciones.",
                "items": genre_items,
            },
            "complex_type": {
                "total": screenings_total, "basis": "screenings",
                "items": breakdown(
                    [(r["key"], complex_type_label(r["key"]), r["count"]) for r in complex_rows],
                    extra={r["key"]: {"theaters": r["theaters"]} for r in complex_rows},
                ),
            },
        },
        "tables": {
            "states": {
                "truncated_to": top_n,
                "total_states": len(state_rows),
                "unmapped_screenings": queries.unmapped_screenings(db, show_date=show_date),
                "rows": [dict(r) for r in state_rows[:top_n]],
            },
            "theaters": {
                "truncated_to": top_n,
                "sort": "auditoriums",
                # Names repeat across regular and VIP complexes (Perisur,
                # Universidad, Galerias Monterrey...), so city and the VIP flag
                # are what keep the table from looking like duplicate rows.
                "rows": [{**dict(r), "is_vip": bool(r["is_vip"])} for r in theater_rows],
            },
        },
    }
