# Blip — Claude Instructions

Blip is a LAN-hosted movie discovery app: browse TMDB lists, add movies to Radarr.

## Reading docs (IMPORTANT — token discipline)

- Do NOT read all docs up front.
- Read ONLY the current milestone's section in docs/IMPLEMENTATION_PLAN.md.
- Consult docs/DECISIONS.md or docs/PRD.md only when the milestone touches that area; prefer grep/targeted section reads over full-file reads.
- docs/ARCHIVES.md holds completed-milestone details — read only if you need history.

## Stack

Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2.x, SQLite, httpx, pytest,
Jinja2 + HTMX + Alpine.js + Tailwind (CDN). Docker Compose is the run path.

## Rules

- One milestone at a time; app stays runnable after each. KISS.
- Keep the ## Features list in README.md up to date if adding a new feature.
- No React/Vue/Svelte/Next/Vite/npm pipeline.
- Modern typing (`str | None`, `list[str]`). Thin routes; HTTP in `clients/`, logic in `services/`.
- Never expose API keys to browser HTML or logs.
- HTMX v2 trigger filters `[expr]` must come immediately after the event name, before modifiers like `from:`. Prefer placing triggers directly on the element and omitting `from:`.
- Avoid `hx-trigger="load"` when HTMX is deferred alongside Alpine — the `setTimeout(0)` callback can be swallowed by Alpine's initialization. Use `x-init="$nextTick(() => htmx.ajax(...))"` instead.
- `htmx.ajax()`'s context object has no `indicator` key (only `source`, `event`, `handler`, `headers`, `values`, `target`, `swap`, `select`) — it's silently ignored. For a programmatic call that needs an indicator, toggle the `htmx-request` class manually and remove it in `.finally()` on the returned promise.
- Tailwind's CDN script injects its stylesheet after `app.css`, so a Tailwind utility class (e.g. `flex`) can silently beat a same-specificity `app.css` rule (e.g. `display: none`) on the same element. Use `!important`, as `[x-cloak]` already does.

## Workflow

v1 (milestones 1–11) is complete. Default to the lightweight path; use the milestone
path only when starting a planned milestone.

**Default (bugfix / small feature):**
1. State the files you'll touch.
2. Implement. Run `pytest -q`.
3. Report: files changed, commands run, assumptions.

**Milestone path (starting a planned milestone):**
1. Read the current milestone section in docs/IMPLEMENTATION_PLAN.md. State files to create/change.
2. Implement only that milestone. Run `pytest -q`.
3. On completion: mark milestone ✅ in the plan, move details to docs/ARCHIVES.md,
   leave max 5 one-line handoff bullets.

**Either path:** a new architectural choice → add a short ADR (≤10 lines) to
docs/DECISIONS.md and a one-line entry to its index.

**Test cleanup.** Check what is already running before starting an app, container,
or mock service. Use an isolated instance for tests that require a restart or
rebuild if the user's instance is already running. Before reporting back, stop
any instances you started for the task, including after failed checks, and verify
they are stopped. Keep existing services running and preserve persistent data.
Leave a test instance running only if the user asks.

## Out of scope (v1)

Auth, multi-user, mobile app, Jellyfin, scheduled adding, RT scraping,
indexer integration, approval workflows, bulk adding, SPA.
