"""Per-chain vocabulary, SQL fragments and panel flags for the dashboard.

The two chains land in the same tables but their screen-type codes, VIP
detection and state values diverge enough that mixing them produces
numbers that look comparable and aren't. This module is the one place
the builder looks to answer "what does this chain call things, and which
panels does its snapshot include?"

Cinemex v1 is intentionally reduced: only the panels that don't require
a Cinemex-specific vocab table. Panels flip on here as their maps land.

The `is_vip_sql` and `non_film_prefixes` fragments are inlined into
queries, not passed as bind parameters, so they must never be sourced
from user input. Both are compile-time constants in this module.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Mapping


@dataclass(frozen=True)
class ChainDashboardConfig:
    chain: str
    screen_type_labels: Mapping[str, str] = field(default_factory=dict)
    language_labels: Mapping[str, str] = field(default_factory=dict)
    complex_type_labels: Mapping[str, str] = field(default_factory=dict)
    # SQL predicate identifying a VIP-brand complex, evaluated against
    # `t.*` (theaters). None when the concept is not yet mapped for this
    # chain -- callers substitute the literal `0` so the SELECT shape
    # stays stable across chains.
    is_vip_sql: str | None = None
    # Prefix filter for `movies.external_id` rows that are not actually
    # films (food combos, festival accreditations). Empty is honest for
    # a chain whose noise we haven't catalogued.
    non_film_prefixes: tuple[str, ...] = ()
    # Named panel groups this chain's snapshot includes. Absent groups
    # are simply not emitted -- the frontend guards with .get()/optional
    # chaining.
    supported_panels: frozenset[str] = field(default_factory=frozenset)

    def supports(self, panel: str) -> bool:
        return panel in self.supported_panels

    def screen_type_label(self, key: str) -> str:
        """Display label for a screen-type code. Unknown codes fall through
        unchanged so a new brand renders as its raw code rather than crash
        the 10:45 cron job."""
        return self.screen_type_labels.get(key, key)

    def language_label(self, key: str) -> str:
        return self.language_labels.get(key, key)

    def complex_type_label(self, key: str) -> str:
        return self.complex_type_labels.get(key, key)


CINEPOLIS = ChainDashboardConfig(
    chain="cinepolis",
    screen_type_labels={
        "2D": "2D",
        # 4DX and IMAX 3D screenings are counted under their experience,
        # so what lands here is 3D in an otherwise ordinary hall.
        "3D": "3D (sala regular)",
        "SP": "Sala Platino",
        "SJ": "Sala Junior",
        "XE": "Macro XE",
        "SCREENX": "ScreenX",
        "XESCREENX": "Macro XE ScreenX",
        "LED": "Sala LED",
        "IMAX": "IMAX",
        "4DX": "4DX",
    },
    language_labels={
        "ESP": "Español (doblada)",
        "SUB": "Subtitulada",
        "ORIGINAL": "Idioma original",
    },
    complex_type_labels={
        "regular": "Complejos regulares",
        "vip": "Cinépolis VIP",
    },
    # 78 slugs are `cinepolis-vip-*`, plus `vip-city-center-leon` -- a
    # real VIP complex a single-prefix filter would drop into `regular`.
    is_vip_sql=(
        "(t.external_id LIKE 'cinepolis-vip-%' "
        "OR t.external_id LIKE 'vip-%')"
    ),
    non_film_prefixes=("menu-tematico-", "acreditaciones-"),
    supported_panels=frozenset({
        "screen_type_breakdown",
        "language_breakdown",
        "genre_breakdown",
        "complex_type_breakdown",
        "vip_flag",
        "rotation_and_new",
        "coming_soon",
        "departed",
        "movie_cards",
        "state_table",
        "theater_table",
    }),
)

CINEMEX = ChainDashboardConfig(
    chain="cinemex",
    language_labels={
        # Cinemex uses the same language codes as Cinepolis so far.
        "ESP": "Español (doblada)",
        "SUB": "Subtitulada",
        "ORIGINAL": "Idioma original",
    },
    complex_type_labels={
        "regular": "Cinemex",
        "vip": "CinemexPlatino",
    },
    supported_panels=frozenset({
        "language_breakdown",
        "movie_cards",
        "state_table",
        "theater_table",
    }),
)

_BY_NAME: dict[str, ChainDashboardConfig] = {
    c.chain: c for c in (CINEPOLIS, CINEMEX)
}


def get_chain_config(name: str) -> ChainDashboardConfig:
    try:
        return _BY_NAME[name]
    except KeyError:
        raise ValueError(
            f"unknown chain '{name}'; expected one of {sorted(_BY_NAME)}"
        )
