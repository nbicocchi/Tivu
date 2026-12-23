<h1><img src="src/tivu/web/assets/favicon.svg" width="48" height="48" alt=""> Tivu</h1>

A personal TV streaming library and recorder for IPTV-org.

## Features

- Browse a local library with Favorites, TV Series, Continue Watching, Discover and fixed genre collections.
- Use the EPG guide with text/country/channel/genre filters, scheduled recordings and one-off AI discovery.
- Automatically curate recordings from a persistent interest query with configurable exploration.
- Record broadcasts as verified H.264/AAC MP4 using CPU, VAAPI or NVIDIA encoding.
- Play recordings in the browser with resume progress, favorites and local artwork.
- Download M3U playlists for live channels for use with an external player.
- Manage storage with rolling 90%/80% cleanup and 90-day favorite protection.

## Install

From the repository root, with Docker Engine and Compose:

```bash
mkdir -p tivu-data/{data,epg}
export TIVU_UID="$(id -u)" TIVU_GID="$(id -g)"
docker compose up -d --build
```

Open `http://<server-LAN-IP>:17863` and configure countries in Settings. `TIVU_HOST` and `TIVU_PORT` change the listen address and port; Compose defaults to `0.0.0.0:17863`. The private EPG service reads `tivu-data/epg/channels.xml` at its next six-hour grab. Guide coverage and stream availability vary by channel.

**Trusted LAN only.** Tivu has no login. Anyone who can reach the port can change settings, schedule recordings or delete files. Do not forward the port to the internet. Set `TIVU_BIND=127.0.0.1` for access only on the Docker host. Use only streams you are authorized to access.

## Configure

Use **Settings** for countries, timezone, automatic curation, storage cap, appearance and Advanced options (AI provider/model/endpoint and credentials, padding, concurrency). Tivu saves preferences in SQLite under `tivu-data/data`.

There is no configuration file: deployment uses environment variables (`TIVU_HOST`, `TIVU_PORT`, `TIVU_BIND`, `TIVU_ENCODER`, `TIVU_EPG_DIR`, `TIVU_EPG_URL`, `TIVU_REFRESH_MINUTES`, `TIVU_RESERVE_FREE_GB`, ...).

Enter the AI credential in Settings → Advanced, or supply `TIVU_AI_API_KEY`. Saved credentials live in the SQLite `credentials` table and are never returned by the API. Keep backups private. Automatic curation uses the saved interest query and exploration percentage; guide AI search never schedules anything.

At 90% of the storage cap, Tivu deletes the oldest eligible recordings until usage falls below 80%. Active jobs, active playback and unexpired favorites are protected. Favorites last 90 days and can be renewed.

## Encoding

All variants require verified H.264/AAC MP4 with fast-start metadata before publication. The default CPU encoder uses libx264.

```bash
export TIVU_RENDER_GID="$(stat -Lc '%g' /dev/dri/renderD128)"
docker compose -f compose.yaml -f compose.vaapi.yaml up -d --build
```

For NVIDIA drivers and NVIDIA Container Toolkit:

```bash
docker compose -f compose.yaml -f compose.nvidia.yaml up -d --build
```

View the active encoder, queue and source freshness under Settings → Advanced.


