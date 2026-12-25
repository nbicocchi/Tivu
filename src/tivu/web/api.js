/* Thin same-origin HTTP client for the Tivu API. No mock data. */
(function () {
  'use strict';

  class ApiError extends Error {
    constructor(message, status, code) {
      super(message || 'Request failed');
      this.name = 'ApiError';
      this.status = status || 0;
      this.code = code || 'error';
    }
  }

  function queryString(params) {
    const search = new URLSearchParams();
    Object.keys(params || {}).forEach((key) => {
      const value = params[key];
      if (value === undefined || value === null || value === '') {
        return;
      }
      search.set(key, String(value));
    });
    const text = search.toString();
    return text ? '?' + text : '';
  }

  async function request(method, path, body, options) {
    const opts = options || {};
    const init = {
      method,
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    };
    if (body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    if (opts.keepalive) {
      init.keepalive = true;
    }
    let response;
    try {
      response = await fetch(path, init);
    } catch (error) {
      throw new ApiError('Cannot reach the Tivu server', 0, 'network');
    }
    let data = null;
    const type = response.headers.get('content-type') || '';
    if (type.includes('application/json')) {
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }
    }
    if (!response.ok) {
      const detail = data && data.error ? data.error : {};
      throw new ApiError(
        detail.message || ('Request failed (' + response.status + ')'),
        response.status,
        detail.code || 'error',
      );
    }
    return data;
  }

  window.TivuApi = {
    ApiError,
    library() {
      return request('GET', '/api/library');
    },
    listMedia(params) {
      return request('GET', '/api/media' + queryString(params));
    },
    seriesList() {
      return request('GET', '/api/series');
    },
    series(key) {
      return request('GET', '/api/series/' + encodeURIComponent(key));
    },
    media(id) {
      return request('GET', '/api/media/' + encodeURIComponent(id));
    },
    progress(id, position, keepalive) {
      return request(
        'PUT',
        '/api/media/' + encodeURIComponent(id) + '/progress',
        { position },
        { keepalive: Boolean(keepalive) },
      );
    },
    regeneratePoster(id) {
      return request('POST', '/api/media/' + encodeURIComponent(id) + '/poster', {});
    },
    favorite(id, active) {
      return request(
        'PUT',
        '/api/media/' + encodeURIComponent(id) + '/favorite',
        { active },
      );
    },
    deleteMedia(id) {
      return request('DELETE', '/api/media/' + encodeURIComponent(id));
    },
    channels() {
      return request('GET', '/api/channels');
    },
    setChannelState(id, enabled) {
      return request(
        'PUT',
        '/api/channels/' + encodeURIComponent(id) + '/state',
        { enabled: Boolean(enabled) },
      );
    },
    playlistUrl(id) {
      return '/api/channels/' + encodeURIComponent(id) + '/playlist';
    },
    mediaPlaylistUrl(id) {
      return '/api/media/' + encodeURIComponent(id) + '/playlist';
    },
    guide(params) {
      return request('GET', '/api/guide' + queryString(params));
    },
    discover(query) {
      return request('POST', '/api/guide/discover', { query });
    },
    schedule(programmeId, mode) {
      return request('POST', '/api/recordings', { programme_id: programmeId, mode });
    },
    cancelRecording(id) {
      return request('DELETE', '/api/recordings/' + encodeURIComponent(id));
    },
    activity() {
      return request('GET', '/api/activity');
    },
    stopJob(id) {
      return request('POST', '/api/activity/' + encodeURIComponent(id) + '/stop', {});
    },
    finishJob(id) {
      return request('POST', '/api/activity/' + encodeURIComponent(id) + '/finish', {});
    },
    setRecordingPaused(paused) {
      return request('PUT', '/api/recording/paused', { paused: Boolean(paused) });
    },
    settings() {
      return request('GET', '/api/settings');
    },
    saveSettings(payload) {
      return request('PUT', '/api/settings', payload);
    },
    status() {
      return request('GET', '/api/status');
    },
  };
}());
