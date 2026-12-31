<h1><img src="src/tivu/web/assets/favicon.svg" width="48" height="48" alt=""> Tivu</h1>

**Turn live TV into a library you can watch on your own schedule.** Tivu is a
self-hosted IPTV recorder (DVR) for your home server. Pick a film or series from
the TV guide, or tell Tivu what you like and let it schedule matching broadcasts.
Recordings are saved as local MP4 files you can watch in your browser.

Tivu started as a spec-driven development (SDD) experiment and grew into a
working app. See [SPEC.md](SPEC.md) for the specification behind it.

[Quick start](#quick-start) · [Hardware encoding](#hardware-encoding) · [Report an issue](https://github.com/nbicocchi/Tivu/issues)

![Tivu’s My Library screen showing recordings in the Drama and Family collections](docs/library.webp)

*My Library with recordings from Italian TV.*

[Watch the demo (MP4, 1:24)](docs/demo.mp4) for a look at automatic curation
and the TV guide.

## What you can do

- **Record TV from around the world.** Choose countries in Settings to get channel playlists from [IPTV-org](https://github.com/iptv-org/iptv) and programme schedules from [IPTV-org EPG](https://github.com/iptv-org/epg).
- **Record once or follow a series.** Search the TV guide by title, country or channel and schedule recordings without an AI account.
- **Build a library around your interests.** Connect an optional AI provider to match upcoming guide entries against a saved description of what you like.
  - For example: “Record classic Italian comedies and documentaries about space.”
- **Watch later.** Search your recordings, browse series, and pick up where you left off. Open live channels in VLC or another M3U player.
- **Clean up repeat broadcasts.** Tivu compares the video itself to detect and remove duplicate recordings, even when their guide titles differ.
- **Give the library a disk budget.** Tivu removes the oldest eligible recordings as the library fills up. Favorites are protected from automatic cleanup.

## Quick start

### 1. Start Tivu

On a Linux host with Docker Engine, Docker Compose and space for recordings:

```bash
git clone https://github.com/nbicocchi/Tivu.git
cd Tivu
cp .env.example .env
chmod 600 .env
mkdir -p tivu-data/data tivu-data/epg
```

In `.env`, set `TIVU_UID` and `TIVU_GID` to the output of `id -u` and `id -g`
if your user differs from the defaults (`1000:1000`). If you change the data
paths, ensure both directories exist and are writable by the configured user.

Tivu has no login. Run it on a trusted network; anyone who can reach it can
change settings or delete recordings. For access only from the Docker host,
set `TIVU_BIND=127.0.0.1` in `.env`.

Start Tivu with CPU encoding:

```bash
docker compose up -d
```

To update, change the image tag in `compose.yaml` to a newer release, then
pull and recreate the service:

```bash
docker compose pull
docker compose up -d
```

Back up `tivu-data/data` before updating. The image tag matches the Tivu
version shown in the app; `latest` tracks the latest release.

To build locally from source instead:

```bash
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
```

Open [http://localhost:17863](http://localhost:17863) on the Docker host.

### 2. Set up your TV guide

In **Settings**, choose your countries, timezone and library size limit, then save.

Check **Settings → Service status** for guide freshness. Channel and guide
availability vary by country.

### 3. Record manually

No AI needed. On first start only, after saving your countries, recreate the
EPG container to download the guide immediately and wait about five minutes
for Tivu to load it:

```bash
docker compose up -d --force-recreate epg
```

Open **TV Guide**, find an upcoming programme and choose **Record**.

Track recordings in **Activity** once they start. When encoding finishes,
they appear in **My Library**.

### 4. Record automatically

In **Settings → Automatic curation**, configure an AI provider
(OpenAI-compatible, Anthropic or Ollama), enter your
interests, enable **Record automatically** and save.

Google AI Studio and OpenRouter offer free models that can be enough for
automatic recording at home. For either service, select **OpenAI-compatible**
and enter the endpoint, model ID and API key:

- **[Google AI Studio](https://aistudio.google.com/apikey):** use
  `https://generativelanguage.googleapis.com/v1beta/openai` and a
  [free-tier Gemini model](https://ai.google.dev/gemini-api/docs/pricing)
  with structured output, such as `gemini-helium`.
- **[OpenRouter](https://openrouter.ai/keys):** use `https://openrouter.ai/api/v1`
  and a [free model](https://openrouter.ai/collections/free-models) that supports
  structured output.

Free quotas vary by provider and model. Larger TV guides can use more requests.

## Hardware encoding

CPU encoding works without a GPU. To use a supported VAAPI device instead:

```bash
TIVU_RENDER_GID="$(stat -Lc '%g' /dev/dri/renderD128)" \
docker compose -f compose.yaml -f compose.vaapi.yaml up -d
```

For an NVIDIA GPU with the NVIDIA Container Toolkit:

```bash
docker compose -f compose.yaml -f compose.nvidia.yaml up -d
```

All encoders produce browser-ready H.264/AAC MP4. Check the active encoder,
recording queue and guide freshness under **Settings → Service status**.

## Support

Tell us what you tried to record or where setup got stuck in
[GitHub Issues](https://github.com/nbicocchi/Tivu/issues).

[MIT License](LICENSE)
