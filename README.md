<h1><img src="src/tivu/web/icon.svg" width="48" height="48" alt=""> Tivu</h1>

An IPTV guide and recorder for Linux.

![Tivu channels with current and upcoming programmes](docs/screenshot.png)

## Features

- Browse M3U channels and the XMLTV guide by channel, genre or title.
- Schedule individual or recurring recordings, with optional padding.
- Download M3U playlists for live TV and recordings; manage files from the dashboard.
- Encode recordings with FFmpeg (NVIDIA, VAAPI or CPU).
- Optionally use AI to group genres, discover programmes or schedule matches
  when the guide updates. AI sends queries and guide metadata to your chosen model.

## Install

Requires Docker Engine on Linux and Docker Compose 2.30+. All Compose files
build the same image. From the repository root, create the bind mounts as your
user:

```bash
mkdir -p config data
export TIVU_UID="$(id -u)" TIVU_GID="$(id -g)"
```

Pick the Compose file for your encoding backend (`compose.nvidia.yaml`,
`compose.vaapi.yaml` or `compose.cpu.yaml`), generate the initial
configuration, then start Tivu. For example, CPU:

```bash
docker compose -f compose.cpu.yaml run --build --rm tivu --chatgpt-status
docker compose -f compose.cpu.yaml up -d
```

In `config/config.toml`, select the matching encoding `command` (NVIDIA,
VAAPI or CPU `libx264`). Intel/AMD needs a VAAPI-capable GPU and
`TIVU_RENDER_GID` set from the render device (see `compose.vaapi.yaml`);
NVIDIA needs the driver and Container Toolkit.

Open [the dashboard](http://127.0.0.1:17863). Compose publishes port
`17863` on all host interfaces; if you change `server.port`, update the
mapping. `./config` holds settings and credentials; `./data` holds the
database and recordings. When reusing an existing configuration, set
`storage.data_directory` to `/data/tivu` and `server.hosts` to `["0.0.0.0"]`.

## Configure

The container creates `config/config.toml` on first launch. See the
[template](src/tivu/config.toml) for all settings; edit the file and restart
Tivu.

- Set `storage.data_directory` to the data root. Tivu stores the database in
  `db/recorder.sqlite` and recordings in `recordings/`; `config.toml` and
  `chatgpt*` stay outside it.
- Set `channels_url` and `epg_url` under `[sources]`, then select **Refresh
  guide** in **Stats**. At startup Tivu refreshes the guide in the background
  if either source has no successful update within `sources.refresh_minutes`.
- To enable AI, run `tivu --chatgpt-login` for the ChatGPT endpoint, or add an
  `[[llm.endpoints]]` entry (`driver = "openai-compatible"`, `base_url`,
  `model`). The model must support JSON Schema responses. Keep secrets in the
  environment via `api_key_env`. Remove all endpoints to disable AI.

## Encode recordings

`[encoding]` accepts only `enabled` and `command`, an argument array without
a shell. `{input}` and `{output}` must be separate arguments; Tivu replaces
them with absolute paths. FFmpeg progress flags are added automatically.

The [template](src/tivu/config.toml) includes commands for NVIDIA
(`hevc_nvenc`), VAAPI and CPU H.264 (`libx264`). Enable only one `command`
array. If `command` is missing, encoding is disabled.

Keep `-f matroska`: output retains its `.mkv` filename, but the temporary
path has no media extension. Set `enabled = false` to publish without
encoding. New recordings keep the same `.mkv` filename throughout:
`downloading/ → to_verify/ → to_encode/ → recordings/`. **Activity** shows
progress; restart clears `downloading/` and resumes the other queues. With
encoding disabled, Tivu publishes the verified original. Encoding failures
retain the original and diagnostics in `to_encode/`; fix the command and
restart.

## API

Open `/docs` on the dashboard address for offline Swagger UI, or
`/openapi.json` for the OpenAPI schema.
