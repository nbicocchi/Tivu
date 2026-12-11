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

To publish on AUR, submit `PKGBUILD`, `.SRCINFO`, `tivu.service`,
`tivu-desktop.service`, and `tivu.desktop`
from `packaging/aur` to its separate `tivu-git` repository. After changing the
packaging, regenerate metadata with `makepkg --printsrcinfo > .SRCINFO`.

### From source

Python 3.10+ and FFmpeg are required. Activate your Python environment first.
`requirements.txt` installs `tomli` on Python 3.10; Python 3.11+ uses the
built-in `tomllib`.

```bash
python -m pip install -r requirements.txt
python recorder.py --daemon
```

Open **http://127.0.0.1:8000**. Use `--refresh` for an immediate source download.
The dashboard shows active recordings, scheduled recordings, recorded files,
and a searchable programme guide. The guide, scheduled recordings, and files
have separate tabs; active recordings remain visible in every tab.
**Record** offers one episode or all episodes with the exact same title and channel.
Recurring rules survive restarts and empty guides; new EPG entries are scheduled
automatically. Delete rules under **Scheduled recordings** to cancel their future
episodes; running recordings and files are kept.
Each scheduled section has a **Cancel all** button with confirmation.
It clears only that section; running recordings and files are kept.
Cleared AI picks may be scheduled again after the next guide update.
To change a scheduled recording, cancel it and create a replacement.
Filter the guide by channel, genre, and title. Genres come from XMLTV
categories; uncategorized programmes appear only with **All genres**.

### Desktop tray

Tivu uses a tray icon when a graphical session is detected; otherwise it runs
headless. For manual launches:

```bash
# Installed package (requires pyside6)
tivu

# From source
python -m pip install -r requirements-desktop.txt
python recorder.py
```

**Show dashboard** opens the browser. **Exit** stops the whole application,
including active recordings, preserving partial files. This also applies when
systemd started the desktop app; a normal exit does not trigger a restart.
KDE supports the tray natively; GNOME needs an AppIndicator/KStatusNotifierItem
extension. Use `--daemon` to run without graphical dependencies or a desktop session.

## Configuration

Edit `config.toml`, then restart the daemon. Paths are relative to the configuration
file. Use `--config /path/to/config.toml` to select another file.

- `sources`: playlist/EPG URLs, shared `refresh_minutes` (default 720), excluded
  channel patterns. Downloads start after the configured interval and repeat
  periodically. Use `--refresh` to download immediately at startup, including
  the first launch. Failed updates preserve the last valid database data.
- `storage`: SQLite database, recording directory, and source cache.
- `recording`: FFmpeg executable, `ts` or `mkv` container, parallel recording limit,
  reconnect attempts, and optional padding for recordings scheduled from the guide.
- `playback.command`: player executable and optional arguments, default `["mpv"]`.
- `time.timezone`: display timezone.
- `server`: localhost address and port. Remote binding is deliberately rejected;
  this initial version has no authentication.

### Optional LLM settings

```toml
[llm]
enabled = false
model = "gpt-6.2-sol"
reasoning_effort = "low"
max_results = 10
max_programmes = 100
timeout_seconds = 30
```

Recommendations use **Sign in with ChatGPT**, not API keys or separately billed
API credits. Install `requirements.txt`, then sign in through your browser:

```bash
python recorder.py --chatgpt-login
python recorder.py --chatgpt-status
```

Authorize Tivu to use your ChatGPT plan. Eligible requests share your subscription
limits with other connected apps. Manage limits and access at
[ChatGPT usage settings](https://chatgpt.com/settings/usage).
Choose a model available to your signed-in account; `reasoning_effort = "low"`
selects light reasoning.

Credentials are stored in `~/.config/tivu/chatgpt.json` (`XDG_CONFIG_HOME` supported),
with owner-only permissions and atomic updates. Access tokens renew automatically;
concurrent processes serialize refreshes. The daemon never opens a login browser
on its own. Run sign-in as the same user who runs Tivu.

```bash
python recorder.py --chatgpt-logout
```

Status lists each saved registration and marks the active one with `*`.
Logout revokes the active renewable session and clears its local tokens, retaining
the registration and host ID for later login. If remote revocation fails, Tivu
reports it; disconnect the app in ChatGPT settings. No API-key fallback is used.

Edit the **Query** under **Scheduled recordings (AI)**, then choose **Save**
to save and run it. The query is stored in SQLite, not in the LLM configuration.
Manual runs use the cached guide and schedule the selected programmes.

Under **Programme guide (AI)**, enter a query and choose **Search** to discover
programmes in the cached guide. Queries and results are not saved; nothing is
scheduled until you choose **Record**. This box requires the LLM to be enabled
and uses the same programme and result limits as AI scheduling.

With the LLM enabled and a query saved, every successful EPG download
automatically schedules recommendations, including downloads forced by `--refresh`.
They appear under **AI scheduled recordings** in the **Scheduled recordings** tab
and use the configured recording padding. New picks replace pending AI recordings
with the same title and channel. Manual and active recordings are preserved;
programmes without valid end times are skipped. Failed requests keep existing picks.
Programmes must still be in the future when the LLM responds. Elapsed pre-roll
is skipped. On restart, overdue AI schedules are discarded, not started;
partial files are retained. SQLite keeps pending and active recordings only.
Terminal records are removed at startup and during scheduling; video files
and recurring rules remain. Without cancellation history, recurring rules can
schedule a cancelled episode again on a later guide refresh; delete the rule
to prevent this.

Set `enabled = true` to show the AI section in the GUI.
Requests send your saved query and programme metadata to the configured LLM.

With the LLM enabled, EPG downloads also send all unique categories in a separate
request, even without a saved query. Synonyms, translations and variants are merged
into a shorter vocabulary that replaces programme categories; genre filters stay
unchanged. Playlist refreshes do not invoke category normalization.
Failed or incomplete mappings preserve all original categories.

`max_programmes` caps the input at the earliest 100 guide events by default.
Only programmes starting in the future are sent. Later events beyond the cap
are not considered; `max_results` only limits the returned matches.
Disabled channels are excluded before this cap. The prompt requests results ranked
by viewing preferences, at most one episode per series, and no repeated airings.
It allows fewer results when matches are weak.

Each request uses short IDs mapped to its own guide snapshot. The compact input
contains title, subtitle, year, genres, description, and integer start/end hours
(0–23) in the configured timezone. Minutes and dates are omitted; unknown end
hours are `null`. Channels and stream URLs are not sent.
Descriptions are whitespace-normalized and capped at
500 characters; no extra LLM call is used to summarize them. Empty metadata is
left empty. Existing cached guides gain subtitle/year metadata on the next refresh.

Existing configurations default to disabled. Requests use the public Responses
API with `store = false` and `stream = true`. Interrupted or failed streams never
produce recommendations. Provider data policies still apply.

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
- Scheduled requests survive restarts. Terminal requests are pruned from SQLite;
  files remain on disk. Active progress reflects elapsed scheduled time, not
  verified bytes.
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

For desktop autostart, install `pyside6` and use the graphical-session service
instead:

```bash
systemctl --user disable --now tivu.service
systemctl --user enable --now tivu-desktop.service
```

Enable only one service. The desktop service starts at graphical login;
**Exit** stops it until the next session or manual start. To disable its
autostart, run `systemctl --user disable tivu-desktop.service`.

To keep the user service running without an active login, an administrator may
need to enable lingering (headless service only):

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
`GET /health` returns `200` with `{"ok": true}` when HTTP is responsive;
it does not check storage, recording workers, or external services.
`POST /api/recordings/{id}/cancel` accepts `{}`.
For recurring recordings, add `"mode":"series"` and `"channel":"Channel name"`
to the recording payload. `POST /api/series/{id}/delete` accepts `{}`.
`POST /api/play` accepts `{"name":"recording.ts"}` from the configured folder.
`POST /api/files/delete` accepts the same payload and rejects active recordings.

## Tests

```bash
python -m unittest discover -s tests -v
node --test tests/*.mjs
```
