# Tivu

A local recording daemon with a browser dashboard. The guide shows matched
playlist channels only.

## Run

### Arch Linux / AUR

The `tivu-git` packaging is in `packaging/aur`; it is not yet published on AUR.
Build and install as a regular user:

```bash
sudo pacman -S --needed base-devel git python ffmpeg tzdata nodejs
cd packaging/aur
makepkg -si
tivu
```

The package builds from GitHub, so packaging changes must be pushed there first.
The first launch creates `~/.config/tivu/config.toml`. Database and recordings
default to `~/.local/share/tivu/`; cache defaults to `~/.cache/tivu/`.
`XDG_CONFIG_HOME`, `XDG_DATA_HOME`, and `XDG_CACHE_HOME` override these locations.
Existing configuration is never overwritten. For another configuration, use
`tivu --config /path/to/config.toml`.

Enable the optional user service:

```bash
systemctl --user enable --now tivu.service
```

Install `mpv` for playback, or configure another player. Disable the development
`tv-recorder.service` before switching to this service. Do not run both daemons
on the same port or database.

To publish on AUR, submit `PKGBUILD`, `.SRCINFO`, and `tivu.service`
from `packaging/aur` to its separate `tivu-git` repository. After changing the
packaging, regenerate metadata with `makepkg --printsrcinfo > .SRCINFO`.

### From source

Python 3.10+ and FFmpeg are required. The local pyenv environment is `.venv`.
`requirements.txt` installs `tomli` on Python 3.10; Python 3.11+ uses the
built-in `tomllib`.

```bash
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python recorder.py
```

Open **http://127.0.0.1:8000**. The first source download may take a minute.
The dashboard shows active recordings, scheduled recordings, recorded files,
and a searchable programme guide. The guide, scheduled recordings, and files
have separate tabs; active recordings remain visible in every tab.
**Record** offers one episode or all episodes with the exact same title and channel.
Recurring rules survive restarts and empty guides; new EPG entries are scheduled
automatically. Delete rules under **Scheduled recordings** to cancel their future
episodes; running recordings and files are kept.
To change a scheduled recording, cancel it and create a replacement.
Filter the guide by channel, genre, title, and date. Genres come from XMLTV
categories; uncategorized programmes appear only with **All genres**.

## Configuration

Edit `config.toml`, then restart the daemon. Paths are relative to the configuration
file. Use `--config /path/to/config.toml` to select another file.

- `sources`: playlist/EPG URLs, independent refresh intervals in minutes, excluded
  channel patterns. Downloads happen on startup and periodically. Failed updates
  preserve the last valid database data.
- `storage`: SQLite database, recording directory, and source cache.
- `recording`: FFmpeg executable, `ts` or `mkv` container, parallel recording limit,
  reconnect attempts, and optional padding for recordings scheduled from the guide.
- `playback.command`: player executable and optional arguments, default `["mpv"]`.
- `time.timezone`: display timezone.
- `server`: localhost address and port. Remote binding is deliberately rejected;
  this initial version has no authentication.

### Recording folder

Set the output folder in `config.toml`:

```toml
[storage]
database = "data/recorder.sqlite"
recordings_directory = "/home/nicola/Videos/TV"
cache_directory = "data/cache"
max_recordings_gb = 100
```

Absolute paths, `~/…`, and paths relative to the configuration file are supported.
The daemon creates the folder if needed; its user must have write permission.
Restart the daemon after changing it. The dashboard displays the configured path.
Existing files are not moved automatically.

The first panel shows folder usage against `storage.max_recordings_gb`
(default 100 decimal GB). Every 10 seconds, usage at or above 90% triggers
deletion of the oldest videos, by modification time, until usage is below 80%.
Associated logs are deleted too. Active recordings are protected.
All regular files, including subfolders, count toward usage; unrelated files,
subfolder contents, and symbolic links are never deleted.
This is a cleanup threshold, not a hard cap: protected or unrelated files can
prevent reaching the target.

The first tab, **Channels**, shows every channel and its current programme.
Available playlist logos (`tvg-logo`) appear beside channel names.
**Disable** moves a channel to **Disabled channels**; **Enable** restores it.
Disabled channels stay out of the guide and new recurring episodes.
Preferences survive restarts and playlist refreshes, matching channel names.
Existing scheduled and running recordings are unchanged.
Channels without current EPG data remain playable. **Play** opens the live
stream in the configured player on the daemon's computer, not in the browser.

The **Recorded files** tab lists videos currently in this folder, including
untracked and partial recordings; logs and deleted files are excluded.
**Play** launches the player on the daemon's computer, not in the browser.
**Delete** permanently removes a video and its log after confirmation.
Stop active recordings before deleting their files.
Install `mpv`, or configure another player, then restart:

```toml
[playback]
command = ["vlc", "--play-and-exit"]
```

The service needs access to the graphical session to open a player window.

SQLite stores UTC timestamps. The dashboard displays times in the configured
timezone, even if the browser uses another timezone. During the repeated hour at
the end of daylight-saving time, prefer scheduling directly from the guide, which
uses the source's exact UTC timestamp.

Channels are matched by exact EPG ID first, then unambiguous normalized names.
Alternative quality variants are merged, preferring declared resolution. A failed
download never interrupts an active recording or changes an existing schedule.
Playlist options/HTTP headers are not currently passed to FFmpeg.

## Recording behaviour

- One FFmpeg process per recording, up to `max_parallel`. Due recordings wait for
  a free slot until their end time; an expired recording is marked `missed`.
- Audio/video are copied without re-encoding. `.ts` changes the container, not the
  codecs. For incompatible codecs, select `mkv`; no automatic transcoding occurs.
- Each output has a unique name and its own `.log` file.
- Failed or disconnected recordings are retried up to the configured limit.
  Each attempt creates a **separate file**, preserving partial files. The dashboard
  download points to the latest attempt; earlier files remain in the output directory.
- Shutdown asks FFmpeg to finalize files. A clean shutdown marks active recordings
  `interrupted`. After an unexpected crash, recordings left as `recording` are
  rescheduled if their time window is still open; expired ones become `missed`.
- Scheduled requests survive restarts. Completed/failed/cancelled requests remain
  in SQLite, not in the files tab. Active progress reflects elapsed scheduled time,
  not verified bytes.
- Streams may be inaccessible, geoblocked, DRM-protected, or require special
  headers. An available URL does not guarantee a successful recording.

Run only **one daemon per database**.

## Structure

```text
Dashboard -> RecorderService -> HTTP client
                                  |
HTTP handler -> Recorder -> Store / SourceReader / CaptureDriver
                              |          |               |
                            SQLite    HTTP/cache        FFmpeg
```

`configuration.py` validates settings; `domain.py` defines shared states and limits.
Drivers own I/O. Handlers use application operations, never SQL.
`tivu.py` launches the installed app with per-user paths; packages install it as
`/usr/bin/tivu`.

## Start automatically with systemd

The Arch package installs the user service:

```bash
systemctl --user enable --now tivu.service
```

To keep the user service running without an active login, an administrator may
need to enable lingering:

```bash
loginctl enable-linger "$USER"
```

```bash
systemctl --user status tivu
journalctl --user -u tivu -f
```

## API

```bash
curl -H 'Content-Type: application/json' \
  -d '{"name":"Example","url":"https://example.com/live.m3u8","start":1797019200,"end":1797026400}' \
  http://127.0.0.1:8000/api/recordings
```

`start` and `end` are Unix timestamps in seconds; replace the example with future
times. `GET /api/state` returns dashboard data.
`POST /api/recordings/{id}/cancel` accepts `{}`.
For recurring recordings, add `"mode":"series"` and `"channel":"Channel name"`
to the recording payload. `POST /api/series/{id}/delete` accepts `{}`.
`POST /api/play` accepts `{"name":"recording.ts"}` from the configured folder.
`POST /api/files/delete` accepts the same payload and rejects active recordings.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
node --test tests/test_web.mjs
```
