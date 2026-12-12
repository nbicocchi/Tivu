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
metadata or guide categories to OpenAI.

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

Set `[sources].channels_url` to your M3U playlist and `[sources].epg_url` to
your XMLTV guide. The defaults provide Italian channels and guide data.
After restarting, use **Refresh guide** in **Stats** or launch with `--refresh`.

### Enable AI

Sign in using the same Linux account that runs Tivu:

```bash
tivu --chatgpt-login
```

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
