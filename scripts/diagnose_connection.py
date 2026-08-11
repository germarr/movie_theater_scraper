"""Diagnostic: does recreating the AsyncSession restore Cloudflare capacity?

Runs two phases within one process:
  Phase 1: fire N `billboardByCinema` calls on the initial session
  Phase 2: enter a FRESH ApiClient session, fire N more

The circuit breaker is disabled (max_consecutive_429 = huge) and the
per-call retry backoffs are patched off so we see the raw failure
pattern without noise.

Interpretation:
  P1 fails at ~request X, P2 succeeds all N       → per-connection budget
                                                    (fix: recycle session)
  P1 fails at ~X, P2 also fails at ~X             → per-IP or persistent
                                                    fingerprint tracking
  Neither fails                                   → bump --requests-per-phase

Usage:
    uv run python scripts/diagnose_connection.py [--requests-per-phase 200]
                                                 [--sleep-between-phases 0]
"""
from __future__ import annotations
import argparse
import asyncio
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

# Disable per-call backoff so failures surface immediately.
import theater_scraper.chains.cinepolis.api as _api_mod  # noqa: E402
_api_mod._BACKOFFS = ()

from theater_scraper.chains.cinepolis.api import ApiClient  # noqa: E402
from theater_scraper.chains.cinepolis.apikey import ApiKeyStore  # noqa: E402


async def fire_batch(api: ApiClient, slugs: list[str], phase: str) -> dict:
    result = {"ok": 0, "429": 0, "other": 0, "first_failure_at": None, "elapsed": 0.0}
    t0 = time.monotonic()
    for i, slug in enumerate(slugs, 1):
        try:
            data = await api.fetch_billboard_for_cinema(slug)
            bbc = (data.get("data") or {}).get("billboardByCinema") or {}
            n = len(bbc.get("schedules") or [])
            result["ok"] += 1
            marker, detail = "✓", f"{n} movies"
        except Exception as e:  # noqa: BLE001
            msg = str(e)[:120]
            if "429" in msg:
                result["429"] += 1
                marker = "429"
            else:
                result["other"] += 1
                marker = "err"
            detail = msg
            if result["first_failure_at"] is None:
                result["first_failure_at"] = i
        print(f"  [{phase} {i:>3}] {marker:<3} {slug:<45} {detail}", flush=True)
    result["elapsed"] = time.monotonic() - t0
    return result


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests-per-phase", type=int, default=200,
                    help="calls per phase; bump if neither phase fails")
    ap.add_argument("--sleep-between-phases", type=float, default=0.0,
                    help="seconds between phase 1 close and phase 2 open")
    args = ap.parse_args()

    # Pull real theater slugs so each call has a distinct payload
    db_path = _ROOT / "data" / "cinepolis.db"
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT external_id FROM theaters "
        "WHERE latitude IS NOT NULL AND consecutive_empty_scrapes < 3 "
        "ORDER BY RANDOM() LIMIT ?",
        (args.requests_per_phase * 2,),
    ).fetchall()
    conn.close()
    slugs = [r[0] for r in rows]
    if len(slugs) < args.requests_per_phase * 2:
        # Wrap around if we don't have enough non-dark theaters
        slugs = (slugs * ((args.requests_per_phase * 2 // max(len(slugs), 1)) + 1))
    p1_slugs = slugs[:args.requests_per_phase]
    p2_slugs = slugs[args.requests_per_phase:args.requests_per_phase * 2]

    apikey_store = ApiKeyStore(_ROOT / "data" / "apikey.txt")
    huge = 10_000_000  # effectively disable the circuit breaker

    print(f"\n{'=' * 62}")
    print(f"PHASE 1 — {args.requests_per_phase} calls on initial AsyncSession")
    print(f"{'=' * 62}\n")
    async with ApiClient(apikey_store, max_consecutive_429=huge) as api:
        p1 = await fire_batch(api, p1_slugs, "P1")
    print(f"\n[phase1] ok={p1['ok']}  429={p1['429']}  other={p1['other']}  "
          f"first_fail@={p1['first_failure_at']}  elapsed={p1['elapsed']:.1f}s")

    if args.sleep_between_phases > 0:
        print(f"\n[wait] sleeping {args.sleep_between_phases:.0f}s between phases…")
        await asyncio.sleep(args.sleep_between_phases)

    print(f"\n{'=' * 62}")
    print(f"PHASE 2 — {args.requests_per_phase} calls on FRESH AsyncSession")
    print(f"{'=' * 62}\n")
    async with ApiClient(apikey_store, max_consecutive_429=huge) as api:
        p2 = await fire_batch(api, p2_slugs, "P2")
    print(f"\n[phase2] ok={p2['ok']}  429={p2['429']}  other={p2['other']}  "
          f"first_fail@={p2['first_failure_at']}  elapsed={p2['elapsed']:.1f}s")

    print(f"\n{'=' * 62}\nSUMMARY\n{'=' * 62}")
    p1_first = p1["first_failure_at"]
    p2_first = p2["first_failure_at"]
    print(f"P1 (initial session): {p1['ok']:>4} ok, {p1['429']:>3} × 429, "
          f"{p1['other']:>3} other, first fail @ {p1_first}")
    print(f"P2 (fresh session):   {p2['ok']:>4} ok, {p2['429']:>3} × 429, "
          f"{p2['other']:>3} other, first fail @ {p2_first}")

    if p1_first is None and p2_first is None:
        print("\n→ Neither phase failed. Increase --requests-per-phase.")
    elif p1_first and (p2_first is None or p2_first > p1_first + 20):
        print("\n→ HYPOTHESIS CONFIRMED: fresh session restored capacity.")
        print("  Fix: recycle ApiClient session between batches.")
    elif p1_first and p2_first and abs(p1_first - p2_first) <= 20:
        print("\n→ HYPOTHESIS WRONG: fresh session fails at ~same request count.")
        print("  Likely IP-level tracking or persistent fingerprint. Fix would")
        print("  require IP rotation (proxy/VPN cycle) or slowing overall rate.")
    else:
        print("\n→ Mixed pattern. Inspect the per-request log above.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
