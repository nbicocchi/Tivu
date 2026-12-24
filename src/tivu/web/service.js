/* Domain state, formatting helpers and service calls for the Tivu UI. */
(function () {
  'use strict';

  const api = window.TivuApi;

  const VIEW = Object.freeze({
    LIBRARY: 'library',
    COLLECTION: 'collection',
    PLAYER: 'player',
    GUIDE: 'guide',
    LIVE: 'live',
    ACTIVITY: 'activity',
    SETTINGS: 'settings',
  });

  const THEME = Object.freeze({ LIGHT: 'light', DARK: 'dark', SYSTEM: 'system' });
  const MS_PER_SECOND = 1000;
  const MS_PER_MINUTE = 60 * 1000;
  const SECONDS_PER_MINUTE = 60;
  const SECONDS_PER_HOUR = 3600;
  const GUIDE_PAGE_SIZE = 20;
  const MEDIA_PAGE_SIZE = 100;
  const LIMITED_COLLECTION_PAGE_SIZE = 24;
  const TOAST_MS = 3600;
  const MAX_QUERY_LENGTH = 600;

  const state = {
    view: VIEW.LIBRARY,
    settings: null,
    status: null,
    home: { rows: [], counts: {}, collections: {} },
    channels: { countries: [], available: [] },
    countryNames: Object.create(null),
    channelNames: Object.create(null),
    library: {
      query: '',
      carouselOffsets: {},
      scrollY: 0,
      searchReturnY: 0,
      searchResult: null,
      searchRequest: 0,
    },
    collection: {
      kind: null,
      genre: null,
      seriesKey: null,
      title: '',
      scrollY: 0,
      items: [],
      seriesList: [],
      loading: false,
    },
    player: {
      mediaId: null,
      media: null,
      originView: VIEW.LIBRARY,
      originCollection: null,
      saveTimer: null,
      lastPosition: 0,
    },
    guide: {
      items: [],
      total: 0,
      page: 1,
      nextPage: 1,
      hasMore: false,
      categories: [],
      now: 0,
      query: '',
      day: 'all',
      country: 'all',
      channel: 'all',
      genre: 'all',
      scheduledOnly: false,
      limit: GUIDE_PAGE_SIZE,
      expandedIds: new Set(),
      choiceEventId: null,
      aiQuery: '',
      aiItems: null,
      aiRan: false,
      aiBusy: false,
      loading: false,
    },
    activity: {
      jobs: [],
      counts: { active: 0, finished: 0, failed: 0 },
      timer: null,
      confirmStopId: null,
      scrollY: 0,
      loading: false,
    },
    settingsDraft: null,
    settingsReturnView: VIEW.LIBRARY,
    settingsScrollY: 0,
    settingsSavedNote: '',
  };

  /* ---------- Text and formatting helpers ---------- */

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function normalizeText(value) {
    return String(value == null ? '' : value)
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .toLowerCase();
  }

  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, value));
  }

  function plural(count, singular, pluralForm) {
    return count + ' ' + (count === 1 ? singular : pluralForm);
  }

  function formatDuration(seconds) {
    const total = Number(seconds);
    if (!Number.isFinite(total) || total <= 0) {
      return '';
    }
    const minutes = Math.max(1, Math.round(total / SECONDS_PER_MINUTE));
    const hours = Math.floor(minutes / 60);
    const rest = minutes % 60;
    if (hours === 0) {
      return rest + 'm';
    }
    if (rest === 0) {
      return hours + 'h';
    }
    return hours + 'h ' + rest + 'm';
  }

  const BYTES_PER_GB = 1000000000;
  const BYTES_PER_MB = 1000000;
  const BYTES_PER_KB = 1000;

  function formatGb(bytes) {
    const gb = Number(bytes) / BYTES_PER_GB;
    if (!Number.isFinite(gb)) {
      return '0';
    }
    if (gb >= 10) {
      return String(Math.round(gb));
    }
    return (Math.round(gb * 10) / 10).toString();
  }

  function formatFileSize(bytes) {
    const value = Number(bytes);
    if (!Number.isFinite(value) || value <= 0) {
      return '';
    }
    if (value >= BYTES_PER_GB) {
      return formatGb(value) + ' GB';
    }
    if (value >= BYTES_PER_MB) {
      return (Math.round(value / BYTES_PER_MB * 10) / 10) + ' MB';
    }
    return Math.max(1, Math.round(value / BYTES_PER_KB)) + ' KB';
  }

  function countryName(code) {
    if (!code) {
      return '';
    }
    return state.countryNames[code] || code;
  }

  function timeZone() {
    return (state.settings && state.settings.timezone) || 'UTC';
  }

  function timeInZone(epochSeconds, zone) {
    const ms = Number(epochSeconds) * MS_PER_SECOND;
    if (!Number.isFinite(ms)) {
      return '';
    }
    try {
      return new Intl.DateTimeFormat('en-GB', {
        timeZone: zone || timeZone(),
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      }).format(new Date(ms));
    } catch (error) {
      return '';
    }
  }

  function dayKeyInZone(epochSeconds, zone) {
    const ms = Number(epochSeconds) * MS_PER_SECOND;
    if (!Number.isFinite(ms)) {
      return '';
    }
    try {
      const parts = new Intl.DateTimeFormat('en-CA', {
        timeZone: zone || timeZone(),
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
      }).formatToParts(new Date(ms));
      const values = {};
      parts.forEach((part) => {
        values[part.type] = part.value;
      });
      return values.year + '-' + values.month + '-' + values.day;
    } catch (error) {
      return '';
    }
  }

  function dayLabelInZone(epochSeconds, zone) {
    const ms = Number(epochSeconds) * MS_PER_SECOND;
    if (!Number.isFinite(ms)) {
      return '';
    }
    try {
      return new Intl.DateTimeFormat('en-US', {
        timeZone: zone || timeZone(),
        weekday: 'short',
        month: 'short',
        day: 'numeric',
      }).format(new Date(ms));
    } catch (error) {
      return '';
    }
  }

  function formatDate(epochSeconds) {
    if (!epochSeconds) {
      return '';
    }
    const ms = Number(epochSeconds) * MS_PER_SECOND;
    try {
      return new Intl.DateTimeFormat('en-US', {
        timeZone: timeZone(),
        year: 'numeric',
        month: 'short',
        day: 'numeric',
      }).format(new Date(ms));
    } catch (error) {
      return '';
    }
  }

  function formatDateTime(epochSeconds) {
    if (!epochSeconds) {
      return '';
    }
    return formatDate(epochSeconds) + ' ' + timeInZone(epochSeconds);
  }

  function formatMetaLine(media) {
    const parts = [];
    if (media.release_year) {
      parts.push(String(media.release_year));
    }
    const duration = formatDuration(media.duration);
    if (duration) {
      parts.push(duration);
    }
    return parts.join(' · ');
  }

  function formatTechnical(media) {
    const parts = [];
    const codecs = [];
    if (media.video_codec) {
      codecs.push(media.video_codec.toUpperCase());
    }
    if (media.audio_codec) {
      codecs.push(media.audio_codec.toUpperCase());
    }
    if (codecs.length) {
      parts.push(codecs.join(' / '));
    }
    if (media.width && media.height) {
      parts.push(media.width + '×' + media.height);
    }
    if (media.pixel_format) {
      const label = media.pixel_format === 'yuv420p' ? '8-bit 4:2:0' : media.pixel_format;
      parts.push(label);
    }
    return parts.join(' · ');
  }

  function rebuildLookups() {
    state.countryNames = Object.create(null);
    const options = (state.settings && state.settings.options) || {};
    (options.countries || []).forEach((item) => {
      state.countryNames[item.code] = item.name;
    });
    state.channelNames = Object.create(null);
    (state.channels.available || []).forEach((channel) => {
      state.channelNames[channel.id] = channel.name;
    });
  }

  function mediaPools() {
    const pools = [
      state.collection.items || [],
      state.guide.aiItems || [],
    ];
    (state.home.rows || []).forEach((row) => {
      pools.push(row.items || []);
    });
    const home = state.home.collections || {};
    ['favorites', 'continue', 'recent', 'discover'].forEach((key) => {
      pools.push(home[key] || []);
    });
    Object.keys(home.genres || {}).forEach((genre) => {
      pools.push(home.genres[genre] || []);
    });
    const search = state.library.searchResult;
    if (search && search.items) {
      pools.push(search.items);
    }
    return pools;
  }

  function mediaById(id) {
    const pools = mediaPools();
    for (let index = 0; index < pools.length; index += 1) {
      const match = pools[index].find((item) => item.id === id);
      if (match) {
        return match;
      }
    }
    if (state.player.media && state.player.media.id === id) {
      return state.player.media;
    }
    return null;
  }

  async function loadSettings() {
    const settings = await api.settings();
    state.settings = settings;
    rebuildLookups();
    return settings;
  }

  async function loadHome() {
    const home = await api.library();
    state.home = home || { rows: [], counts: {}, collections: {} };
    return state.home;
  }

  async function loadChannels() {
    const channels = await api.channels();
    state.channels = channels || { countries: [], available: [] };
    rebuildLookups();
    return state.channels;
  }

  async function loadStatus() {
    state.status = await api.status();
    return state.status;
  }

  async function bootstrap() {
    const results = await Promise.all([
      loadSettings(),
      loadHome(),
      loadChannels(),
      loadStatus(),
    ]);
    return {
      settings: results[0],
      home: results[1],
      channels: results[2],
      status: results[3],
    };
  }

  function resetGuidePaging() {
    state.guide.limit = GUIDE_PAGE_SIZE;
    state.guide.choiceEventId = null;
  }

  function guideFilterParams() {
    const guide = state.guide;
    return {
      date: guide.day !== 'all' ? guide.day : undefined,
      country: guide.country !== 'all' ? guide.country : undefined,
      channel: guide.channel !== 'all' ? guide.channel : undefined,
      genre: guide.genre !== 'all' ? guide.genre : undefined,
      q: guide.query.trim() || undefined,
      scheduled_only: guide.scheduledOnly ? 'true' : 'false',
    };
  }

  function mergeGuideResponse(response, reset) {
    const guide = state.guide;
    const incoming = response.items || [];
    if (reset) {
      guide.items = incoming;
    } else {
      const seen = new Set(guide.items.map((item) => item.id));
      incoming.forEach((item) => {
        if (!seen.has(item.id)) {
          seen.add(item.id);
          guide.items.push(item);
        }
      });
    }
    guide.page = Number(response.page) || 1;
    guide.nextPage = guide.page + 1;
    guide.total = Number(response.total) || 0;
    guide.hasMore = Boolean(response.has_more);
    guide.categories = response.categories || [];
    guide.now = response.now || guide.now;
    if (response.timezone) {
      guide.timezone = response.timezone;
    }
    return response;
  }

  async function loadGuide(reset) {
    const request = state.guide.request = (state.guide.request || 0) + 1;
    const params = Object.assign(guideFilterParams(), { page: 1, page_size: GUIDE_PAGE_SIZE });
    const response = await api.guide(params);
    if (request !== state.guide.request) {
      return null;
    }
    return mergeGuideResponse(response, reset);
  }

  async function loadMoreGuide() {
    const guide = state.guide;
    if (!guide.hasMore) {
      return null;
    }
    const request = guide.request;
    const params = Object.assign(guideFilterParams(), {
      page: guide.nextPage || (guide.page + 1),
      page_size: GUIDE_PAGE_SIZE,
    });
    const response = await api.guide(params);
    if (request !== guide.request) {
      return null;
    }
    return mergeGuideResponse(response, false);
  }

  function clearGuide() {
    const guide = state.guide;
    guide.query = '';
    guide.day = 'all';
    guide.country = 'all';
    guide.channel = 'all';
    guide.genre = 'all';
    guide.scheduledOnly = false;
    guide.expandedIds = new Set();
    guide.choiceEventId = null;
    guide.page = 1;
    guide.nextPage = 1;
    guide.hasMore = false;
    guide.items = [];
  }

  async function setFavorite(id, active) {
    const updated = await api.favorite(id, active);
    applyMediaUpdate(updated);
    return updated;
  }

  function setChannelState(id, enabled) {
    return api.setChannelState(id, enabled);
  }

  function applyMediaUpdate(updated) {
    if (!updated || !updated.id) {
      return;
    }
    const id = updated.id;
    const pools = mediaPools();
    pools.forEach((pool) => {
      for (let index = 0; index < pool.length; index += 1) {
        if (pool[index].id === id) {
          pool[index] = updated;
        }
      }
    });
    if (state.player.media && state.player.media.id === id) {
      state.player.media = updated;
    }
  }

  async function deleteMedia(id) {
    const result = await api.deleteMedia(id);
    const filter = (items) => (items || []).filter((item) => item.id !== id);
    state.collection.items = filter(state.collection.items);
    (state.home.rows || []).forEach((row) => {
      row.items = filter(row.items);
      row.count = (row.items || []).length;
    });
    const collections = state.home.collections || {};
    ['favorites', 'continue', 'recent', 'discover'].forEach((key) => {
      collections[key] = filter(collections[key]);
    });
    Object.keys(collections.genres || {}).forEach((genre) => {
      collections.genres[genre] = filter(collections.genres[genre]);
    });
    if (state.library.searchResult && state.library.searchResult.items) {
      state.library.searchResult.items = filter(state.library.searchResult.items);
    }
    state.guide.aiItems = filter(state.guide.aiItems);
    return result;
  }

  async function search(query) {
    const token = ++state.library.searchRequest;
    const result = await listAllMedia({ q: query });
    if (token !== state.library.searchRequest) {
      return null;
    }
    result.query = query;
    state.library.searchResult = result;
    return result;
  }

  async function listAllMedia(filters) {
    const items = [];
    let response;
    let page = 1;
    do {
      response = await api.listMedia({ ...filters, page, page_size: MEDIA_PAGE_SIZE });
      items.push(...response.items);
      page += 1;
    } while (response.has_more);
    return { items, total: response.total };
  }

  async function loadCollection(kind, genre, seriesKey, target) {
    const collection = target || state.collection;
    if (kind === 'series' && !seriesKey) {
      const result = await api.seriesList();
      collection.seriesList = result.items || [];
      return collection.seriesList;
    }
    if (kind === 'series') {
      const result = await api.series(seriesKey);
      collection.title = result.title || collection.title;
      collection.items = result.items || [];
      return collection.items;
    }
    const params = {};
    if (kind === 'genre') {
      params.genre = genre;
    } else if (kind) {
      params.collection = kind;
    }
    if (kind === 'continue' || kind === 'recent') {
      const result = await api.listMedia({
        collection: kind, page: 1, page_size: LIMITED_COLLECTION_PAGE_SIZE,
      });
      collection.items = result.items || [];
      return collection.items;
    }
    const result = await listAllMedia(params);
    collection.items = result.items || [];
    return collection.items;
  }

  window.Tivu = {
    api,
    VIEW,
    THEME,
    state,
    MS_PER_SECOND,
    MS_PER_MINUTE,
    GUIDE_PAGE_SIZE,
    TOAST_MS,
    MAX_QUERY_LENGTH,
    BYTES_PER_GB,
    escapeHtml,
    normalizeText,
    clamp,
    plural,
    formatDuration,
    formatGb,
    formatFileSize,
    countryName,
    timeZone,
    timeInZone,
    dayKeyInZone,
    dayLabelInZone,
    formatDate,
    formatDateTime,
    formatMetaLine,
    formatTechnical,
    rebuildLookups,
    mediaById,
    loadSettings,
    loadHome,
    loadChannels,
    loadStatus,
    bootstrap,
    resetGuidePaging,
    loadGuide,
    loadMoreGuide,
    clearGuide,
    setFavorite,
    setChannelState,
    applyMediaUpdate,
    deleteMedia,
    search,
    loadCollection,
  };
}());
