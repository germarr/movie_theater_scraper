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


# --- movies section -------------------------------------------------------

from cinepolis_scraper.dashboard.build import (  # noqa: E402
    align_series,
    concentration,
    format_headline,
    full_billboard_through,
    movie_status,
    rotation_date,
    wow_delta,
)


@pytest.mark.parametrize(
    "day,expected",
    [
        ("2026-08-06", "2026-08-06"),  # Thursday maps to itself
        ("2026-08-07", "2026-08-06"),  # Friday
        ("2026-08-09", "2026-08-06"),  # Sunday
        ("2026-08-05", "2026-07-30"),  # Wednesday looks back a full week
        ("2026-08-03", "2026-07-30"),  # Monday
    ],
)
def test_rotation_date_lands_on_the_previous_thursday(day, expected):
    assert rotation_date(day) == expected


def test_rotation_date_crosses_a_month_boundary():
    assert rotation_date("2026-09-01") == "2026-08-27"


def test_movie_status_uses_the_release_date_when_present():
    got, censored = movie_status(release_date="2026-08-06", debut_date="2026-08-06",
                                 rotation="2026-08-06", data_floor="2026-07-25")
    assert (got, censored) == ("new", False)
    got, censored = movie_status(release_date="2026-07-16", debut_date="2026-07-25",
                                 rotation="2026-08-06", data_floor="2026-07-25")
    assert (got, censored) == ("holdover", False)


def test_movie_status_counts_a_wednesday_preview_as_new():
    # Spider-Man opened Wednesday 2026-07-29, the day before its rotation.
    # Without the preview lead the biggest opening in the data reads as a
    # holdover during its own first week.
    assert movie_status(release_date="2026-07-29", debut_date="2026-07-29",
                        rotation="2026-07-30", data_floor="2026-07-25",
                        preview_lead_days=1) == ("new", False)
    assert movie_status(release_date="2026-07-29", debut_date="2026-07-29",
                        rotation="2026-07-30", data_floor="2026-07-25",
                        preview_lead_days=0) == ("holdover", False)


def test_movie_status_without_a_release_date_falls_back_to_first_sighting():
    assert movie_status(release_date=None, debut_date="2026-08-06",
                        rotation="2026-08-06", data_floor="2026-07-25") == ("new", False)


def test_movie_status_never_calls_a_pre_existing_film_new():
    # A film whose first sighting is the earliest date we hold was already
    # running before records began. Without this guard, a database only a few
    # days old labels its entire billboard "new".
    assert movie_status(release_date=None, debut_date="2026-07-25",
                        rotation="2026-07-23", data_floor="2026-07-25") == ("holdover", True)


def test_movie_status_with_no_information_is_not_new():
    assert movie_status(release_date=None, debut_date=None,
                        rotation="2026-08-06", data_floor="2026-07-25") == ("holdover", True)


def test_align_series_pads_absent_days_with_zero():
    dates = ["2026-08-05", "2026-08-06", "2026-08-07"]
    assert align_series({"2026-08-06": 1798, "2026-08-07": 1835}, dates) == [0, 1798, 1835]


def test_align_series_preserves_a_full_run():
    dates = ["2026-08-05", "2026-08-06", "2026-08-07"]
    assert align_series({d: i for i, d in enumerate(dates)}, dates) == [0, 1, 2]


def test_wow_delta_real_values():
    assert wow_delta(7821, 9139) == -14.4
    assert wow_delta(1647, 2427) == -32.1


def test_wow_delta_is_none_when_the_film_did_not_play():
    # A new release is not "+100%"; it has no prior week.
    assert wow_delta(1835, 0) is None


def test_concentration_on_the_real_billboard():
    pcts = [50.79, 11.92, 10.70, 5.57, 5.57, 4.05, 3.95, 1.83, 1.33, 1.25, 1.21,
            0.48, 0.47, 0.19, 0.18, 0.12, 0.11, 0.08, 0.06, 0.06, 0.04, 0.03, 0.01]
    got = concentration(pcts)
    assert got["top1_pct"] == 50.79
    assert got["top3_pct"] == 73.41
    assert got["tail_films"] == 16


def test_concentration_handles_an_empty_billboard():
    assert concentration([])["top1_pct"] == 0.0


def test_format_headline_flags_a_2d_only_film():
    got = format_headline([{"key": "2D", "label": "2D", "count": 28, "pct": 100.0}])
    assert got["only_2d"] is True
    assert got["extra"] == []


def test_format_headline_drops_2d_from_the_notable_list():
    items = [{"key": "2D", "count": 6556}, {"key": "3D", "count": 815}, {"key": "IMAX", "count": 53}]
    got = format_headline(items)
    assert got["only_2d"] is False
    assert [i["key"] for i in got["extra"]] == ["3D", "IMAX"]


def test_full_billboard_through_finds_the_presale_cliff():
    # Real shape: a real billboard for a few days, then advance sales only.
    depth = [{"show_date": d, "movies": m} for d, m in [
        ("2026-08-08", 23), ("2026-08-09", 23), ("2026-08-10", 23),
        ("2026-08-11", 24), ("2026-08-12", 24),
        ("2026-08-13", 3), ("2026-08-14", 6), ("2026-08-15", 6)]]
    assert full_billboard_through(depth, 23) == "2026-08-12"


def test_full_billboard_through_with_no_future_data():
    assert full_billboard_through([], 23) is None
