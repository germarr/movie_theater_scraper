"""Pure transforms and baseline math — no database, no fixtures."""
import pytest

from cinepolis_scraper.dashboard.build import (
    baseline,
    breakdown,
    date_label_es,
    is_complete_day,
    language_label,
    normalize_genre,
    same_weekday_baseline,
    screen_type_label,
    split_genres,
)


class _Row(dict):
    """Stand-in for sqlite3.Row, which is subscriptable by column name."""


# --- labels ---------------------------------------------------------------

def test_screen_type_labels_known_codes():
    assert screen_type_label("SP") == "Sala Platino"
    assert screen_type_label("XE") == "Macro XE"
    assert screen_type_label("3D") == "3D (sala regular)"


def test_screen_type_falls_through_for_unknown_codes():
    # A new Cinepolis brand must render as its raw code rather than blow up
    # the 10:45 cron job. FINA/FINB are already in the data unidentified.
    assert screen_type_label("FINA") == "FINA"
    assert screen_type_label("SOMETHING_NEW") == "SOMETHING_NEW"


def test_language_labels():
    assert language_label("ESP") == "Español (doblada)"
    assert language_label("SUB") == "Subtitulada"
    assert language_label("ZZZ") == "ZZZ"


def test_date_label_es():
    assert date_label_es("2026-08-07") == "viernes 7 de agosto de 2026"


# --- genres ---------------------------------------------------------------

def test_normalize_genre_casing_and_whitespace_only():
    assert normalize_genre("  CIENCIA   FICCIÓN ") == "Ciencia Ficción"
    assert normalize_genre("DRAMA") == "Drama"
    assert normalize_genre("   ") == ""


def test_split_genres_counts_each_tag_fully():
    rows = [_Row(genre="DRAMA,SUSPENSO", count=100)]
    counts = split_genres(rows)
    assert counts["Drama"] == 100
    assert counts["Suspenso"] == 100
    assert sum(counts.values()) == 200  # tags, not screenings


def test_split_genres_keeps_synonyms_and_nationalities_separate():
    # Deliberate: merging TERROR/HORROR or dropping MEXICANA is an editorial
    # call, not a data-cleaning one.
    rows = [
        _Row(genre="TERROR", count=5),
        _Row(genre="HORROR", count=7),
        _Row(genre="MEXICANA", count=3),
    ]
    counts = split_genres(rows)
    assert counts["Terror"] == 5
    assert counts["Horror"] == 7
    assert counts["Mexicana"] == 3


def test_split_genres_skips_empty_and_null():
    counts = split_genres([_Row(genre=None, count=9), _Row(genre="", count=4),
                           _Row(genre="DRAMA,,", count=2)])
    assert dict(counts) == {"Drama": 2}


# --- breakdown ------------------------------------------------------------

def test_breakdown_percentages_sum_to_100():
    items = breakdown([("a", "A", 30), ("b", "B", 70)])
    assert [i["pct"] for i in items] == [70.0, 30.0]
    assert abs(sum(i["pct"] for i in items) - 100.0) < 0.01


def test_breakdown_sorts_descending_then_by_key():
    items = breakdown([("b", "B", 5), ("a", "A", 5), ("c", "C", 9)])
    assert [i["key"] for i in items] == ["c", "a", "b"]


def test_breakdown_empty_input_is_empty_not_an_error():
    assert breakdown([]) == []


def test_breakdown_explicit_total_changes_the_base():
    items = breakdown([("a", "A", 50)], total=200)
    assert items[0]["pct"] == 25.0


def test_breakdown_merges_extra_fields():
    items = breakdown([("vip", "VIP", 10)], extra={"vip": {"theaters": 79}})
    assert items[0]["theaters"] == 79


# --- completeness ---------------------------------------------------------

def test_is_complete_day_uses_real_timestamps():
    # 2026-07-25 finished at 20:06 UTC against a 14:14-18:13 norm and came in
    # ~3,000 screenings light, because the API drops showtimes already started.
    assert is_complete_day("2026-07-25T20:06:53+00:00", cutoff_utc="19:00") is False
    assert is_complete_day("2026-08-07T14:21:28+00:00", cutoff_utc="19:00") is True


def test_is_complete_day_handles_missing_and_malformed():
    assert is_complete_day(None, cutoff_utc="19:00") is False
    assert is_complete_day("not a timestamp", cutoff_utc="19:00") is False


def test_is_complete_day_normalizes_to_utc():
    # 21:30-04:00 is 01:30 UTC the next day, comfortably under the cutoff.
    assert is_complete_day("2026-08-07T21:30:00-04:00", cutoff_utc="19:00") is True


# --- baselines ------------------------------------------------------------

@pytest.mark.parametrize(
    "today,expected",
    [
        (103, "typical"),   # +3%
        (105, "typical"),   # exactly the band edge
        (95, "typical"),    # exactly the band edge, below
        (109, "above"),
        (91, "below"),
    ],
)
def test_baseline_verdict_bands(today, expected):
    out = baseline(today, [100] * 8, band_pct=5.0)
    assert out["verdict"] == expected


def test_baseline_withholds_verdict_below_min_samples():
    assert baseline(200, [100] * 4, band_pct=5.0)["verdict"] == "unknown"
    assert baseline(200, [100] * 5, band_pct=5.0)["verdict"] == "above"


def test_baseline_empty_samples():
    out = baseline(100, [], band_pct=5.0)
    assert out == {"samples": 0, "median": None, "delta_pct": None,
                   "verdict": "unknown", "confidence": "low"}


def test_baseline_zero_median_does_not_divide_by_zero():
    out = baseline(10, [0] * 8, band_pct=5.0)
    assert out["delta_pct"] is None
    assert out["verdict"] == "unknown"


def test_baseline_uses_median_so_one_odd_day_cannot_drag_it():
    # The truncated 2026-07-25 shape: one much lower day among normal ones.
    samples = [12409, 15420, 15629, 15301, 15321, 15291]
    assert baseline(15421, samples, band_pct=5.0)["median"] == 15311.0


def test_baseline_confidence_tiers():
    assert baseline(1, [1] * 12, band_pct=5.0)["confidence"] == "low"
    assert baseline(1, [1] * 20, band_pct=5.0)["confidence"] == "medium"
    assert baseline(1, [1] * 30, band_pct=5.0)["confidence"] == "high"


def test_same_weekday_insufficient_until_four_samples():
    assert same_weekday_baseline(100, [100], band_pct=5.0)["verdict"] == "insufficient"
    assert same_weekday_baseline(100, [100] * 3, band_pct=5.0)["verdict"] == "insufficient"
    assert same_weekday_baseline(100, [100] * 4, band_pct=5.0)["verdict"] == "typical"
