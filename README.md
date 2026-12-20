<h1><img src="src/tivu/web/icon.svg" width="48" height="48" alt=""> Tivu</h1>

An IPTV guide and recorder for Linux.

![Tivu channels with current and upcoming programmes](docs/screenshot.png)

## Features

- Browse M3U channels and the XMLTV guide by channel, genre or title.
- Schedule individual or recurring recordings, with optional padding.
- Download M3U playlists for live TV and recordings; manage files from the dashboard.
- Encode recordings with FFmpeg (NVIDIA, VAAPI or CPU).
- Use AI to group genres, discover programmes or schedule matches
  when the guide updates. AI sends queries and guide metadata to your chosen model.

## Install

From the repository root, with Docker Engine and Compose:

```bash
mkdir -p config data
export TIVU_UID="$(id -u)" TIVU_GID="$(id -g)"
docker compose -f compose.cpu.yaml up -d --build
```

Open [the dashboard](http://127.0.0.1:17863). Follow the logs with:

```bash
docker logs --tail 100 -f tivu
```

## Configure

Edit `config/config.toml` after the first start, then restart Tivu.
See the [template](src/tivu/config.toml) for examples.

- **Guide:** Set `[sources].channels_url` (M3U) and `epg_url` (XMLTV).
- **Recordings:** Set padding under `[recording]` and the size limit under
  `[storage]`. The database and recordings are saved in `./data`.
- **Encoding:** Match `[encoding].command` to the Compose file. CPU uses
  `libx264`; `compose.nvidia.yaml` needs NVIDIA Container Toolkit;
  `compose.vaapi.yaml` needs `TIVU_RENDER_GID`. Set `enabled = false` to
  keep the original recordings.
- **AI (optional):** Configure an `[[llm.endpoints]]` entry or sign in to
  ChatGPT from the repository root:

  ```bash
  docker --context default run --rm -it --network host \
    --user "${TIVU_UID:-$(id -u)}:${TIVU_GID:-$(id -g)}" \
    -v "$PWD/config:/config/tivu" \
    tivu:local --chatgpt-login
  ```

  Open the printed link in your browser. The login is saved in `./config`.
