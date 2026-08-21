"""Capture Python builder output as test fixtures for the TypeScript port.

The Astro app's snapshot builder is a port of `theater_scraper/dashboard`.
While both exist, the TypeScript side is held to the Python side's output --
not to expectations someone wrote by hand and might have talked themselves
into. This script produces that ground truth.

Two fixtures land in `movie_webapp/src/lib/build/__fixtures__/`:

  py-round-cases.json  CPython round() over values weighted towards exact
                       binary midpoints (100*c/2^k). Those are the only
                       inputs where Python's round-half-to-EVEN and JS's
                       round-half-away-from-zero actually disagree, and
                       percentages in this dashboard are exactly that shape.

  py-helpers.json      Every pure helper in dashboard/build.py exercised with
                       seeded random inputs.

Run from the repo root:

    PYTHONPATH=. uv run python scripts/gen_dashboard_fixtures.py

Deterministic: the seeds are fixed, so re-running on unchanged Python
produces a byte-identical file and an empty diff. A non-empty diff means the
Python behaviour moved and the port needs to follow it.

Delete this script, and the fixtures, when the Python builder is retired at
the end of the cutover (ADR-0002).
"""
from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path
from typing import Any

from theater_scraper.dashboard import build as B

FIXTURES = Path(__file__).resolve().parents[1] / "movie_webapp/src/lib/build/__fixtures__"


def round_cases() -> list[dict[str, Any]]:
    random.seed(7)
    cases: list[tuple[float, int]] = []

    # Exact binary midpoints -- where naive JS rounding diverges.
    for base in (2, 4, 8, 16, 32, 64, 128, 256, 512, 1024):
        for c in range(1, min(base, 40)):
            cases.append((100.0 * c / base, 2))
            cases.append((100.0 * c / base, 1))

    # pct-shaped and delta-shaped values from plausible counts.
    for _ in range(400):
        c = random.randint(1, 5000)
        b = random.randint(c, 200000)
        cases.append((100.0 * c / b, 2))
    for _ in range(400):
        t = random.randint(0, 5000)
        m = random.randint(1, 5000)
        cases.append((100.0 * (t - m) / m, 1))
    for _ in range(200):
        cases.append((random.uniform(-1000, 1000), random.choice([0, 1, 2])))

    seen: set[tuple[float, int]] = set()
    out: list[dict[str, Any]] = []
    for x, n in cases:
        if (x, n) in seen:
            continue
        seen.add((x, n))
        out.append({"x": x, "n": n, "r": round(x, n)})
    return out


def helper_cases() -> dict[str, Any]:
    random.seed(11)
    out: dict[str, Any] = {}

    tokens = [
        "DRAMA", " suspenso ", "ACCIÓN", "ciencia   ficción", "", "  ",
        "MEXICANA", "terror", "Comedia Romántica", "ANIMACIÓN/INFANTIL",
        "sci-fi", "DOCUMENTAL",
    ]
    out["normalize_genre"] = [{"in": t, "out": B.normalize_genre(t)} for t in tokens]

    genre_rows = [
        [
            {"genre": "DRAMA,SUSPENSO", "count": 100},
            {"genre": None, "count": 5},
            {"genre": "ACCIÓN", "count": 7},
            {"genre": "drama , acción", "count": 3},
            {"genre": "", "count": 9},
        ],
        [{"genre": "TERROR", "count": 1}],
        [],
    ]
    out["split_genres"] = [
        {"in": r, "out": dict(B.split_genres(r))} for r in genre_rows
    ]

    breakdowns = []
    for _ in range(40):
        n = random.randint(0, 6)
        pairs = [(f"k{i}", f"L{i}", random.randint(0, 500)) for i in range(n)]
        total = random.choice([None, sum(p[2] for p in pairs), 1000, 0])
        breakdowns.append(
            {"pairs": pairs, "total": total, "out": B.breakdown(pairs, total=total)}
        )
    out["breakdown"] = breakdowns

    stamps = [
        "2026-07-25T20:06:00+00:00", "2026-08-21T14:23:25+00:00",
        "2026-08-16T23:42:42+00:00", "2026-08-18 14:15:08+00:00",
        "2026-08-18T19:00:00+00:00", "2026-08-18T19:00:01+00:00",
        "2026-08-18T18:59:59+00:00", "2026-08-18T10:00:00-04:00",
        None, "", "not-a-date",
    ]
    out["is_complete_day"] = [
        {"stamp": s, "cutoff": c, "out": B.is_complete_day(s, cutoff_utc=c)}
        for s in stamps
        for c in ("19:00", "14:20", "23:59")
    ]

    days = [(dt.date(2026, 7, 20) + dt.timedelta(days=i)).isoformat() for i in range(30)]
    out["rotation_date"] = [{"in": d, "out": B.rotation_date(d)} for d in days]

    statuses = []
    for _ in range(60):
        rot = random.choice(days)
        rel = random.choice([
            None, rot, "2026-07-01",
            (dt.date.fromisoformat(rot) - dt.timedelta(days=random.randint(0, 10))).isoformat(),
        ])
        deb = random.choice([None, "2026-07-25", rot, "2026-08-01"])
        floor = random.choice([None, "2026-07-25"])
        status, unknown = B.movie_status(
            release_date=rel, debut_date=deb, rotation=rot, data_floor=floor
        )
        statuses.append({
            "release_date": rel, "debut_date": deb, "rotation": rot,
            "data_floor": floor, "out": [status, unknown],
        })
    out["movie_status"] = statuses

    aligned = []
    for _ in range(20):
        ds = sorted(random.sample(days, random.randint(0, 8)))
        pts = {d: random.randint(0, 90) for d in random.sample(days, random.randint(0, 10))}
        aligned.append({"points": pts, "dates": ds, "out": B.align_series(pts, ds)})
    out["align_series"] = aligned

    out["wow_delta"] = [
        {"today": t, "prev": p, "out": B.wow_delta(t, p)}
        for t in (0, 1, 7, 100, 333, 1024)
        for p in (0, 1, 3, 8, 16, 100, 999)
    ]

    conc = []
    for _ in range(30):
        pcts = [round(random.uniform(0, 60), 2) for _ in range(random.randint(0, 25))]
        conc.append({"pcts": pcts, "out": B.concentration(pcts)})
    conc.append({"pcts": [], "out": B.concentration([])})
    out["concentration"] = conc

    headlines = [
        [{"key": "2D", "n": 1}, {"key": "IMAX", "n": 2}],
        [{"key": "2D", "n": 1}],
        [],
        [{"key": "4DX", "n": 3}],
    ]
    out["format_headline"] = [
        {"items": i, "out": B.format_headline(i)} for i in headlines
    ]

    depth = []
    for _ in range(20):
        n = random.randint(0, 12)
        rows = [
            {"show_date": days[i], "movies": random.randint(0, 30)} for i in range(n)
        ]
        today_movies = random.randint(0, 30)
        depth.append({
            "rows": rows, "today_movies": today_movies,
            "out": B.full_billboard_through(rows, today_movies),
        })
    out["full_billboard_through"] = depth

    baselines = []
    for _ in range(120):
        n = random.randint(0, 35)
        samples = [random.randint(0, 6000) for _ in range(n)]
        today = random.randint(0, 6000)
        band = random.choice([5.0, 7.5, 10.0])
        baselines.append({
            "today": today, "samples": samples, "band_pct": band,
            "baseline": B.baseline(today, samples, band_pct=band),
            "same_weekday": B.same_weekday_baseline(today, samples, band_pct=band),
        })
    out["baseline"] = baselines

    blocks = []
    for _ in range(40):
        n = random.randint(0, 30)
        complete = [
            {"screenings": random.randint(0, 6000), "dow": random.randint(0, 6)}
            for _ in range(n)
        ]
        value = random.randint(0, 6000)
        dow = random.randint(0, 6)
        excluded = random.choice([[], ["2026-07-25"], ["2026-07-25", "2026-08-16"]])
        suppress = random.choice([True, False])
        note = random.choice([None, "parcial"])
        blocks.append({
            "value": value, "complete": complete, "today_dow": dow,
            "band_pct": 7.5, "excluded_days": excluded,
            "suppress_verdict": suppress, "note": note,
            "out": B._metric_block(
                value=value, metric="screenings", complete=complete,
                today_dow=dow, band_pct=7.5, excluded_days=excluded,
                suppress_verdict=suppress, note=note,
            ),
        })
    out["metric_block"] = blocks

    return out


def main() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)

    rounds = round_cases()
    (FIXTURES / "py-round-cases.json").write_text(
        json.dumps(rounds, indent=0) + "\n", encoding="utf-8"
    )

    helpers = helper_cases()
    (FIXTURES / "py-helpers.json").write_text(
        json.dumps(helpers, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    print(f"wrote {len(rounds)} rounding cases")
    for name, cases in helpers.items():
        print(f"wrote {len(cases):>4} cases for {name}")


if __name__ == "__main__":
    main()
