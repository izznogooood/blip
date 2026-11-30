# Blip — Claude Instructions

Blip is a self-hosted dashboard for Radarr and Sonarr. Discover movies and TV shows, choose which seasons to monitor, and review stuck imports before replacing a release.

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

### Phone and desktop

- Every UI change must work on phones (360–390px wide) and desktop. One set of markup serves both, using `md:` responsive classes. Never duplicate controls for mobile (ADR-032).
- Page toolbars: on phones, lists and filters go in the `.swipe-row` wrapper (`md:contents` on desktop), with search on its own full-width row below.
- Header links must still fit on a 360px screen; use short labels or icons below `md`.
- When checking UI work at runtime, look at both widths. Browser windows can't shrink below about 500px, so load the page in 390px and 360px iframes.
- A new CSS or JS file must be added to `asset_version()` in `app/main.py` and linked with `?v={{ request.app.state.asset_version }}`, as `app.css`/`app.js` are, so home-screen apps don't keep stale copies.

## Workflow

Use the lightweight path by default. Use the milestone path for planned milestone work.

**Default (bugfix / small feature):**
1. State the files you'll touch.
2. Implement. Run `pytest -q`.
3. Report: files changed, commands run, assumptions.

### Milestone path

1. Read the [active milestone](docs/IMPLEMENTATION_PLAN.md#active-milestone) and its assigned session. State which files you’ll touch and deliver one working slice per session.
2. Add focused pytest cases for the changed behavior. Use synthetic upstream responses to exercise failures or destructive actions when relevant.
3. Run the focused cases, then `.venv/bin/python -m pytest -q`. Include the exact focused test command in the handoff.
4. For runtime verification, build and start Blip with `docker compose up -d --build` under the test cleanup rules below. Check `/health` on the configured port (default 8080) and follow the session’s **Try it** instructions, if present.
5. Report files, commands, results, and assumptions. Record automated and manual results separately and mark any outstanding checks as pending. Advance the active pointer if more sessions remain. When the milestone is complete, mark it ✅, move its details to [the archive](docs/ARCHIVES.md), update the progress link, reset the active pointer, and leave at most five one-line handoff bullets.

### Both paths

When a feature or fix commit completes a GitHub issue, include `Fixes #<issue-number>` in the commit message body. If the change is squash-merged, carry that line into the final squash commit message so GitHub closes the issue when the commit reaches the default branch.

`dev` is the test build and merges to `master` (the default branch) only at release, so `Fixes` won't close issues until then. After pushing a fix to `dev`, label the issue: `gh issue edit <n> --add-label fixed-in-dev`. Leave it open. If a fix commit lacks a `Fixes` line, comment the commit hash on the issue and add `Fixes #<n>` to the dev→master PR body.

For a new architectural choice, add a short ADR (≤10 lines) to docs/DECISIONS.md
and a one-line entry to its index.

**Test cleanup.** Check what is already running before starting an app, container,
or mock service. Use an isolated instance for tests that require a restart or
rebuild if the user's instance is already running. Before reporting back, stop
any instances you started for the task, including after failed checks, and verify
they are stopped. Keep existing services running and preserve persistent data.
Leave a test instance running only if the user asks.

## Out of scope (v1)

Auth, multi-user, mobile app, Jellyfin, scheduled adding, RT scraping,
indexer integration, approval workflows, bulk adding, SPA.
