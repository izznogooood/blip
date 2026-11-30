# Blip

Blip is a self-hosted dashboard for Radarr and Sonarr. Discover movies and TV shows, choose which seasons to monitor, and review stuck imports before replacing a release.

![Blip Movies view with poster cards, Radarr status, and Add + Search controls](docs/app_picture.png)

[Quick Start](#quick-start-with-docker) · [Updating](#updating) · [Features](#features) · [Configuration](#configuration)

## Quick Start with Docker

### Use a published image

Use `latest` for the current v2 release or `dev` to try a development build. After starting Blip, open **Settings** to connect TMDB, Radarr, or Sonarr.

**Latest release** at <http://localhost:8080/>

```bash
docker run -d --name blip -p 8080:8080 -v blip-data:/app/data izno/blip:latest
```

**Development build** at <http://localhost:8081/>

```bash
docker run --pull always -d --name blip-dev -p 8081:8080 -v blip-dev-data:/app/data izno/blip:dev
```

Each example uses its own named volume so you can recreate the container and keep its settings. Use a free host port if another service already occupies the one shown.

### Docker Compose example

To run a published image with Compose, save this as `compose.yaml` in a new directory.

```yaml
services:
  blip:
    image: izno/blip:${BLIP_TAG:-latest}
    ports:
      - "${BLIP_PORT:-8080}:8080"
    volumes:
      - blip-data:/app/data
    restart: unless-stopped

volumes:
  blip-data:
```

Start the latest release and open <http://localhost:8080/>.

```bash
docker compose -p blip-latest up -d
```

To try the development build alongside it, start a separate Compose project and open <http://localhost:8081/>. Each project gets its own settings volume.

```bash
BLIP_TAG=dev BLIP_PORT=8081 docker compose -p blip-dev up -d --pull always
```

### Build from source

```bash
git clone https://github.com/izznogooood/blip.git
cd blip
docker compose up -d --build
```

Open <http://localhost:8080/>. The included Compose file keeps settings and the SQLite cache in a named volume. To change the host port, set `BLIP_PORT` in `.env`.

The published image is built for `amd64` only. On ARM devices such as a Raspberry Pi, build from source.

### Updating

Settings live in the named volume, so they survive recreating the container. Blip creates any new database tables on startup, so upgrading from v1 needs no manual steps.

```bash
# docker run: pull, remove the container, then rerun your original docker run command
docker pull izno/blip:latest
docker rm -f blip

# Compose with a published image
docker compose -p blip-latest pull && docker compose -p blip-latest up -d

# Built from source
git pull && docker compose up -d --build
```

`GET /health` returns `200` when Blip is running, for uptime monitors or a Docker healthcheck.

## Features

### Movies

Browse TMDB lists such as **In Theaters**, **New at Home**, and **Top Rated**. Filter by genre, search by title, or open a poster for a synopsis and trailer. See whether a movie is already in Radarr, choose a quality profile, and use **Add + Search** to start a search when you add it.

### Series

Browse **Trending**, **On The Air**, **New Series** (premiering within 30 days of today), and all-time **Top Rated** shows, or pick a genre to see its top-rated series of all time. Search by title, and open a show for its synopsis and trailer. With Sonarr connected, the **In Sonarr** category lists every show in your library, sorted alphabetically or by next air date. Searching while it is selected filters your library by title. You can also pick which seasons to monitor when adding a show, choose a quality profile, and opt in to monitoring future seasons. For shows already in Sonarr, check how many episodes are monitored or on disk, change the quality profile, change monitoring by season, and use **Search missing** for missing aired episodes. Blip also shows when the next episode airs, if Sonarr knows the date.

![Series details with per-season monitoring, episode counts, and Search missing buttons](docs/series-seasons.png)

### Import Issues

See completed downloads that Radarr or Sonarr could not import, with Sonarr season packs grouped into one issue. The navigation badge shows how many releases need attention.

![Import Issues showing a blocked Radarr movie and a grouped Sonarr season pack](docs/import-issues.png)

Open **Review release** to see the import reason and what replacing the release would remove. On confirmation, the connected service removes and blocklists the entire download. Radarr searches again if the movie has no file. Sonarr searches for affected episodes that still have no file.

![Review release showing the affected episodes, removal scope, and Confirm replacement button](docs/review-release.png)

### Phones

Blip works on phones with the same menus as on desktop. To use it like an app, open Blip in Safari (iPhone) and choose **Share → Add to Home Screen**, or in Chrome (Android) choose **⋮ → Add to Home screen**. Chrome opens it as a standalone app only when Blip is served over HTTPS.

## Configuration

Blip needs **TMDB plus at least one of Radarr or Sonarr**. Radarr-only and Sonarr-only setups are fully supported. With TMDB alone you can browse, and Blip shows a notice until Radarr or Sonarr is connected.

> **Keep Blip private.** Blip has no login. It holds your TMDB, Radarr, and Sonarr API keys and can remove and blocklist downloads. Run it on your LAN or VPN, or behind a reverse proxy that requires authentication. Do not expose it directly to the internet.

Set up connections in **Settings** after startup, or provide environment variables. Values saved in Settings take precedence.

| What you want to do | Connection needed |
| --- | --- |
| Browse and search Movies or Series | TMDB |
| View movie library status, add movies, or run backlog searches | Radarr |
| View series library status, add shows, or manage seasons | Sonarr |
| Review or replace a release in Import Issues | Radarr for movies, Sonarr for series |

Get a TMDB API key from your account's **Settings → API** on [The Movie Database](https://www.themoviedb.org/). In Radarr and Sonarr, find the API key under **Settings → General**. Enter each service URL as it is reachable from the Blip container. A LAN address works when the services run separately. A Compose service name works when they share a Docker network.

### Environment variables

For the checkout-based Compose setup, copy [`.env.example`](.env.example) to `.env` and uncomment the settings you use. For a published image started with `docker run`, pass the integration variables with `--env-file .env` or configure them in **Settings**.

### Scheduled backlog search

In **Settings**, set **Scheduled backlog search** to **Daily** or **Weekly** to have Blip ask Radarr to search for monitored, released movies that are still missing. It runs at a random time within the selected period and defaults to **Off**. Use **Run search now** to search on demand or set `SCHEDULER_ENABLED=false` to disable the background scheduler entirely.

## Development

See [local development](docs/DEVELOPMENT.md) for Python setup, [the implementation plan](docs/IMPLEMENTATION_PLAN.md) for the roadmap, and [AGENTS.md](AGENTS.md) for contributor instructions.
