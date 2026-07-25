"""Reverse-geocode theaters via Nominatim and fill in `state` + `address`.

Nominatim (openstreetmap.org) has a strict 1 req/sec rate limit and
requires a real User-Agent that identifies the caller. See
https://operations.osmfoundation.org/policies/nominatim/

Usage:
    uv run python scripts/backfill_state.py                       # default DB
    uv run python scripts/backfill_state.py --db data/cinepolis_v2.db
    uv run python scripts/backfill_state.py --all                 # re-geocode already-filled rows
    uv run python scripts/backfill_state.py --csv theaters.csv    # also export the CSV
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

DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "cinepolis.db"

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
        "zoom": "18",  # building-level detail so we get street address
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
    addr = payload.get("address") or {}
    for key in ("state", "region", "state_district", "province"):
        v = addr.get(key)
        if v:
            return v
    return None


def pick_address(payload: dict) -> str | None:
    """Prefer the human-readable one-line address."""
    disp = payload.get("display_name")
    return disp.strip() if disp else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=DEFAULT_DB,
                    help=f"SQLite DB to backfill (default: {DEFAULT_DB})")
    ap.add_argument("--csv", type=Path, default=None,
                    help="if given, regenerate this CSV after backfill")
    ap.add_argument("--only-missing", action="store_true", default=True,
                    help="skip theaters that already have BOTH state and address (default on)")
    ap.add_argument("--all", dest="only_missing", action="store_false",
                    help="re-geocode every theater, even those already populated")
    args = ap.parse_args()

    if not args.db.exists():
        print(f"[error] DB not found: {args.db}")
        return 1

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row

    if args.only_missing:
        rows = conn.execute(
            "SELECT id, external_id, name, latitude, longitude "
            "FROM theaters "
            "WHERE latitude IS NOT NULL AND longitude IS NOT NULL "
            "  AND ((state IS NULL OR state = '') OR (address IS NULL OR address = '')) "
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
    print(f"[backfill] {args.db}: {total} theaters to geocode")
    filled_state = 0
    filled_address = 0
    for i, row in enumerate(rows, 1):
        lat = float(row["latitude"])
        # Some rows have longitude entered as positive by mistake; MX is west.
        lng = float(row["longitude"])
        if lng > 0:
            lng = -lng
        payload = reverse_geocode(lat, lng)
        state = pick_state(payload) if payload else None
        address = pick_address(payload) if payload else None
        if state or address:
            conn.execute(
                "UPDATE theaters SET state = COALESCE(?, state), "
                "                    address = COALESCE(?, address) "
                "WHERE id = ?",
                (state, address, row["id"]),
            )
            conn.commit()
            if state:
                filled_state += 1
            if address:
                filled_address += 1
            marker = "✓" if (state and address) else "◐"
        else:
            marker = "·"
        state_disp = state or "(?)"
        addr_disp = (address[:60] + "…") if address and len(address) > 60 else (address or "(?)")
        print(f"  [{i:>3}/{total}] {marker} {row['external_id']:<40} "
              f"{state_disp:<20} | {addr_disp}")
        # Nominatim: 1 req/sec strict.
        time.sleep(1.1)

    print(f"\n[backfill] filled state on {filled_state}/{total}, "
          f"address on {filled_address}/{total}")

    if args.csv:
        out_rows = conn.execute(
            "SELECT external_id, name, city, state, address, "
            "       latitude, longitude, url "
            "FROM theaters ORDER BY state, city, name"
        ).fetchall()
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["external_id", "name", "city", "state", "address",
                        "latitude", "longitude", "url"])
            for r in out_rows:
                w.writerow(list(r))
        print(f"[csv] wrote {args.csv} with {len(out_rows)} rows")

    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
