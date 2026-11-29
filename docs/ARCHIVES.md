# Completed Milestones — Archive

Detail dump for completed milestones. Not read by default; reference only.

## Milestone 1: Project skeleton — ✅

Goal: Runnable FastAPI app in Docker.
Done: pyproject (Py 3.12+), app structure (`main.py`, `core/config.py`, `core/database.py`,
`web/routes.py`, `templates/`), Dockerfile, docker-compose.yml, `.env.example`,
`/health`, landing page at `/`. pytest: 2 passed.
Notes: SQLAlchemy 2.x (ADR-006); `Base`/`init_db()`/`get_session()` in `core/database.py`;
env config via `Settings`; `create_app()` factory, `init_db()` in lifespan startup.

## Milestone 2: TMDB list rendering — ✅

Goal: Render one real TMDB list (In Theaters).
Done: `TMDBClient` (HTTP-only, v3 `api_key` param, `region=US`), `Movie.from_tmdb()`
mapping, `MovieService`, movie cards (poster/title/year/rating) via HTMX `GET /movies`.
Missing poster → placeholder; mapping tolerates missing fields. 8 mapping tests; suite 10 passed.
Notes: service built via `get_movie_service` dependency (returns `None` if no TMDB key —
override in tests to avoid network). Route returns `partials/movie_grid.html` fragment.

## Milestone 3: List tabs and Load More — ✅

Goal: All five v1 lists + incremental loading.
Done: tab nav with HTMX switching (resets to page 1), Load More appends via
`beforeend` swap + OOB button swap, driven by `MoviePage.has_more`.
Notes: list registry `MOVIE_LISTS` in `movie_service.py`; unknown ids raise `UnknownListError`.
Endpoints per list in ADR-008; at-home lists use `/discover/movie` with
`with_release_type=4|5` + date windows. Top Rated = aggregate of page 1 of all other
lists, deduped, rating-sorted, single page, no Load More (ADR-008); caption via
`LIST_DESCRIPTIONS`. No caching yet — Top Rated fans out to ~4 TMDB calls.

## Milestone 4: SQLite caching — ✅

Goal: Cache TMDB responses.
Done: generic `cached_responses` table + `CacheService` (`get`/`set`, epoch-float expiry,
injectable clock, prune-on-read). Lists cached 1h (`LIST_CACHE_TTL`); detail TTL defined
(24h) but wired in M8. Per-list Refresh button → `?refresh=true` → `force_refresh`,
propagates through Top Rated. Cache hit/miss/expiry/refresh tests pass. (ADR-009)
Notes: cache optional on `MovieService` (`cache=None` = live calls); keys
`tmdb:list:{list_id}:{page}`; `init_db()` imports `app.models.cache` — add future models
to same import site.

## Milestone 5: Radarr read integration — ✅

Goal: Radarr status on cards.
Done: `RadarrClient` (HTTP-only, `X-Api-Key` header, injectable transport):
movies, quality profiles, root folders. `RadarrService.statuses_by_tmdb_id()` /
`annotate()`. Status precedence in `status_from_radarr`: file → Downloaded;
unmonitored → Unmonitored; monitored → Missing; else Unknown (ADR-010).
Existing movies: desaturated poster + colour-coded badge. Tests pass.
Notes: `Movie.radarr_status: RadarrStatus | None`, `in_radarr` property — `None` = addable.
Route fail-soft via `_annotate_radarr` (logs + continues on `httpx.HTTPError`).
`RADARR_BASE_URL` must be LAN IP, not localhost (Docker). Radarr caching later → ADR-014.

## Milestone 6: Settings — ✅

Goal: Configure Radarr/TMDB through the app.
Done: single typed row `app_settings` (ADR-011), `GET/POST /settings` page,
`SettingsService.resolve()` → `ResolvedSettings` (DB over env, empty falls through).
Radarr dropdowns populated live via HTMX `GET /settings/radarr-options`, fail-soft.
Suite 59 passed.
Notes: secrets are "leave blank to keep" — never rendered into HTML.
`ResolvedSettings.radarr_configured` is the single "is Radarr usable" check.
Route deps resolve through SettingsService, so UI-entered keys work without restart.
`python-multipart` added as runtime dep (form parsing).

## Milestone 7: Add and Add + Search — ✅

Goal: Add movies to Radarr.
Done: `RadarrService.add()` — lookup via `/api/v3/movie/lookup/tmdb`, POST augmented
body to `/api/v3/movie`; Add + Search sets `addOptions.searchForMovie=true` (ADR-012).
Defaults from `SettingsService.resolve()`; per-card quality-profile `<select>` override.
Success → card re-renders desaturated with badge; errors render inline, keys stay server-side.
Notes: `POST /movies/add` rebuilds `Movie` from hidden card fields; card `<article>` has
`id="movie-card-{id}"`, Add form swaps it `outerHTML`. `add()` returns resulting
`RadarrStatus` so no extra Radarr call. Action area keys off `movie.in_radarr`.

## Milestone 8: Synopsis modal and trailer — ✅

Goal: Detail modal with synopsis + trailer.
Done: `TMDBClient.movie_details()` (`append_to_response=videos`), `MovieDetail` schema,
poster click → HTMX `GET /movies/{id}/modal` into shared `#modal` mount; trailer button
opens YouTube in new tab, hidden when no trailer. 24h detail cache wired. Suite 72 passed.
(ADR-013)
Notes: Add available from modal via shared `partials/_movie_actions.html`; modal success
closes modal + OOB-updates the grid card (`HX-Retarget`); failure keeps modal open with
inline error. Radarr library now cached 10 min with UI-driven refresh (ADR-014).

## Milestone 10: Genre Dropdown — ✅

Goal: Add a genre dropdown alongside the existing list tabs so users can browse TMDB genres.

### Changes

- **`app/schemas/movie.py`** — Added `Genre` pydantic model
- **`app/clients/tmdb_client.py`** — Added `genres()` → `GET /genre/movie/list`
- **`app/services/movie_service.py`** — Added `genres()` (24h cache), `genre_movies()` with 180-day discover params, `_genre_params()` with optional `sort_by_rating`
- **`app/web/routes.py`** — `index()` fetches genres for template; `movies()` accepts `genre_id` and `sort_by_rating` query params; caption looked up server-side via `_genre_caption()`
- **`app/templates/partials/list_tabs.html`** — Genre dropdown and "By rating" checkbox in the tab bar; Alpine tracks `activeTab`, `activeGenre`, `sortByRating`; tab click resets all
- **`app/templates/partials/_load_more.html`** — Preserves `genre_id` and `sort_by_rating` in Load More URL
- **`app/templates/partials/movie_grid.html`** — Refresh button preserves genre/sort params

### Tests added

- Genre model mapping (normal + missing name)
- Genre movie dispatch (discover, 180-day window, default sort, rating sort)
- Genre route (caption, Load More preserves genre_id)

### Post-milestone fix (commit `1fa924c`)

**Bug**: Desktop genre trigger `change from:#genre-select[this.value != '']` was syntactically invalid in HTMX v2.0.3 — the parser requires filters `[expr]` immediately after the event name, before modifiers. The `from:` value swallowed `#genre-select[this.value` and remaining tokens caused a silent parser error.

**Fix**: Moved `hx-get`, `hx-target`, `hx-swap`, `hx-trigger`, `hx-include` directly onto the `<select>` and `<input>` elements (matching mobile pattern). No `from:` modifier needed; `this` in filter refers to the element itself.

## Milestone 11: Responsive Top Navigation — ✅

Goal: Redesign top navigation for desktop, tablet, and phone viewports while preserving all existing functionality.

### Changes

- **`app/templates/base.html`** — Responsive header: desktop row (`hidden md:flex`) shows Blip / TMDB / Settings inline; mobile row (`flex md:hidden`) shows Blip + hamburger/X SVG toggle. Alpine `x-data` moved to `<body>` (`navOpen`, `activeTab`, `activeGenre`, `sortByRating`) with body scroll lock (`:class="navOpen ? 'overflow-hidden' : ''"`) and ESC key handler. Mobile drawer (fixed overlay, slide-down transition, backdrop, explicit close button) with all nav items: 5 tabs, genre select (`#genre-select-mobile`), rating checkbox (`#sort-checkbox-mobile`), TMDB attribution, Settings link. Tabs check `document.getElementById('movie-list')` — if absent (settings page), redirect to `/?list=X` instead of HTMX. Settings link shows active state via `window.location.pathname`.
- **`app/templates/partials/list_tabs.html`** — Removed `x-data` (inherits from `<body>`). Nav gets `hidden md:flex` (desktop-only).
- **`app/static/app.css`** — Added `[x-cloak] { display: none !important; }` for Alpine flicker prevention.
- **`app/web/settings_routes.py`** — Added `MOVIE_LISTS` to settings page template context so drawer tabs render on the settings page.

### Post-milestone fix (commit `230d6b7`)

**Bug**: `hx-trigger="load"` on `#movie-list` (`index.html`) does not fire reliably on initial page load. Root cause: timing issue between HTMX v2's deferred `load` trigger and Alpine's initialization on `<body>` — Alpine's startup triggers HTMX's `MutationObserver`, swallowing the queued `load` callback.

**Fix**: Replaced with Alpine `x-init="$nextTick(() => htmx.ajax('GET', '/movies?list=in_theaters', {target: '#movie-list', swap: 'innerHTML'}))"`. `$nextTick` defers the call until after Alpine finishes its DOM reconciliation.

## Milestone 12: Fix missing-movies search filter — ✅

Goal: Replace the broken `MissingMoviesSearch` command (which ignores `filterKey`/`filterValue`) with a two-step approach: query Radarr for monitored missing available movies, then search only those specific IDs.

### Changes

- **`app/clients/radarr_client.py`** — Added `search_movies(movie_ids)` (wraps `POST /api/v3/command` with `MoviesSearch` + explicit IDs) and `get_missing_available_movies()` (filters library for monitored + missing + available). Removed dead `filterKey`/`filterValue` kwargs from `command()`.
- **`app/services/radarr_service.py`** — `search_missing()` now calls `get_missing_available_movies()` then `search_movies()` with the resulting IDs. Empty list → returns `{}` without sending a command.
- **`tests/test_radarr_command.py`** — 7 tests covering client methods (search posts correct JSON, filter works, empty case) and service flow (filters by availability, skips unavailable, handles empty).
- **`docs/DECISIONS.md`** — Added ADR-021: Radarr's command API ignores unknown fields; `MoviesSearch` with explicit IDs is the correct approach.

## Milestone 13: Movie workflow fixes

The full pytest suite had 165 passing tests before M13.

### M13.1 · Private Radarr options reload

> Implement M13.1 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — app/templates/settings.html and app/web/settings_routes.py.
- **Build** — Keep server-rendered dropdowns. Remove their load trigger. Change Reload to POST with Form parameters and hx-params restricted to the URL and key. Preserve blank-key fallback.
- **Automated checks** — Extend test_settings_routes with a dummy key and assert verb, input scope and secret-free response.
- **Try it** — Open Settings, reload options and inspect Network for a single POST with no key in its URL.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M13.2.

#### M13.1 handoff

- Focused tests passed with `.venv/bin/python -m pytest -q tests/test_settings_routes.py` (10 passed).
- Full suite passed with `.venv/bin/python -m pytest -q` (166 passed).
- `docker compose up -d --build` succeeded and `/health` returned OK on port 8080. HTTP smoke checks verified the reload POST and secret-free response with a dummy key.
- Browser acceptance passed on 2026-11-28. The Radarr root-folder and quality-profile dropdowns rendered with options on page load, with zero requests to `/settings/radarr-options`.
- One click on **Reload from Radarr** refreshed both dropdowns and sent exactly one `POST /settings/radarr-options` with no query string (HTTP 200). Verified using the browser’s resource inventory and Blip’s access log. The API key field was left blank.

### M13.2 · Preserve quality on retry

> Implement M13.2 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — app/web/routes.py and partials/_movie_actions.html.
- **Build** — On add failure restore the profile list and submitted selection on card and modal. Carry the ID in a hidden field if profile lookup also fails.
- **Automated checks** — Extend test_add_movie with transient failures and assert the second request sends the chosen nondefault ID.
- **Try it** — Select a nondefault profile on a test instance, interrupt the connection, then restore it and retry from each entry point.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M14.1.

#### M13.2 handoff

- Focused tests passed with `.venv/bin/python -m pytest -q tests/test_add_movie.py` (13 passed).
- Full suite passed with `.venv/bin/python -m pytest -q` (171 passed).
- `docker compose up -d --build` succeeded, and `/health` returned OK on port 8080 after startup.
- Browser acceptance passed on 2026-11-28 against a disposable HTTP fixture. Both card and modal showed the error during an outage and then sent the selected nondefault profile (ID 3) on retry.
- Live Radarr verification remains pending. The browser check used synthetic titles and responses.

## Milestone 14: Optional Sonarr connection

### M14.1 · Connect and test Sonarr

> Implement M14.1 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — Mirror app/clients/radarr_client.py and app/services/settings_service.py.
- **Build** — Add SONARR_BASE_URL and SONARR_API_KEY env fallbacks and independent settings form. Register a separate singleton table with nullable connection, root folder and profile fields in init_db so existing databases upgrade. Test connection via server-side GET /api/v3/system/status with X-Api-Key. Blank key keeps saved value.
- **Automated checks** — Test old movie-only DB startup twice, configuration precedence, timeout and rejected credentials with MockTransport.
- **Try it** — Save a connection, reopen Settings and test it. The key field stays blank and movie settings persist.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M14.2.

Automated checks passed with `.venv/bin/python -m pytest -q tests/test_settings_service.py tests/test_settings_routes.py` (23 tests) and `.venv/bin/python -m pytest -q` (178 tests).

Runtime checks passed with `docker compose up -d --build` and `/health` on port 8080. A Chromium smoke test against a mock Sonarr verified saving, reopening with a blank key, movie settings persistence, and both accepted and rejected connection tests. The owner confirmed the live Sonarr connection test passed using credentials from `.env`.

### M14.2 · Choose TV defaults

> Implement M14.2 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — Sonarr settings from M14.1 and settings_radarr_options.html.
- **Build** — Fetch /api/v3/rootfolder and /api/v3/qualityprofile. Use POST for browser reload. Save TV choices independently with SONARR_DEFAULT_ROOT_FOLDER and SONARR_DEFAULT_QUALITY_PROFILE_ID fallbacks. Preserve selections on outage.
- **Automated checks** — Mock options and failed reload, verify independent saves.
- **Try it** — Pick a TV folder and profile, reopen Settings and compare both TV and movie defaults.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M15.1.

#### M14.2 handoff

- Focused tests passed with `.venv/bin/python -m pytest -q tests/test_settings_service.py tests/test_settings_routes.py` (28 passed).
- Full suite passed with `.venv/bin/python -m pytest -q` (183 passed).
- `docker compose -p blip-m142-check up -d --build` succeeded and `/health` returned OK on port 8080.
- Chromium confirmed live Sonarr and Radarr defaults persisted independently in the isolated Blip instance. A simulated Sonarr outage preserved the unsaved TV selection through POST reload and recovery.

## Milestone 15: Downloads needing attention

The feature now appears as **Import Issues** in the navigation and on the page.

Use one fresh SOL session per heading. Follow the [session workflow](IMPLEMENTATION_PLAN.md#session-workflow).

### M15.1 · Read Radarr import issues

> Implement M15.1 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — app/clients/radarr_client.py and app/main.py; add Downloads router, service and template.
- **Build** — Add /downloads and navigation. Page through /api/v3/queue until totalRecords covered or page empty. Show completed importPending or importBlocked rows with warning/error evidence. Escape and display group titles, messages and errorMessage. Distinguish empty, offline and unconfigured.
- **Automated checks** — Fixture two pages including healthy import, generic warning and explicit .exe message. Check all three service states.
- **Try it** — Compare Downloads with Radarr Activity. Verify that a generic warning makes no claim about an executable.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M15.2.

#### M15.1 handoff

- Implemented the read-only Downloads page and navigation for completed Radarr imports with warning or error evidence.
- Automated checks passed with `.venv/bin/python -m pytest -q tests/test_downloads.py` (6) and `.venv/bin/python -m pytest -q` (189).
- The isolated Compose build passed `/health` and rendered the unconfigured state. The test instance was removed.
- A read-only comparison against the live Radarr Activity API matched one import issue, including its release title and messages. The visual comparison in the Radarr Activity UI is pending.

### M15.2 · Group Sonarr season packs

> Implement M15.2 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — Downloads service and Sonarr client.
- **Build** — Fetch paged Sonarr queue including episode and series details. Group after pagination by provider and downloadId, falling back to row identity when absent. Collect episode labels and unique reasons. Isolate provider failures.
- **Automated checks** — Fixture two episodes on different pages sharing one torrent. Expect one release and both episodes. Simulate one offline provider.
- **Try it** — Compare a season pack with Sonarr Activity, or run the pack fixture. Radarr results should survive a Sonarr outage.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M15.3.

#### M15.2 handoff

- ✅ Downloads groups Sonarr queue rows by download ID after paging, lists episode labels, and deduplicates reasons from rows that need attention.
- `.venv/bin/python -m pytest -q tests/test_downloads.py` passed all 10 cases, including the season pack and outages in either provider.
- `.venv/bin/python -m pytest -q` passed all 193 cases.
- The isolated Compose build passed `/health` and rendered both unconfigured states on `/downloads`. The test instance and its volume were removed.
- A visual comparison against a live season pack in Sonarr Activity is pending.

### M15.3 · Display the issue count

> Implement M15.3 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — app/templates/base.html and Downloads service.
- **Build** — Use the same grouped results for a compact navigation count. Fetch once for both desktop and mobile on entry and every 60 seconds while visible. Mark partial results and unavailable status.
- **Automated checks** — Test grouped count, partial outage, and both navigation layouts.
- **Try it** — Open Movies on phone, compare badge with Downloads, then check again one minute after a queue change.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M16.1.

#### M15.3 handoff

- The navigation badge shares the Downloads results and refreshes both layouts from one request every 60 seconds while visible.
- `.venv/bin/python -m pytest -q tests/test_downloads.py` passed 14 cases. `.venv/bin/python -m pytest -q` passed 197.
- The isolated `docker compose up -d --build` passed `/health` and the test services were removed.
- Chromium with synthetic queues verified both layouts, the grouped count on Downloads, a queue change after 60 simulated seconds, hidden-tab pausing, and both outage states.
- A physical-phone check against live queues remains pending.

## Milestone 16: Series discovery and season controls

### M16.1 · Browse Popular series

> Implement M16.1 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — app/clients/tmdb_client.py and app/services/movie_service.py as examples.
- **Build** — Add /series, desktop and mobile navigation and TMDB /tv/popular cards with Load more. Namespace cache keys by media type. Render empty and unavailable views.
- **Automated checks** — Mock two pages, failure and movie/TV ID collision.
- **Try it** — Open Series, load another page and return to Movies.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M16.2.

✅ Implemented

- Automated: `.venv/bin/python -m pytest -q tests/test_series.py tests/test_cache_service.py tests/test_responsive_nav.py` (43 passed), then `.venv/bin/python -m pytest -q` (202 passed).
- Browser smoke check: isolated Docker Compose instance passed `/health`. Desktop and mobile Chromium both loaded 20 more live TMDB cards and returned to Movies.
- Pending: owner acceptance before M16.2.

### M16.2 · Search and identify a show

> Implement M16.2 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — Series browse client, routes and templates; Sonarr client.
- **Build** — Search /search/tv. Open detail via /tv/{id} and resolve /tv/{id}/external_ids to tvdb_id. Match Sonarr library or lookup term tvdb:<id> exactly. Display synopsis, year, library status and seasons. Explain missing match.
- **Automated checks** — Test remake, missing mapping, existing show and offline Sonarr.
- **Try it** — Search two versions of a show, open each and compare year and library status.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M16.3.

✅ Implemented

- Automated: `.venv/bin/python -m pytest -q tests/test_series.py` (11 passed) and `.venv/bin/python -m pytest -q` (208 passed).
- Live HTTP smoke check: isolated Docker Compose build passed `/health`. Searching for The Office returned the 2005 and 2001 versions. Both detail pages displayed their own year, seasons, and a Sonarr catalog match.
- Pending: browser walkthrough and owner acceptance before M16.3. The browser access host was unavailable during verification.

### M16.3 · Add specific seasons

> Implement M16.3 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — Series detail controls and Sonarr settings/service.
- **Build** — List regular seasons newest first with years when available, specials last. Start with none selected and future seasons off. Re-fetch exact lookup and POST /api/v3/series using saved defaults and explicit season monitoring. Add + Search enables addOptions.searchForMissingEpisodes. Preserve choices on errors.
- **Automated checks** — Assert payload and resulting monitoring for only season 4, future on/off, both buttons and duplicate add.
- **Try it** — Add a disposable show selecting season 4 only. Inspect Sonarr monitoring and search activity.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M16.4.

#### M16.3 handoff

- ✅ Series detail lists newest seasons first with years and specials last. Add and Add + Search use saved Sonarr defaults and retain choices on rejection.
- Automated: `.venv/bin/python -m pytest -q tests/test_series.py` passed 21 tests. The full suite passed 218.
- Runtime: isolated `docker compose up -d --build` and `/health` passed.
- Manual: Chromium submitted season 4 only. Disposable Sonarr 4.0.20 saved only season 4 and its 13 episodes as monitored, kept future monitoring off, and completed a missing-episode search. A second add verified future monitoring on.

### M16.4 · Manage existing seasons

> Implement M16.4 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — Existing series detail and Sonarr service.
- **Build** — Show saved flags, future preference and file counts. Re-fetch series, merge only requested changes, and PUT /api/v3/series/{id} using Sonarr season-edit semantics. Search a selected season via EpisodeSearch with missing aired episode IDs.
- **Automated checks** — Cover unrelated seasons, existing files, complete season, failed save and external edits.
- **Try it** — Change monitoring for one season, reopen it, then search it. Verify other seasons and files in Sonarr.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M17.1.

#### M16.4 handoff

- ✅ Series detail shows saved monitoring, future-season preference, and file counts. Each monitoring save applies one change to the freshly fetched Sonarr series.
- Automated. `.venv/bin/python -m pytest -q tests/test_series.py -k 'monitoring or season_search'` passed 7 cases and `.venv/bin/python -m pytest -q` passed 225.
- Runtime. An isolated `docker compose up -d --build` passed `/health`. The test containers and temporary storage were removed.
- Manual. Chromium monitored and reopened season 4, then queued `EpisodeSearch` for 12 missing aired episodes in disposable Sonarr 4.0.20. Sonarr kept the existing episode file and the other seasons' monitoring. The disposable instance had no indexers configured.

## Milestone 17: Reviewed release replacement

Use one fresh SOL session per heading. Follow the [session workflow](IMPLEMENTATION_PLAN.md#session-workflow).
Use the focused pytest commands in the handoff notes to replay synthetic failures without a real failed torrent. Use disposable releases for live replacement tests.

### M17.1 · Preview a replacement

> Implement M17.1 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — Import Issues page, `app/services/downloads_service.py`, and both queue clients.
- **Build** — Add read-only Review release. Re-read queue identity, grab history and target IDs. Display affected title or episodes, actual reason and deletion scope for the entire download. Mark stale or unverified releases ineligible.
- **Automated checks** — Test partial pack, missing history and changed download. Assert zero upstream mutations.
- **Try it** — Open and dismiss a pack preview from Import Issues. Compare its episode list with Activity.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M17.2.

#### M17.1 handoff

- Automated checks passed with `.venv/bin/python -m pytest -q tests/test_downloads.py` (20) and `.venv/bin/python -m pytest -q` (233).
- The isolated Compose build passed `/health`. An HTTP smoke test followed the preview and return links using a partial-pack Sonarr fixture.
- Manual browser verification with a live Sonarr pack and comparison with Activity are pending.

### M17.2 · Replace a movie release

> Implement M17.2 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — Radarr client, preview route and a new SQLite replacement record registered in init_db.
- **Build** — On confirmed POST revalidate identity and scope. Atomically claim service, instance and download identity before deletion. Persist target and stage. DELETE /api/v3/queue/{id} with removeFromClient=true, blocklist=true and skipRedownload=true. After acknowledgement recheck movie file then submit MoviesSearch if missing. Allow search-only retry after definite search failure. Show outcome unknown after ambiguous calls or interruption.
- **Automated checks** — Mock duplicate submit, stale queue, timeout, interrupted stages, search rejection and search-only retry. Verify ordered calls and counts.
- **Try it** — Use mocked failures first. For a disposable movie confirm once, inspect history and search activity, then refresh without repeating actions.
- **Stop** — Report results and pending manual checks. Next session after acceptance: M17.3.

#### M17.2 handoff

- `.venv/bin/python -m pytest -q tests/test_downloads.py` passed (38), and `.venv/bin/python -m pytest -q` passed against an isolated SQLite database (251).
- Isolated `docker compose up -d --build` passed `/health` and the HTTP review, confirmation, rejected search, retry, refresh, and duplicate-submit checks against a Radarr fixture.
- Manual verification with a disposable live Radarr release, including comparison with History and search activity, is pending.

### M17.3 · Replace a series pack

> Implement M17.3 only. Read AGENTS.md and this session. State the files you will touch, deliver the behavior below, and follow the shared session workflow.

- **Start here** — Movie recovery stages and Sonarr client.
- **Build** — Reuse the persisted claim and recovery flow. Revalidate all episodes and pack identity. Delete once with the same flags. Recheck episode files after removal and send one EpisodeSearch for affected missing episodes. Skip search when all are present.
- **Automated checks** — Fixture partial pack across pages. Assert one deletion, one filtered command, safe repeat confirmation and search-only retry after restart.
- **Try it** — Run the partial-pack test. For a disposable live pack compare affected episodes and search activity with existing files.
- **Stop** — Report results and pending manual checks. Next session after acceptance: [M18.1 · Showcase Blip v2](#m181--showcase-blip-v2).

#### M17.3 handoff

- ✅ Confirmed Sonarr pack replacement removes and blocklists the download once, then searches for affected episodes that still lack files.
- Automated checks passed with `.venv/bin/python -m pytest -q tests/test_downloads.py` (44) and `.venv/bin/python -m pytest -q` (257) against isolated SQLite.
- The isolated Compose build passed `/health` and HTTP checks for review, confirmation, duplicate submission, restart, and search-only retry against a Sonarr fixture.
- Manual verification with a disposable live Sonarr pack is pending, including comparison of existing files and search activity.

## Milestone 18: v2 README showcase

### M18.1 · Showcase Blip v2

> Start after M17 is accepted. Read AGENTS.md and follow the [session workflow](IMPLEMENTATION_PLAN.md#session-workflow). Update the README and its screenshot assets for the finished v2.

- **Images** — Show how to run the bleeding-edge development image in the Docker examples.
- **Build** — Rewrite the opening and Features section around what users can do with v2. Showcase movie discovery and Radarr, series discovery and Sonarr season controls, Import Issues, and reviewed release replacement. Use the public labels from the app.
- **Screenshots** — Replace the lead screenshot with a current v2 view and add screenshots that illustrate the key new workflows. Use sample data and keep credentials, private hostnames, and local library details out of the images.
- **Setup** — Keep Docker Quick Start easy to find and check the examples against the shipped configuration. Explain which integrations each workflow needs, including optional Sonarr setup.
- **Checks** — Verify relative links and images, preview the rendered README, and check that the documented commands and workflows match the accepted build. Run the full pytest suite.
- **Stop** — Report verification results. After acceptance, archive this milestone and mark the v2 roadmap complete.
