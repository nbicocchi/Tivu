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
  programmes when the guide updates.
- **Simpler genres.** AI groups category synonyms and translations for easier browsing.
- **One episode or a series.** Schedule individual programmes or recurring
  recordings, with optional start/end padding.
- **A local library.** Record with FFmpeg, play through mpv or VLC, and manage files
  from the dashboard.
- **Desktop or background.** Use the system tray or run headless, with optional
  systemd startup.

AI is optional. Your library stays local; AI features send queries and programme
metadata or guide categories to OpenAI.

## Install

Requires **Python 3.11+**, **FFmpeg**, timezone data and **Git**.
Install **mpv** or configure another player for playback.

### Linux · pipx

Install system dependencies through your distribution:

```bash
# Debian / Ubuntu
sudo apt install git pipx python3-venv ffmpeg tzdata mpv

# Fedora
sudo dnf install git pipx python3 ffmpeg-free tzdata mpv
```

Then install Tivu:

```bash
git clone https://github.com/nbicocchi/Tivu.git
cd Tivu
pipx ensurepath
pipx install '.[desktop]'
tivu --refresh
```

Reopen your terminal if `tivu` is not on PATH. Open
**http://127.0.0.1:17863**, then explore **Channels**, **Guide**, **Schedule** and
**Files**. **Stats** shows configuration, storage and the **Refresh guide** button.

For headless use, install with `pipx install .` and run `tivu --daemon --refresh`.
To update, pull the checkout and run `pipx install --force '.[desktop]'`.
Tivu is not yet published on PyPI.

### Arch Linux · AUR packaging

From a checkout, build as a regular user:

```bash
sudo pacman -S --needed base-devel git
cd packaging/aur
makepkg -si
sudo pacman -S --needed pyside6 mpv
tivu --refresh
```

The package installs a desktop menu entry, SVG icon and user services.
Packaging is available in [`packaging/aur`](packaging/aur), but is **not yet
published on AUR**. It builds from GitHub, so changes must be pushed before building.

### Development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[desktop]'
tivu --refresh
```

On Arch, run directly from the project root without installation or a virtualenv:

```bash
sudo pacman -S --needed python python-pyjwt python-cryptography ffmpeg tzdata pyside6 mpv
PYTHONPATH=src python -m tivu.recorder --refresh
```

This keeps configuration, database, cache and recordings in the ignored `.tivu/`
directory in the project root.
Existing configuration is preserved. Add `--daemon` to skip the tray.

Run checks with Node.js and FFmpeg installed:

```bash
pip install -e '.[test]'
ruff check src tests
python -m unittest discover -s tests
node --test tests/*.mjs
```

## Configure

The first launch creates **`~/.config/tivu/config.toml`**.
Edit it and restart Tivu. See the [configuration template](src/tivu/config.toml)
for all settings.

| Section | What to set |
| --- | --- |
| `sources` | M3U playlist URL, XMLTV guide URL, refresh interval and excluded channels |
| `storage` | Recording folder, database, cache and cleanup threshold |
| `recording` | Concurrent recordings, retries, `ts`/`mkv` format and recording padding |
| `playback` | Player command, such as `["mpv"]` or `["vlc", "--play-and-exit"]` |
| `time` | Display timezone |
| `llm-openai` | Select a model and limit guide input/results |
| `server` | Localhost address and port |

Recordings and database default to `~/.local/share/tivu/`; cache defaults to
`~/.cache/tivu/`. XDG environment variables are supported. Existing configuration
is kept unchanged. Use `tivu --config /path/to/config.toml` for another file.

Only the current configuration and database schema are supported; there are no
legacy migrations. Older installations need a fresh database and configuration.
Back up existing data before replacing either.

Use **Refresh guide** or `--refresh` for an immediate download; otherwise downloads
begin after the configured refresh interval.

**Storage cleanup:** at 90% of `storage.max_recordings_gb`, Tivu deletes the oldest
eligible recordings until usage falls below 80%. Active recordings are protected.
Choose a dedicated recording folder.

### Enable AI

Sign in using the same Linux account that runs Tivu:

```bash
tivu --chatgpt-login
```

Login enables AI, including automatic guide updates that send metadata to OpenAI.
Logout disables new AI requests. No `enabled` setting or restart is required.
Choose an available model in `[llm-openai]`; restart after changing model settings.
For development, use `PYTHONPATH=src python -m tivu.recorder --chatgpt-login`.

- In **Guide**, use the AI search to discover programmes without scheduling them.
- In **Schedule**, save an AI query to schedule matches now and on future guide updates.
- Guide refreshes also simplify genres while signed in.

No API key is required. Eligible requests use your ChatGPT plan and share its
usage limits. Credentials are stored with owner-only permissions.
Use `tivu --chatgpt-status` to check sign-in or `tivu --chatgpt-logout` to sign out.

### Start automatically

With the Arch package, choose **one** user service:

```bash
# Background recorder
systemctl --user enable --now tivu.service

# Or desktop tray at graphical login (requires pyside6)
systemctl --user enable --now tivu-desktop.service
```

For pipx, copy the units from `packaging/aur` to `~/.config/systemd/user/`,
replace `/usr/bin/tivu` with the absolute path from `command -v tivu`, and run
`systemctl --user daemon-reload` before enabling.
