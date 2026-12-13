<h1><img src="src/tivu/web/icon.svg" width="48" height="48" alt=""> Tivu</h1>

**An AI-enabled TV guide and recorder for Linux.**

Find something worth watching—and keep it. Tivu brings your IPTV channels,
programme guide and recordings into one browser dashboard. Search by preference,
schedule a programme or follow a series, and save recordings on your own machine.

![Tivu channels with current and upcoming programmes](docs/screenshot.png)

*Dashboard preview with demonstration data.*

## Features

- **Your TV, organized.** Import M3U playlists and XMLTV guides; browse by channel,
  genre or title.
- **AI discovery.** Describe what you want to watch and get suggestions from your
  guide. Nothing is recorded until you choose.
- **AI scheduling.** Save your viewing preferences and let Tivu schedule matching
  programmes immediately and when the guide updates.
- **Simpler genres.** AI groups category synonyms and translations for easier browsing.
- **One episode or a series.** Schedule individual programmes or recurring
  recordings, with optional start/end padding.
- **A local library.** Record with FFmpeg, play through mpv or VLC, and manage files
  from the dashboard.
- **Desktop or background.** Use the system tray or run headless, with optional
  systemd startup.

AI is optional. Your library stays local; AI features send queries and programme
metadata or guide categories to your configured model, local or remote.

## Install

### pipx

Install system packages through your distribution:

- **Debian/Ubuntu:** `git`, `pipx`, `python3-venv`, `ffmpeg`, `tzdata`.
- **Fedora:** `git`, `pipx`, `python3`, `ffmpeg-free`, `tzdata`.
- **Desktop playback:** also install `mpv`.

pipx manages its virtualenv automatically; `.[desktop]` installs PySide6.

```bash
git clone https://github.com/nbicocchi/Tivu.git
cd Tivu
pipx ensurepath
```

**Headless:**

```bash
pipx install .
tivu --daemon --refresh
```

**Desktop instead:**

```bash
pipx install '.[desktop]'
tivu --refresh
```

Reopen your terminal if `tivu` is not on PATH.

### Arch Linux · AUR packaging

Install `base-devel` and `git` through pacman. For desktop mode, also install
`pyside6` and `mpv`. makepkg installs the remaining dependencies.
Build as a regular user; no pipx or virtualenv is needed.

```bash
git clone https://github.com/nbicocchi/Tivu.git
cd Tivu/packaging/aur
makepkg -si
```

**Headless:**

```bash
tivu --daemon --refresh
```

**Desktop instead:**

```bash
tivu --refresh
```

The package builds from GitHub and is not yet published on AUR.

Desktop mode adds the system tray and local playback.
All installations provide the dashboard at **http://127.0.0.1:17863**.
Headless mode runs the dashboard and recorder without a system tray or player.

## Configure

The first launch creates **`~/.config/tivu/config.toml`**.
Edit it and restart Tivu. See the [configuration template](src/tivu/config.toml)
for all settings.

Running from the source checkout uses `.tivu/config.toml` in the working
directory, creating it from the template when missing. `--config PATH`
requires an existing file and never creates a configuration.

Set `[sources].channels_url` to your M3U playlist and `[sources].epg_url` to
your XMLTV guide. The defaults provide Italian channels and guide data.
After restarting, use **Refresh guide** in **Stats** or launch with `--refresh`.

### Encode recordings

`ffmpeg` and `ffprobe` 5.1+ must be on `PATH`.
Encoding is disabled by default and when `[encoding]` is omitted:

```toml
[encoding]
enabled = false
encoder = "libx264"
quality = 26
```

Supported encoders: `libx264`, `libx265`, `libsvtav1`, `h264_nvenc`,
`hevc_nvenc`, `av1_nvenc`. They must be available in your FFmpeg build;
NVENC also requires compatible NVIDIA hardware and drivers.
Quality maps to CRF for software encoders, CQ with unconstrained VBR for NVENC.
Values are not equivalent across encoders.

Completed recordings enter a persistent SQLite queue, processed one at a time.
Video retains dimensions and frame rate, without filters; audio is copied.
Output is MKV, published after metadata checks and a full decode; originals are
then deleted. Recording now shows queued files and encoding/verification progress
in distinct colors for recording, encoding and verification; the bar resets for each phase.
Encoding failures retain the original; interlaced input is currently rejected.
Interrupted or failed captures, including cancelled attempts, are deleted.
Finished encoding jobs leave no database history. Interrupted encoding retries
after restart; disabling encoding pauses pending jobs.
**Stop** in **Recording now** cancels the selected capture or encoding job and
deletes its original, temporary files and output after stopping its processes.

### Enable AI

Use an OpenAI-compatible server, such as LM Studio, by replacing the AI section:

```toml
[llm]
max_programmes = 100
max_results = 10
timeout_seconds = 120

[[llm.endpoints]]
driver = "openai-compatible"
base_url = "http://localhost:1234/v1"
model = "your-loaded-model"
max_input_tokens = 20000
```

The model must support JSON Schema structured output. `max_input_tokens` is an
optional per-endpoint input budget, for local or remote models. Tivu estimates
tokens from UTF-8 bytes; leave a margin for tokenizer differences and output.
For a loaded 32k context, start with a 20k input budget.

Oversized guides are split without dropping programmes. Each batch produces
candidates, then further requests rank them together under `max_results`.
Additional ranking rounds may be needed. Unknown IDs, wrong types, duplicates,
and excess suggestions are discarded in model order, for every driver.
Blocks with no valid IDs contribute no candidates. Invalid final ranking keeps
previous candidates; an explicit empty selection remains empty. If ranking
cannot reduce candidates within budget, Tivu keeps the first `max_results`.
An oversized single programme, preferences, or category mapping fails explicitly.
Without a budget, Tivu sends one request.

For a remote service, set its `base_url` and `model`, and add
`api_key_env = "YOUR_API_KEY_VARIABLE"`. Set that variable in Tivu's environment,
including its systemd service when applicable. Never put API keys in the TOML:
the dashboard displays it.

For example, OpenRouter's free-model router (requires a key; quotas apply):

```toml
[[llm.endpoints]]
driver = "openai-compatible"
base_url = "https://openrouter.ai/api/v1"
model = "openrouter/free"
api_key_env = "OPENROUTER_API_KEY"
```

Multiple endpoints can use the same driver. `openai-compatible` handles local
or remote Chat Completions; `openai` uses ChatGPT authentication and Responses.

Add more `[[llm.endpoints]]` tables in preference order. Tivu falls back after
connection failures, timeouts, rate limits, or temporary server errors.
Authentication, configuration, malformed JSON, and missing selection lists
stop the request.
Missing credentials skip an endpoint. Only configure remote/paid fallbacks you
consent to use; they receive the same input. Logs identify each attempted endpoint.
If a batch fails temporarily, fallback restarts the full task on the next endpoint.
“Enabled” means credentials/configuration are present, not that inference was probed.

For ChatGPT, add an endpoint:

```toml
[[llm.endpoints]]
driver = "openai"
model = "gpt-6.2-sol"
reasoning_effort = "low"
```

Then sign in using the same Linux account that runs Tivu:

```bash
tivu --chatgpt-login
```

An empty or omitted `llm.endpoints` list disables AI.

### Start automatically

The Arch package installs both user services. For pipx installations, copy
`tivu.service` and `tivu-desktop.service` from `packaging/aur` to
`~/.config/systemd/user/`. In both files, replace `/usr/bin/tivu` with the
absolute path from `command -v tivu`, then run `systemctl --user daemon-reload`.
Choose **one** user service:

```bash
# Background recorder
systemctl --user enable --now tivu.service

# Or desktop tray at graphical login (requires the desktop installation)
systemctl --user enable --now tivu-desktop.service
```

Architecture and checks: [development notes](docs/architecture.md).
