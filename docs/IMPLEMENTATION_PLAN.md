# Blip Implementation Plan

Build in small vertical slices. One milestone per session. Keep the app runnable after each milestone.

## Progress

| Milestone | Status |
|---|---|
| 1. Project skeleton | ✅ Complete |
| 2. TMDB list rendering | ✅ Complete |
| 3. List tabs and Load More | ✅ Complete |
| 4. SQLite caching | ✅ Complete |
| 5. Radarr read integration | ✅ Complete |
| 6. Settings | ✅ Complete |
| 7. Add and Add + Search | ✅ Complete |
| 8. Synopsis modal and trailer | ✅ Complete |
| 9. Polish and tests | ❌ Scrapped |
| 10. Genre dropdown | ✅ Complete |
| 11. Responsive Top Navigation | ✅ Complete |
| 12. Fix missing-movies search filter | ✅ Complete |

### v2

| Milestone | Status |
|---|---|
| [13. Movie workflow fixes](ARCHIVES.md#milestone-13-movie-workflow-fixes) | ✅ Complete |
| [14. Optional Sonarr connection](ARCHIVES.md#milestone-14-optional-sonarr-connection) | ✅ Complete |
| [15. Downloads needing attention](ARCHIVES.md#milestone-15-downloads-needing-attention) | ✅ Complete |
| [16. Series discovery and season controls](ARCHIVES.md#milestone-16-series-discovery-and-season-controls) | ✅ Complete |
| [17. Reviewed release replacement](ARCHIVES.md#milestone-17-reviewed-release-replacement) | ✅ Complete |
| [18. v2 README showcase](milestones/M18.md) | ⬜ Not started |

### After v2

| Milestone | Status |
|---|---|
| [19. Delete movies and whole shows](milestones/M19.md) | ⬜ Not started |

Status: ⬜ Not started · 🚧 In progress · ✅ Complete · ❌ Scrapped

## Active milestone

**M17.3** is implemented and verified with fixtures. After M17 acceptance, the next session is **M18.1**, [Showcase Blip v2](milestones/M18.md#m181--showcase-blip-v2).

## Session workflow

1. Read AGENTS.md, the active pointer and the assigned session. Name the files to touch. Deliver one working UI slice per session.
2. Write focused pytest cases using synthetic upstream responses for failures and deletion. Update README Features when a capability ships. Record new architectural choices per AGENTS.md.
3. Run the focused cases, then `.venv/bin/python -m pytest -q`. Baseline before M13 was 165 passing tests. Include the exact focused test command in the handoff so the owner can replay fixtures without a real failed torrent.
4. Run `docker compose up -d --build` and check `/health` on the configured port (default 8080). Follow the session’s **Try it** instructions. Use disposable releases for live replacement tests.
5. Report files, commands, results and assumptions. Record automated and manual results separately. Mark unperformed checks pending. Advance the next-session pointer. On milestone completion archive the detailed sessions, update the index link and status, and keep at most five one-line handoff bullets.

## Adding a milestone

1. Decide the path: a minor feature or bugfix → use the prompt path (no milestone). Major or
   architectural work → add a milestone.
2. Add a row to the Progress table (next number, status ⬜). For a body of work spanning several
   slices, add a `### v2` group heading and a small cluster of rows (12, 13, …).
3. Copy the template below into **Active milestone** and fill in Goal/Plan/Files/Tests.
4. Build per CLAUDE.md's Milestone path. On completion: flip the row to ✅, move the filled-in
   spec from **Active milestone** to docs/ARCHIVES.md, reset Active to the placeholder, and leave
   ≤5 one-line handoff bullets.

## Milestone template

```
## Milestone N: <name> — ⬜
Goal: <one-line outcome; one runnable vertical slice>
Plan: <2–5 bullets of what to build>
Files: <files to create/change>
Tests: <what pytest coverage proves it works>
ADRs: <new architectural choices → add an ADR to docs/DECISIONS.md>
```

## Handoff notes

- Milestones 1–12 complete. Two post-milestone HTMX v2 bug fixes applied (commits `230d6b7`, `1fa924c`) — see ADR-018 in docs/DECISIONS.md for the rules and rationale.
- Desktop genre controls now match the mobile pattern: each element owns its own HTMX attributes (`hx-get`, `hx-trigger`, `hx-include`); avoid the `from:` modifier in HTMX v2.
- Title search: `GET /movies?query=` is a third mode of the movies endpoint (precedence query > genre_id > list), reusing the grid/Load More/modal/add pipeline. Backed by `TMDBClient.search` → `/search/movie` and `MovieService.search`. Search box in desktop nav + mobile drawer.
- Radarr search: `search_missing()` now fetches the library, filters for monitored+missing+available, then sends `MoviesSearch` with explicit IDs (ADR-021). `filterKey`/`filterValue` removed from `command()` — Radarr silently ignored them.
- Import Issues shows completed Radarr and Sonarr downloads with import warnings or errors. The shared desktop and mobile badge counts affected releases, grouping Sonarr season packs. See the [M15 handoff](ARCHIVES.md#m153-handoff).
