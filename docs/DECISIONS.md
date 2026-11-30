# Architecture Decisions

Index (grep to the ADR you need; don't read the whole file):

- ADR-001 — Backend-first architecture (Jinja2 + HTMX + Alpine + Tailwind, no JS build)
- ADR-002 — Python backend, modern typing
- ADR-003 — Integration boundaries (clients = HTTP, services = logic, thin routes)
- ADR-004 — Docker-first deployment
- ADR-005 — KISS principle
- ADR-006 — ORM choice: SQLAlchemy 2.x
- ADR-007 — Tailwind delivery: CDN only for v1
- ADR-008 — TMDB endpoints per movie list
- ADR-009 — TMDB response caching: generic key-value table, epoch TTL
- ADR-010 — Radarr read integration: status mapping and merge
- ADR-011 — Settings storage: single typed row, env fallback
- ADR-012 — Radarr add: lookup-then-post, search via addOptions
- ADR-013 — Synopsis modal: HTMX partial, append_to_response videos
- ADR-014 — Radarr library caching: 10-minute TTL with UI-driven refresh
- ADR-015 — Documentation structure: short current-state files, archive for history
- ADR-016 — Genre discovery: live genre list, 180-day window, tabs+dropdown coexistence
- ADR-017 — Responsive top navigation
- ADR-018 — HTMX v2 trigger compatibility
- ADR-019 — Cross-tool agent instructions: single source via symlink
- ADR-020 — Scheduled Radarr backlog search: in-app asyncio loop, random-phase runs
- ADR-021 — Radarr missing-movies search: client-side filter with MoviesSearch
- ADR-022 — Sonarr settings in an independent singleton table
- ADR-023 — Shared Import Issues count uses the grouped queue results (updated by ADR-031)
- ADR-024 — TMDB cache keys include the media type
- ADR-025 — Sonarr series identity uses the exact TVDB ID
- ADR-026 — Sonarr add applies explicit season flags
- ADR-027 — Sonarr season edits merge into the freshly fetched series
- ADR-028 — Release previews verify queue identity against grab history and library targets
- ADR-029 — Replacement attempts persist before sending Radarr mutations
- ADR-030 — Sonarr replacement confirmations bind the reviewed pack scope
- ADR-031 — Render the Import Issues badge from a server snapshot
- ADR-032 — One header for phones and desktop; installable without a service worker

## ADR-001: Backend-first architecture

Blip uses a backend-first server-rendered architecture.

FastAPI renders HTML with Jinja2 templates. HTMX handles server-driven interactivity. Alpine.js handles small local UI state such as modals. Tailwind CSS handles styling.

Blip does not use React, Vue, Svelte, Next.js, Nuxt, Vite, or a JavaScript build pipeline in v1.

## ADR-002: Python backend

Use Python 3.12+ with modern typing syntax.

Prefer:

- `str | None` instead of `Optional[str]`
- `list[str]` instead of `List[str]`
- Pydantic v2 models
- typed service/client boundaries
- explicit return types

## ADR-003: Integration boundaries

External API clients handle HTTP and response parsing only.

Business logic lives in services.

Routes stay thin.

## ADR-004: Docker-first deployment

The app must run with Docker Compose.

SQLite data should live in a mounted Docker volume.

## ADR-005: KISS principle

Do not introduce unnecessary abstractions, background workers, queues, frontend frameworks, auth systems, or plugin architectures in v1.

## ADR-006: ORM choice — SQLAlchemy 2.x

Use SQLAlchemy 2.x with typed sessions and explicit models.

Rationale: it is the more standard and explicit option, and it fits the small model set in v1.

## ADR-007: Tailwind delivery — CDN only for v1

Use the Tailwind CSS CDN script.

Do not introduce an npm/Vite build step for CSS in v1.

## ADR-008: TMDB endpoints per movie list

Map the five v1 lists to TMDB endpoints as follows:

| List | Source | Notes |
|---|---|---|
| In Theaters | `/movie/now_playing` | region `US` |
| Upcoming Theatrical | `/movie/upcoming` | region `US` |
| New at Home | `/discover/movie` | `with_release_type=4\|5`, `release_date.gte=today-90d`, `release_date.lte=today`, `sort_by=primary_release_date.desc` |
| Upcoming at Home | `/discover/movie` | `with_release_type=4\|5`, `release_date.gte=today`, `release_date.lte=today+180d`, `sort_by=primary_release_date.asc` |
| Top Rated | `/movie/top_rated` | region `US`; TMDB's own weighted all-time rating chart, paginated like any other list |

“At home” is approximated using digital or physical release type and a date window.

Top Rated calls TMDB's own chart directly — it spans any release year by design, not just current releases. (Earlier versions computed it as an aggregate of the other lists' page 1; abandoned because the "at home" date filters match on re-release dates, not original release dates, so old movies leaked in unpredictably.)

## ADR-009: TMDB response caching — generic key-value table, epoch TTL

Cache TMDB responses in a single generic `cached_responses` table with:

- `key`
- `value`
- `expires_at`

Use a `CacheService` with `get` and `set`.

Decisions:

- One generic table, not per-endpoint tables.
- Expiry is stored as a Unix epoch float.
- The clock is injectable for deterministic tests.
- Cache is optional on `MovieService`.
- Manual refresh bypasses the cache with `force_refresh`.
- Expired rows are pruned on read.

## ADR-010: Radarr read integration — status mapping and merge

Read Radarr state through a `RadarrClient` and `RadarrService`.

Decisions:

- Auth uses the `X-Api-Key` header.
- Status precedence is:
  - `hasFile` → `Downloaded`
  - else `monitored == false` → `Unmonitored`
  - else `monitored == true` → `Missing`
  - else `Unknown`
- Match on `tmdbId`.
- Merge Radarr data in the route and fail soft on HTTP errors.
- Radarr service is optional when unset.
- No Radarr caching in v1 unless later needed.

## ADR-011: Settings storage — single typed row, env fallback

Store app settings in a single-row `app_settings` table with typed columns.

Decisions:

- Single typed row, not key-value rows.
- Database values override environment values.
- Empty values fall through to env.
- Secret fields use “leave blank to keep”.
- Radarr dropdowns are fetched live and fail soft.
- `python-multipart` is required for settings forms.

## ADR-012: Radarr add — lookup-then-post, search via addOptions

Add movies through `RadarrService.add()`.

Decisions:

- Look up the movie via `/api/v3/movie/lookup/tmdb`.
- POST the augmented movie body back to `/api/v3/movie`.
- Use `addOptions.searchForMovie=true` for Add + Search.
- Root folder, quality profile, and minimum availability come from resolved settings.
- Quality profile can be overridden per movie.
- `add()` returns the resulting Radarr status.
- Add runs server-side only and fails soft.

## ADR-013: Synopsis modal — HTMX-loaded partial, append_to_response videos

Show movie details in a modal loaded on demand.

Decisions:

- Poster click loads `/movies/{id}/modal` into a shared mount.
- Use `append_to_response=videos` for details and trailer data.
- Trailer selection prefers official YouTube Trailer, then Trailer, then Teaser.
- Detail data is cached for 24 hours.
- Modal state is handled with Alpine.
- Add controls are shared between card and modal.
- Modal add success closes the modal and OOB-updates the card.
- Modal add failure keeps the modal open with inline error.

## ADR-014: Radarr library caching — 10 minute TTL with UI-driven refresh

Cache Radarr library-derived statuses for 10 minutes.

Decisions:

- Cache the status map, not raw Radarr payloads.
- Use a dedicated `RADARR_CACHE_TTL`.
- `annotate()` supports `force_refresh`.
- Refresh on explicit user intent and on initial list loads.
- Keep fail-soft behavior unchanged.

## ADR-015: Documentation structure — short current-state files, archive for history

Keep active docs short and use an archive for completed detail.

Decisions:

- `IMPLEMENTATION_PLAN.md` contains only:
  - progress table
  - short handoff notes
  - current state
  - a brief template for the next milestone
- `ARCHIVES.md` contains the detailed writeup of completed milestones.
- `DECISIONS.md` contains only lasting architectural decisions.
- Completed milestone notes should be moved out of the implementation plan.
- The implementation plan should not accumulate history over time.
- Keep docs optimized for low-token re-reading in future sessions.

## ADR-016: Genre discovery — live genre list, 180-day discover window, tabs-and-dropdown coexistence

Add a genre dropdown alongside the existing list tabs.

Decisions:
- Genres are fetched live from TMDB (`/genre/movie/list`) on page load and cached 24h.
- Genre discovery uses `/discover/movie` with `with_genres=<id>`, a 180-day lookback window, and `sort_by=primary_release_date.desc`.
- Genres are not added to `MOVIE_LISTS` — they are a separate browsing dimension, distinct from the fixed list registry (ADR-008).
- The dropdown uses Alpine.js for local state (active tab vs active genre) and HTMX for server requests via `htmx.ajax()`.
- Genre name is looked up server-side from the cached genre list for the grid caption.
- Load More preserves the `genre_id` query parameter.

## ADR-017 Responsive top navigation

*Superseded by ADR-032: the mobile drawer was removed.*

- Breakpoint at `md` (768px). Desktop is two-row header; mobile is hamburger + overlay drawer.
- Alpine state shared via `<body>` scope so desktop and mobile navs stay synced without duplication.
- Mobile form controls use `-mobile` ID suffix with their own HTMX `hx-get`/`hx-include` — no ID collision, no double requests (hidden DOM elements can't fire change events).
- Drawer lives in `base.html` (not `list_tabs.html`) so it's available on all pages including settings.
- `x-cloak` prevents flash of unstyled SVG toggle icons before Alpine initializes.

## ADR-018: HTMX v2 trigger compatibility

Lessons from two post-milestone bugs:

1. **Avoid `hx-trigger="load"` when HTMX is deferred alongside Alpine**: the `load` trigger uses `setTimeout(0)` internally, which can be swallowed by Alpine's initialization triggering HTMX's `MutationObserver`. Use Alpine `x-init="$nextTick(() => htmx.ajax(...))"` instead for initial-load requests.

2. **Filters must precede modifiers**: HTMX v2.0.3 parses trigger specs with the filter `[expr]` expected immediately after the event name. `change from:#el[filter]` is invalid — the `from:` value swallows everything up to the next whitespace. Write `change[filter] from:#el` or (simpler) put triggers directly on the element and omit `from:`.

## ADR-019: Cross-tool agent instructions — single source via symlink

`CLAUDE.md` is the one source of project instructions for AI coding tools. `AGENTS.md` is a symlink to it so opencode (and other AGENTS.md-aware tools) read the same content with zero duplication.

Decisions:

- Do not maintain a separate `AGENTS.md` — keep it a symlink to avoid drift.
- Edit instructions in `CLAUDE.md` only.

## ADR-020: Scheduled Radarr backlog search

Blip can trigger Radarr's `MissingMoviesSearch` on a Daily/Weekly schedule
(default Off), selectable on the Settings page, since Radarr never re-searches
its existing backlog on its own.

Decisions:

- **Mechanism:** one in-app `asyncio` task started in the FastAPI lifespan (single-process uvicorn — no `--workers`), no APScheduler/new dependency. Ticks every 60s; the sync Radarr HTTP call is offloaded via `asyncio.to_thread`. Gated by `SCHEDULER_ENABLED` (default true).
- **Random phase:** each run fires at a random time within its period, re-randomized after every run — spreads load so many installs don't hammer Radarr/indexers at once.
- **State:** a dedicated single-row `search_schedule` table (schedule + next/last run), not new `app_settings` columns. The app has no migrations (`create_all` only adds tables, never columns), so a new table applies cleanly on existing DBs.
- **Two triggers:** the schedule and a manual "Run search now" button; both reuse `RadarrService.search_missing()`.

## ADR-021: Radarr missing-movies search: client-side filter with MoviesSearch

Radarr's ``POST /api/v3/command`` silently ignores unknown JSON fields. The
``filterKey``/``filterValue`` parameters that some client libraries document
were never implemented server-side — sending them has no effect.

Radarr's own UI "Search All" on the Wanted → Missing page does not use
``MissingMoviesSearch`` either. It filters client-side, then sends
``MoviesSearch`` with explicit movie IDs.

Decisions:

- **Client-side filter:** fetch the full library (``GET /api/v3/movie``),
  filter for ``monitored == true``, ``hasFile == false``, ``isAvailable == true``
  in Python, then send ``MoviesSearch`` with the resulting IDs.
- **``isAvailable`` as the gate:** a movie is available when its release date
  has passed (Radarr computes this). Unavailable titles (announced, in-cinemas)
  are skipped.
- **Empty list → no command:** if no movies match, we don't send a
  ``MoviesSearch`` command at all.

## ADR-022: Independent Sonarr settings

Store optional Sonarr configuration in a typed singleton `sonarr_settings`
table. `init_db()` creates the table on existing SQLite installs without a
schema change to `app_settings`. Connection fields follow ADR-011's database
precedence, environment fallback, and blank-key behavior. Save the connection
and TV defaults together in one transaction, independently of movie settings.

## ADR-023: Shared Import Issues count

The Import Issues page (`/downloads`) and `/downloads/count` use the same
provider results for completed downloads with import warnings or errors. Seed
the navigation from the Import Issues page's results on entry. On other pages a
single browser poll feeds both layouts and refreshes every 60 seconds while
the document is visible. Count a responding provider's issues during an outage
and mark the count partial. An optional unconfigured provider does not reduce
coverage. If no provider responds, mark the count unavailable.

## ADR-024: TMDB cache keys include the media type

Prefix TMDB cache keys with `tmdb:movie:` or `tmdb:tv:` because movie and TV
IDs can overlap. Both use the existing SQLite cache and TTL policy. Legacy
movie cache entries are bypassed and the new keys are populated on demand.

## ADR-025: Sonarr series identity uses the exact TVDB ID

Resolve the TVDB ID from TMDB external IDs. Check Sonarr's library by that ID,
then try a `tvdb:<id>` lookup if the library has no exact match. Verify the ID
on every candidate. Keep Sonarr status live and use cached TMDB details and
external IDs so metadata stays available when Sonarr is offline.

## ADR-026: Sonarr add applies explicit season flags

Build the season flags from the fresh exact Sonarr lookup and submit them with
`addOptions.monitor = "skip"` so Sonarr initializes episodes from those flags.
Map the future-seasons checkbox to `monitorNewItems` and enable
`searchForMissingEpisodes` only for Add + Search. Treat an exact library match
as a completed add so repeating a request preserves existing monitoring.

[Sonarr episode monitoring implementation](https://github.com/Sonarr/Sonarr/blob/main/src/NzbDrone.Core/Tv/EpisodeMonitoredService.cs)

## ADR-027 — Sonarr season edits merge into the freshly fetched series

Each form submits one monitoring preference. Serialize Blip edits and fetch the
exact Sonarr series before applying that preference and sending Sonarr's series
PUT with file moves disabled. Sonarr propagates changed season flags to their
episodes. A manual season search uses `EpisodeSearch` with currently missing
aired episode IDs from that season.

[Sonarr series update implementation](https://github.com/Sonarr/Sonarr/blob/main/src/NzbDrone.Core/Tv/SeriesService.cs#L179-L206)

## ADR-028 — Release previews verify queue identity against grab history and library targets

Use a digest of queue identity and target IDs to detect changes since Import Issues
was rendered. Re-read the complete queue and matching grab history on review.
Resolve current library targets from the grab so a partial pack includes episodes
that have left Activity. Mark conflicting or incomplete evidence ineligible.

## ADR-029 — Replacement attempts persist before sending Radarr mutations

Use the provider, configured instance URL, and download ID as a unique SQLite
claim. Commit removal and search stages before sending the corresponding requests.
Leave interrupted stages visible as unknown. Allow a search-only retry when
Radarr explicitly rejects the command or the library file check fails before
submission. A conditional update consumes each retry form once.

## ADR-030 — Sonarr replacement confirmations bind the reviewed pack scope

Include the verified series and episode identities in the confirmation digest.
Sonarr grab history can change while the queue rows stay the same. Rebuild
the digest on confirmation before claiming the download. Persist the episode
IDs in the existing replacement record and recheck them after Sonarr
acknowledges removal or when a search is retried.

## ADR-031 — Render the Import Issues badge from a server snapshot

A background task reads the configured queues at startup and about once a
minute. Full pages render the latest count in HTML, and browser refreshes read
the same snapshot from `/downloads/count`. During startup the badge shows
`?` and checks again shortly. The Import Issues page still loads live queue
details and uses those results for its initial badge.

## ADR-032 One header for phones and desktop; installable without a service worker

- The four page links fit on a 360px phone, so one header serves every size; Import Issues shortens to "Issues" and Settings becomes an icon below `md`.
- The Movies toolbar (`list_tabs.html`) shows on phones and wraps like the Series toolbar. This removes the drawer and its duplicated `-mobile` controls, which loaded results behind the open menu. On phones the lists and genre share one sideways-swipe row (`.swipe-row`, `md:contents` on desktop) with search on a full-width row below.
- TMDB attribution moves to a phone-only footer.
- Home-screen install uses `static/manifest.json` plus `apple-*` meta tags and PNG icons rendered from `static/icon.svg`. No service worker: Blip needs live Radarr/Sonarr data, so there is nothing useful to cache offline.
- Chrome on Android installs a standalone app only over HTTPS; over plain HTTP it adds a shortcut that opens in the browser.
