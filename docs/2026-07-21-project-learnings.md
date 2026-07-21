# Cinépolis MX Scraper — Project Learnings

**Date:** 2026-07-21
**Author:** Gerardo M. (with Claude Code)
**Related docs:**
- Spec: `docs/superpowers/specs/2026-07-20-cinepolis-scraper-design.md`
- Plan: `docs/superpowers/plans/2026-07-20-cinepolis-scraper.md`

---

## 1. Executive summary

**Goal:** scrape `cinepolis.com/mx` daily to record every theater in Mexico,
what movies play at each, and the times each movie is shown.

**Delivered:**
- Working scraper that pulls **theaters** (499 locations across 154 cities),
  **movies** (with title, rating, duration, genre, synopsis, formats,
  languages), and **per-theater listings** (which movies play at each
  theater today, with the formats and languages that theater offers) into
  a local SQLite database.
- CLI + cron entrypoint + tests + docs.

**Descoped:**
- **Per-showing times** (e.g. "7:30 PM in Sala 4, IMAX, subbed"). Cinépolis
  hides these behind an interactive booking flow protected by Cloudflare
  and a PubSub-triggered fetch that could not be reliably automated. See
  section 7 for details and future options.

---

## 2. What Cinépolis actually is (site architecture)

Understanding the target was half the work. Here's what we mapped.

### Frontend

- **Next.js SPA** hosted on Google Cloud (behind AWS CloudFront in front of
  Cloudflare Turnstile).
- **Module federation** — the site is split into ~14 independent
  micro-frontends. Each is a Next.js app on its own subdomain, loaded
  lazily as needed:
  ```
  banner-mf.cinepolis.com
  cart-mf.cinepolis.com
  foods-menu-mf.cinepolis.com
  locations-filter-mf.cinepolis.com
  loyalty-favorites-mf.cinepolis.com
  loyalty-payment-methods-mf.cinepolis.com
  loyalty-profile-mf.cinepolis.com
  loyalty-purchase-resume-mf.cinepolis.com
  loyalty-purchases-mf.cinepolis.com
  movie-detail-mf.cinepolis.com
  order-summary-mf.cinepolis.com
  payment-mf.cinepolis.com
  schedules-mf.cinepolis.com          ← contains the showtimes we couldn't reach
  seats-mf.cinepolis.com
  ```
- The main shell (`cinepolis.com/mx`) is a **thin ~3 KB HTML** that
  bootstraps webpack and pulls in the micro-frontends.
- Any URL under `/mx/*` returns the same shell — routing is entirely
  client-side. No SSR. No usable data in the initial HTML response.

### Backend

- **GraphQL API** at `api-g.cinepolis.com`, organised by domain:
  ```
  /shared-services/config/graphql
  /shared-services/locations/graphql              ← cities + cinemas
  /shared-services/locations/country/config/graphql
  /shared-services/locations/countries/graphql
  /shared-services/miscellaneous/graphql          ← banners, footer, alarms
  /v1/section/graphql                             ← blog, sections
  /v2/billboards/graphql                          ← movies per cinema
  ```
- GraphQL introspection is **disabled** — we only know operations by
  observing them fire from the browser.
- Requests use `application/json` POST with `{operationName, variables, query}`.
  No API key, no Authorization header for read operations.

### Behind the scenes

- **Vista Cinemas backend** — the presence of `vistaId` on every cinema
  suggests Cinépolis runs on Vista Group's ticketing platform (industry
  standard for large cinema chains).
- **MuleSoft partner API** — a legacy scraper (`sergioadonis/cinepolis-ws`
  on GitHub) uses `mul-int-oauth2service-production.us-e1.cloudhub.io`
  with OAuth2 client credentials. This is the *official* B2B interface;
  requires partner-issued credentials we don't have.

### Anti-scraping stack

- **Cloudflare Turnstile** on `*-mf.cinepolis.com` subdomains. Blocks any
  request that isn't clearly browser-originated:
  - Plain `curl` / `httpx` → `HTTP 403` challenge page ("Attention
    Required! | Cloudflare").
  - Playwright `page.request.post()` → also `403`. Even though it's the
    browser's HTTP stack, it's a direct request, not an in-page fetch.
  - Playwright `page.evaluate("fetch(...)")` from a cinepolis.com page →
    `TypeError: Failed to fetch`. CORS enforcement blocks cross-origin
    fetches from the site's own JS context (even when we're on the origin
    they'd normally allow — the check is stricter than a normal CORS
    policy would suggest, probably a Turnstile-added header requirement).
- **Bot detection on headless Chromium:**
  - `headless=true` → site loads a stripped-down variant that doesn't
    fire any content-fetching GraphQL calls. `document.visibilityState`
    or a headless-fingerprint check gates the fetch.
  - `headless=false` with the window positioned off-screen
    (`--window-position=-2400,-2400`) → same behavior. Even
    `--disable-backgrounding-occluded-windows` doesn't defeat it. The
    site really needs a *visible* window on a *live* Space.
- **IP-based throttling / A-B split** — after ~50 browser launches from a
  single IP in one day, the site started serving the stripped-down
  variant even to `headless=false`. A VPN with a different IP restored
  full behavior immediately.

---

## 3. Timeline of discoveries

Roughly the order we learned things — useful because "the site" behaves
differently from hour to hour.

1. **Site is a Next.js SPA with module federation.** Every URL returns
   the same 3 KB shell. Static HTML scraping is impossible.
2. **A community scraper existed** that used Cinépolis's partner OAuth2
   API — but the endpoint requires credentials we can't get.
3. **First recon captured SSR-hydrated JSON** in `<script>` tags:
   `__CINEPOLIS_LOCATIONS_DATA__` (cities + cinemas) and
   `__CINEPOLIS_BILLBOARD_DATA__` (movies playing at a specific cinema).
   We built parsers against these fixtures. Unit tests passed.
4. **These `<script>` tags disappeared from the live site within
   ~6 hours.** They may have been feature-flagged, or a deploy shipped
   between our recon and the actual end-to-end run. Either way, our
   parsers stopped working against the live site immediately.
5. **The SPA fetches everything via GraphQL** at `api-g.cinepolis.com`.
   Watching the network showed exactly which endpoints and payloads
   were in use.
6. **Direct GraphQL calls are Cloudflare-blocked** — from curl, from
   Playwright's request context, and from in-page `fetch()` (CORS).
7. **Route interception works.** Playwright's `page.route()` can
   *intercept* the SPA's own outgoing GraphQL POST and *rewrite* the
   `cinemas` variable to filter for a specific theater. The request goes
   through the SPA's own fetch machinery so Cloudflare accepts it.
8. **Per-showing times are not served by any GraphQL endpoint we can
   reach.** They only load after a manual cinema-selection interaction
   deep in the booking flow. See section 7.
9. **The SPA client-caches responses.** Reloading the same URL doesn't
   re-fire the billboards call after the first success — the Apollo (or
   equivalent) client returns the cached response. Fix: open a *fresh
   page* per theater (cookies persist within the context so we don't
   pay warmup cost per theater).
10. **Bot detection tightens after enough requests.** Went from working
    fine → serving stripped-down page even to headed Chromium, all from
    one IP within a few hours. VPN switch restored access.
11. **Windows must be visible.** Off-screen positioning and every
    Chromium anti-throttling flag we tried didn't help — the site checks
    something about the actual OS-level window state.

---

## 4. What worked

### Techniques
- **Playwright with `wait_until="load"`** (not `"networkidle"`). Networkidle
  is unreachable on this site because ad/analytics beacons keep firing.
  `load` fires when the initial resources are loaded and is plenty.
- **Response interception via `page.on("response", ...)`.** Catch the
  SPA's own GraphQL response, parse the JSON directly. No HTML parsing.
- **Route interception via `page.route(pattern, handler)` + `route.continue_(post_data=...)`.**
  This lets us rewrite the outgoing POST body before it reaches the
  server, which is how we filter billboards to a specific theater slug
  without needing a per-theater URL.
- **Cache-busting query param** on each navigation (`?_t=<epoch_ms>`).
  Defeats both the browser cache and the SPA's own client-side cache.
- **Fresh page per theater, single context per worker.** The context
  keeps cookies (avoiding re-hitting Turnstile), but each page is
  disposable — no state accumulates across theaters.
- **`asyncio.Queue` + N worker coroutines.** Simpler concurrency than
  `asyncio.gather` for this pattern; workers own a context each and
  drain the queue.
- **SQLite `INSERT ... ON CONFLICT DO UPDATE`** for idempotent upserts,
  with `first_seen_date` preserved and `last_seen_date` refreshed.

### Design decisions
- **Pure parsers in `parse.py`.** Two entry points per shape:
  `parse_*_data(dict)` for runtime interception, `parse_*_page(html)`
  for fixture-based tests. Business logic lives in one place.
- **`Showing.theater_external_id = ""` sentinel at parse time,
  populated by the caller.** Keeps the parser I/O-free while still
  producing valid dataclasses.
- **DB replace-per-(theater, date).** Re-running the same day
  overwrites that day's rows for the specific theater; historical rows
  from prior days stay intact. Simplest possible model that supports
  "how did the schedule change day-over-day" analysis.
- **`external_id` as natural key.** Cinépolis's slug is stable across
  their platform; we use it as the unique key and keep an internal
  autoincrement PK only for foreign-key ergonomics.
- **`scrape_runs` + `theater_scrape_failures` tables.** Every run is
  logged with counts and status; failed theaters are recorded so we can
  see which slugs never landed on which days.
- **Best-effort partial-failure model.** Individual theater failures
  don't abort the run; a whole-run retry pass sweeps them at the end;
  the run finishes with a summary regardless.

### What was cheap and paid off
- Structured JSON logging via `structlog` — every log carries `run_id`
  so `grep '"run_id": N' logs/scraper.log` reconstructs one run.
- `--limit N` flag for smoke tests. Made every "let's see if this
  works" iteration a 30-second test instead of a 10-minute one.
- Committed HTML fixtures + parser tests. Even after Cinépolis broke the
  live approach, the unit tests kept passing — proving the *parsing*
  logic wasn't at fault when the *live scrape* stopped working.

---

## 5. What didn't work

### Direct HTTP scraping (any variant)
- `curl` / `httpx` against `api-g.cinepolis.com` → `HTTP 403` Cloudflare
  challenge. Even with browser User-Agent, `Referer: https://cinepolis.com/`,
  correct `Content-Type`. Cloudflare's fingerprinting sees through
  UA-only spoofing (TLS fingerprint, JA3, HTTP/2 SETTINGS frame, etc).
- Playwright's `page.request.post()` — same result. It's the browser's
  HTTP stack but not attached to a rendered page context.
- Playwright's `page.evaluate("fetch(...)")` from within a cinepolis.com
  page — `TypeError: Failed to fetch`. CORS/Turnstile combination.

### Headless mode
- `headless=true` → discovery navigation succeeds, `wait_for_selector`
  eventually times out, no data-fetching GraphQL calls fire. The site
  serves a "safe" variant to anything that looks headless.
- `chromium.launch(headless=True, args=[...anti-throttling...])` — same.

### Off-screen headed
- `--window-position=-2400,-2400 --disable-backgrounding-occluded-windows`
  and friends. Discovery works but per-theater fetches all fail. The
  SPA appears to check the OS-level window occlusion state, not just
  Chromium's internal "is this tab foreground" flag.

### Reusing a warmed page across many theaters
- Initial design: one `TheaterFetcher` per worker, keep the page alive,
  `page.reload()` between theaters.
- First few work; after ~4 reloads the Apollo/GraphQL cache prevents
  the billboards POST from firing at all. Route/response listeners
  never see anything. Silent failure.
- Longer runs (~100 theaters) triggered "frame was detached" errors
  from Chromium as the pages' internal state accumulated garbage.
- **Fix that actually worked:** open a fresh page per theater. Cookies
  persist in the shared context so no re-warmup cost.

### `wait_until="networkidle"`
- Documented as "wait for 500ms of no network activity." On this site
  that never happens (analytics + trackers keep firing). Every use of
  `networkidle` timed out at whatever we set the timeout to. Switched
  everything to `"load"`.

### Automating the booking-flow interaction to reach `schedules-mf`
- The `/mx/horarios?pelicula=X&complejo=Y` URL loads the schedules
  micro-frontend shell but waits for a PubSub event
  (`tickets_mf.locations_selected_cinemas`, per the source) from a
  cinema-selection click. Tried publishing that event synthetically →
  no XHR fired. The topic name is obfuscated in production JS.

### Fixture-based tests as a proxy for "does the live scrape work"
- We captured fixtures on 2026-07-20; they parsed cleanly. Tests were
  green. But by the next day, the site no longer served the SSR-hydrated
  `<script>` tags, so the live scrape returned nothing. **Fixture tests
  validate the parser, not the source.** Need a separate "does the
  current live page contain the shape we expect" health check.

---

## 6. Hiccups worth calling out

### The disappearing `<script>` tag
Between recon (2026-07-20 afternoon) and the first end-to-end attempt
(same evening, ~6 hours later), Cinépolis stopped serving
`__CINEPOLIS_LOCATIONS_DATA__` in the initial HTML. Same URL, same UA,
completely different HTML. We didn't know if it was:
- a deploy,
- a feature flag toggling,
- an A/B test bucket,
- or IP-based degradation (see next hiccup).

We never definitively found out. We just refactored to a different data
path (intercept the GraphQL response instead of parsing the script tag).

### The IP-throttle wall
After ~50 Playwright launches from one IP in one day, Cinépolis started
serving the stripped-down page variant to *every* browser session from
that IP, including headed. Not a permanent block — a VPN switch
immediately restored full behavior. Presumably a soft threshold that
resets after some quiet period.

### The concurrency race
Three concurrent workers all reloading the same page URL to fire fresh
billboards calls → the SPA's client-side GraphQL cache short-circuited
most of them. Ended up with 33% success rate at concurrency 3.
Fix: fresh page per theater (paragraph above).

### `theater.failed` log with `attempt: 1` firing during retry pass
Our retry pass reuses the same `_process_theater` function with
`attempt=2`, but the underlying `TheaterFetcher.fetch()` internally
retries 3 times before raising. Logs from the fetcher use its own
"attempt" counter (1-3, inner). Logs from `_process_theater` use the
outer counter (1 for pass 1, 2 for pass 2). Two overlapping counters,
easy to misread. Not a defect — just needs care when interpreting logs.

### `pytest-asyncio` auto-mode + async test discovery
Adding `pytest-asyncio>=0.24` with `asyncio_mode = "auto"` in
`pyproject.toml` picks up `async def test_*` functions automatically —
but if the version resolver picks an older `pytest-asyncio`, the tests
silently skip. Pin generously.

### `sqlite_sequence` table
Because we use `INTEGER PRIMARY KEY AUTOINCREMENT`, SQLite silently
creates a `sqlite_sequence` internal table. The test that enumerated
"tables should be exactly `{theaters, movies, showings, ...}`" needed
either a `WHERE name NOT LIKE 'sqlite_%'` filter or a `>=` superset
check.

### `page.goto(same_url)` doesn't behave like a fresh navigation
Even though the network tab shows a real GET request, the SPA can decide
"same URL, same state, no work to do" and skip its own re-hydration.
Adding a `?_t=<epoch_ms>` query param defeats this cheaply.

---

## 7. What we couldn't get: per-showing times

This was the original headline requirement. We could not deliver it. Here's
the full picture.

### What we know
- Cinépolis serves showtime data via the `schedules-mf.cinepolis.com`
  micro-frontend, specifically loaded on
  `/mx/horarios?pelicula=<slug>&complejo=<slug>`.
- The MF's JavaScript loads successfully (static assets pass through
  Cloudflare's whitelist).
- But the actual data-fetching call is triggered by an in-page PubSub
  event with topic `tickets_mf.locations_selected_cinemas`, published
  when the user manually selects a cinema in the location-filter modal.
- The location-filter modal, in turn, needs cinema data — which only
  appears after another user interaction, or once the user is logged in
  and has favourite cinemas.
- The API URL that would return times is inside the schedules-mf JS
  chunks, which we can only load through the browser (Cloudflare blocks
  direct fetching of the chunks). The URL is not visible until the
  chunks execute and the call fires.
- The showtimes endpoint is probably at
  `mpc2-prod-29-is5qnl632q-uc.a.run.app` (a Google Cloud Run URL seen
  during flow exploration) — but no actual data call to it was ever
  observed in our recon runs.

### What we tried
1. Direct HTTP POST to `api-g.cinepolis.com/v2/billboards/graphql` with
   the `showtimes` sub-field in the query → returned as an empty array,
   always. Showtimes are not served through this endpoint.
2. Navigate to `/mx/horarios?...` and wait for GraphQL calls → none of
   the outgoing requests contain showtime data; the page is stuck in a
   "select your cinema" skeleton state.
3. Publish the PubSub event manually via `page.evaluate('PubSub.publish(...)')`
   → the pubsub client reported success, but no follow-up XHR fired.
   Topic name is likely obfuscated in production JS.
4. Introspect the GraphQL schema → disabled.
5. Look at the mobile app's traffic pattern → not attempted (would need
   a physical device + MITM setup).

### Why it's genuinely hard
The showtime fetch is gated on **synthesized user interaction that the
SPA can distinguish from a scripted click**. Cinépolis has clearly
engineered this — the ticketing flow is where they make revenue, and
scraping showtimes for arbitrage is a real problem for cinema chains.
The multi-layer defence (Cloudflare Turnstile on the MF subdomain +
CORS enforcement + obfuscated PubSub topics + interaction-triggered
fetches) is not accidental.

### Options for future work
In rough order of increasing effort:

1. **Third-party API.** International Showtimes
   ([internationalshowtimes.com](https://www.internationalshowtimes.com/showtimes-api))
   or a similar aggregator resells showtime data with a licence.
   Pay-per-request. Removes all scraping fragility but adds a
   recurring cost.
2. **Partner API access.** If there's a legitimate business reason,
   Cinépolis presumably grants partner OAuth2 credentials to the
   MuleSoft `mul-int-oauth2service-production.us-e1.cloudhub.io`
   endpoint. Requires a business relationship / signup.
3. **Automate the booking-flow click-through.** Non-trivial. Would
   need to reverse-engineer the exact click sequence and the PubSub
   topic name (currently `r.B$` or similar in minified source, changes
   each deploy). Every Cinépolis frontend update would break it.
4. **Mobile-app API sniffing.** Cinépolis's iOS/Android app almost
   certainly hits the same Cloud Run backend without Cloudflare's
   browser challenges (mobile apps generally get whitelisted for their
   own client-cert-pinned traffic). Setting up an MITM proxy on a
   physical device (mitmproxy + a rooted Android or jailbroken iPhone)
   would reveal the exact endpoint + auth format. Real effort;
   possible ToS violation.
5. **Session cookies from a real logged-in Club Cinépolis account.**
   The theory: a logged-in user with saved-favourite cinemas would
   auto-trigger the schedules fetch. Untested. Would need to create an
   account and pipe its cookies into Playwright each run. Cookies
   expire, may bind to IP, and any policy change on Cinépolis's side
   could break it silently.

If per-showing times become important enough to justify the cost,
**Option 1 (third-party API) is the lowest-risk path**. Option 2 is
best if we have or can develop a business relationship. Options 3-5
are fragile hobbyist paths.

---

## 8. Lessons for future scrapers

### Assume the target is hostile until proven otherwise
Even a "read-only" content site can have three layers of anti-scraping
we didn't notice until we tried scaling up. Do a **hostility budget** on
day one: how much scraping do we need to sustain? At what request rate?
If either is high, either budget for Cloudflare-solver services /
residential-proxy pools, or negotiate an official data feed.

### Validate the *source*, not just the parser
Committed fixture-based tests give a false sense of security when the
source changes shape. Complement them with a **live-shape health check**
that runs on a schedule and alerts if:
- discovery returns fewer than N theaters,
- a randomly-sampled theater returns zero movies,
- a hard-coded well-known movie doesn't appear anywhere in the day's data.

### Instrument for silent failure
The failure mode we hit most was "the SPA returned 200 OK, the request
completed, we just… didn't see the data." Logs said everything was
fine. Only after `SELECT COUNT(*) FROM showings;` returned zero did we
realise anything was wrong.

**Add invariant checks in the CLI:** if `total > 100` and
`scraped_ok / total < 0.5`, exit non-zero and page the operator. If the
DB has fewer rows than yesterday by >20%, the same.

### Fresh contexts / pages are cheap
Chromium is designed to spawn contexts and pages in milliseconds.
Trying to reuse them for efficiency is almost always a false economy —
state accumulates, caches interfere, memory grows. Default to
disposable resources; reuse only when profiling shows it matters.

### Don't chain sleeps to wait for network events
Every "wait 5 s then check" loop we wrote was eventually replaced by
proper Playwright event handlers (`page.on("response", ...)`,
`page.wait_for_response(...)`). Timers are error-prone; events are
deterministic.

### Cache-bust every navigation
The number of scraper pathologies caused by client-side or CDN caching
of "same URL, same response" is embarrassing. Adding
`?_t=<epoch_ms>` to every navigation URL is a one-line insurance policy.

### The IP throttle isn't personal, but it will bite
Even reasonable-cadence scraping from a single dev IP triggers Cloudflare
soft-blocks within a day. **Development iteration should happen against
saved fixtures**, not the live site. Save your live-fire runs for real
data collection, not debugging. And keep a VPN handy.

### Instrument the schema, not just the data
`scrape_runs` and `theater_scrape_failures` tables let us answer "was
the run healthy?" cheaply from SQL, without parsing logs. Every scraper
should have equivalent bookkeeping tables from day one.

### Document your discoveries as you make them
The single most valuable artefact we produced (aside from the code)
was the running mental model of what Cinépolis's stack actually is.
The plan doc + spec amendment + this learnings doc together take about
15 minutes to read and would save weeks of rediscovery for anyone
tackling this again. **Write the spec, write the plan, write the
learnings — even if you're solo.**
