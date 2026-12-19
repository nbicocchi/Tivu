const JSON_TYPE = "application/json";
const STATE_PATH = "/api/state";
const REFRESH_PATH = "/api/refresh";
const RESET_PATH = "/api/reset";
const RECORDINGS_PATH = "/api/recordings";
const STOP_RECORDING_PATH = "/api/recordings/stop";
const FILES_PATH = "/api/files";
const PLAYLIST_PATH = "/api/playlist";
const CHANNEL_STATE_PATH = "/api/channels/state";
const SERIES_PATH = "/api/series";
const DELETE_FILE_PATH = `${FILES_PATH}/delete`;
const AI_QUERY_PATH = "/api/ai/query";
const AI_RUN_PATH = "/api/ai/run";
const AI_RESET_PATH = "/api/ai/reset";
const AI_DISCOVER_PATH = "/api/ai/discover";
const METHOD = Object.freeze({GET: "GET", POST: "POST"});
const DEFAULT_ERROR = "Unable to load dashboard";

// Keep HTTP details out of application and rendering code.
export class RecorderAPI {
  async #send(path, method, payload) {
    const options = {method};

    if (method === METHOD.POST) {
      options.headers = {"Content-Type": JSON_TYPE};
      options.body = JSON.stringify(payload);
    }

    const response = await fetch(path, options);

    if (!response.ok) {
      const result = await response.json();
      throw new Error(result.error || DEFAULT_ERROR);
    }

    return response;
  }

  async #request(path, method, payload) {
    const response = await this.#send(path, method, payload);
    return response.json();
  }

  state() {
    return this.#request(STATE_PATH, METHOD.GET);
  }

  refreshSources() {
    return this.#request(REFRESH_PATH, METHOD.POST, {});
  }

  resetGuide() {
    return this.#request(RESET_PATH, METHOD.POST, {});
  }

  saveAiQuery(query) {
    return this.#request(AI_QUERY_PATH, METHOD.POST, {query});
  }

  runAi() {
    return this.#request(AI_RUN_PATH, METHOD.POST, {});
  }

  resetAi() {
    return this.#request(AI_RESET_PATH, METHOD.POST, {});
  }

  discoverAi(query) {
    return this.#request(AI_DISCOVER_PATH, METHOD.POST, {query});
  }

  schedule(payload) {
    return this.#request(RECORDINGS_PATH, METHOD.POST, payload);
  }

  cancel(id) {
    return this.#request(`${RECORDINGS_PATH}/${id}/cancel`, METHOD.POST, {});
  }

  stopRecording(payload) {
    return this.#request(STOP_RECORDING_PATH, METHOD.POST, payload);
  }

  clearRecordings(group) {
    return this.#request(`${RECORDINGS_PATH}/clear`, METHOD.POST, {group});
  }

  deleteSeries(id) {
    return this.#request(`${SERIES_PATH}/${id}/delete`, METHOD.POST, {});
  }

  async playlist(kind, name) {
    const response = await this.#send(PLAYLIST_PATH, METHOD.POST, {kind, name});
    return response.blob();
  }

  setChannelState(channel, state) {
    return this.#request(CHANNEL_STATE_PATH, METHOD.POST, {channel, state});
  }

  deleteFile(name) {
    return this.#request(DELETE_FILE_PATH, METHOD.POST, {name});
  }
}
