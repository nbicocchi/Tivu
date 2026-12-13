import {RecorderAPI} from "./api.js";

export const Status = Object.freeze({
  SCHEDULED: "scheduled",
  RECORDING: "recording"
});

export const RecordingMode = Object.freeze({ONCE: "once", SERIES: "series"});
export const RecordingOrigin = Object.freeze({MANUAL: "manual", AI: "ai"});
export const RecordingGroup = Object.freeze({
  RECURRING: "series", MANUAL: "scheduled", AI: "ai-scheduled"
});
export const ChannelState = Object.freeze({ENABLED: "enabled", DISABLED: "disabled"});
export const EncodingPhase = Object.freeze({
  PENDING: "pending", ENCODING: "encoding", VERIFYING: "verifying", READY: "ready",
  PAUSED: "paused", CANCELLING: "cancelling"
});
export const ProgrammeFilter = Object.freeze({ALL: "", WITH: "with", WITHOUT: "without"});
const UPCOMING_WINDOW_SECONDS = 60 * 60;

export class RecorderService {
  #api;

  constructor(api = new RecorderAPI()) {
    this.#api = api;
  }

  refresh() {
    return this.#api.state();
  }

  refreshSources() {
    return this.#api.refreshSources();
  }

  resetGuide() {
    return this.#api.resetGuide();
  }

  saveAiQuery(query) {
    return this.#api.saveAiQuery(query);
  }

  runAi() {
    return this.#api.runAi();
  }

  discoverAi(query) {
    return this.#api.discoverAi(query);
  }

  schedule(payload) {
    return this.#api.schedule(payload);
  }

  recordProgramme(programme, padding, mode = RecordingMode.ONCE) {
    const payload = {
      name: programme.title,
      url: programme.url,
      start: programme.start - padding.start,
      end: programme.end + padding.end
    };

    if (mode === RecordingMode.SERIES) {
      payload.mode = mode;
      payload.channel = programme.channel;
    }

    return this.schedule(payload);
  }

  deleteSeries(id) {
    return this.#api.deleteSeries(id);
  }

  cancel(id) {
    return this.#api.cancel(id);
  }

  stopRecording(payload) {
    return this.#api.stopRecording(payload);
  }

  clearRecordings(group) {
    return this.#api.clearRecordings(group);
  }

  play(name) {
    return this.#api.play(name);
  }

  playLive(channel) {
    return this.#api.playLive(channel);
  }

  setChannelState(channel, state) {
    return this.#api.setChannelState(channel, state);
  }

  liveChannels(channels, programmes, now) {
    // Index current and upcoming programmes, retaining channels without guide data.
    const current = new Map();
    const upcoming = new Map();

    for (const row of programmes) {
      if (row.start > now + UPCOMING_WINDOW_SECONDS) {
        continue;
      }

      if (row.start > now) {
        const rows = upcoming.get(row.url) ?? [];
        rows.push(row);
        upcoming.set(row.url, rows);

        continue;
      }

      if (row.end == null || row.end <= now) {
        continue;
      }

      const previous = current.get(row.url);

      if (!previous || row.start > previous.start) {
        current.set(row.url, row);
      }
    }

    return channels.map(channel => ({
      ...channel,
      programme: current.get(channel.url),
      upcoming: (upcoming.get(channel.url) ?? []).sort((left, right) => left.start - right.start)
    }));
  }

  deleteFile(name) {
    return this.#api.deleteFile(name);
  }

  protectedFiles(recordings, encoding) {
    return new Set([...recordings
      .filter(row => row.status === Status.RECORDING)
      .map(row => row.file), ...encoding.flatMap(row => [row.source, row.output])]);
  }

  async deleteFiles(files, recordings, encoding) {
    // Keep capture/encoding inputs and outputs; the server rechecks each deletion.
    const active = this.protectedFiles(recordings, encoding);

    for (const file of files) {
      if (active.has(file.name)) {
        continue;
      }

      await this.deleteFile(file.name);
    }
  }

  genres(programmes) {
    return [...new Set(programmes.flatMap(row => row.categories ?? []))].sort();
  }

  guideProgrammes(programmes, filters, now) {
    const search = filters.search.toLowerCase();

    // Filter before sorting; callers paginate without changing source order.
    return programmes.filter(row =>
      (row.end == null || row.end > now) &&
      (!filters.channel || row.channel === filters.channel) &&
      [row.title, row.channel].some(value => (value ?? "").toLowerCase().includes(search)) &&
      this.matchesGenre(row, filters.genre))
      .sort((left, right) => left.start - right.start);
  }

  filterChannels(channels, title, genre, availability = ProgrammeFilter.ALL) {
    const search = title.trim().toLowerCase();

    // Search names and displayed titles, retaining availability and genre filters.
    return channels.filter(row => {
      const programmes = [row.programme, ...(row.upcoming ?? [])].filter(Boolean);

      if (availability === ProgrammeFilter.WITH && !programmes.length) {
        return false;
      }

      if (availability === ProgrammeFilter.WITHOUT && programmes.length) {
        return false;
      }

      return [row.name, ...programmes.map(programme => programme.title)]
        .some(value => (value ?? "").toLowerCase().includes(search)) &&
        (!genre || programmes.some(programme => this.matchesGenre(programme, genre)));
    });
  }

  matchesGenre(programme, genre) {
    return !genre || (programme.categories ?? []).includes(genre);
  }

  isPending(row) {
    return [Status.SCHEDULED, Status.RECORDING].includes(row.status);
  }

  isSingleScheduled(row) {
    // Recurring episodes are represented by their rule, not this list.
    return row.status === Status.SCHEDULED && row.series_id == null &&
      row.origin !== RecordingOrigin.AI;
  }

  isAiScheduled(row) {
    return row.status === Status.SCHEDULED && row.origin === RecordingOrigin.AI;
  }

  isScheduled(programme, recordings) {
    return recordings.some(row =>
      this.isPending(row) && row.url === programme.url &&
      row.start <= programme.start && row.end >= programme.end);
  }
}
