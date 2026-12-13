<h1><img src="src/tivu/web/icon.svg" width="48" height="48" alt=""> Tivu</h1>

An IPTV guide and recorder for Linux.

![Tivu channels with current and upcoming programmes](docs/screenshot.png)

## Features

- Browse M3U channels and the XMLTV guide by channel, genre or title.
- Schedule individual or recurring recordings, with optional padding.
- Play live TV and recordings through mpv or VLC; manage files from the dashboard.
- Optionally use AI to group genres, discover programmes or schedule matches
  when the guide updates. AI sends queries and guide metadata to your chosen model.

## Install

### pipx

Requires Python 3.11+, Git, pipx, FFmpeg (`ffmpeg` and `ffprobe`) and timezone
data. Install `mpv` for playback.

```bash
git clone https://github.com/nbicocchi/Tivu.git
cd Tivu
pipx ensurepath
pipx install .              # Or: pipx install '.[desktop]' for the tray
```

### Arch Linux · AUR packaging

Install `base-devel` and `git`; add `pyside6` for the tray and `mpv` for playback.
Build as a regular user:

```bash
git clone https://github.com/nbicocchi/Tivu.git
cd Tivu/packaging/aur
makepkg -si
```

The package builds from GitHub and is not published on AUR.

Run `tivu --daemon` for headless mode or `tivu` for the tray.
Open [the dashboard](http://127.0.0.1:17863).

## Configure

The installed app creates `$XDG_CONFIG_HOME/tivu/config.toml` on first launch
(`~/.config/tivu/config.toml` by default). A source checkout uses
`.tivu/config.toml` in the working directory. Use `--config PATH` for an
existing file. Edit the file and restart Tivu.

Set `channels_url` and `epg_url` under `[sources]`, then select **Refresh
guide** in **Stats**. See the [template](src/tivu/config.toml) for all settings.
At startup Tivu refreshes the guide in the background if either source has no
successful update within `sources.refresh_minutes`.

### Encode recordings

The template enables `hevc_nvenc`, which requires NVIDIA hardware and drivers.
For CPU encoding, use `encoder = "libx264"` under `[encoding]`. `quality` is
CRF for CPU encoders and CQ for NVENC. Set `enabled = false` to disable encoding.

Each periodic cycle (`sources.refresh_minutes`) checks finished videos and
removes unreadable files. With encoding enabled, it encodes finished Tivu
captures one at a time. Tivu verifies the MKV before replacing the original.
**Stop** during encoding keeps the original.

### Enable AI

For the template’s ChatGPT endpoint, run `tivu --chatgpt-login` as the user
running Tivu. For a local or remote OpenAI-compatible endpoint, use:

```toml
[[llm.endpoints]]
driver = "openai-compatible"
base_url = "http://localhost:1234/v1"
model = "your-loaded-model"
```

The model must support JSON Schema responses. For a service that requires a
key, set `api_key_env` to the name of an environment variable. The dashboard
shows the configuration file, so keep secrets in the environment.
Endpoints are tried in order. Remove all endpoint entries to disable AI.

### Start automatically

The Arch package installs both user services. With pipx, copy the `.service`
files from [`packaging/aur`](packaging/aur) to `~/.config/systemd/user/`, replace
`/usr/bin/tivu` with the path from `command -v tivu`, and run
`systemctl --user daemon-reload`. Choose one:

```bash
systemctl --user enable --now tivu.service          # Headless
systemctl --user enable --now tivu-desktop.service  # Tray
```
