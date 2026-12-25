<h1><img src="src/tivu/web/assets/favicon.svg" width="48" height="48" alt=""> Tivu</h1>

A personal TV streaming library and recorder for IPTV-org: a VCR for the future that uses AI to record what you care about and serves it through a Netflix-like interface.

## Features

- Records live TV based on your interests, surfacing films and shows that often never reach major streaming stores.
- Builds a self-updating, ad-free library and presents it with a fluid streaming-style interface.
- Supports browsing, search, favorites, TV series, Continue Watching and resume playback with local artwork.
- Keeps storage under control by automatically removing the oldest eligible recordings when space runs out.
- With 2 TB of storage it maintains a dynamic collection of roughly 1,000 movies ready to watch.
- Encodes verified H.264/AAC MP4 for browser playback using CPU, VAAPI or NVIDIA, with optional AI discovery from the EPG guide.

## Install

From the repository root, with Docker Engine and Compose:

```bash
./launch.sh
```

The launcher uses CPU encoding and stores Tivu data in `tivu-data/` next to the script. VAAPI and NVIDIA remain available through `compose.vaapi.yaml` and `compose.nvidia.yaml`; this machine's local VAAPI setup is kept in the ignored `launch.local.sh`.

All encoder variants publish verified H.264/AAC MP4 with fast-start metadata. View the active encoder, queue and source freshness under Settings → Advanced.

## Configure

Use **Settings** for countries, timezone, automatic curation, storage cap, appearance and Advanced options (AI provider/model/endpoint and credentials, padding, concurrency). Tivu saves preferences in SQLite under `tivu-data/data`.

Deployment environment variables:

- `TIVU_HOST`, `TIVU_PORT`, `TIVU_BIND`: listen address and port.
- `TIVU_DATA_DIR`, `TIVU_EPG_DIR`, `TIVU_UID`, `TIVU_GID`: host data paths and container user.
- `TIVU_ENCODER`, `TIVU_RENDER_DEVICE`, `TIVU_RENDER_GID`: encoder and render device.
- `TIVU_EPG_URL`, `TIVU_EPG_GUIDES_URL`, `TIVU_REFRESH_MINUTES`: guide source and refresh interval.
- `TIVU_IPTV_BASE`, `TIVU_DISABLE_CHANNELS`: channel playlist source and disabled patterns.
- `TIVU_RESERVE_FREE_GB`, `TIVU_RECONNECT_ATTEMPTS`: free-space reserve and capture retries.
- `TIVU_AI_API_KEY`: optional AI credential fallback.

