"""Chain adapter registry."""
from __future__ import annotations

from .base import ChainAdapter, ChainDefaults

# Imported lazily inside get_adapter so that `--chain cinemex` never pays for
# Cinepolis's Playwright import chain, and vice versa.
CHAIN_NAMES = ("cinepolis", "cinemex")


def get_adapter(name: str) -> ChainAdapter:
    if name == "cinepolis":
        from .cinepolis.adapter import CinepolisAdapter
        return CinepolisAdapter()
    if name == "cinemex":
        from .cinemex.adapter import CinemexAdapter
        return CinemexAdapter()
    raise ValueError(f"unknown chain {name!r}; expected one of {CHAIN_NAMES}")


__all__ = ["CHAIN_NAMES", "ChainAdapter", "ChainDefaults", "get_adapter"]
