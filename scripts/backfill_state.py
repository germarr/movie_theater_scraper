"""Reverse-geocode every theater in the DB via Nominatim and fill in `state`.

Nominatim (openstreetmap.org) has a strict 1 req/sec rate limit and
requires a real User-Agent that identifies the caller. See
https://operations.osmfoundation.org/policies/nominatim/

Usage:
    uv run python scripts/backfill_state.py [--csv theaters.csv]
"""
from __future__ import annotations
import argparse
import csv
import json
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DB_PATH = Path(__file__).resolve().parents[1] / "data" / "cinepolis.db"
CSV_PATH = Path(__file__).resolve().parents[1] / "theaters.csv"

NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
USER_AGENT = (
    "cinepolis-scrapper/0.1 (personal analytics; contact: me@gmarr.com)"
)


def reverse_geocode(lat: float, lng: float) -> dict | None:
    params = {
        "format": "jsonv2",
        "lat": f"{lat:.6f}",
        "lon": f"{lng:.6f}",
        "accept-language": "es",
        "zoom": "10",  # zoom 10 ≈ state / administrative area
        "addressdetails": "1",
    }
    url = f"{NOMINATIM_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"  ! http error: {e}")
        return None


def pick_state(payload: dict) -> str | None:
    """Nominatim uses different keys per country; try a sensible order."""
    if not payload:
        return None
    addr = payload.get("address") or {}
    for key in ("state", "region", "state_district", "province"):
        v = addr.get(key)
        if v:
            return v
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", type=Path, default=CSV_PATH,
                    help="also regenerate this CSV after backfill")
    ap.add_argument("--only-missing", action="store_true", default=True,
                    help="skip theaters that already have a state (default on)")
    ap.add_argument("--all", dest="only_missing", action="store_false",
                    help="re-geocode every theater, even ones that already have state")
    args = ap.parse_args()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    if args.only_missing:
        rows = conn.execute(
            "SELECT id, external_id, name, latitude, longitude "
            "FROM theaters "
            "WHERE latitude IS NOT NULL AND longitude IS NOT NULL "
            "  AND (state IS NULL OR state = '') "
            "ORDER BY id"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, external_id, name, latitude, longitude "
            "FROM theaters "
            "WHERE latitude IS NOT NULL AND longitude IS NOT NULL "
            "ORDER BY id"
        ).fetchall()

    total = len(rows)
    print(f"[backfill] {total} theaters to geocode")
    filled = 0
    for i, row in enumerate(rows, 1):
        lat = float(row["latitude"])
        # Some rows have longitude entered as positive by mistake; MX is west.
        lng = float(row["longitude"])
        if lng > 0:
            lng = -lng
        payload = reverse_geocode(lat, lng)
        state = pick_state(payload) if payload else None
        if state:
            conn.execute(
                "UPDATE theaters SET state=? WHERE id=?", (state, row["id"])
            )
            conn.commit()
            filled += 1
            marker = "✓"
        else:
            marker = "·"
        print(f"  [{i:>3}/{total}] {marker} {row['external_id']:<40} → {state or '(none)'}")
        # Nominatim: 1 req/sec strict.
        time.sleep(1.1)

    print(f"\n[backfill] filled state for {filled}/{total} theaters")

    # Regenerate the CSV so it reflects the freshly-filled states.
    if args.csv:
        out_rows = conn.execute(
            "SELECT external_id, name, city, state, latitude, longitude, url "
            "FROM theaters ORDER BY state, city, name"
        ).fetchall()
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["external_id", "name", "city", "state",
                        "latitude", "longitude", "url"])
            for r in out_rows:
                w.writerow(list(r))
        print(f"[csv] wrote {args.csv} with {len(out_rows)} rows")

    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
