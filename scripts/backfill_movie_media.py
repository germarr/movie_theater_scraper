"""Fill in movie artwork, release dates, distributors and original titles.

The daily scrape learns these now, but only for films it happens to see, and
only from the next run onward. This pulls the national catalog directly -- one
request per category, not one per theater -- so existing rows get populated
immediately.

`release_date` is the one that matters most: it is the real theatrical date,
which is what "new this week" has to be judged on. `movies.first_seen_date`
looks like it would do the job and does not -- for most rows it is just the day
scraping started, and for pre-sale titles it can lead the first showtime by a
month.

Safe to re-run: pure UPDATE keyed on external_id, no inserts. Values survive
later scrapes because `upsert_movie` merges them with COALESCE.

Usage:
    uv run python scripts/backfill_movie_media.py
    uv run python scripts/backfill_movie_media.py --dry-run
    uv run python scripts/backfill_movie_media.py --check-urls 5

Args:
    --db PATH        default: ./data/cinepolis.db
    --limit N        catalog page size per category (default 100)
    --check-urls N   after writing, HTTP-check N poster URLs actually resolve
    --dry-run        report what would change, write nothing
"""
from __future__ import annotations
import argparse
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from theater_scraper.chains.cinepolis.api import ApiClient  # noqa: E402
from theater_scraper.chains.cinepolis.apikey import ApiKeyStore  # noqa: E402
from theater_scraper.db import Database  # noqa: E402
from theater_scraper.chains.cinepolis.parse import _release_date, poster_url_from_media  # noqa: E402

DB_PATH = _ROOT / "data" / "cinepolis.db"
CATEGORIES = ("now-playing", "coming-soon")


def _rows_from(payload: dict) -> list[dict]:
    edges = ((payload.get("data") or {}).get("movies") or {}).get("edges") or []
    out = []
    for e in edges:
        node = (e or {}).get("node") or {}
        slug = node.get("id")
        if not slug:
            continue
        out.append({
            "external_id": slug,
            "poster_url": poster_url_from_media(node.get("media")),
            "release_date": _release_date(node.get("releaseDate")),
            "original_name": (node.get("originalName") or "").strip() or None,
            "distributor": (node.get("distributor") or "").strip() or None,
        })
    return out


async def _fetch_all(limit: int) -> list[dict]:
    store = ApiKeyStore(DB_PATH.parent / "apikey.txt")
    seen: dict[str, dict] = {}
    async with ApiClient(store) as api:
        for category in CATEGORIES:
            payload = await api.fetch_catalog(category=category, limit=limit)
            rows = _rows_from(payload)
            print(f"  {category}: {len(rows)} titles")
            # now-playing wins on overlap; it is the more current record.
            for r in rows:
                seen.setdefault(r["external_id"], r)
    return list(seen.values())


async def _check(urls: list[str]) -> None:
    from curl_cffi.requests import AsyncSession
    async with AsyncSession() as s:
        for u in urls:
            try:
                r = await s.get(u, impersonate="chrome124", timeout=25,
                                headers={"referer": "https://cinepolis.com/"})
                body = r.content or b""
                ok = r.status_code == 200 and body[:2] == b"\xff\xd8"
                print(f"  {'ok  ' if ok else 'FAIL'} {r.status_code} {len(body)//1024:>4} KB  {u[-58:]}")
            except Exception as exc:
                print(f"  FAIL {type(exc).__name__}: {str(exc)[:60]}")


def main() -> int:
    parser = argparse.ArgumentParser(prog="backfill-movie-media")
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--check-urls", type=int, default=0,
                        help="HTTP-check N poster URLs after writing")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    print("fetching the national catalog")
    rows = asyncio.run(_fetch_all(args.limit))
    print(f"{len(rows)} distinct titles from the API")

    db = Database(args.db)
    try:
        known = {r["external_id"] for r in db.conn.execute("SELECT external_id FROM movies")}
        matched = unknown = 0
        filled = {"poster_url": 0, "release_date": 0, "original_name": 0, "distributor": 0}
        for r in rows:
            if r["external_id"] not in known:
                unknown += 1
                continue
            matched += 1
            for k in filled:
                if r[k]:
                    filled[k] += 1
            if not args.dry_run:
                db.conn.execute(
                    """
                    UPDATE movies SET
                        poster_url    = COALESCE(?, poster_url),
                        release_date  = COALESCE(?, release_date),
                        original_name = COALESCE(?, original_name),
                        distributor   = COALESCE(?, distributor)
                    WHERE external_id = ?
                    """,
                    (r["poster_url"], r["release_date"], r["original_name"],
                     r["distributor"], r["external_id"]),
                )
        if not args.dry_run:
            db.conn.commit()

        verb = "would update" if args.dry_run else "updated"
        print(f"{verb} {matched} movies already in the database")
        if unknown:
            print(f"  {unknown} catalog titles not in the database yet "
                  f"(they arrive with their first showtime)")
        for k, n in filled.items():
            print(f"  {k:<14} present for {n}/{matched}")

        have = db.conn.execute(
            "SELECT COUNT(*), COUNT(poster_url), COUNT(release_date) FROM movies"
        ).fetchone()
        print(f"  database now: {have[0]} movies, {have[1]} with a poster, "
              f"{have[2]} with a release date")

        if args.check_urls and not args.dry_run:
            urls = [r[0] for r in db.conn.execute(
                "SELECT poster_url FROM movies WHERE poster_url IS NOT NULL LIMIT ?",
                (args.check_urls,),
            )]
            print(f"\nchecking {len(urls)} poster URLs")
            asyncio.run(_check(urls))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
