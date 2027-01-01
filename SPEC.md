# Tivu — Full Product and Engineering Specification

**Target:** next generation of [nbicocchi/Tivu](https://github.com/nbicocchi/Tivu).  
**Language:** English UI and specification.  
**Dominant principle:** Keep It Simple.  
**Status:** as-built specification of the current Tivu Next implementation, 1 January 2027. It describes the repository as it exists: APIs, schema, module boundaries, UI behavior, deployment files and internal defaults.

## 1. Product and scope

Tivu is a lightweight self-hosted personal TV streaming service that automatically fills a media library from international television broadcasts. Configure it once, watch and discover content as it arrives, and use the guide when manual scheduling is useful.

This document describes the implemented production interface and backend: My Library with compact home cards, Activity with a brief Finalizing status for metadata/publication, Favorites with permanent retention protection, and TV Series grouping.

- Keep Python, FastAPI, SQLite, FFmpeg/FFprobe, Docker Compose, semantic HTML5, CSS and vanilla JavaScript; preserve Tivu's layered design.
- IPTV-org is the exclusive upstream channel and guide ecosystem. Use its official EPG container, not custom guide scrapers.
- Metadata comes exclusively from the EPG. No external metadata providers, databases or web scraping. A video frame and local placeholder artwork provide imagery.
- One personal installation, one shared library, one saved interest query. No application authentication, login, accounts, profiles or complex recommendation engine. SQLite represents current state, not an accumulating historical archive; two days of terminal recording Activity is the sole diagnostic history exception.
- Browser playback uses verified H.264/AAC MP4 directly; live TV and recordings offer downloaded M3U playlists for external players.
- The production frontend is the static application in `src/tivu/web/`: `index.html`, `style.css`, `api.js` (HTTP transport), `service.js` (state, formatting, data loading) and `app.js` (views and interaction), with local SVG demo artwork under `assets/`. It uses no fixtures, framework, bundler or `prototype/` directory. No React, Vue, Tailwind or new frontend build system.
- The application is a single process with worker threads over local SQLite and filesystem storage. Do not introduce Redis, external databases, task brokers, microservices or on-demand transcoding.

The requirements in this document describe the current implementation unless explicitly marked optional. Endpoint names, table names and defaults below match the code. Read `AGENTS.md` before changing the implementation.

# Part A — Approved user interface

## 2. Visual identity

Create a refined, modern, artwork-first streaming-library experience with an original identity. Tivu should feel like a personal collection rather than a commercial streaming platform. Avoid copying any existing proprietary interface.

- Prefer a deep charcoal background, neutral elevated surfaces, subtle dividers, crisp typography and a restrained teal accent. These palette choices are suggested, not mandatory.
- Provide equally polished dark and light themes. Use CSS custom properties and the system preference as the default. The theme selector belongs in Settings, not the header.
- Use consistent poster aspect ratios (2:3), rounded corners with a restrained radius, and clear spacing. The imagery provides the visual variety.
- Use a compact header and avoid promotional heroes, background banners, autoplay trailers, decorative status badges, oversized headings and excessive explanatory copy.
- Use clear, consistent icons with accessible names and tooltips.

## 3. Information architecture

The normal experience is a single **My Library** home screen. Secondary views are available from the header:

| Header element | Behavior |
| --- | --- |
| Tivu wordmark and running version | Return to My Library. |
| Recording control | Shows active or paused state; click toggles global recording pause. |
| Pulse / activity icon | Open the recording Activity view. |
| Calendar / guide icon | Open the text-based TV Guide. |
| Settings gear | Open the Settings panel. |

Search is an integral part of My Library. Favorites, TV Series and Live TV are home collections. Do not add a separate search page, admin dashboard, statistics page or navigation sidebar.

Genre collection grids and the video player are secondary views. Retain the browsing position when returning from them. Settings may be a compact page or panel, using the same visual identity, with a clear way back.

## 4. My Library

### UI-01 — Home composition

Display a compact search field immediately below the header. Then display vertically stacked horizontal rows (carousels) with a text heading at the left and a small See all action or chevron at the right.

Default sequence (fixed in `LibraryService.home`; rows with no items are omitted):

1. Favorites (only if favorite recordings exist).
2. TV Series (only if identifiable series recordings exist).
3. Continue Watching (only if unfinished recordings exist).
4. Populated genres in fixed order.
5. Live TV as the final row.

Live TV should remain visible whenever enabled channels exist, even if the recording library is empty. Hide other empty collections. Do not use genre chips or a giant featured image. Do not display all 24 categories when some have no contents. Recordings in every media collection (home and See all) are sorted by added timestamp newest first, except Continue Watching (last progress timestamp newest first). Series groups are sorted by latest added episode timestamp newest first; episodes inside a series keep season/episode order. Continue Watching See all is limited to one page (24 items).

### UI-02 — Media cards

Each home card has a prominent vertical poster and the following information directly underneath:

- Title.
- Release year and duration on a compact secondary line.
- Thin progress indication only when playback is unfinished.
- Small M3U download link at the right of the year/duration line, like Live TV, for the recording URL.

Home cards have no extra metadata line and no Details expander. Full information lives in the player view (UI-05).

**Clicking the poster or title must immediately navigate to the browser player and attempt immediate playback. Do not open an enlarged poster.**

Next to the poster favorite star, provide a small refresh/re-roll button that asks FFmpeg for a new poster frame at a random timestamp between 10% and 90% of the recording duration (same 2:3 crop, 600×900 WebP). Extract to a temporary file and atomically replace the deterministic `posters/frame-<digest(media_id)>.webp` poster; a failed extraction keeps the previous poster valid and unchanged. The poster URL carries the file modification time as `?v=` so the immutable cache refreshes without a new filename; when replacing a fallback SVG or different path, update `poster_path` and delete the previous file.

Collection and search-result cards use the same poster/title/year/duration layout and have no inline Details expander; full information and controls live in the player view (UI-05). Do not create a separate media-details page, modal or large artwork backdrop.

### UI-03 — Fixed genre collections

Use the following fixed, canonical 24 genre identifiers in one internal code module (e.g. genres.py):

Action, Adventure, Animation, Biography, Comedy, Crime, Documentary, Drama, Family, Fantasy, History, Horror, Music, Mystery, News, Reality, Romance, Science Fiction, Sport, Talk Show, Thriller, War, Western, Other.

This is Tivu’s approved taxonomy, inspired by streaming services, not an assertion about Netflix’s official categories. It is not user-configurable. Library genres come only from the AI curation selection, validated against these 24 categories; recordings without a valid AI genre are Other. A recording may appear in multiple home collections (for example Favorites and its genre) without duplication in search. Do not add genre creation or merging tools.

Clicking the heading or See all opens a simple responsive grid of every matching recording, using the same card design and interactions. Provide a back action. Sort by added timestamp newest first, except Continue Watching (latest progress first), which is limited to one page of 24.

### UI-04 — Integrated search

Use a single search field directly on My Library, with a clear-input action and Escape handling. Search the local library by title, original title, genre, release year, synopsis, channel name and country. The field debounces requests (180 ms) and fetches all pages of local results.

While a query is active, replace the horizontal rows with a single responsive search-results grid using search-result cards. Show a friendly empty-results message. Clearing the field restores the normal home layout and browsing position. No AI chat and no upcoming broadcasts in library search.

### UI-05 — Browser player

Provide a minimal dedicated player view with the title, a year/duration/genre meta line, a back action naming the originating view, and a 16:9 native HTML5 video player. Attempt playback immediately after the user selects a poster; show native controls if browser autoplay policy prevents it. Play only verified local MP4 recordings via HTTP Range. Resume from saved position, save playback progress while playing (at most every 5 seconds), on pause, end, tab hide and unload; positions at or above 95% mark playback complete and reset resume progress. Show unavailable files clearly. Internal HTTP playback is reference-counted; deletion is rejected with 409 while a video request is active.

Below the player, show a Details section containing:

- Short synopsis, original title and genres.
- Series title and `SxxExx` when the recording is grouped into a series.
- Original channel and country, plus recording date.
- Available language, codecs, dimensions, 8-bit 4:2:0 format and file size information.
- Favorite status with add/remove controls and Delete action with inline confirmation before deletion.

Hide unknown optional metadata rather than displaying repeated “N/A” labels.

### UI-06 — Live TV

Present Live TV as the last row on My Library, including when My Library has no recordings. The row contains enabled channels only; channel cards use logos rather than movie posters. Clicking the Live TV heading or See all opens a responsive grid of all available channels (including disabled channels), with text search by channel name and a country filter. The two filters combine and clear together.

Clicking an enabled channel with an available stream immediately downloads its single-channel M3U playlist for use with an external player. Do not show a confirmation dialog, embed live playback or proxy live video through Tivu. Disabled channels, or enabled channels with no valid stream, are not downloadable; enabled channels without a stream show “Stream unavailable”. Each grid card has an Enable/Disable action that persists channel state in SQLite and refreshes the shared EPG grabber list. Disabling a channel removes it from the home Live TV row, guide and playlist endpoint, and cancels its future scheduled jobs; stale scheduled jobs for disabled or removed channels are dropped before launch.

### UI-12 — Favorites

Favorites is an ordinary home collection, not a separate navigation tab. Provide a small overlay star control on cards (distinct from poster playback) and favorite controls in player details. Clicking it marks the recording as a favorite. Favorites never expire and remain protected from automatic cleanup until removed. The star reflects favorite status; details show Favorite status and Remove favorite controls. Removing clears protection immediately and makes the recording eligible for normal FIFO cleanup again. Favorite state is shared across clients. Explicit confirmed deletion remains possible.

### UI-13 — TV Series

TV Series is a special home collection of series, using series artwork and title plus the number of episodes currently retained. The TV Series collection first lists series groups; opening a series shows a responsive grid of its existing recordings using standard media cards and direct playback. Sort by known season/episode when both are available, otherwise by recording date. Player details show series title and `SxxExx` when both season and episode are known. Do not invent missing episode data. Only recordings with reliable series identity are grouped (see BE-09); other content remains in ordinary genre collections, including Other. No separate series management, subscriptions or per-series retention.

### UI-14 — Recording status and pause control

The header has a dedicated recording control separate from the Activity icon with exactly two states:

- Active (not paused): red button background and filled red dot, tooltip/accessible label “Recordings active — click to pause”.
- Paused: warning-tone button background and pause-bars icon, tooltip/accessible label “Recording paused — click to resume”.
- Clicking to pause shows an inline confirmation because active captures stop immediately; confirming toggles the global persisted pause state. Resuming takes effect without confirmation. Neither action shows a success toast. Pulsing stops under `prefers-reduced-motion`; state is conveyed by both icon/shape and colour.

Pausing immediately stops all active `recording` captures, discards partial staging files and marks those jobs Failed with reason “Recording stopped by pause”. Verifying, Encoding and Finalizing jobs continue because they use no network. While paused, the scheduler launches no captures; scheduled jobs whose start passes during pause fail as “Recording missed: recording paused”. Future scheduled jobs run normally after resume. Pause state is shared across clients and persists across restarts.

## 5. TV Guide

### UI-07 — Compact textual guide

The calendar icon opens a secondary TV Guide backed by the local SQLite guide snapshot. It is a dense chronological list, not a poster catalog or channel-by-time grid.

- No artwork, poster cards, external metadata enrichment or visual hero.
- Provide text search by programme title, subtitle or description (debounced 220 ms).
- Filters: day (`All days`, `Today · Live now` for programmes currently on air, plus seven selectable days including Today/Tomorrow labels), country, channel and original EPG category. Country filters the channel choices and resets an invalid channel. Enabled channels only. Filters wrap naturally on phones and combine.
- List upcoming broadcasts chronologically under day headings. Every row shows start/end times, programme title, channel, country, original category where known, and a Record or scheduled action. `SxxExx` is shown when both season and episode are present.
- Clicking a row's title expands the EPG description inline; do not open a new detail page. Missing descriptions state that no description is available.
- Record opens an inline choice between once and recurring series. Recurring series creates a persistent series rule for upcoming guide airings matching the normalized title on the channel. Scheduled rows show the job stage and Cancel only while scheduled; cancelled AI-origin recordings add a temporary exclusion so the next curation refresh does not recreate them. Expanded rows distinguish manual versus automatic origin and single versus recurring mode.
- Provide a Scheduled only toggle to inspect active and scheduled recordings; the action area shows the current job stage. No separate scheduling page.
- Include a collapsed AI discovery search control for one-off natural language discovery. Results are actual guide entries shown with a “Show in guide” action that switches filters and expands the matching row; they are never scheduled automatically. This is separate from the persistent AI interest query in Settings.
- Show times in the user's selected timezone. Load 20-row pages with “Show more” progressive pagination.
- Include no-results, missing-description and missing-guide states, distinguish a selected channel with no guide data, and offer retry on network/API errors.

## 6. Recording Activity

### UI-08 — Recording pipeline list

The pulse icon opens a secondary Activity view. It is a live monitor of actual recording jobs, not a log of user actions and not a scheduling page. Pending schedules appear only in the Guide.

- List active and terminal jobs (excluding scheduled jobs), active jobs first in newest-start order, then terminal jobs in newest-outcome order. Finished and Failed jobs stay in the list for two days after their outcome time, then disappear automatically.
- Activity also lists periodic duplicate cleanup runs (`kind=dedupe`): Fingerprinting with determinate progress over pending films, then Comparing duplicates with indeterminate progress; finished rows show the duplicates deleted in that run. No stop action is offered.
- Each recording job enters as Recording, then passes through Verifying and Encoding, briefly shows Finalizing (`enriching`) during final classification/publication, and ends as Finished or Failed. Show the current state as a status pill at the top right of the row; do not add a separate stage rail or stepper line.
- Show determinate progress for Recording (elapsed capture window), Encoding (`ffmpeg out_time_us` / source duration) and duplicate Fingerprinting (processed/total films). Show Verifying, Finalizing and duplicate Comparing as indeterminate progress. During Encoding also show the active encoder label (CPU/VAAPI/NVIDIA); no quality profile.
- Each row shows channel logo, title, channel, full date/time for active start and terminal outcome in the selected timezone, plus encoder label during Encoding. Duplicate cleanup rows show the deleted title and resolution. Failed rows show the reason.
- Active Recording and Encoding rows offer Stop with inline confirmation (“Keep running” cancels). Confirming Stop job discards active work, cleans staging files and marks the job Failed with a user-stopped reason. Active Recording rows also offer **Stop & encode**, which closes the capture cleanly and continues through Verifying and Encoding instead of failing. Stopping Encoding does not publish partial output; Verifying and Finalizing are brief and not stoppable.
- Job state is durable; activity continues independently of which screen or browser is open. Refresh while Activity is open and the tab is visible with lightweight polling every 3 seconds. Terminal rows remain available for exactly two days after completion or failure, including across restarts, and are pruned on startup, periodic maintenance and activity queries.
- Show summary counts (`active · finished · failed`) and an empty state when no activity exists. Active counts include recording, verifying, encoding, finalizing and duplicate cleanup jobs; finished counts ready jobs; failed counts failed jobs.

## 7. Settings

### UI-09 — Main panel

Use a single, orderly form with clearly separated sections. Ordinary setup should take less than a minute. A Save button persists validated preferences and provides clear confirmation.

**Television sources**

- Searchable multiple-country selector with checkboxes and removable chips for selected countries.
- Timezone selector with IANA timezone choices (plus the browser's system zone labelled “— System”), default `Europe/Rome` on first run.
- Brief indication that IPTV-org is the intended source of channels and international guides. No source URL inputs in the ordinary form.

**Automatic curation**

- Enable/disable automatic recording.
- Persistent natural-language preference field.
- AI provider selector (`openai-compatible`, `anthropic`, `ollama`; arbitrary saved provider names remain selectable), model, optional endpoint URL and write-only masked credential input (blank preserves a saved key; saved state is indicated).
- Automatic recording is off by default. Enabling it blocks save until the persistent preference and required provider fields (model, effective endpoint, credential for hosted defaults) are complete; clearing it allows saving an incomplete AI block.

**Storage**

- Maximum library size as a whole-GB slider (minimum 1 GB), not radio buttons.
- Editable numeric value in GB synchronized with the slider. The slider maximum derives from recording filesystem capacity minus `TIVU_RESERVE_FREE_GB` (default 1 GB), never below the current configured cap or 1 GB.
- Show a storage usage bar with used GB, configured limit, percentage and over-limit state. If the limit is below current usage, show an honest warning rather than a negative remaining-space value.
- Explain rolling storage: automatic cleanup starts at 90% of the configured cap and deletes oldest eligible recordings until usage falls strictly below 80%. Active jobs, active playback and favorites are protected. Lowering a limit below current usage requires inline confirmation before retention acts.

**Appearance**

- Light / Dark / System theme selector. Switching theme updates all views immediately.
- No separate theme toggle in the header.

### UI-10 — Recording and service status

Keep these controls visible in the single form; do not hide a small group of settings inside a collapsed Advanced section.

- Recording start/end padding in minutes (backend stores seconds; default 120 seconds each; server maximum 3600 seconds) and maximum simultaneous recordings (default 4, range 1–16 server-side; the form renders the server maximum). No total or daily recording budget.
- Encoder and mandatory output format H.264 / AAC / MP4 are determined by the deployment variant (`TIVU_ENCODER`), not form fields; no quality selector, FFmpeg command or tuning controls. Show active encoder and output format in Service status.
- Compact service status refreshed while the settings view is open: IPTV-org channels, guide freshness with refresh-pending state, automatic curation state (off, missing preference, waiting, running, last successful run or provider error with a red dot), recording queue counts, active encoder/output format and an additional Storage warning when captures are suspended. It is the final visible Settings section.

Credentials are submitted only to the same-origin trusted-local backend (no application login), saved in the SQLite `credentials` table and never returned to the browser. The client supports OpenAI-compatible JSON-schema endpoints (with a per-client `x-opencode-session` header on OpenCode Go endpoints), Anthropic tool-schema requests and a local/Ollama endpoint preset, with configurable HTTP(S) endpoints validated server-side. No page for statistics, category normalization, caching parameters or source refresh intervals.

## 8. Responsive interaction and visual quality

### UI-11 — Desktop and mobile

- Start from a mobile-friendly layout. Target 320–430 px phones, 768 px tablets and 1280–1920 px desktop displays.
- Home carousels should show roughly two posters on a phone, three or four on tablets and five to seven on desktop, adapting to real available width. A partial next card may hint at horizontal scrolling. Use native swipe scrolling on phones and discreet desktop arrows where useful.
- Genre and search result grids should use responsive CSS Grid, with roughly two columns on phones, three or four on tablets and four to seven on desktops.
- Horizontal scrolling belongs only to carousel rows: the page and form must never overflow horizontally.
- Keep guide rows legible and compact on narrow screens, reorganizing metadata beneath the title rather than squeezing a desktop table.
- Keep controls touch-friendly (approximately 44 px hit targets where practical), keyboard accessible and independent of hover.
- Include visible focus, appropriate contrast, semantic labels, alt text and sensible reduced-motion behavior.

# Part B — Backend specification

## 9. Architecture and reuse

### BE-01 — Current modules and boundaries

The implementation is a single Python package under `src/tivu/` with a static frontend under `src/tivu/web/`. Layering follows `AGENTS.md`: frontend (`api.js` transport → `service.js` state/loading → `app.js` views) → `webserver.py` transport → `Recorder` application facade → `LibraryService`/`SourceService`/curation service logic → `Store` and hardware/process/network drivers. `webserver.py` calls `Recorder` methods only and does not execute SQL, subprocesses or outbound requests.

| Module(s), under `src/tivu/` | Responsibility |
| --- | --- |
| `cli.py`, `runtime.py`, `instance_lock.py`, `release.py`, `http_driver.py` | CLI/version, process startup and shutdown, file locks for database and recordings directory, Uvicorn listener binding. |
| `configuration.py`, `domain.py`, `countries.py`, `genres.py` | Environment-derived configuration and validation, shared enums/constants, country names, fixed 24-genre taxonomy and text normalization. |
| `sources.py`, `source_service.py`, `safe_http.py` | IPTV-org country playlist and `guides.json` parsing, XMLTV parsing and channel matching, deterministic guide mapping and `channels.xml` generation, bounded SSRF-aware HTTP fetches. |
| `llm.py`, `curation.py` | Structured-output provider client (OpenAI-compatible, Anthropic, local/Ollama endpoint), compact candidate batching, interest selection and one-off discovery validation. |
| `storage.py` | Versioned SQLite schema (schema version 8), repository operations, settings revisioning, jobs, media, series rules, exclusions and source status. |
| `capture_driver.py`, `probe_driver.py`, `encoding_driver.py`, `artwork.py`, `fingerprint_driver.py` | FFmpeg capture and stream selection, FFprobe validation/fast-start checks, fixed H.264/AAC/MP4 encoders (CPU/VAAPI/NVIDIA), local WebP frame extraction, normalized WebP channel logos, SVG fallback posters/logos and 25-minute grayscale frame streams for fingerprinting. |
| `phash.py`, `phash_store.py`, `duplicates.py`, `dedupe.py` | 64-bit DCT perceptual hash, rebuildable `db/phash.sqlite` hash cache keyed by `media_id`, rare-hash prefilter, 10-minute aligned block matching, duplicate selection and periodic fingerprint/cleanup service. |
| `recorder.py` | Application facade and worker loops: scheduler, retry/reconnect, verification, encoding, finalization, curation, source refresh, maintenance, duplicate cleanup and status. |
| `library.py` | Library catalog reads, home collections, search pagination, playback state, favorites, series grouping, channel playlists, artwork resolution, storage accounting and rolling cleanup. |
| `webserver.py` | FastAPI routes, static frontend serving, Host/Origin/body/Content-Type checks, error mapping and media Range responses. |
| `web/` | Production static UI: `index.html`, `style.css`, `api.js`, `service.js`, `app.js`, `assets/` demo posters/logos. |
| `tests/`, `Dockerfile`, `compose*.yaml`, `pyproject.toml`, `README.md` | Python integration tests, Playwright smoke script with fixture server, container images and hardware override Compose files. |

The current service implements the scheduler, source import, AI curation/discovery, manual scheduling, capture/verification/encoding/finalization, library browsing and playback, rolling storage cleanup, periodic duplicate recording cleanup, local artwork and HTTP interface. There is no `prototype/`, `reference/`, fixtures-only frontend or legacy module set.

### BE-02 — Two-container deployment

`compose.yaml` defines two services and hardware overlays are additive files:

- **tivu:** released `ghcr.io/nbicocchi/tivu:<version>` image pinned by `compose.yaml`; `main` pushes validate the Docker build without publishing, while `v*` tags matching `project.version` publish `:<version>`, `:<major.minor>` and `:latest`. `compose.dev.yaml` overrides it with a local build for development. Python/FastAPI application plus FFmpeg/FFprobe and all worker threads (scheduler, verify, encode, enrich, refresh, maintenance, dedupe). Serves the static UI and API on the same origin. Compose sets `TIVU_ENCODER=cpu`, `TIVU_DATA_DIR=/data`, `TIVU_EPG_DIR=/epg`; `.env.example` defaults `TIVU_HOST=0.0.0.0`, `TIVU_PORT=17863` and optional `TIVU_AI_API_KEY`. Runs as `${TIVU_UID:-1000}:${TIVU_GID:-1000}` with `restart: unless-stopped` and JSON-file log rotation (10 MB × 3). Persistent mounts: `${TIVU_DATA_DIR:-./tivu-data/data}` → `/data` and `${TIVU_EPG_DIR:-./tivu-data/epg}` → `/epg`.
- **epg:** pinned `ghcr.io/iptv-org/epg@sha256:c77d5ea8234bd9badb0c36811896baea56bd31072110cd361efdde594112685a`. Only this service uses Node.js. Environment uses `CRON_SCHEDULE=0 */6 * * *` and `RUN_AT_STARTUP=true`; mounts the same `${TIVU_EPG_DIR:-./tivu-data/epg}` directory at `/epg/public`. It reads `channels.xml` written by Tivu and writes generated XMLTV files there. No EPG port is published.

Tivu fetches XMLTV from `TIVU_EPG_URL`, default `http://epg:3000/guide.xml`; configuration rejects endpoints other than the internal `epg` host, loopback/private addresses. `compose.vaapi.yaml` sets `TIVU_ENCODER=vaapi`, maps the render device and requires `TIVU_RENDER_GID`. `compose.nvidia.yaml` uses `gpus: all` and sets `TIVU_ENCODER=nvidia` with NVIDIA driver capabilities `compute,video,utility`. No additional always-on services. Health/status information lives in Settings → Service status.

The EPG refresh path is asynchronous: Tivu writes `/epg/channels.xml` atomically with mode 0644, preserving directory-inode semantics; the EPG container reads it on its next grab (`RUN_AT_STARTUP=true` runs one at container start). Tivu shows `guide_refresh_pending` after selected countries change until a refresh succeeds. The refresh loop polls XMLTV every five minutes and ignores unchanged bytes by SHA-256 fingerprint.

    IPTV-org playlists/catalog ────────────────┐
    IPTV-org EPG worker ── XMLTV ──────────────┤
                                              v
    Tivu: source import → guide → manual/AI selection → scheduler
                                                        |
                                                        v
           browser ← API ← library ← enrich ← encode ← verify ← capture
                             |          |
                       local SQLite   local artwork
                             |
                       local MP4 files

Keep the shared EPG directory mount, atomic replacement of `channels.xml`, upstream cron execution and no Docker socket, shell injection or user-generated commands. A changed channel mapping takes effect on the next EPG container grab. No Node.js is required by the frontend build.

## 10. International channel and guide sources

### BE-03 — IPTV-org as sole authority

Use the IPTV-org ecosystem as the only source:

- [iptv-org/iptv](https://github.com/iptv-org/iptv): country playlists from `TIVU_IPTV_BASE` (default `https://iptv-org.github.io/iptv`) at `/countries/{code}.m3u`; `GB` maps to `uk`.
- [iptv-org/epg](https://github.com/iptv-org/epg): official guide grabber container and mapping data fetched from `TIVU_EPG_GUIDES_URL` (default `https://iptv-org.github.io/api/guides.json`).

The user selects countries, not individual source URLs. Only selected country playlists and the guide catalog are fetched. Playlist entries are keyed by stable `tvg-id` (otherwise `stream-` plus a SHA-1 prefix of the URL), merge duplicate entries, prefer a display name with a `(NNNp)` resolution suffix, retain the first non-empty logo URL and sort streams with HTTPS before HTTP then lexicographically. `TIVU_DISABLE_CHANNELS` accepts comma-separated case-insensitive wildcard patterns matched against channel name, upstream id and alias to initially disable channels; an existing persisted channel state is preserved across refreshes. Never match channels or programmes by display name alone.

Guide mappings are matched by `xmltv_id` (`channel` or `channel@feed` from `guides.json`) to the channel's `tvg-id`. If multiple mappings exist, choose deterministically by exact id before `@feed` prefix, then `site`, `site_id` and `lang`. Each playlist channel receives at most one mapping; duplicate broadcasts are not merged from multiple guides.

Write `channels.xml` atomically with enabled mapped channels containing `site`, `site_id`, `lang` and `xmltv_id` (sorted by id/site/site_id; mode 0644; skipped when unchanged). A channel without guide data remains visible in Live TV but has no guide rows and is not eligible for EPG-driven recording. There is no stream probe during scheduling: scheduling chooses the first HTTPS-preferring validated candidate and reconnect attempts rotate through candidates; capture probes the stream at start to select video and audio streams. Use only lawful authorized streams; do not bypass geographic restrictions, DRM or access controls.

### BE-04 — Refresh and time

Source refresh runs in the `sources` worker using `TIVU_REFRESH_MINUTES` (default 360 minutes; initial attempt immediately at startup) for country playlists/catalog and a 5-minute poll (`_GUIDE_POLL_SECONDS`) for XMLTV from the internal EPG container. A country change sets `guide_refresh_pending` and signals an immediate channel refresh. Source status is stored per source name (`channels`, `epg`) with `last_success`, `last_attempt` and `error`, exposed via `/api/status`. Unchanged XMLTV bytes are detected by SHA-256 (`guide_fingerprint` in `meta`) and skipped without updating `last_success`. Parse/validate outside database writes; replace channels and matched programmes transactionally only after successful parsing. Failed, empty or malformed updates keep the last valid data and record the error; no matched programmes for enabled channels is also a failed EPG refresh. Successful channel refresh removes obsolete channels and their programmes while preserving saved channel state and logo paths; successful EPG refresh replaces the current guide. Expired programmes (`end <= now`) are purged at startup, maintenance and successful EPG refresh (which replaces the guide with upcoming entries). Active jobs and media retain self-contained snapshots.

Broadcast start/end and padded capture times are stored as UTC epoch seconds. XMLTV timestamps with offsets are converted to UTC; an XMLTV timestamp without an offset is treated as UTC. The configured IANA timezone controls guide day filtering and UI presentation only; changing it never shifts stored UTC times. Python `zoneinfo` handles DST transitions.

Guide data stays lightweight: XMLTV `title`, `sub-title` (stored as subtitle), `desc`, release year parsed from `date`, `episode-num` fields (`xmltv_ns` season/episode plus raw episode number), `category` list, `language` element, channel, start/end and language. `original_title` is currently empty for EPG matches. No external metadata queries, image fetching or web enrichment for unscheduled future airings. Guide category filtering uses original EPG categories. Do not normalize the EPG, including before AI selection. Only successfully encoded recordings are classified into the fixed library taxonomy during finalization.

## 11. Selection and scheduling

### BE-05 — Persistent automatic curation

Store one natural-language interest query (max 600 chars) and an `auto_record` flag (default off) in SQLite `settings`. After a successful EPG refresh or a change to query/auto-record/AI provider settings, the `sources` worker signals curation. Enabling `auto_record` requires the query and complete AI provider settings server-side; incomplete AI settings are allowed while automatic recording is off. Curation runs with the settings revision captured before starting; a successful, validated result replaces only future automatic schedules (`origin` = `interest`) and updates the persisted last-success timestamp. Manual schedules and active jobs are preserved. A failed or malformed AI response preserves existing schedules and persists the sanitized provider error for `/api/status`; changing curation settings, turning curation off or a later success clears the outcome. Playback history, stream URLs, credentials and filesystem paths are never sent.

The compact candidate representation is JSON-lines batches (`_BATCH_BYTES = 48_000`), header row defining columns, columns `id`, `title`, `subtitle`, `year`, `season`, `episode`, `language`, `categories`, `description` (clean whitespace, description truncated to 300 chars); no broadcast start/end times are sent. Candidates are upcoming enabled-stream guide rows, deduplicated by normalized title, capped by the fixed internal `max_programmes` default 3000, and batched before an LLM call. IDs sent to the model are 1-based local batch integers mapped back to guide IDs; the server resolves IDs to full programmes and future UTC times. No embeddings, RAG, vector storage or new deduplication algorithm is added.

Selection uses one pool: programmes matching expressed interests (origin `interest`). Selection keeps every confident proposal across all batches with no fixed count cap; the model is instructed to include only programmes it is confident are a strong match and to omit uncertain or weak matches. Explicit user exclusions apply. No daily/weekly quota. Operational limits are the configured maximum simultaneous captures (default 4) and storage capacity with rolling 90%/80% cleanup. No priority or overlap optimization algorithm.

Use JSON-schema-constrained structured output: `{"interest":[{"id":integer,"genre":enum24}]}`. Each selected entry carries one fixed 24-genre enum value; missing/invalid genre normalizes to `Other` without discarding a valid selection. Unknown, already-seen, expired or excluded IDs are discarded; if a non-empty result contains only unknown/invalid IDs the selection fails and existing schedules remain. Valid selections create once jobs with `origin` set to `interest` and `snapshot.ai_genre` set. Ignore model-provided URLs/commands; treat guide text as untrusted data. Disabling automatic recording or clearing the query cancels only future `interest` jobs (active and manual untouched). An unavailable AI leaves guide, library, live and existing manual schedules functional.

### BE-06 — Manual guide discovery

Guide text filters, one-off AI discovery (`POST /api/guide/discover`) and manual once/series scheduling are supported. One-off discovery uses the same compact candidates and JSON schema `{"ids":[integer]}` with a single query, keeps all confident matches across batches without a count cap, returns validated actual guide items without scheduling or side effects, and rejects unknown-only results; AI failure maps to 503. It never schedules anything.

Scheduling persists a full broadcast snapshot at job creation: `programme_id`, title, original_title, subtitle, description, year, raw categories, ai_genre, language, season/episode/episode_num, channel id/name/country, broadcast UTC start/end and sorted stream URL plus candidate list. A refresh may replace guide rows but never erases an accepted job snapshot. Jobs are created with padded capture start/end (`start_padding_seconds`, `end_padding_seconds`); once schedules avoid duplicate active jobs for the same programme/broadcast start. `mode=series` creates a persistent `series_rules` row for the channel and normalized title and schedules all matching upcoming airings; a rule with no upcoming airings is deleted and returns `id: null` with a message. Guide refresh also syncs series rules and adjusts uniquely identifiable moved manual jobs within ±15 minutes matching title and snapshot subtitle/season/episode evidence; ambiguous matches are left untouched.

Cancellation deletes a scheduled job immediately, or a series rule and its future scheduled jobs. Cancelling an `interest` job inserts an `ai_exclusions` row (title/channel/broadcast start, expiring after job end + 6 hours) so the next curation does not immediately recreate that airing; expired exclusions are pruned. Manual cancellations do not add exclusions. Active jobs cannot be cancelled through this endpoint. Duplicate checks, unique job identity and retry/publication idempotency remain mandatory; content-level deduplication at scheduling time, conflict priority/ranking and global overlap optimization are not implemented.

## 12. Recording and finalization lifecycle

### BE-07 — Capture, verification, encoding and finalization workers

    SCHEDULED → RECORDING → VERIFYING → ENCODING → ENRICHING → READY
         |            |           |          |          |
         └─────────── failure / cancellation handling ──┘

1. **Schedule:** durable SQLite job with a full EPG snapshot, padded UTC start/end, sorted stream candidates and opaque job id (`j-` + 20 hex). Active duplicate for the same programme/broadcast start is prevented by a unique partial index.
2. **Capture:** the scheduler thread polls every 0.1 s. It launches due jobs (`start <= now < end`, `broadcast_end > now`) only at their start time (within a 5 s scheduler grace); jobs whose start passed before service readiness or due to no recorder slot/storage suspension fail as missed rather than starting late. Only when active captures < `max_parallel` and storage is not suspended; missed windows fail. FFprobe probes the stream at capture start; FFmpeg then captures one selected video stream and optional audio stream by stream copy into `staging/<job>.capture.mkv` with `-rw_timeout` and allowed network protocols. For HLS inputs FFmpeg also receives `-seg_format_options merge_pmt_versions=1`. `TIVU_RECONNECT_ATTEMPTS` (default 3) allows retrying failed capture with rotated stream candidates while before job end. Recording progress is elapsed/window percentage. Exceeding the window stops capture cleanly.
3. **Verify:** `probe_driver.verify_video` runs FFprobe (15 s timeout) and requires at least one non-attached video stream with width/height and positive duration; invalid or missing capture fails and cleans files.
4. **Encode:** `EncodingRun` probes the verified capture, runs the deployment encoder into a temporary `.mp4.encoding`, reports progress from `out_time_us`, validates output, then renames to `<job>.mp4`. Output validation requires MP4 container, H.264 video, `yuv420p`, positive duration, AAC for every audio stream, and fast-start (`moov` before `mdat`).
5. **Finalize (`enriching`):** validates the encoded file again, builds the media row from the job snapshot, generates frame/fallback artwork, moves the MP4 into `recordings/<job>.mp4`, inserts the media row and marks the job `ready` in one SQLite transaction. Metadata failure is retried once by the enrichment worker; encoding failure is terminal.
6. **Publish:** media is exposed through Library/Player only after the transaction succeeds. Job id maps to media id `m-` + suffix (or generated uuid).
7. **Clean:** staging capture, logs and `.encoding` files are removed on success, failure or cancellation. Successful publication removes only temporary sidecars.
8. **Pause:** global pause is persisted in `meta.recording_paused`; while set, `_launch_due` launches nothing and fails due jobs as missed. Toggling pause stops every active `recording` job with Failed “Recording stopped by pause” and discards its staging files (`_poll_captures` kills the capture and cleans); local verifying/encoding/finalizing stages continue.

Workers are separate daemon threads (`scheduler`, `verify`, `encode`, `enrich`, `sources`, `maintenance`, `dedupe`), not HTTP requests. Job stage/progress/error/attempts/times and temp path are durable. On startup `Recorder._recover` reconciles: removes staging files not belonging to active jobs, prunes expired programmes/activity/exclusions, marks interrupted `recording` jobs Failed, marks already-started `scheduled` jobs Failed as missed without starting them late, recovers a complete validated encoded file from `encoding` to `enriching`, resumes `verifying`/`encoding` when capture exists, restores or fails `enriching` when staging/library files are missing, and reconciles the media catalog against local files. Idempotent retries never duplicate media because `media.origin_job_id` is unique.

A periodic `dedupe` worker runs daily at 06:00 in the configured timezone, starting the day after first startup (`meta.dedupe_next_date` seeds that date when absent), independent of guide refreshes. It fingerprints pending ready recordings into `<data-dir>/db/phash.sqlite` (`hashes(media_id, timestamp_s, phash)`, linked to `media.id`), limiting FFmpeg to 2 threads and pausing between films while an encoding is active; it compares rare-hash candidate pairs using aligned blocks of at least 600 seconds, and deletes duplicates through `LibraryService`: one favorite beats any non-favorite, then lower `width × height`, then shorter duration, smaller file size and larger `media_id`. Missing files, both favorites, missing dimensions or active playback skip the pair; skipped pairs are retried on the next daily run. Deletion removes the video, media row, unreferenced artwork and hashes. Activity uses `jobs` rows with `kind=dedupe`: `fingerprinting` (determinate progress over pending films), `comparing` (indeterminate), then `ready`/`failed`; `jobs.snapshot` stores total/processed counts and the deleted duplicate list. Dedupe progress and deleted titles are also logged. Interrupted dedupe rows are marked Failed on startup.

Activity exposes stages except `scheduled`: `recording`→Recording, `verifying`→Verifying, `encoding`→Encoding, `enriching`→Finalizing, `fingerprinting`→Fingerprinting, `comparing`→Comparing duplicates, `ready`→Finished, `failed`→Failed. Terminal jobs remain in `jobs` for two days from `outcome` (or `updated` fallback), pruned on startup, every 20-second maintenance and activity queries. Scheduled and active jobs are never age-pruned; cancelled scheduled jobs are deleted immediately. Stop is allowed only for active `recording` and `encoding`: it marks the job Failed immediately with reason “Recording stopped by user.” or “Encoding stopped by user.”, and the worker discards active work/files. `Stop & encode` (`finish_recording`) is allowed only for an active `recording` with a live capture; it stops FFmpeg cleanly (`q`/“completed”) so the job enters Verifying normally. Verifying and Finalizing are not stoppable. No partial or unverified file is published. Progress is deterministic for Recording/Encoding and indeterminate for Verifying/Finalizing; it is never simulated.

### BE-08 — Mandatory browser-compatible encoding

Published media must be MP4 containing H.264 video in 8-bit 4:2:0 (`yuv420p`), AAC audio when an audio stream is present, and fast-start metadata placement (`-movflags +faststart`). FFprobe validates container, first video codec/pixel format/dimensions, all audio codecs and positive duration; a fast-start check requires the `moov` atom before `mdat`. Capture chooses one non-attached video stream by largest resolution then bitrate, and one audio stream by channels, bitrate and sample rate; encoding maps `0:v:0` and optional `0:a:0`. Resolution is preserved without upscaling. No subtitle extraction or multi-track selection.

Encoders are fixed internal FFmpeg argument templates selected by `TIVU_ENCODER` (`cpu` default, `vaapi`, `nvidia`), checked at startup by encoding a one-frame test via `check_encoder`:

- CPU: `libx264`, `-preset medium -crf 28`, `-pix_fmt yuv420p`.
- VAAPI: `h264_vaapi` on `/dev/dri/renderD128`, `-qp 28`, VAAPI hardware decode with `scale_vaapi=format=nv12`; retries once with software decode and `format=nv12,hwupload` if the hardware-decode encode fails (including mid-stream resolution changes).
- NVIDIA: `h264_nvenc`, `-preset p4 -cq 28`, `-pix_fmt yuv420p`.

All use `-reinit_filter 0`, `-c:a aac -b:a 128k -ac 2`, `-f mp4`, `-movflags +faststart`, `-protocol_whitelist file`; the validated output contract is `yuv420p`. There is no remux shortcut: verified captures are always encoded into a temporary output and validated before publication. No hardware auto-detection, quality profile, bitrate/CRF UI, arbitrary FFmpeg arguments or shell command. Never publish HEVC, Matroska, raw capture, partially encoded files or output after stopped encoding; encoding failure is a real terminal failure. Failed staging files are cleaned on failure/startup.

## 13. Metadata and artwork: EPG only

### BE-09 — Finalization after recording

Metadata finalization runs only in the `enriching` stage after successful encoding and validation. It uses the full job snapshot: title, original_title (currently empty from EPG import), release year parsed as 4 digits in 1800–2199 else null, description as synopsis, language, channel/country, broadcast start/end (`recorded_at`/`broadcast_start` = broadcast start), original EPG categories and `ai_genre`. No external metadata provider, metadata language, provider credential or lookup cache is used.

Store one library genre per media row: `[normalize_genre(snapshot.ai_genre)]`, where valid fixed 24-category values pass through and missing/invalid becomes `Other`. Never derive library genres from EPG categories; original categories remain only in `epg_snapshot`/programmes. `media.genres` is a JSON array with exactly one canonical value. No user-defined genres or guide normalization.

Series grouping is conservative: only if the snapshot has a non-null season or episode and a non-empty normalized title, set `series_title = title` and `series_key = "epg:" + slug(channel_id + "|" + language + "|" + normalized_title)` (lowercase alphanumeric/dash slug truncated to 120 chars before the `epg:` prefix). Recordings lacking season/episode are never grouped and remain in their genre collection (often Other). Store `series_key`, `series_title`, optional `season`/`episode` directly on media rows; no series table.

Generate an artwork frame from the encoded local video at the midpoint (center-cropped from the original frame to 2:3, then scaled to 600×900 WebP, quality 75) when possible; otherwise generate a deterministic local SVG placeholder poster with title/initial and palette. Channel logos are normalized to at most 320×180 WebP. Missing channel logos serve a deterministic fallback SVG immediately; enabled channels also fetch the bounded playlist logo asynchronously (3 s timeout, 4 MB limit, raster signature validation), saving it on success. Unknown metadata is omitted. Artwork failures do not block publication. Use FFprobe duration for playback. Original broadcast snapshot is stored in `media.epg_snapshot` without stream URLs/candidates.

### BE-10 — Local metadata

SQLite is the durable metadata source; no per-recording JSON metadata sidecars exist. Metadata lives on the one-row-per-recording `media` table; `epg_snapshot` preserves original broadcast data separately from display classification (`genres`, `series_*`). Artwork files are local under the artwork directory and resolved through `LibraryService`/`Artwork`. Rendering, search and playback of published recordings require no external network or AI.

## 14. Persistence

### BE-11 — Versioned SQLite schema

`storage.py` owns all SQL. `_SCHEMA_VERSION = 8`; database opens use WAL, `synchronous=NORMAL`, foreign keys off, 30 s timeout, one write transaction per operation (`BEGIN IMMEDIATE`). `Store._check_database` rejects any existing non-empty database that lacks the core tables (`meta`, `settings`, `jobs`, `media`) or whose stored `schema_version` differs from this version, without modifying it; schemas are never upgraded or migrated at runtime. No automatic backup file is created. `<data-dir>/db/phash.sqlite` is a separate rebuildable cache with only the `hashes(media_id, timestamp_s, phash)` table; it has no foreign key to `recorder.sqlite` and orphans are pruned by the next dedupe sync.

SQLite is the only source for editable Settings preferences. Environment variables configure deployment paths/network/encoder and optional `TIVU_AI_API_KEY`; they do not override saved preferences. The AI credential is stored in the separate `credentials` table and never returned in settings responses or logs. A stored credential takes precedence over the environment variable.

Tables:

| Table | Core columns |
| --- | --- |
| `meta` | `key`, `value` — `schema_version`, `guide_fingerprint`, `recording_paused` (`0`/`1`), `dedupe_next_date` (`YYYY-MM-DD`), `curation_error`, `curation_last_success` epoch. |
| `settings` | Single row `id=1`: `countries` JSON, `timezone` (default `Europe/Rome`), `auto_record` (default 0), `query`, `storage_cap_bytes` (default 100 GB), `start_padding_seconds` / `end_padding_seconds` (default 120), `max_parallel` (default 4), `theme` (`system`), `ai_provider` (`openai-compatible`), `ai_model`, `ai_endpoint`, `guide_refresh_pending`, `revision`, `created`, `updated`. Encoder and quality are not stored. |
| `channels` | `id` (upstream tvg-id or stream hash), `upstream_id`, `name`, `country`, `streams` JSON, `logo_path`, `logo_source`, `guide_id`, `guide_site`, `guide_site_id`, `guide_lang`, `state` (`enabled`/`disabled`), `updated_at`. |
| `programmes` | `id` (`p-`+SHA-1), `channel_id`, `start`, `end` UTC, `title`, `original_title`, `description`, `year`, `categories` JSON, `language`, `subtitle`, `season`, `episode`, `episode_num`, `updated_at`. |
| `jobs` | `id` (`j-`+20 hex or `d-`+20 hex), `kind` (`recording`/`dedupe`), `programme_id`, `title`, `channel_id`, `channel_name`, `country`, `origin` (`manual`/`interest`), `mode` (`once`/`series`), `series_rule_id`, `stream_url`, `snapshot` JSON, capture `start`/`end`, `broadcast_start`/`broadcast_end`, `stage` (`scheduled`/`recording`/`verifying`/`encoding`/`enriching`/`fingerprinting`/`comparing`/`ready`/`failed`), `progress`, `encoder`, `error`, `attempts`, `temp_path`, `media_id`, `created`, `updated`, `started`, `outcome`, `stopped`. |
| `series_rules` | `id` (`r-`+20 hex), `title`, `channel_id`, `channel_name`, `country`, `created`, `updated`. |
| `ai_exclusions` | `title`, `channel_id`, `broadcast_start`, `expires_at`; composite primary key. |
| `media` | `id` (`m-`+20 hex), `origin_job_id` UNIQUE, `relative_path`, `size`, `duration`, `width`, `height`, `video_codec`, `audio_codec`, `pixel_format`, `title`, `original_title`, `release_year`, `synopsis`, `genres` JSON (one canonical genre), `language`, `channel_id`, `channel_name`, `country`, `recorded_at`, `added_at`, `broadcast_start`/`broadcast_end`, `poster_path`, `origin`, `resume_position`, `playback_completed`, `favorite` INTEGER (0/1), `series_key`, `series_title`, `season`, `episode`, `state` (`ready`), `epg_snapshot` JSON, `progress_updated_at`, `updated_at`. |
| `source_status` | `name`, `last_success`, `last_attempt`, `error`. |
| `credentials` | `key`, `value`. |

Indexes cover `channels(country)`, `channels(guide_id)`, `programmes(start)`, `programmes(channel_id,start)`, `jobs(stage)`, `jobs(start)`, `jobs(outcome)`, active job uniqueness `jobs(programme_id,broadcast_start)` for non-empty programme ids in scheduled/active stages, `media(added_at)`, `media(recorded_at)`, `media(series_key)` and `media(state)`. Search uses SQL filtering with a registered `fold()` function: `instr(fold(...))` over combined media display fields and `LIKE`/`json_each` over guide data; there is no external full-text index. JSON is used for small structured fields (`streams`, `categories`, `genres`, `snapshot`, `epg_snapshot`); media publication and job completion are one short transaction. No scheduled aggressive `VACUUM` is run.

### BE-11a — Current-state persistence and retention

SQLite MUST represent the current operating state, not the history of the service. Keep current configured channels, current/future guide airings, active and scheduled recording jobs, active recurring rules and applicable AI cancellation exclusions, the media actually retained, and current preferences. Exclusions expire when no longer relevant to future scheduling. The sole retained diagnostic history is Finished/Failed recording Activity for two days, in the existing job table. Favorites and series membership are current media attributes; remove with the media row, do not persist a history of favorites. Do not add audit trails, historical EPG, decision logs, deleted-media tombstones or indefinite viewing histories. Store only current resume state per retained media item.

Prune expired programme/job rows at startup and periodically, in short transactions. Deleting a media item removes its catalog row; it does not erase the still-in-window Activity outcome. Pruning Activity never removes a published media row or its file: library metadata and original broadcast snapshot are self-contained and have no lifetime dependency on jobs, programmes or channels. Use non-reused opaque job identity for idempotent publication. Reuse freed SQLite pages; no scheduled aggressive VACUUM is necessary. Validate that database allocation remains bounded by current data and the two-day window rather than elapsed service life.

### BE-12 — Filesystem and storage policy

The app uses `TIVU_DATA_DIR` when set (`/data` in Docker), otherwise `$XDG_DATA_HOME/tivu-data` or `~/.local/share/tivu-data`. Layout:

- `db/recorder.sqlite` (plus `recorder.sqlite.lock` and WAL/SHM files while open)
- `recordings/` — published `<job>.mp4` files and `.tivu.lock` lock file
- `staging/` — temporary captures `<job>.capture.mkv`, logs, encoded `<job>.mp4`/`.mp4.encoding`
- `artwork/posters/` and `artwork/logos/` — generated/extracted/fallback images

Store relative paths/opaque IDs; clients never supply filesystem paths. `LibraryFiles` and `Artwork` resolve paths under their roots, reject path traversal and symlinks, and never touch files outside managed storage.

Storage cap (`storage_cap_bytes`) is editable from Settings (whole GB in UI, min 1 GB). The server validates a new cap against `max(previous_cap, filesystem_total - reserve)` where reserve is `TIVU_RESERVE_FREE_GB` (default 1 GB); the UI slider maximum is `max(1, floor((filesystem_total - reserve)/1e9), ceil(current_cap_bytes/1e9))`. Usage reports sum of ready media sizes, configured cap, remaining (clamped at 0), over-limit flag, used/cap GB, percentage, filesystem total/free bytes and media count. Lowering the cap below current usage requires `confirm_storage_reduction=true`, otherwise 400.

Rolling cleanup (`LibraryService.clean_storage`) is byte-based and hysteretic with fixed constants `STORAGE_HIGH_WATER=0.9`, `STORAGE_LOW_WATER=0.8`: reclaim when used bytes >= 90% of cap or a previous reclaim is in progress; iterate eligible READY media ordered by `(recorded_at, id)` oldest first, deleting file then DB row until used bytes < 80% of cap. Favorites (`favorite = 1`) and protected IDs are skipped until the favorite is removed; protection also includes active playback requests, a 15-second playback grace after progress/playback requests, and active job media IDs. If free filesystem space is below reserve or used bytes remain >= 80% after cleanup, captures are suspended and `storage.suspended_reason` is reported; favorite protection is never overridden. Cleanup runs at startup/maintenance boundaries (20-second maintenance loop), after publication and after confirmed cap reductions. Explicit confirmed deletion is allowed. Orphan artwork not referenced by any media/channel is removed on delete/reconcile/cleanup; failed staging and orphan files are cleaned on recovery/failure.

Deletion (`DELETE /api/media/{media_id}`) is rejected with 409 while a video response is actively streaming that media, then removes the file (missing file tolerated) and catalog row and cleans orphan artwork. `LibraryService.reconcile` at startup removes catalog rows whose managed media file is missing or resolved outside the library root, updates changed sizes, clears missing poster paths and cleans orphan artwork. Existing untracked files are not imported or deleted. Metadata is never deleted merely because it lacks an external provider; no date-based expiry, total recording budget or retention setting exists.

## 15. HTTP API and frontend integration

### BE-13 — Same-origin API and transport

FastAPI routes in `webserver.py` call only `Recorder` methods. Requests validate types/lengths; validation/data errors map to JSON `{"error":{"code","message"}}` with 400 (`invalid_request`, `invalid_host`), 403 (`invalid_origin`, `forbidden`), 404 (`not_found`), 409 (`conflict`), 413 (`body_too_large`), 415 (`invalid_content_type`), 503 (`ai_unavailable`) or 500 (`internal_error`); other Starlette HTTP errors keep their status with code `http_error` (404 uses `not_found`). No stack traces or secrets are returned. Catalog/guide responses are paginated.

| Method and route | Current behavior |
| --- | --- |
| GET `/` and static | Serves `index.html`; `GET /style.css`, `/api.js`, `/service.js`, `/app.js`, `/assets/{asset_path:path}` serve local static files with safe resolution and no-cache/asset caching. |
| GET `/api/library` | Home `rows`, `counts`, `collections`; READY media only; rows capped at 12 items (`_HOME_LIMIT`). |
| GET `/api/media` | Query `collection` (`favorites`, `continue`), `genre` (one of 24), `q` (max 600, folded substring over title/original_title/genres/year/synopsis/channel/country), `page` ≥ 1, `page_size` 1–100 default 24. Returns `items` sorted by added timestamp newest first, except Continue Watching by latest progress first; a text query sorts alphabetically by title unless combined with Continue Watching; plus `page`, `page_size`, `total`, `has_more`. |
| GET `/api/media/{media_id}` | Decorated single READY media metadata; 404 otherwise. |
| GET `/api/media/{media_id}/playlist` | READY media only (else 404); returns single-item M3U (`audio/x-mpegurl`) linking to `{base_url}/api/media/{media_id}/video`, as attachment with ASCII fallback filename and UTF-8 disposition, `no-store`. |
| GET/HEAD `/api/media/{media_id}/video` | `FileResponse` `video/mp4`, `Cache-Control: no-store`, Starlette byte-range support: valid single range 206 + `Content-Range`, unsatisfiable 416, GET/HEAD correct length. Registers active playback reference; releases when response finishes. |
| PUT `/api/media/{media_id}/progress` | JSON `{position: finite number ≥ 0}`. Clamps to duration; `≤0` resets; `≥95%` duration marks `playback_completed=true` and `resume_position=0`, otherwise stores position. Returns updated decorated media. |
| POST `/api/media/{media_id}/poster` | JSON `{}`; extracts a random 10–90% poster frame with FFmpeg to the deterministic poster path via atomic temp replace, versions the poster URL by file mtime, updates `poster_path` only when replacing a fallback or different path, returns updated decorated media; 404 unknown/not ready, failure keeps previous poster. |
| PUT `/api/media/{media_id}/favorite` | JSON `{active: boolean}`. `true` marks the recording as a permanent favorite (`favorite = 1`), `false` clears it; returns updated media. |
| DELETE `/api/media/{media_id}` | Confirmed client deletion; 409 if that media is actively streaming (`Conflict`), else removes file/catalog/artwork and returns `{ok,id}`. |
| GET `/api/series` | `{items:[{kind:"series",id,series_key,title,episode_count,latest_added,poster_url}],total}` sorted by latest added episode newest first. |
| GET `/api/series/{key:path}` | `{key,title,episode_count,items}` sorted by season/episode when both are known, otherwise by recorded_at; 404 if no retained recordings for key. |
| GET `/api/artwork/{identifier}` | Resolves/generates local media poster or channel logo/fallback; posters `private, max-age=31536000, immutable`, logos `private, max-age=3600`; 404 unknown. |
| GET `/api/channels` | `{countries: selectedCodes, available: all channels}` with `id,name,country,country_name,logo_url,has_guide,stream_count,stream_available,enabled`; disabled channels included. |
| PUT `/api/channels/{channel_id}/state` | JSON `{enabled: boolean}`; persists state and rewrites shared `channels.xml`; returns `{ok,id,enabled}`. |
| GET `/api/channels/{channel_id}/playlist` | Enabled channel with valid stream only (else 404/400); returns single-channel M3U (`audio/x-mpegurl`) as attachment with ASCII fallback filename and UTF-8 disposition, `no-store`. |
| GET `/api/guide` | Query `date` (`live` or `YYYY-MM-DD`), `country`, `channel`, `genre` (exact original category), `q` (title/subtitle/description), `scheduled_only` bool text, `page` ≥ 1, `page_size` 1–100 default 30. Returns `items`, `page`, `page_size`, `total`, `has_more`, `categories` currently in use, `now`, `timezone`. Items include programme and channel fields, `scheduled`, `job_id`, `job_stage`, `job_origin`, `series_rule_id`, `stream_available`. |
| POST `/api/guide/discover` | JSON `{query: string}` (max 600, non-empty); returns `{items: actual guide items}` with no scheduling. AI unavailable/failure maps to 503. |
| POST `/api/recordings` | JSON `{programme_id: string, mode: "once"|"series"}` (mode default `once`); schedule validates upcoming enabled stream and returns `{id, job_ids}` (existing once job adds `existing:true`; empty series adds `message`). |
| DELETE `/api/recordings/{recording_id}` | Deletes series rule and its future scheduled jobs, or cancels a scheduled job (adds AI exclusion when automatic); active jobs return 409; unknown 404. |
| GET `/api/activity` | Active and two-day terminal jobs (scheduled excluded), progress/error/encoder/flags, `summary` and `counts` with active/finished/failed, `timezone`, `now`. |
| POST `/api/activity/{job_id}/stop` | Recording or encoding only; marks Failed immediately with user-stopped reason. Other stages 409. |
| POST `/api/activity/{job_id}/finish` | Recording with live capture only; closes capture cleanly to continue pipeline; otherwise 409. |
| PUT `/api/recording/paused` | JSON `{paused: boolean}`; persists global pause state, immediately fails active recording jobs with reason “Recording stopped by pause” when pausing, returns `{ok,paused}`. |
| GET/PUT `/api/settings` | Revision-aware read/save. GET returns saved fields plus `revision`, `ai_api_key_set`, `storage`, `storage.slider_max_gb`, `guide_refresh_pending`, `encoder`, `output_format`, `options` (countries, timezones, themes, storage bounds, max parallel/padding limits, encoder, output format), never the secret. PUT requires matching integer `revision`, rejects unknown keys, validates all fields and requires complete query/provider settings when enabling `auto_record`; `ai_api_key` write-only (blank ignored); `confirm_storage_reduction` required to lower cap below usage; revision mismatch 409. |
| GET `/api/status` | Version, `recording_paused`, timezone/countries, storage usage/suspension/reserve, source status entries, guide freshness summary, AI `curation_state`/`curation_error`/`curation_running`/`curation_last_success`, queue stage counts, encoder, output format and `now`. |

The browser polls Activity every 3 seconds while open and status every 3 seconds globally while the tab is visible (header recording control and Settings service status); guide requests use tokens to ignore stale responses, and settings edits are not overwritten by status refreshes. Progress is sent periodically and on lifecycle events. External source/artwork/provider calls remain server-side; browser requests are same-origin local assets/API. Startup loads settings, library and status only; channel lists load when Live TV or Guide opens. Gzip compresses eligible responses of at least 500 bytes when accepted; paths under `/api/artwork/` and `/api/media/` and image/video suffixes are left uncompressed. M3U output sanitizes whitespace and quotes and uses only an enabled channel's validated stream; there is no live proxy or runtime transcoding.

## 16. Security, operation and failure handling

### BE-14 — Personal deployment and security

Deploy for a trusted home LAN; there is no Tivu authentication, login, session, profile or role. Every reachable client shares library/settings and can modify or delete recordings; do not expose the port to the public internet. Remote access/auth is out of scope.

`SecurityMiddleware` in `webserver.py` enforces on every HTTP request:

- Host must be valid and match configured hosts, `localhost`, a private/loopback/link-local IP, a dotless hostname or a `.local`/`.lan`/`.home`/`.internal`/`.home.arpa` suffix; otherwise 400 `invalid_host`. Invalid/missing Host rejected.
- Mutating/body methods (`POST`, `PUT`, `PATCH`, `DELETE`) with an Origin header require exact same scheme, hostname and port; mismatch or `null` returns 403 `invalid_origin`. `DELETE` and mutations have JSON-only content-type checks (non-empty body/content-type must be `application/json` or 415 `invalid_content_type`).
- Request bodies are buffered with a 65,536-byte hard limit (`413 body_too_large`); static/assets paths resolve inside the web root and reject traversal/symlinks; video and artwork paths resolve inside managed roots; never serve config, credentials, raw diagnostics or arbitrary files.
- Baseline response headers: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, CSP `default-src 'self'; img-src 'self' data:; media-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`.
- Configuration validates `TIVU_HOST` (IP/localhost, rejecting multicast/link-local/reserved), `TIVU_PORT` (1–65535), and source URLs. `TIVU_EPG_URL` only accepts internal `epg` host or loopback/private endpoints.

Credentials stay server-side in the SQLite `credentials` table (or optional `TIVU_AI_API_KEY` env fallback); settings GET exposes only `ai_api_key_set`, never the value. Provider errors redact bearer/API-key patterns in `llm.py`; upstream JSON error messages are bounded and shown in curation status and AI discovery results. Database backup includes the credential table; keep backups private.

Outbound HTTP (`safe_http.py`) uses disabled environment proxies, validates URLs (HTTP/HTTPS only, no credentials), bounds response size and timeout, rejects oversized/decompression bombs and unsupported images, and restricts redirects to configured `trusted_urls` where supplied (source/provider requests) and blocks private/loopback/link-local hosts unless explicitly allowed. XMLTV parsing rejects DTD/ENTITY and NUL bytes, decompresses gzip with a 64 MB cap, and treats EPG text and LLM output as untrusted data. FFmpeg/FFprobe use argument arrays, protocol whitelists, bounded timeouts and no shell. LLM requests use structured JSON schemas; selected IDs are resolved server-side, unknown IDs discarded and model commands ignored.

Startup (`runtime.main`) checks FFmpeg/FFprobe, verifies the selected encoder can initialize (`check_encoder`), acquires exclusive database and recordings locks, then reconciles DB/files/staging. Workers resume or fail recoverably and never duplicate published media. Logs use bounded JSON-file rotation (10 MB × 3) and concise warnings/errors; EPG/AI failures do not block existing library browsing or playback. A manual backup must cover the whole data directory (database including credentials, recordings, artwork); restore requires stopping Tivu first.

# Part C — Implementation and verification

## 17. Acceptance tests and current coverage

Tests use local fixtures/mocked external endpoints; no third-party streams or paid AI calls. Current automated coverage:

- `tests/test_integration.py`: startup/settings persistence, channel disable state and grabber sync, guide live filter and accent folding, TMDB rejection, country playlist codes, source refresh preservation/failure, HTTP media GET/HEAD/Range/416, channel and media M3U attachments, settings validation/revision/secrets, Host/Origin/JSON/body/path checks and symlink rejection, previous and incompatible schema rejection, untracked files untouched, Activity retention/order/missed/stop rules, finish-to-pipeline, storage hysteresis/protection/favorites, recording pause stop/discard/block/persist/resume, curation validation/replacement/failure and per-batch IDs, LLM retry/OpenCode session header, portrait/midpoint poster and WebP logo extraction, poster re-roll replacement, H.264/AAC output validation/finalization, VAAPI decode/fallback templates, direct HLS stream selection/PMT merge, fallback publication and restart with fixture stream.
- `tests/browser_fixture.py` + `tests/browser.cjs` (Playwright/Chromium): populated UI smoke test for version badge, Live TV last-row layout/search/country clear/download/channel toggle/logo fit, poster playback, search, favorites, Activity Stop & encode confirmation, Settings absence of removed metadata and exploration controls, no overflow at 320/390/768/1440 px in light/dark, guide pagination/schedule/cancel, and zero page errors.

Retained acceptance criteria:

| ID | Test and acceptance |
| --- | --- |
| A-01 | Configure two countries; derive correct IPTV-org channels and grabber mapping. EPG container produces XMLTV, Tivu imports and matches it; changing countries updates the grabber automatically on its next refresh. |
| A-02 | Malformed/missing EPG leaves last valid guide and library usable; channels lacking guide remain in Live TV. Verify UTC/DST and changed timezone. |
| A-03 | Save interests; successful new guide/query change recalculates future automatic selections using compact original EPG fields, valid IDs and one validated genre per selection (invalid/missing becomes Other). Manual and active jobs survive; no new content deduplication or overlap policy. One-off AI search creates no jobs. AI off/failure preserves manual functionality. |
| A-04 | Schedule short fixture stream; observe actual persistent Activity stages. Stop recording/encoding => failed; no unverified/raw publication. Restart at each stage without duplicate media. |
| A-05 | Encode non-MP4/non-AAC input and verify H.264/AAC MP4, 8-bit 4:2:0, fast-start. Reject broken output; test CPU and available hardware separately. |
| A-06 | Completed recording uses EPG metadata, the validated AI genre or Other, and produces a video frame or local placeholder artwork; no external metadata traffic. |
| A-07 | Completed recordings are placed in one of the 24 fixed genres only via validated AI selection, otherwise Other; Continue Watching by last progress, home media collections by added order newest first, Favorites by permanent favorite status and TV Series by reliable grouping. Search returns each media row once. Offline browsing and playback work. |
| A-08 | GET/HEAD/full and partial Range responses, seeking, resume, deletion and unavailable file behavior are correct. M3U downloads only for enabled channels with available streams and READY media. |
| A-09 | With differently sized media files, at 90% or above of cap delete oldest eligible recordings until strictly below 80%; preserve active jobs/playback and favorites, suspend capture if space cannot be reclaimed. Favorite add/remove persists across restart and favorites never expire. Reconciliation removes stale references safely; artwork cleanup preserves shared assets. |
| A-10 | Verify home cards, Favorites and TV Series, grid/search cards, player details, Activity, Guide, Live TV, Settings (sources, availability, recording, storage, appearance, service status; default 4 workers, no quality or authentication controls) in light/dark themes at 320, 390, 768 and 1440 px, keyboard/touch, no overflow. Verify Live TV search and country filtering combine and the first click downloads the M3U without a dialog. |
| A-11 | Trusted-LAN clients use the service without login; test invalid IDs/path traversal, secret redaction, invalid host/origin, untrusted metadata input and bounded network/file downloads. |
| A-12 | Start independently of the previous release. Reject its database without modifying it and do not import untracked recordings. No removed prototype/reference directory is required. |
| A-13 | Simulate repeated refresh/record/delete cycles and clock advancement: past guide rows and obsolete channels disappear, Finished/Failed Activity expires after two days including across restart, active jobs remain, media survives Activity pruning, deleted media leaves no tombstone, and artwork cleanup preserves shared assets. |
| A-14 | Pause immediately stops active captures and discards partials, blocks queued launches, persists across restart, shows header state, and resumes future scheduled recordings without toast or confirmation. |

## 18. Current delivery state and upgrade rules

The implementation is complete across the layering in BE-01: versioned SQLite schema and durable job snapshots, two-container Compose with pinned EPG image, IPTV-org source import and `channels.xml` generation, compact interest curation and one-off discovery, capture/verify/encode/finalize pipeline with fixed encoder variants, library/search/player/favorites/series, rolling 90/80 retention, and the static responsive UI wired to the API. CPU is the validated default; VAAPI and NVIDIA are provided as Compose overlays and must satisfy the same output contract.

Do not migrate configuration files, databases or recordings from previous releases. Tivu Next rejects incompatible or differently versioned databases without modifying them and never imports untracked files from `recordings/`. Back up the whole `tivu-data/data` directory (including credentials in SQLite) while stopped; the EPG directory is disposable and regenerated.

## 19. Internal constants, engineering choices and non-goals

The following current defaults are fixed internal implementations, not user preferences:

- Activity retention: 2 days; favorites never expire; playback completion threshold: 95%; playback protection grace: 15 seconds.
- Storage hysteresis: 90% high water, 80% low water; default cap 100 GB; default reserve free space 1 GB; maintenance loop every 20 seconds; home row limit 12; Continue Watching See all page 24; search debounce 180 ms; guide pagination 20 rows (30 API default); Activity/status polling 3 seconds.
- Source refresh default 360 minutes; guide XMLTV poll 300 seconds; manual moved-airing match window ±15 minutes; AI exclusion grace 6 hours; default max parallel 4 (limit 16); padding default 120 seconds each (max 3600); LLM batch byte budget 48,000, description 300 chars, max candidates 3000, no fixed result count cap, timeout 120 s with 3 attempts/backoff.
- Encoder templates: CPU `libx264 -preset medium -crf 28 -pix_fmt yuv420p`; VAAPI `h264_vaapi -qp 28` on `/dev/dri/renderD128` with VAAPI hardware decode (one software-decode retry on encode failure); NVIDIA `h264_nvenc -preset p4 -cq 28 -pix_fmt yuv420p`; all include `-reinit_filter 0`, `-c:a aac -b:a 128k -ac 2`, `-f mp4`, `-movflags +faststart` and validate `yuv420p` output. No quality tuning in UI.
- Series grouping occurs only with season or episode evidence and uses channel/language/normalized-title identity. Initial artwork frame is midpoint 600×900 WebP (poster re-roll uses a random 10–90% timestamp); channel logos are normalized to ≤320×180 WebP; fallback SVG posters/logos are local.

Non-goals: new deduplication or scheduling-overlap/priority algorithms (separate project), daily/weekly recording quotas, extra quality profiles, application authentication, full EPG poster enrichment, custom IPTV scrapers, other metadata providers, external image search, AI-generated artwork, live browser player, browser-side HLS/DASH playback, separate HLS segment collectors, transcoding on playback, separate media-server infrastructure, multi-user profiles, behavioral recommendation engine, mobile native app, extensive admin interface, indefinite recording history, historical EPG, audit trails or AI decision archives.

**Definition of done:** one Compose launch, minimal configuration, international guide, scheduler and AI discovery, verified MP4, EPG metadata with local frame or placeholder artwork, responsive UI with Favorites and TV Series, rolling library, offline playback of recordings made by Tivu Next, and recoverable failures.

## 20. Source references

- Previous Tivu baseline (historical comparison only): https://github.com/nbicocchi/Tivu
- IPTV-org playlists: https://github.com/iptv-org/iptv
- IPTV-org guide container documentation: https://github.com/iptv-org/epg#docker
- Guide mapping conventions: https://github.com/iptv-org/epg/blob/master/CONTRIBUTING.md
