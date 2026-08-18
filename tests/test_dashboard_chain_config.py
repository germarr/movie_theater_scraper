"""The dashboard's per-chain vocabulary and panel flags.

Cinemex and Cinepolis land in the same tables but their screen-type codes,
VIP detection and state values diverge. This module is the one place the
snapshot builder looks to answer "what does this chain call things, and
which panels does its snapshot include?"

Cinemex v1 is intentionally reduced -- only the panels that don't need a
Cinemex-specific vocab table. Test locks the missing-panels contract so a
well-meaning refactor cannot silently start emitting empty screen-type
bars or a fabricated rotation banner."""
import pytest

from theater_scraper.dashboard.chain_config import (
    CINEMEX,
    CINEPOLIS,
    ChainDashboardConfig,
    get_chain_config,
)


def test_cinepolis_is_the_full_panel_set():
    assert CINEPOLIS.chain == "cinepolis"
    assert CINEPOLIS.supports("screen_type_breakdown")
    assert CINEPOLIS.supports("vip_flag")
    assert CINEPOLIS.supports("genre_breakdown")
    assert CINEPOLIS.supports("rotation_and_new")
    assert CINEPOLIS.supports("coming_soon")
    assert CINEPOLIS.supports("departed")
    assert CINEPOLIS.screen_type_labels["SP"] == "Sala Platino"
    assert "menu-tematico-" in CINEPOLIS.non_film_prefixes


def test_cinemex_is_the_reduced_panel_set():
    # v1: headline + movies list + state + theater tables + language.
    # Everything that needs a Cinemex-specific vocab table is off until
    # we build it.
    assert CINEMEX.chain == "cinemex"
    assert not CINEMEX.supports("screen_type_breakdown")
    assert not CINEMEX.supports("vip_flag")
    assert not CINEMEX.supports("genre_breakdown")
    assert not CINEMEX.supports("rotation_and_new")
    assert not CINEMEX.supports("coming_soon")
    assert not CINEMEX.supports("departed")
    # Non-film prefixes exist in Cinemex too but haven't been catalogued;
    # the fixture shows numeric ids with no observable noise. Empty tuple
    # is honest for now (nothing filtered).
    assert CINEMEX.non_film_prefixes == ()


def test_vip_sql_is_only_meaningful_for_cinepolis():
    # A Cinemex VIP concept exists (CinemexPlatino) but its slug pattern
    # is not established; refusing to guess is the right call.
    assert CINEPOLIS.is_vip_sql is not None
    assert CINEMEX.is_vip_sql is None


def test_language_breakdown_is_supported_on_both_chains():
    # Language codes overlap (ESP/SUB), so this panel is safe for
    # both chains from day one.
    assert CINEPOLIS.supports("language_breakdown")
    assert CINEMEX.supports("language_breakdown")


def test_get_chain_config_by_name():
    assert get_chain_config("cinepolis") is CINEPOLIS
    assert get_chain_config("cinemex") is CINEMEX


def test_get_chain_config_rejects_unknown_chain():
    with pytest.raises(ValueError, match="unknown chain 'terraplex'"):
        get_chain_config("terraplex")


def test_chain_config_is_immutable():
    # Frozen dataclass -- prevents someone patching CINEPOLIS.screen_type_labels
    # at import time and having half the dashboards render wrong.
    with pytest.raises(Exception):
        CINEPOLIS.non_film_prefixes = ("mutated-",)  # type: ignore[misc]
