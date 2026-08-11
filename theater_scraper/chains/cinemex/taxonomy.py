"""Cinemex's version vocabulary, mapped onto the schema's format/language/experience.

A version's `type` array is a flat bag of tokens — `["lang_es", "premium", "v3d"]`
— that the site itself renders as a label ("Premium 3D Español"). Three
independent axes are tangled in there:

  * language    `lang_*`         — what you hear
  * experience  hall brand       — what you sit in (Platino, Premium, Confort)
  * format      projection/sound — how it's shown (3D, IMAX, 4DX, Dolby Atmos)

The split matters because the schema already models those as separate columns
for Cinepolis, where `experience` is the upsell hall (Sala Platino) and
`format` the projection (IMAX). Keeping the same meaning on both chains is
what will eventually make a cross-chain premium-share comparison honest.

Observed across a 20-cinema sample: `traditional` appears only on versions
with no hall brand, so a branded version carrying no projection token is a
plain 2D screening in a premium hall.
"""
from __future__ import annotations

LANG_PREFIX = "lang_"

# Cinepolis stores "ESP"/"SUB"; reuse the same codes so the two chains'
# `language` columns are directly comparable.
LANGUAGE_CODES = {
    "lang_es": "ESP",
    "lang_sub": "SUB",
    "lang_orig": "ORIGINAL",
}

# Hall brands -> `experience`. Order matters: "Premium Confort" is its own
# product and carries both tokens, so it has to be tested before plain
# "Premium" or it would be mislabelled as the cheaper tier.
EXPERIENCE_RULES: tuple[tuple[frozenset[str], str], ...] = (
    (frozenset({"premium", "confort"}), "Premium Confort"),
    (frozenset({"platinum"}), "Platino"),
    (frozenset({"premium"}), "Premium"),
    (frozenset({"confort"}), "Confort"),
)

# Projection / sound -> `format`. First match wins, so the ranking below is
# the presentation hierarchy: a 3D IMAX screening reads as IMAX.
FORMAT_RULES: tuple[tuple[str, str], ...] = (
    ("imax", "IMAX"),
    ("v4d", "4DX"),
    ("screenx", "ScreenX"),
    ("v3d", "3D"),
    ("dolby_atmos", "Dolby Atmos"),
    ("jumbo", "Jumbo"),
    ("traditional", "2D"),
)

DEFAULT_FORMAT = "2D"

# The upsell halls, for a future cross-chain "premium share" metric. The
# Cinepolis equivalent is `experience IS NOT NULL AND experience <> 'SJ'`.
PREMIUM_EXPERIENCES = frozenset({"Platino", "Premium", "Premium Confort", "Confort"})


def split_version_type(tokens: list[str] | None) -> tuple[str, str | None, str | None]:
    """Split a version's `type` bag into (format, language, experience).

    The `lang_` prefix rather than an allow-list is deliberate — it is the
    rule the Cinemex SPA itself applies, so an unrecognised language token
    still lands on the language axis instead of being mistaken for a format.
    """
    toks = set(tokens or ())

    language = None
    for tok in toks:
        if tok.startswith(LANG_PREFIX):
            # Unknown languages keep their raw token rather than vanishing.
            language = LANGUAGE_CODES.get(tok, tok[len(LANG_PREFIX):].upper())
            break

    experience = None
    for needed, label in EXPERIENCE_RULES:
        if needed <= toks:
            experience = label
            break

    fmt = DEFAULT_FORMAT
    for tok, label in FORMAT_RULES:
        if tok in toks:
            fmt = label
            break

    return fmt, language, experience
