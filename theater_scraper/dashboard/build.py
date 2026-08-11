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

SNAPSHOT_VERSION = 2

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


def rotation_date(show_date: str, *, weekday: int = 3) -> str:
    """The most recent billboard rotation on or before `show_date`.

    Cinepolis rotates on Thursdays, so a film opening on rotation day is new
    that same day -- `(d.weekday() - 3) % 7` is 0 on a Thursday.
    """
    d = dt.date.fromisoformat(show_date)
    return (d - dt.timedelta(days=(d.weekday() - weekday) % 7)).isoformat()


def movie_status(
    *,
    release_date: str | None,
    debut_date: str | None,
    rotation: str,
    data_floor: str | None,
    preview_lead_days: int = 1,
) -> tuple[str, bool]:
    """Classify a film as ``new`` or ``holdover``, plus whether its start is unknown.

    `release_date` is the real theatrical date and settles it outright. The
    preview lead exists because tentpoles open the Wednesday before their
    rotation; without it, the biggest opening in the dataset reads as a
    holdover during its own first week.

    Only when there is no release date do we fall back to the first show_date
    we happened to observe -- and then a film whose first observation equals
    the earliest date in the database was already running before records began,
    so it must never be called new. Without that guard, a database only a few
    days old labels the *entire* billboard as new.
    """
    window_start = (
        dt.date.fromisoformat(rotation) - dt.timedelta(days=preview_lead_days)
    ).isoformat()
    if release_date:
        return ("new" if release_date >= window_start else "holdover"), False
    if debut_date is None:
        return "holdover", True
    if data_floor is not None and debut_date <= data_floor:
        return "holdover", True
    return ("new" if debut_date >= window_start else "holdover"), False


def align_series(points: dict[str, int], dates: Sequence[str]) -> list[int]:
    """Densify ragged per-day counts onto a shared date axis.

    Zero rather than null for a missing day: a film absent from the billboard
    genuinely ran nothing, and the zeros are what make the rotation breaks
    legible in the bar strip.
    """
    return [points.get(d, 0) for d in dates]


def wow_delta(today: int, prev: int) -> float | None:
    """Percent change against the same weekday a week ago.

    None when the film did not play then -- a new release is not "+100%", it
    has no prior week to compare against.
    """
    if not prev:
        return None
    return round(100.0 * (today - prev) / prev, 1)


def concentration(pcts: Sequence[float], *, tail_below: float = 2.0) -> dict[str, Any]:
    """How top-heavy the billboard is. One film is over half of it today."""
    ordered = sorted(pcts, reverse=True)
    tail = [p for p in ordered if p < tail_below]
    return {
        "top1_pct": round(ordered[0], 2) if ordered else 0.0,
        "top3_pct": round(sum(ordered[:3]), 2),
        "top5_pct": round(sum(ordered[:5]), 2),
        "tail_films": len(tail),
        "tail_pct": round(sum(tail), 2),
    }


def format_headline(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Split a film's format mix into "is it only 2D" plus the notable rest.

    2D is the baseline and is never worth drawing: most films are entirely 2D,
    and a full-width bar labelled 2D says nothing. What is worth showing is
    what else a film plays in.
    """
    extra = [i for i in items if i["key"] != "2D"]
    return {"only_2d": not extra, "extra": extra}


def full_billboard_through(
    depth_rows: Sequence[dict[str, Any]], today_movies: int, *, ratio: float = 0.5
) -> str | None:
    """Last future date that still looks like a real billboard.

    Beyond roughly a week ahead the rows are advance sales for one-off events,
    and the film count collapses -- 24 a day to 3. Anything past this date will
    keep growing as those dates fill in, so it must not be compared with today.
    """
    cutoff = today_movies * ratio
    last = None
    for row in depth_rows:
        if row["movies"] < cutoff:
            break
        last = row["show_date"]
    return last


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


def _group(rows: Iterable[Any], key: str = "movie_id") -> dict[int, list[Any]]:
    out: dict[int, list[Any]] = {}
    for r in rows:
        out.setdefault(r[key], []).append(r)
    return out


def build_movies_section(
    db: Database, *, show_date: str, cfg: Config, series_dates: Sequence[str]
) -> dict[str, Any]:
    """The per-film section: what is playing, what moved, what is new, what is coming."""
    rows = queries.by_movie(db, show_date=show_date)
    total = sum(r["screenings"] for r in rows)

    formats = _group(queries.movie_screen_type(db, show_date=show_date))
    langs = _group(queries.movie_language(db, show_date=show_date))
    wow = {r["movie_id"]: r for r in queries.movie_week_over_week(db, show_date=show_date)}
    debuts = {r["movie_id"]: r for r in queries.movie_debuts(db, show_date=show_date)}
    series: dict[int, dict[str, int]] = {}
    for r in queries.movie_series(db, show_date=show_date, window_days=cfg.movies_series_days):
        series.setdefault(r["movie_id"], {})[r["show_date"]] = r["count"]

    data_floor = next(iter(debuts.values()))["data_floor"] if debuts else None
    rotation = rotation_date(show_date, weekday=cfg.billboard_rotation_weekday)
    compare_date = (
        dt.date.fromisoformat(show_date) - dt.timedelta(days=7)
    ).isoformat()
    # With under a week of history every film would look "departed" and every
    # comparison would be against nothing. Say so rather than publish noise.
    has_prior = data_floor is not None and compare_date >= data_floor

    films: list[dict[str, Any]] = []
    for r in rows:
        mid = r["movie_id"]
        d = debuts.get(mid)
        status, censored = movie_status(
            release_date=r["release_date"],
            debut_date=d["debut_date"] if d else None,
            rotation=rotation,
            data_floor=data_floor,
            preview_lead_days=cfg.billboard_preview_lead_days,
        )
        n = r["screenings"]
        # A percentage off a handful of screenings is not a fact about a film.
        show_pct = n >= cfg.movies_min_screenings_for_pct
        fmt_items = breakdown(
            [(x["key"], screen_type_label(x["key"]), x["count"]) for x in formats.get(mid, [])]
        )
        lang_items = breakdown(
            [(x["key"], language_label(x["key"]), x["count"]) for x in langs.get(mid, [])]
        )
        w = wow.get(mid)
        prev = w["prev_screenings"] if w else 0
        films.append({
            "movie_id": mid,
            "title": (r["title"] or "").strip(),
            "rating": r["rating"],
            "duration_min": r["duration_min"],
            "genres": [g for g in (normalize_genre(t) for t in (r["genre"] or "").split(",")) if g],
            "poster_url": r["poster_url"],
            "distributor": r["distributor"],
            "release_date": None if censored else r["release_date"],
            "status": status,
            "start_unknown": censored,
            "screenings": n,
            "pct": r["pct"],
            "theaters": r["theaters"],
            "auditoriums": r["auditoriums"],
            "screens_per_theater": round(r["auditoriums"] / r["theaters"], 1)
            if r["theaters"] else None,
            "premium": r["premium"],
            "premium_pct": round(100.0 * r["premium"] / n, 1) if (show_pct and n) else None,
            "show_pct": show_pct,
            "week_over_week": None if not has_prior else {
                "prev_screenings": prev,
                "prev_theaters": w["prev_theaters"] if w else 0,
                "delta_pct": wow_delta(n, prev),
            },
            "formats": {"total": n, "basis": "screenings", "items": fmt_items,
                        **format_headline(fmt_items)},
            "languages": {"total": n, "basis": "screenings", "items": lang_items,
                          "single": len(lang_items) == 1},
            "series": align_series(series.get(mid, {}), series_dates),
        })

    # Per film, format is sparse -- most play only 2D. Per format, films are
    # concentrated, and that is the finding worth showing: the premium circuit
    # today is one blockbuster plus a single IMAX title.
    owners: dict[str, dict[str, Any]] = {}
    for mid, items in formats.items():
        title = next((f["title"] for f in films if f["movie_id"] == mid), None)
        for x in items:
            if x["key"] == "2D":
                continue
            o = owners.setdefault(x["key"], {"key": x["key"],
                                             "label": screen_type_label(x["key"]),
                                             "count": 0, "films": []})
            o["count"] += x["count"]
            o["films"].append({"title": title, "count": x["count"]})
    for o in owners.values():
        o["films"].sort(key=lambda f: -f["count"])
    format_owners = sorted(owners.values(), key=lambda o: -o["count"])

    depth = [dict(r) for r in queries.forward_billboard_depth(
        db, show_date=show_date, horizon_days=cfg.movies_coming_soon_days)]
    reliable_through = full_billboard_through(depth, len(rows))
    soon = []
    for r in queries.coming_soon(db, show_date=show_date,
                                 horizon_days=cfg.movies_coming_soon_days):
        soon.append({
            "movie_id": r["movie_id"],
            "title": (r["title"] or "").strip(),
            "poster_url": r["poster_url"],
            "distributor": r["distributor"],
            "rating": r["rating"],
            "debut_date": r["debut_date"],
            "debut_screenings": r["debut_screenings"],
            "debut_theaters": r["debut_theaters"],
            # Past the reliable window these are advance sales for one-off
            # events, and their numbers will keep growing.
            "presale_only": bool(reliable_through and r["debut_date"] > reliable_through),
        })

    departed = [] if not has_prior else [
        {"movie_id": r["movie_id"], "title": (r["title"] or "").strip(),
         "poster_url": r["poster_url"], "prev_screenings": r["prev_screenings"],
         "prev_theaters": r["prev_theaters"], "last_show_date": r["last_show_date"]}
        for r in queries.departed_movies(db, show_date=show_date)
    ]

    return {
        "basis": "screenings",
        "total_screenings": total,
        "film_count": len(films),
        "card_limit": cfg.movies_card_limit,
        "series_dates": list(series_dates),
        "rotation": {
            "date": rotation,
            "label": date_label_es(rotation),
            "preview_lead_days": cfg.billboard_preview_lead_days,
            "new_count": sum(1 for f in films if f["status"] == "new"),
            "start_unknown_count": sum(1 for f in films if f["start_unknown"]),
            "data_floor": data_floor,
        },
        "week_over_week": {
            "compare_date": compare_date if has_prior else None,
            "available": has_prior,
        },
        "concentration": concentration([f["pct"] for f in films]),
        "films": films,
        "departed": departed,
        "format_owners": format_owners,
        "coming_soon": {
            "horizon_days": cfg.movies_coming_soon_days,
            "reliable_through": reliable_through,
            "rows": soon,
        },
    }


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
        # Per-film series share the headline sparklines' date axis, so the two
        # read against each other and there is only one axis to reason about.
        "movies": build_movies_section(
            db, show_date=show_date, cfg=cfg,
            series_dates=[d["show_date"] for d in history],
        ),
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
