import {RecorderAPI} from "./api.js";

export const Status = Object.freeze({
  SCHEDULED: "scheduled",
  RECORDING: "recording"
});

export const RecordingMode = Object.freeze({ONCE: "once", SERIES: "series"});
export const ChannelState = Object.freeze({ENABLED: "enabled", DISABLED: "disabled"});

export class RecorderService {
  #api;

  constructor(api = new RecorderAPI()) {
    this.#api = api;
  }

  refresh() {
    return this.#api.state();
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
    // Index current programmes once, keeping channels without guide data visible.
    const current = new Map();

    for (const row of programmes) {
      if (row.start > now || row.end == null || row.end <= now) {
        continue;
      }

      const previous = current.get(row.url);

      if (!previous || row.start > previous.start) {
        current.set(row.url, row);
      }
    }

    return channels.map(channel => ({...channel, programme: current.get(channel.url)}));
  }

  deleteFile(name) {
    return this.#api.deleteFile(name);
  }

  genres(programmes) {
    return [...new Set(programmes.flatMap(row => row.categories ?? []))].sort();
  }

  filterChannels(channels, title, genre) {
    const search = title.trim().toLowerCase();

    // Match channel names, but use the current programme for genre.
    return channels.filter(row =>
      row.name.toLowerCase().includes(search) &&
      this.matchesGenre(row.programme ?? {}, genre));
  }

  matchesGenre(programme, genre) {
    return !genre || (programme.categories ?? []).includes(genre);
  }

  isPending(row) {
    return [Status.SCHEDULED, Status.RECORDING].includes(row.status);
  }

  isSingleScheduled(row) {
    // Recurring episodes are represented by their rule, not this list.
    return row.status === Status.SCHEDULED && row.series_id == null;
  }

  isScheduled(programme, recordings) {
    return recordings.some(row =>
      this.isPending(row) && row.url === programme.url &&
      row.start <= programme.start && row.end >= programme.end);
  }
}
