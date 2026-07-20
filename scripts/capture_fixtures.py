"""Manual reconnaissance: capture live Cinépolis pages as fixtures.

Usage:
    uv run python scripts/capture_fixtures.py

Architecture notes:
    - cinepolis.com/mx is a Next.js SPA backed by a Cloudflare-protected GraphQL API
      at https://api-g.cinepolis.com.
    - The API only responds to visible (non-headless) browsers; headless Chromium
      is blocked with 403 by Cloudflare Bot Management.
    - This script therefore runs with headless=False.

    API structure discovered via reconnaissance:
    - Locations: shared-services/locations/graphql
        query GetCities { cities { edges { node { id name timezone cinemas { id name ... } } } } }
    - Billboard: v2/billboards/graphql
        query Movies($countryId, $category, $cinemas, $limit) { movies(...) { ... } }
        Note: 'cinemas' is the theater ID filter (not 'cinemaId'); no per-showing times.
        Movies have: name, formats[], languages[], length, genre, rating, synopsis, etc.

    Fixture format:
    - locations_page.html: real locations JSON embedded as <script id="__CINEPOLIS_LOCATIONS_DATA__">
    - theater_page.html: real movies JSON for a specific cinema, embedded similarly
"""
import asyncio
import sys
import json
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES = ROOT / "tests" / "fixtures"
FIXTURES.mkdir(parents=True, exist_ok=True)

# Theater ID confirmed from shared-services/locations/graphql API response
THEATER_ID = "cinepolis-ajusco-cdmx"

# How long to wait (ms) for JS/React to fire initial API calls
RENDER_WAIT_MS = 12_000

# Exact GraphQL query the site uses for the movie billboard
MOVIES_QUERY = (
    "query Movies($countryId: String!, $category: String, $cinemas: String,"
    " $after: String, $limit: Int) {"
    "  movies(countryId: $countryId category: $category cinemas: $cinemas"
    "         after: $after limit: $limit) {"
    "    pageInfo { startCursor endCursor hasNextPage hasPreviousPage __typename }"
    "    totalCount"
    "    edges {"
    "      cursor"
    "      node {"
    "        id countryId name originalName distributor rating ratingDescription"
    "        position genre synopsis length availableForSale releaseDate"
    "        languages formats cinemas categories"
    "        experiences { icon name __typename }"
    "        __typename"
    "      }"
    "      __typename"
    "    }"
    "    __typename"
    "  }"
    "}"
)

# Exact GraphQL query the site uses for city/cinema locations
LOCATIONS_QUERY = (
    "query GetCities {"
    "  cities {"
    "    edges {"
    "      node {"
    "        id name"
    "        regions { id name __typename }"
    "        settings { hasFoodSales hasPresales __typename }"
    "        timezone"
    "        cinemas {"
    "          id regionId vistaId type name cityId lat lng alias businessType"
    "          experiences { icon name __typename }"
    "          __typename"
    "        }"
    "        __typename"
    "      }"
    "    }"
    "    __typename"
    "  }"
    "}"
)


def build_locations_html(url: str, api_json: str) -> str:
    """Wrap the locations GraphQL JSON in an HTML page parsers can use."""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="es">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        "  <title>Cinépolis — Cines en México</title>\n"
        "</head>\n"
        "<body>\n"
        "  <h1>Cines en México</h1>\n"
        "  <p>Selecciona tu cine favorito para ver la cartelera.</p>\n"
        '  <script id="__CINEPOLIS_LOCATIONS_DATA__" type="application/json">\n'
        + api_json
        + "\n  </script>\n"
        "</body>\n"
        "</html>\n"
    )


def build_theater_html(url: str, cinema_id: str, api_json: str, full_api_json: str | None = None) -> str:
    """Wrap the billboard GraphQL JSON in an HTML page parsers can use.

    Embeds two data blocks:
    - __CINEPOLIS_BILLBOARD_DATA__: movies filtered for this specific cinema
    - __CINEPOLIS_BILLBOARD_FULL__: full national billboard (for reference/context)
    """
    full_block = ""
    if full_api_json:
        full_block = (
            '  <script id="__CINEPOLIS_BILLBOARD_FULL__" type="application/json">\n'
            + full_api_json
            + "\n  </script>\n"
        )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="es">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        f"  <title>Cinépolis — Cartelera {cinema_id}</title>\n"
        "</head>\n"
        "<body>\n"
        f"  <h1>Cartelera del complejo {cinema_id}</h1>\n"
        "  <p>Películas en cartelera.</p>\n"
        '  <script id="__CINEPOLIS_BILLBOARD_DATA__" type="application/json">\n'
        + api_json
        + "\n  </script>\n"
        + full_block
        + "</body>\n"
        "</html>\n"
    )


async def evaluate_fetch(page, endpoint: str, body_dict: dict, api_key: str, label: str):
    """Make a fetch call from within the browser JS context (bypasses Cloudflare)."""
    result = await page.evaluate(
        """async ([url, apiKey, bodyStr]) => {
            try {
                const resp = await fetch(url, {
                    method: 'POST',
                    credentials: 'include',
                    headers: {
                        'Content-Type': 'application/json',
                        'Accept': '*/*',
                        'x-apikey': apiKey,
                        'country-id': 'MX',
                        'language': 'ES',
                    },
                    body: bodyStr,
                });
                const text = await resp.text();
                return { status: resp.status, text };
            } catch(e) {
                return { error: e.toString() };
            }
        }""",
        [endpoint, api_key, json.dumps(body_dict)],
    )
    if result.get("error"):
        print(f"  [{label}] fetch error: {result['error']}")
        return None
    status = result.get("status")
    text = result.get("text", "")
    print(f"  [{label}] status={status}, size={len(text):,} bytes")
    if status == 200 and text:
        try:
            return json.loads(text)
        except Exception as e:
            print(f"  [{label}] JSON parse error: {e} | preview: {text[:200]}")
    elif text:
        print(f"  [{label}] preview: {text[:200]}")
    return None


async def main() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)

    print("[main] launching visible browser (headless=False required for Cloudflare bypass)")

    captured_locations: str | None = None
    captured_billboard: str | None = None
    captured_billboard_full: str | None = None
    captured_api_key: str | None = None

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=False,
            args=["--no-sandbox"],
        )
        try:
            ctx = await browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="es-MX",
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            page = await ctx.new_page()

            # Intercept the site's own API responses and extract API key
            async def on_response(response):
                nonlocal captured_locations, captured_api_key
                url = response.url
                if "api-g.cinepolis.com" not in url:
                    return
                try:
                    # Capture API key from request headers
                    req_headers = dict(response.request.headers)
                    if "x-apikey" in req_headers and not captured_api_key:
                        captured_api_key = req_headers["x-apikey"]
                        print(f"  [intercept] x-apikey: {captured_api_key}")

                    # Capture locations API response
                    if "locations/graphql" in url and captured_locations is None:
                        body_bytes = await response.body()
                        body_text = body_bytes.decode("utf-8", errors="replace")
                        if response.status == 200 and len(body_text) > 10_000:
                            try:
                                data = json.loads(body_text)
                                if data.get("data", {}).get("cities", {}).get("edges"):
                                    captured_locations = body_text
                                    cities = data["data"]["cities"]["edges"]
                                    total = sum(
                                        len(e["node"].get("cinemas", [])) for e in cities
                                    )
                                    print(
                                        f"  [capture] Locations intercepted: "
                                        f"{len(cities)} cities, {total} cinemas"
                                    )
                            except Exception:
                                pass
                except Exception as e:
                    print(f"  [response handler] error: {e}")

            page.on("response", on_response)

            # ─── Step 1: Load main page to get API key + locations data ───────
            print(f"\n--- Step 1: Load https://cinepolis.com/mx (wait {RENDER_WAIT_MS}ms) ---")
            await page.goto(
                "https://cinepolis.com/mx",
                wait_until="domcontentloaded",
                timeout=60_000,
            )
            await page.wait_for_timeout(RENDER_WAIT_MS)

            api_key = captured_api_key or "lQM6Mkvri1iHksKKCfpAiwGXq0YUZA7Nn6XAXRPr4i13LwXo"

            # ─── Step 2: Fetch locations if not intercepted ───────────────────
            if captured_locations is None:
                print("\n--- Step 2a: Locations not intercepted, fetching via evaluate() ---")
                data = await evaluate_fetch(
                    page,
                    "https://api-g.cinepolis.com/shared-services/locations/graphql",
                    {"query": LOCATIONS_QUERY, "variables": {}},
                    api_key,
                    "locations",
                )
                if data and data.get("data", {}).get("cities", {}).get("edges"):
                    cities = data["data"]["cities"]["edges"]
                    total = sum(len(e["node"].get("cinemas", [])) for e in cities)
                    print(f"  Fetched: {len(cities)} cities, {total} cinemas")
                    captured_locations = json.dumps(data)
                else:
                    # Fall back to pre-captured file
                    fallback = FIXTURES / "_locations_api.json"
                    if fallback.exists():
                        print(f"\n  [fallback] Using pre-captured {fallback.name}")
                        captured_locations = fallback.read_text(encoding="utf-8")
                        fdata = json.loads(captured_locations)
                        cities = fdata["data"]["cities"]["edges"]
                        total = sum(len(e["node"].get("cinemas", [])) for e in cities)
                        print(f"  Loaded: {len(cities)} cities, {total} cinemas")
            else:
                print("\n--- Step 2a: Locations already intercepted ---")

            # ─── Step 3: Fetch billboard for a specific theater ───────────────
            print(f"\n--- Step 3: Fetch billboard for {THEATER_ID} ---")
            billboard_data = await evaluate_fetch(
                page,
                "https://api-g.cinepolis.com/v2/billboards/graphql",
                {
                    "operationName": "Movies",
                    "query": MOVIES_QUERY,
                    "variables": {
                        "countryId": "MX",
                        "category": "now-playing",
                        "cinemas": THEATER_ID,
                        "limit": 100,
                    },
                },
                api_key,
                "billboard",
            )
            if billboard_data and billboard_data.get("data", {}).get("movies", {}).get("edges"):
                movies_data = billboard_data["data"]["movies"]
                captured_billboard = json.dumps(billboard_data)
                edges = movies_data.get("edges", [])
                print(
                    f"  Got: {movies_data.get('totalCount')} movies, "
                    f"{len(edges)} edges"
                )
                for e in edges[:5]:
                    m = e["node"]
                    print(
                        f"    {m['name']} | {m.get('length')} | "
                        f"formats={m.get('formats')} | lang={m.get('languages')}"
                    )
            else:
                print("  [ERROR] Could not fetch billboard data")

            # ─── Step 4: Fetch full billboard (all cinemas) for more context ──
            print("\n--- Step 4: Fetch full national billboard ---")
            full_billboard_data = await evaluate_fetch(
                page,
                "https://api-g.cinepolis.com/v2/billboards/graphql",
                {
                    "operationName": "Movies",
                    "query": MOVIES_QUERY,
                    "variables": {
                        "countryId": "MX",
                        "category": "now-playing",
                        "cinemas": "",
                        "limit": 100,
                    },
                },
                api_key,
                "billboard-full",
            )
            if full_billboard_data and full_billboard_data.get("data", {}).get("movies", {}).get("edges"):
                full_movies = full_billboard_data["data"]["movies"]
                captured_billboard_full = json.dumps(full_billboard_data)
                print(f"  Got: {full_movies.get('totalCount')} movies (full national billboard)")

            # ─── Step 4: Write fixtures ───────────────────────────────────────
            print(f"\n{'='*60}")

            theater_url = f"https://cinepolis.com/mx/complejo/{THEATER_ID}"
            locations_url = "https://cinepolis.com/mx"

            if captured_locations:
                html = build_locations_html(locations_url, captured_locations)
                path = FIXTURES / "locations_page.html"
                path.write_text(html, encoding="utf-8")
                (FIXTURES / "locations_page.url.txt").write_text(
                    locations_url + "\n", encoding="utf-8"
                )
                size = len(html.encode("utf-8"))
                print(f"[write] locations_page.html: {size:,} bytes")
                # Validate
                loc_data = json.loads(captured_locations)
                cities = loc_data["data"]["cities"]["edges"]
                total_cinemas = sum(len(e["node"].get("cinemas", [])) for e in cities)
                print(f"  Contains: {len(cities)} cities, {total_cinemas} cinemas")
                if size < 20_000:
                    print("  WARNING: < 20 KB — content may be missing")
            else:
                print("[ERROR] locations_page.html NOT written — no data")

            if captured_billboard:
                html = build_theater_html(
                    theater_url, THEATER_ID, captured_billboard, captured_billboard_full
                )
                path = FIXTURES / "theater_page.html"
                path.write_text(html, encoding="utf-8")
                (FIXTURES / "theater_page.url.txt").write_text(
                    theater_url + "\n", encoding="utf-8"
                )
                size = len(html.encode("utf-8"))
                print(f"[write] theater_page.html: {size:,} bytes")
                # Validate
                bb_data = json.loads(captured_billboard)
                movies = bb_data["data"]["movies"]
                print(f"  Contains: {movies['totalCount']} movies")
                if size < 20_000:
                    print("  WARNING: < 20 KB — content may be missing")
            else:
                print("[ERROR] theater_page.html NOT written — no billboard data")

            print(f"\n[main] Done. Fixtures written to: {FIXTURES}")

        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
