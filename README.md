<h1><img src="src/tivu/web/icon.svg" width="48" height="48" alt=""> Tivu</h1>

An IPTV guide and recorder for Linux.

![Tivu channels with current and upcoming programmes](docs/screenshot.png)

## Features

- Browse M3U channels and the XMLTV guide by channel, genre or title.
- Schedule individual or recurring recordings, with optional padding.
- Download M3U playlists for live TV and recordings; manage files from the dashboard.
- Optionally use AI to group genres, discover programmes or schedule matches
  when the guide updates. AI sends queries and guide metadata to your chosen model.

## Install

### Docker Compose

Requires Docker Engine on Linux and Docker Compose 2.30+. All Compose files
build the same image. From the repository root, create the bind mounts as
your user:

```bash
mkdir -p config data
export TIVU_UID="$(id -u)" TIVU_GID="$(id -g)"
```

**NVIDIA:** install the NVIDIA driver and configure NVIDIA Container Toolkit
for Docker on the host. Generate the configuration if needed:

```bash
docker compose -f compose.nvidia.yaml run --build --rm tivu --chatgpt-status
```

In `config/config.toml`, select the NVIDIA `command` array, then start Tivu:

```bash
docker compose -f compose.nvidia.yaml up -d
```

**Intel/AMD:** use a GPU with VAAPI H.264 encoding support. Set the render
device group ID and generate the initial configuration:

```bash
export TIVU_RENDER_GID="$(stat -c '%g' "${TIVU_RENDER_DEVICE:-/dev/dri/renderD128}")"
docker compose -f compose.vaapi.yaml run --build --rm tivu --chatgpt-status
```

In `config/config.toml`, select the VAAPI `command` array, then start Tivu:

```bash
docker compose -f compose.vaapi.yaml up -d
```

`TIVU_RENDER_DEVICE` selects a different host render device if needed. You
can save these `TIVU_*` values in `.env` for later Compose commands.

**CPU:** generate `config/config.toml` if it does not exist:

```bash
docker compose -f compose.cpu.yaml run --build --rm tivu --chatgpt-status
```

In `[encoding]`, keep the CPU `command` (`libx264`) and `enabled = true`.
Then start Tivu:

```bash
docker compose -f compose.cpu.yaml up -d --build
```

Open [the dashboard](http://127.0.0.1:17863). Set `server.hosts` to `["0.0.0.0"]`
if reusing an older configuration. Compose publishes port `17863` on all
host interfaces. If you change `server.port`, update the Compose mapping.
Run only one setup at a time. `./config` holds settings and credentials;
`./data` holds the database and recordings. If reusing an existing
configuration, set `storage.data_directory` to `/data/tivu`.

### pipx

Requires Python 3.11+, Git, pipx, FFmpeg (`ffmpeg` and `ffprobe`) and timezone
data.

```bash
git clone https://github.com/nbicocchi/Tivu.git
cd Tivu
pipx ensurepath
pipx install .
```

### Source checkout

```bash
python -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m tivu
```

### Arch Linux · AUR packaging

Install `base-devel` and `git`.
Build as a regular user:

```bash
git clone https://github.com/nbicocchi/Tivu.git
cd Tivu/packaging/aur
makepkg -si
```

The package builds from GitHub and is not published on AUR.

Run `tivu` to start the service.
Open [the dashboard](http://127.0.0.1:17863).

The template listens on all IPv4 interfaces. For local-only native access,
set `[server]` to:

```toml
[server]
hosts = ["127.0.0.1"]
port = 17863
```

Restart Tivu after changing the list. `::` listens on every IPv6 interface.
LAN clients can use the dashboard and API without authentication.

## Configure

The installed app creates `$XDG_CONFIG_HOME/tivu/config.toml` on first launch
(`~/.config/tivu/config.toml` by default). A source checkout uses
`.tivu/config.toml` in the working directory. Use `--config PATH` for an
existing file. Edit the file and restart Tivu.

Set `storage.data_directory` to the data root. Tivu stores the database in
`db/recorder.sqlite` and recordings in `recordings/` under that root.
`config.toml` and `chatgpt*` stay outside it.

Set `channels_url` and `epg_url` under `[sources]`, then select **Refresh
guide** in **Stats**. See the [template](src/tivu/config.toml) for all settings.
At startup Tivu refreshes the guide in the background if either source has no
successful update within `sources.refresh_minutes`.

### Encode recordings

`[encoding]` accepts only `enabled` and `command`, an argument array without
a shell. `{input}` and `{output}` must be separate arguments; Tivu replaces
them with absolute paths. Tivu supports FFmpeg; other commands are user-managed.
FFmpeg progress flags are added automatically.

The [template](src/tivu/config.toml) includes commands for NVIDIA (`hevc_nvenc`),
VAAPI, and CPU H.264 (`libx264`). Enable only one
`command` array. If `command` is missing, encoding is disabled.

Keep `-f matroska`: output retains its `.mkv` filename, but the temporary
path has no media extension. Filters, codecs and stream selection are yours;
output verification requires readable video, not unchanged properties.
Set `enabled = false` to publish without encoding.

New recordings keep the same `.mkv` filename throughout:
`downloading/ → to_verify/ → to_encode/ → recordings/`. Verification and
encoding run independently, one video each. **Activity** shows progress.
Restart clears `downloading/` and resumes the other queues.
With encoding disabled, Tivu publishes the verified original.
**Stop** asks whether to keep or discard the recording. Encoding failures
retain the original and diagnostics in `to_encode/`; fix the command and restart.

### API

Open `/docs` on the dashboard address for offline Swagger UI, or `/openapi.json`
for the OpenAPI schema.

### Enable AI

For the template’s ChatGPT endpoint, run `tivu --chatgpt-login` as the user
running Tivu. With Compose, run `tivu --config config/config.toml --chatgpt-login`
from a native Tivu installation so the browser can reach the login callback.
Credentials are stored beside `config.toml`. For a local or remote
OpenAI-compatible endpoint, use:

```toml
[[llm.endpoints]]
driver = "openai-compatible"
base_url = "http://localhost:1234/v1"
model = "your-loaded-model"
```

With Compose, use an address reachable from the container for a model running
on the host (`host.docker.internal` on Docker Desktop).

The model must support JSON Schema responses. For a service that requires a
key, set `api_key_env` to the name of an environment variable. The dashboard
shows the configuration file, so keep secrets in the environment.
Endpoints are tried in order. Remove all endpoint entries to disable AI.

### Start automatically

The Arch package installs `tivu.service`. With pipx, copy
[`tivu.service`](packaging/aur/tivu.service) to `~/.config/systemd/user/`,
replace `/usr/bin/tivu` with the path from `command -v tivu`, and run
`systemctl --user daemon-reload`.

```bash
systemctl --user enable --now tivu.service
```
