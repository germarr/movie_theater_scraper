"""The seam between the orchestrator and a specific cinema chain.

`cli.py` knows nothing about GraphQL, REST, api-keys or poster CDNs — it
drives whichever adapter it was handed. Adding a chain means writing one of
these and registering it in `chains/__init__.py`; nothing in `cli.py`,
`db.py` or the batching machinery should need to change.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Protocol

from ..config import Config
from ..core.http import BaseApiClient
from ..models import Movie, Showing, Showtime, Theater


@dataclass(frozen=True)
class ChainDefaults:
    """Per-chain tuning the CLI applies unless the user overrides it.

    Cinepolis sits behind Cloudflare and needs every defence: small batches,
    long pauses, session recycling under the ~150-request wall. Cinemex has
    none of that — it only starts refusing above roughly 12 simultaneous
    connections — so it wants plain concurrency and no artificial pauses.
    """
    concurrency: int
    batch_size: int
    batch_sleep_seconds: float
    recycle_session_after: int


class ChainAdapter(Protocol):
    """Everything chain-specific, behind four calls."""

    name: str
    defaults: ChainDefaults

    def client(self, cfg: Config) -> BaseApiClient:
        """Build the (not yet entered) API client for this chain."""
        ...

    async def discover_theaters(self, api: BaseApiClient) -> list[Theater]:
        """Every theater the chain operates. Raises if it finds none."""
        ...

    async def scrape_catalog(
        self, api: BaseApiClient, theater: Theater, *, show_date: str,
    ) -> tuple[list[Movie], list[Showing]]:
        """Films playing at one theater on `show_date`, plus the day's listings."""
        ...

    async def scrape_showtimes(
        self, api: BaseApiClient, theater: Theater,
    ) -> list[Showtime]:
        """Every individual screening at one theater across its forward window."""
        ...
