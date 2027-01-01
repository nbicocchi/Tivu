/* Tivu production frontend: views, rendering and event wiring. */
(function () {
  'use strict';

  const T = window.Tivu;
  const api = T.api;
  const state = T.state;
  const {
    escapeHtml, normalizeText, clamp, plural, formatDuration, formatGb, formatFileSize,
    countryName, timeInZone, dayKeyInZone, dayLabelInZone, formatDate,
    formatDateTime, formatMetaLine, formatTechnical,
  } = T;

  const VIEW = T.VIEW;
  const THEME = T.THEME;
  const TOAST_MS = T.TOAST_MS;
  const MAX_QUERY_LENGTH = T.MAX_QUERY_LENGTH;

  const RECORD_MODE = Object.freeze({ ONCE: 'once', SERIES: 'series' });
  const STAGE_LABELS = Object.freeze({
    scheduled: 'Scheduled',
    recording: 'Recording',
    verifying: 'Verifying',
    encoding: 'Encoding',
    enriching: 'Finalizing',
    fingerprinting: 'Fingerprinting',
    comparing: 'Comparing duplicates',
    ready: 'Finished',
    failed: 'Failed',
  });
  const ACTIVE_STAGES = new Set([
    'recording', 'verifying', 'encoding', 'enriching',
    'fingerprinting', 'comparing',
  ]);
  const ENCODER_LABELS = Object.freeze({ cpu: 'CPU', vaapi: 'VAAPI', nvidia: 'NVIDIA' });
  const ROW_NAMES = Object.freeze({
    favorites: 'Favorites',
    continue: 'Continue Watching',
    live: 'Live TV',
  });
  const VIEW_TITLES = Object.freeze({
    [VIEW.LIBRARY]: 'My Library',
    [VIEW.GUIDE]: 'TV Guide',
    [VIEW.LIVE]: 'Live TV',
    [VIEW.ACTIVITY]: 'Activity',
    [VIEW.SETTINGS]: 'Settings',
    [VIEW.PLAYER]: 'Player',
    [VIEW.COLLECTION]: 'Collection',
  });
  const VIEW_FOCUS = Object.freeze({
    [VIEW.LIBRARY]: 'library-title',
    [VIEW.COLLECTION]: 'collection-title',
    [VIEW.PLAYER]: 'player-title',
    [VIEW.GUIDE]: 'guide-title',
    [VIEW.LIVE]: 'live-title',
    [VIEW.ACTIVITY]: 'activity-title',
    [VIEW.SETTINGS]: 'settings-title',
  });

  const PERCENT_MAX = 100;
  const SEARCH_DEBOUNCE_MS = 180;
  const PROGRESS_SAVE_MS = 5000;
  const ACTIVITY_POLL_MS = 3000;
  const DAY_MS = 86400000;
  const LIVE_DAY = 'live';
  const CAROUSEL_STEP = 0.8;
  const STORAGE_GB_STEP = 1000000000;
  const DEFAULT_AI_ENDPOINTS = Object.freeze({
    'openai-compatible': 'https://api.openai.com/v1',
    anthropic: 'https://api.anthropic.com/v1',
    ollama: 'http://localhost:11434/v1',
  });
  const AI_KEY_ENDPOINTS = new Set([
    'https://api.openai.com/v1', 'https://api.anthropic.com/v1',
  ]);
  const FAVORITE_STAR_PATH = 'm12 3.7 2.6 5.3 5.8.8-4.2 4.1 1 5.8L12 16.9l-5.2 2.8 1-5.8-4.2-4.1 5.8-.8L12 3.7Z';

  const $ = (id) => document.getElementById(id);
  const darkMedia = window.matchMedia('(prefers-color-scheme: dark)');

  const els = {
    main: $('main'),
    wordmark: $('wordmark'),
    version: $('app-version'),
    openGuide: $('open-guide'),
    openActivity: $('open-activity'),
    openSettings: $('open-settings'),
    recordingToggle: $('recording-toggle'),
    pauseConfirm: $('pause-confirm'),
    pauseConfirmBtn: $('pause-confirm-btn'),
    pauseConfirmCancel: $('pause-confirm-cancel'),
    views: {
      [VIEW.LIBRARY]: $('view-library'),
      [VIEW.COLLECTION]: $('view-collection'),
      [VIEW.PLAYER]: $('view-player'),
      [VIEW.GUIDE]: $('view-guide'),
      [VIEW.LIVE]: $('view-live'),
      [VIEW.ACTIVITY]: $('view-activity'),
      [VIEW.SETTINGS]: $('view-settings'),
    },
    searchForm: $('search-form'),
    librarySearch: $('library-search'),
    searchClear: $('search-clear'),
    homeBrowser: $('home-browser'),
    searchResults: $('search-results'),
    collectionBack: $('collection-back'),
    collectionTitle: $('collection-title'),
    collectionMeta: $('collection-meta'),
    collectionGrid: $('collection-grid'),
    collectionEmpty: $('collection-empty'),
    collectionEmptyBack: $('collection-empty-back'),
    playerBack: $('player-back'),
    playerBackLabel: $('player-back-label'),
    playerTitle: $('player-title'),
    playerMeta: $('player-meta'),
    playerVideo: $('player-video'),
    playerError: $('player-error'),
    playerErrorText: $('player-error-text'),
    playerDetails: $('player-details'),
    guideBack: $('guide-back'),
    guideAi: $('guide-ai'),
    aiSearchForm: $('ai-search-form'),
    aiQuery: $('ai-query'),
    aiResults: $('ai-results'),
    guideSearch: $('guide-search'),
    guideDay: $('guide-day'),
    guideCountry: $('guide-country'),
    guideChannel: $('guide-channel'),
    guideGenre: $('guide-genre'),
    guideScheduledOnly: $('guide-scheduled-only'),
    guideClear: $('guide-clear'),
    guideCount: $('guide-count'),
    guideList: $('guide-list'),
    guideMore: $('guide-more'),
    activityBack: $('activity-back'),
    activitySummary: $('activity-summary'),
    activityList: $('activity-list'),
    activityEmpty: $('activity-empty'),
    settingsBack: $('settings-back'),
    settingsBackLabel: $('settings-back-label'),
    settingsForm: $('settings-form'),
    countryChips: $('country-chips'),
    countrySearch: $('country-search'),
    countryOptions: $('country-options'),
    countryEmpty: $('country-empty'),
    timezone: $('timezone'),
    autoRecord: $('auto-record'),
    preference: $('preference'),
    storageSlider: $('storage-slider'),
    storageInput: $('storage-input'),
    usageSummary: $('usage-summary'),
    usagePercent: $('usage-percent'),
    usageTrack: $('usage-track'),
    usageFill: $('usage-fill'),
    storageWarning: $('storage-warning'),
    storageReductionConfirm: $('storage-reduction-confirm'),
    storageReductionConfirmBtn: $('storage-reduction-confirm-btn'),
    storageReductionCancel: $('storage-reduction-cancel'),
    aiProvider: $('ai-provider'),
    aiModel: $('ai-model'),
    aiEndpoint: $('ai-endpoint'),
    aiCredential: $('ai-credential'),
    aiCredentialHelp: $('ai-credential-help'),
    startPadding: $('start-padding'),
    endPadding: $('end-padding'),
    simultaneousLimit: $('simultaneous-limit'),
    serviceStatus: $('service-status'),
    settingsSaved: $('settings-saved'),
    liveBack: $('live-back'),
    channelSearch: $('channel-search'),
    channelCountry: $('channel-country'),
    channelClear: $('channel-clear'),
    channelCount: $('channel-count'),
    channelGrid: $('channel-grid'),
    channelEmpty: $('channel-empty'),
    channelEmptyTitle: $('channel-empty-title'),
    channelEmptyDetail: $('channel-empty-detail'),
    channelRetry: $('channel-retry'),
    toast: $('toast'),
  };

  let toastTimer = null;
  let searchTimer = null;
  let collectionToken = 0;
  let guideToken = 0;
  let settingsBusy = false;
  let liveScroll = 0;
  let liveChannels = [];
  let playerLoadedId = null;
  let playerResumeApplied = false;
  let lastProgressSaved = 0;
  let activityTimer = null;
  let statusTimer = null;
  let activityLoading = false;
  let navigationRevision = 0;
  let draft = null;
  let draftCountrySearch = '';

  function scrollBehavior() {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
  }

  function domId(value) {
    return String(value == null ? '' : value).replace(/[^a-zA-Z0-9_-]+/g, '-');
  }

  function showToast(message) {
    if (!message) {
      return;
    }
    els.toast.textContent = message;
    els.toast.classList.add('is-visible');
    if (toastTimer !== null) {
      window.clearTimeout(toastTimer);
    }
    toastTimer = window.setTimeout(() => {
      els.toast.classList.remove('is-visible');
      toastTimer = null;
    }, TOAST_MS);
  }

  /* ---------- Theme ---------- */

  function resolveTheme(pref) {
    if (pref === THEME.DARK) {
      return 'dark';
    }
    if (pref === THEME.LIGHT) {
      return 'light';
    }
    return darkMedia.matches ? 'dark' : 'light';
  }

  function persistThemeCache(theme) {
    try {
      localStorage.setItem('tivu:theme', theme);
    } catch (error) {
      /* Private browsing or storage disabled: server preference still applies. */
    }
  }

  function applyTheme(pref, persist) {
    const value = Object.values(THEME).includes(pref) ? pref : THEME.SYSTEM;
    document.documentElement.dataset.theme = resolveTheme(value);
    if (persist) {
      persistThemeCache(value);
    }
  }

  function activeThemePref() {
    if (state.view === VIEW.SETTINGS && draft) {
      return draft.theme;
    }
    return (state.settings && state.settings.theme) || THEME.SYSTEM;
  }

  function handleSystemThemeChange() {
    if (activeThemePref() === THEME.SYSTEM) {
      applyTheme(THEME.SYSTEM, false);
    }
  }

  /* ---------- Navigation ---------- */

  function saveViewScroll() {
    if (state.view === VIEW.LIBRARY) {
      state.library.scrollY = window.scrollY;
    } else if (state.view === VIEW.COLLECTION) {
      state.collection.scrollY = window.scrollY;
    } else if (state.view === VIEW.GUIDE) {
      state.guide.scrollY = window.scrollY;
    } else if (state.view === VIEW.LIVE) {
      liveScroll = window.scrollY;
    } else if (state.view === VIEW.ACTIVITY) {
      state.activity.scrollY = window.scrollY;
    } else if (state.view === VIEW.SETTINGS) {
      state.settingsScrollY = window.scrollY;
    }
  }

  function updateHeaderNav() {
    [els.openGuide, els.openActivity, els.openSettings].forEach((button) => {
      button.removeAttribute('aria-current');
    });
    if (state.view === VIEW.GUIDE) {
      els.openGuide.setAttribute('aria-current', 'page');
    } else if (state.view === VIEW.ACTIVITY) {
      els.openActivity.setAttribute('aria-current', 'page');
    } else if (state.view === VIEW.SETTINGS) {
      els.openSettings.setAttribute('aria-current', 'page');
    }
  }

  function updateDocTitle() {
    let label = VIEW_TITLES[state.view] || 'My Library';
    if (state.view === VIEW.COLLECTION) {
      label = state.collection.title || 'Collection';
    } else if (state.view === VIEW.PLAYER) {
      label = els.playerTitle.textContent || 'Player';
    }
    document.title = 'Tivu — ' + label;
  }

  function focusView(view) {
    const target = view === VIEW.LIBRARY ? els.main : $(VIEW_FOCUS[view]);
    if (target) {
      target.focus({ preventScroll: true });
    }
  }

  function stopPlayer(saveProgress) {
    if (saveProgress) {
      saveProgressNow(false);
    }
    if (els.playerVideo) {
      try {
        els.playerVideo.pause();
      } catch (error) {
        /* Media element not ready. */
      }
      els.playerVideo.removeAttribute('src');
      els.playerVideo.load();
    }
    playerLoadedId = null;
    playerResumeApplied = false;
    lastProgressSaved = 0;
    els.playerError.hidden = true;
    els.playerErrorText.textContent = '';
  }

  function navigate(view, scrollY) {
    navigationRevision += 1;
    if (state.view === VIEW.SETTINGS && view !== VIEW.SETTINGS) {
      cancelSettingsDraftTheme();
    }
    if (state.view === VIEW.PLAYER && view !== VIEW.PLAYER) {
      stopPlayer(true);
    }
    saveViewScroll();
    state.view = view;
    Object.keys(els.views).forEach((key) => {
      els.views[key].hidden = key !== view;
    });
    if (view === VIEW.ACTIVITY) {
      updateActivityPolling();
    } else {
      stopActivityPolling();
    }
    if (view === VIEW.LIBRARY) {
      T.loadHome().then(renderHome).catch(() => null);
    }
    if (view === VIEW.LIBRARY && !els.homeBrowser.hidden) {
      restoreCarouselOffsets();
      syncRowArrows();
    }
    if (view === VIEW.LIBRARY && isSearchActive()) {
      syncLibrarySearch();
    }
    updateHeaderNav();
    updateDocTitle();
    window.scrollTo(0, Math.max(0, scrollY || 0));
    focusView(view);
  }

  function goLibrary() {
    if (state.view === VIEW.LIBRARY) {
      window.scrollTo({ top: 0, behavior: scrollBehavior() });
      return;
    }
    if (state.view === VIEW.SETTINGS) {
      cancelSettingsDraftTheme();
    }
    navigate(VIEW.LIBRARY, state.library.scrollY);
  }

  /* ---------- Poster, details and cards ---------- */

  function fallbackPosterHtml(item) {
    return '<span class="poster-fallback">'
      + '<span class="fallback-top">'
      + '<svg class="icon" aria-hidden="true"><use href="#icon-film"></use></svg>'
      + '<span class="fallback-tag">Tivu</span>'
      + '</span>'
      + '<span class="fallback-title">' + escapeHtml(item.title) + '</span>'
      + '<span class="fallback-note">Artwork unavailable</span>'
      + '</span>';
  }

  function posterHtml(item) {
    if (!item.poster_url) {
      return fallbackPosterHtml(item);
    }
    return '<img class="poster-img" src="' + escapeHtml(item.poster_url) + '" alt="Poster artwork for '
      + escapeHtml(item.title) + '" loading="lazy" decoding="async">';
  }

  function starIconHtml() {
    return '<svg class="icon" aria-hidden="true" viewBox="0 0 24 24"><path d="'
      + FAVORITE_STAR_PATH + '"></path></svg>';
  }

  function posterRerollButtonHtml(media) {
    const title = escapeHtml(media.title);
    return '<button class="poster-reroll-btn" type="button" data-action="poster-reroll" data-id="'
      + escapeHtml(media.id) + '" aria-label="New poster for ' + title + '" title="New poster">'
      + '<svg class="icon" aria-hidden="true"><use href="#icon-refresh"></use></svg></button>';
  }

  function favoriteButtonHtml(media) {
    const active = Boolean(media.favorite);
    const title = escapeHtml(media.title);
    const action = active ? 'Remove ' + title + ' from favorites' : 'Add ' + title + ' to favorites';
    return '<button class="favorite-btn" type="button" data-action="favorite-toggle" data-id="'
      + escapeHtml(media.id) + '" aria-pressed="' + (active ? 'true' : 'false')
      + '" aria-label="' + action + '" title="' + (active ? 'Remove favorite' : 'Add to favorites')
      + '">' + starIconHtml() + '</button>';
  }

  function detailBlock(label, value) {
    return '<div class="detail-block"><span class="detail-label">' + escapeHtml(label)
      + '</span><span class="detail-value">' + escapeHtml(value) + '</span></div>';
  }

  function detailsContentHtml(media) {
    const parts = [];
    if (media.synopsis) {
      parts.push('<p>' + escapeHtml(media.synopsis) + '</p>');
    }
    if (media.original_title) {
      parts.push('<p class="detail-original">Originally titled “' + escapeHtml(media.original_title) + '”</p>');
    }
    if (media.genres && media.genres.length > 0) {
      parts.push(detailBlock('Genres', media.genres.join(' · ')));
    }
    if (media.series_key) {
      const bits = [media.series_title || media.title];
      if (media.season != null && media.episode != null) {
        bits.push('S' + String(media.season).padStart(2, '0') + 'E' + String(media.episode).padStart(2, '0'));
      }
      parts.push(detailBlock('Series', bits.join(' · ')));
    }

    const sourceBits = [];
    if (media.channel_name) {
      const country = media.country ? ' · ' + countryName(media.country) : '';
      sourceBits.push(media.channel_name + country);
    }
    if (media.recorded_at) {
      sourceBits.push('Recorded ' + T.formatDate(media.recorded_at));
    }
    if (sourceBits.length > 0) {
      parts.push(detailBlock('Original broadcast', sourceBits.join(' · ')));
    }

    const techBits = [];
    if (media.language) {
      techBits.push(media.language);
    }
    const technical = formatTechnical(media);
    if (technical) {
      techBits.push(technical);
    }
    if (techBits.length > 0) {
      parts.push(detailBlock('Language & technical', techBits.join(' · ')));
    }

    const size = formatFileSize(media.size);
    if (size) {
      parts.push(detailBlock('File size', size));
    }
    return parts.join('');
  }

  function favoriteRowHtml(media) {
    const title = escapeHtml(media.title);
    const id = escapeHtml(media.id);
    if (!media.favorite) {
      return '<div class="favorite-row">'
        + '<p>Not in Favorites</p>'
        + '<button class="btn btn-secondary btn-small" type="button" data-action="favorite-toggle" data-id="'
        + id + '" aria-pressed="false">'
        + '<span class="favorite-star-inline">' + starIconHtml() + '</span>Add to favorites</button>'
        + '</div>';
    }
    return '<div class="favorite-row">'
      + '<p><span class="favorite-star-inline is-active">' + starIconHtml() + '</span>'
      + 'Favorite</p>'
      + '<button class="btn btn-ghost btn-small" type="button" data-action="favorite-toggle" data-id="'
      + id + '" aria-pressed="true" aria-label="Remove ' + title + ' from favorites">Remove favorite</button>'
      + '</div>';
  }

  function deleteControlsHtml(media) {
    const title = escapeHtml(media.title);
    const id = escapeHtml(media.id);
    return '<button class="detail-delete" type="button" data-action="delete-ask" data-id="'
      + id + '">'
      + '<svg class="icon" aria-hidden="true"><use href="#icon-trash"></use></svg>Delete recording</button>'
      + '<div class="confirm-box" hidden>'
      + '<p>Remove “' + title + '” from your library? This deletes the recording file.</p>'
      + '<div class="confirm-actions">'
      + '<button class="btn btn-danger btn-small" type="button" data-action="delete-confirm" data-id="'
      + id + '">Remove</button>'
      + '<button class="btn btn-secondary btn-small" type="button" data-action="delete-cancel" data-id="'
      + id + '">Cancel</button>'
      + '</div></div>';
  }

  function playerDetailsHtml(media) {
    return '<h2 class="player-details-title">Details</h2>'
      + detailsContentHtml(media)
      + favoriteRowHtml(media)
      + deleteControlsHtml(media);
  }

  function cardHtml(media) {
    const progress = clamp(Number(media.progress) || 0, 0, PERCENT_MAX);
    const hasProgress = progress > 0 && progress < PERCENT_MAX && Boolean(media.unfinished);
    const progressLine = hasProgress
      ? '<div class="progress-bar" role="progressbar" aria-label="Watched ' + Math.round(progress)
        + '%" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + Math.round(progress)
        + '"><span class="progress-fill" style="width:' + progress + '%"></span></div>'
      : '';
    const id = escapeHtml(media.id);
    const title = escapeHtml(media.title);
    const meta = formatMetaLine(media);
    return '<article class="card" data-id="' + id + '">'
      + '<div class="poster-frame">'
      + '<button class="poster-btn" type="button" data-action="play" data-id="' + id
      + '" aria-label="Play ' + title + '" title="Play ' + title + '">' + posterHtml(media) + '</button>'
      + '<div class="poster-controls">' + posterRerollButtonHtml(media)
      + favoriteButtonHtml(media) + '</div>'
      + progressLine
      + '</div>'
      + '<div class="card-body">'
      + '<h3 class="card-title"><button class="card-title-btn" type="button" data-action="play" data-id="'
      + id + '">' + title + '</button></h3>'
      + '<div class="card-meta-row"><p class="card-meta">' + escapeHtml(meta) + '</p>'
      + '<a class="card-m3u" href="' + escapeHtml(api.mediaPlaylistUrl(media.id))
      + '" download aria-label="Download M3U for ' + title + '">'
      + '<svg class="icon" aria-hidden="true"><use href="#icon-download"></use></svg>M3U</a></div>'
      + '</div>'
      + '</article>';
  }

  function seriesCardHtml(series) {
    const key = escapeHtml(series.series_key || series.id);
    const title = escapeHtml(series.title);
    return '<article class="card series-card" data-series="' + key + '">'
      + '<div class="poster-frame">'
      + '<button class="poster-btn" type="button" data-action="open-series" data-series="' + key
      + '" data-title="' + title + '" aria-label="Open series ' + title + '" title="Open ' + title + '">'
      + posterHtml(series) + '</button>'
      + '</div>'
      + '<div class="card-body">'
      + '<h3 class="card-title"><button class="card-title-btn" type="button" data-action="open-series" data-series="'
      + key + '" data-title="' + title + '">' + title + '</button></h3>'
      + '<p class="card-meta series-count">' + escapeHtml(plural(series.episode_count || 0, 'episode', 'episodes'))
      + '</p>'
      + '</div>'
      + '</article>';
  }

  function channelCardHtml(channel, withToggle) {
    const country = channel.country_name || countryName(channel.country);
    const logo = channel.logo_url || 'assets/favicon.svg';
    const disabled = channel.enabled === false;
    const available = Boolean(channel.stream_available);
    const meta = '<span class="channel-logo-wrap"><img src="' + escapeHtml(logo) + '" alt="" loading="lazy"></span>'
      + '<span class="channel-name">' + escapeHtml(channel.name) + '</span>';
    let main;
    if (!disabled && available) {
      const label = 'Download M3U playlist for ' + channel.name
        + (country ? ', ' + country : '');
      main = '<a class="channel-main" href="' + escapeHtml(api.playlistUrl(channel.id))
        + '" download aria-label="' + escapeHtml(label) + '">' + meta + '</a>';
    } else {
      main = '<div class="channel-main"' + (disabled ? ' aria-disabled="true"' : '')
        + '>' + meta + '</div>';
    }
    const actions = [];
    if (!disabled && available) {
      actions.push(
        '<a class="channel-m3u" href="' + escapeHtml(api.playlistUrl(channel.id))
        + '" download aria-label="Download M3U for ' + escapeHtml(channel.name)
        + '"><svg class="icon" aria-hidden="true"><use href="#icon-download"></use></svg>M3U</a>',
      );
    } else if (!disabled) {
      actions.push('<span class="channel-m3u channel-disabled-note">Stream unavailable</span>');
    }
    if (withToggle) {
      const action = disabled ? 'Enable' : 'Disable';
      actions.push(
        '<button class="channel-m3u channel-toggle" type="button" data-action="channel-toggle" data-id="'
        + escapeHtml(channel.id) + '" data-enabled="' + String(!disabled)
        + '" aria-label="' + escapeHtml(action + ' ' + channel.name) + '">' + action + '</button>',
      );
    }
    return '<article class="channel-card' + (disabled ? ' is-disabled' : '') + '">'
      + main
      + '<div class="channel-meta"><span>' + escapeHtml(country) + '</span>'
      + '<span class="channel-actions">' + actions.join('') + '</span></div>'
      + '</article>';
  }

  /* ---------- Home rows and carousels ---------- */

  function rowSlug(key) {
    return String(key || '').replace(/[^a-zA-Z0-9_-]+/g, '-');
  }

  function rowCollection(row) {
    if (row.kind === 'channel') {
      return { kind: 'channels', genre: null, seriesKey: null, title: row.title || ROW_NAMES.live };
    }
    if (row.kind === 'series') {
      return { kind: 'series', genre: null, seriesKey: null, title: row.title || 'TV Series' };
    }
    if (row.genre || String(row.key || '').startsWith('genre:')) {
      const genre = row.genre || String(row.key).slice('genre:'.length);
      return { kind: 'genre', genre, seriesKey: null, title: row.title || genre };
    }
    return {
      kind: row.key,
      genre: null,
      seriesKey: null,
      title: row.title || ROW_NAMES[row.key] || 'Collection',
    };
  }

  function rowHtml(row) {
    const slug = rowSlug(row.key);
    const titleId = 'row-title-' + slug;
    const target = rowCollection(row);
    const kindAttr = ' data-kind="' + escapeHtml(target.kind) + '"'
      + (target.genre ? ' data-genre="' + escapeHtml(target.genre) + '"' : '')
      + (target.seriesKey ? ' data-series="' + escapeHtml(target.seriesKey) + '"' : '');
    const isChannels = row.kind === 'channel';
    const renderCard = isChannels
      ? channelCardHtml
      : row.kind === 'series' ? seriesCardHtml : (media) => cardHtml(media);
    const cards = row.items.map(renderCard).join('');
    const carouselClass = isChannels ? 'carousel carousel--channels' : 'carousel';

    return '<section class="media-row" data-row="' + escapeHtml(slug)
      + '" aria-labelledby="' + escapeHtml(titleId) + '">'
      + '<div class="row-head">'
      + '<h2 class="row-title" id="' + escapeHtml(titleId) + '">'
      + '<button class="row-title-btn" type="button" data-action="open-collection"' + kindAttr + '>'
      + escapeHtml(row.title) + '</button></h2>'
      + '<div class="row-tools">'
      + '<button class="row-arrow" type="button" data-action="row-prev" data-row="' + escapeHtml(slug)
      + '" aria-label="Scroll ' + escapeHtml(row.title) + ' left" title="Scroll left" disabled>'
      + '<svg class="icon" aria-hidden="true"><use href="#icon-chevron-left"></use></svg></button>'
      + '<button class="row-arrow" type="button" data-action="row-next" data-row="' + escapeHtml(slug)
      + '" aria-label="Scroll ' + escapeHtml(row.title) + ' right" title="Scroll right">'
      + '<svg class="icon" aria-hidden="true"><use href="#icon-chevron-right"></use></svg></button>'
      + '<button class="row-seeall" type="button" data-action="open-collection"' + kindAttr
      + '>See all<svg class="icon" aria-hidden="true"><use href="#icon-chevron-right"></use></svg></button>'
      + '</div></div>'
      + '<div class="' + carouselClass + '" data-carousel="' + escapeHtml(slug)
      + '" role="region" aria-label="' + escapeHtml(row.title) + ' titles" tabindex="0">' + cards + '</div>'
      + '</section>';
  }

  function updateRowArrows(carousel) {
    const rowEl = carousel.closest('.media-row');
    if (!rowEl) {
      return;
    }
    const prev = rowEl.querySelector('[data-action="row-prev"]');
    const next = rowEl.querySelector('[data-action="row-next"]');
    const maxScroll = carousel.scrollWidth - carousel.clientWidth;
    if (prev) {
      prev.disabled = carousel.scrollLeft <= 1;
    }
    if (next) {
      next.disabled = carousel.scrollLeft >= maxScroll - 1;
    }
  }

  function captureCarouselOffsets() {
    els.homeBrowser.querySelectorAll('.carousel[data-carousel]').forEach((carousel) => {
      state.library.carouselOffsets[carousel.dataset.carousel] = carousel.scrollLeft;
    });
  }

  function restoreCarouselOffsets() {
    els.homeBrowser.querySelectorAll('.carousel[data-carousel]').forEach((carousel) => {
      const saved = state.library.carouselOffsets[carousel.dataset.carousel];
      if (typeof saved === 'number') {
        carousel.scrollLeft = saved;
      }
    });
  }

  function syncRowArrows() {
    els.homeBrowser.querySelectorAll('.carousel').forEach(updateRowArrows);
  }

  function bindCarousels() {
    restoreCarouselOffsets();
    els.homeBrowser.querySelectorAll('.carousel').forEach((carousel) => {
      updateRowArrows(carousel);
      carousel.addEventListener('scroll', () => updateRowArrows(carousel), { passive: true });
    });
  }

  function emptyLibraryHtml() {
    const hasChannels = Number((state.home.counts || {}).channels || 0) > 0;
    return '<div class="library-empty empty-state">'
      + '<svg class="empty-icon" aria-hidden="true"><use href="#icon-film"></use></svg>'
      + '<h2>Your library is empty</h2>'
      + '<p>Finished recordings will appear here.' + (hasChannels ? ' Live TV is available below.' : '') + '</p>'
      + '</div>';
  }

  function renderHome() {
    if (!els.homeBrowser.hidden) {
      captureCarouselOffsets();
    }
    const rows = state.home.rows || [];
    const counts = state.home.counts || {};
    const hasRecordings = Number(counts.media || 0) > 0;
    let html = '';
    if (!hasRecordings) {
      html += emptyLibraryHtml();
    }
    html += rows.map(rowHtml).join('');
    if (!html) {
      html = '<div class="empty-state"><h2>Nothing to show yet</h2>'
        + '<p>Select countries and configure sources in Settings to load channels and TV guide data.</p></div>';
    }
    els.homeBrowser.innerHTML = html;
    bindCarousels();
  }

  /* ---------- Library search ---------- */

  function isSearchActive() {
    return els.librarySearch.value.trim().length > 0;
  }

  function renderSearchLoading(query) {
    els.searchResults.innerHTML = '<div class="empty-state">'
      + '<svg class="empty-icon" aria-hidden="true"><use href="#icon-search"></use></svg>'
      + '<h3>Searching for “' + escapeHtml(query) + '”…</h3></div>';
  }

  function renderSearchResults(query, result) {
    const items = (result && result.items) || [];
    if (items.length === 0) {
      els.searchResults.innerHTML = '<div class="empty-state">'
        + '<svg class="empty-icon" aria-hidden="true"><use href="#icon-search"></use></svg>'
        + '<h3>No recordings found</h3>'
        + '<p>No matches for “' + escapeHtml(query) + '”. Try a title, genre, year or a word from a synopsis.</p>'
        + '<button class="btn btn-secondary" type="button" data-action="clear-search">Clear search</button>'
        + '</div>';
      return;
    }
    const total = Number(result.total || items.length);
    els.searchResults.innerHTML = '<div class="search-results-head">'
      + '<h2>Results for “' + escapeHtml(query) + '”</h2>'
      + '<p>' + plural(total, 'recording', 'recordings') + '</p>'
      + '</div>'
      + '<div class="card-grid">' + items.map((media) => cardHtml(media)).join('') + '</div>';
  }

  function syncLibrarySearch() {
    const value = els.librarySearch.value;
    const query = value.trim();
    const active = query.length > 0;
    els.searchClear.hidden = value.length === 0;
    els.homeBrowser.hidden = active;
    els.searchResults.hidden = !active;
    if (!active) {
      els.searchResults.innerHTML = '';
      restoreCarouselOffsets();
      syncRowArrows();
      return;
    }
    if (state.library.searchResult && state.library.searchResult.query === query) {
      renderSearchResults(query, state.library.searchResult);
    } else {
      renderSearchLoading(query);
    }
  }

  function runSearch(query) {
    if (!query || state.library.query.trim() !== query) {
      return;
    }
    T.search(query).then((result) => {
      if (!result || state.library.query.trim() !== query) {
        return;
      }
      if (!isSearchActive()) {
        return;
      }
      renderSearchResults(query, result);
    }).catch((error) => {
      if (state.library.query.trim() !== query) {
        return;
      }
      els.searchResults.innerHTML = '<div class="empty-state">'
        + '<svg class="empty-icon" aria-hidden="true"><use href="#icon-search"></use></svg>'
        + '<h3>Search unavailable</h3><p>' + escapeHtml(error.message || 'Cannot search the library') + '</p>'
        + '<button class="btn btn-secondary" type="button" data-action="clear-search">Clear search</button>'
        + '</div>';
    });
  }

  function handleSearchInput() {
    const value = els.librarySearch.value;
    const wasActive = state.library.query.trim().length > 0;
    const query = value.trim();
    const nowActive = query.length > 0;
    if (searchTimer !== null) {
      window.clearTimeout(searchTimer);
      searchTimer = null;
    }
    if (!nowActive) {
      state.library.query = '';
      syncLibrarySearch();
      if (wasActive) {
        window.scrollTo(0, state.library.searchReturnY || 0);
      }
      return;
    }
    if (!wasActive) {
      state.library.searchReturnY = window.scrollY;
      captureCarouselOffsets();
      window.scrollTo(0, 0);
    }
    state.library.query = value;
    syncLibrarySearch();
    searchTimer = window.setTimeout(() => {
      searchTimer = null;
      runSearch(state.library.query.trim());
    }, SEARCH_DEBOUNCE_MS);
  }

  function clearLibrarySearch() {
    const hadQuery = state.library.query.trim().length > 0;
    if (searchTimer !== null) {
      window.clearTimeout(searchTimer);
      searchTimer = null;
    }
    els.librarySearch.value = '';
    state.library.query = '';
    state.library.searchResult = null;
    syncLibrarySearch();
    if (hadQuery) {
      window.scrollTo(0, state.library.searchReturnY || 0);
    }
    els.librarySearch.focus({ preventScroll: true });
  }

  function refreshLibraryViews() {
    renderHome();
    if (isSearchActive()) {
      const query = state.library.query.trim();
      if (state.library.searchResult && searchTimer === null) {
        T.search(query).then((result) => {
          if (result && state.library.query.trim() === query) {
            renderSearchResults(query, result);
          }
        }).catch(() => {
          /* Keep the previous results visible if refresh fails. */
        });
      }
    }
  }

  /* ---------- Collection grid ---------- */

  function collectionTitle(kind, genre, seriesKey, title) {
    if (title) {
      return title;
    }
    if (seriesKey) {
      return 'Series';
    }
    if (kind === 'series') {
      return 'TV Series';
    }
    if (kind === 'genre') {
      return genre || 'Genre';
    }
    return ROW_NAMES[kind] || 'Collection';
  }

  function openCollection(kind, genre, seriesKey, title) {
    if (kind === 'channels') {
      openLive();
      return;
    }
    const token = ++collectionToken;
    const parent = state.view === VIEW.COLLECTION && kind === 'series' && seriesKey
      ? state.collection
      : null;
    if (parent) {
      parent.scrollY = window.scrollY;
    }
    state.collection = {
      kind,
      genre: genre || null,
      seriesKey: seriesKey || null,
      title: collectionTitle(kind, genre, seriesKey, title),
      scrollY: 0,
      items: [],
      seriesList: [],
      parent,
      loading: true,
      error: '',
    };
    const collection = state.collection;
    renderCollection();
    navigate(VIEW.COLLECTION, 0);
    T.loadCollection(kind, genre, seriesKey, collection).then(() => {
      if (token !== collectionToken) {
        return;
      }
      collection.loading = false;
      renderCollection();
    }).catch((error) => {
      if (token !== collectionToken) {
        return;
      }
      collection.loading = false;
      collection.error = error.message || 'Could not load this collection';
      renderCollection();
    });
  }

  function backFromCollection() {
    const parent = state.collection.parent;
    if (parent) {
      const scroll = parent.scrollY;
      state.collection = parent;
      renderCollection();
      navigate(VIEW.COLLECTION, scroll);
      parent.scrollY = scroll;
      return;
    }
    navigate(VIEW.LIBRARY, state.library.scrollY);
  }

  function setCollectionEmpty(title, text, gridClass) {
    const heading = els.collectionEmpty.querySelector('h2');
    const detail = els.collectionEmpty.querySelector('p');
    if (heading) {
      heading.textContent = title;
    }
    if (detail) {
      detail.textContent = text;
    }
    els.collectionGrid.className = gridClass || 'card-grid';
    els.collectionGrid.hidden = true;
    els.collectionGrid.innerHTML = '';
    els.collectionEmpty.hidden = false;
  }

  function renderCollection() {
    const collection = state.collection;
    els.collectionTitle.textContent = collection.title || 'Collection';
    if (collection.loading) {
      els.collectionMeta.textContent = 'Loading…';
      els.collectionGrid.hidden = true;
      els.collectionGrid.innerHTML = '';
      els.collectionEmpty.hidden = true;
      return;
    }
    if (collection.error) {
      els.collectionMeta.textContent = '';
      setCollectionEmpty('Could not load collection', collection.error, 'card-grid');
      return;
    }

    if (collection.kind === 'series' && !collection.seriesKey) {
      const items = collection.seriesList || [];
      els.collectionMeta.textContent = plural(items.length, 'series', 'series') + ' · sorted by latest episode';
      if (items.length === 0) {
        setCollectionEmpty('No TV series yet', 'Recorded episodes grouped by series will appear here.', 'card-grid');
        return;
      }
      els.collectionEmpty.hidden = true;
      els.collectionGrid.className = 'card-grid';
      els.collectionGrid.hidden = false;
      els.collectionGrid.innerHTML = items.map(seriesCardHtml).join('');
      return;
    }

    const items = collection.items || [];
    if (collection.kind === 'series') {
      els.collectionMeta.textContent = plural(items.length, 'episode', 'episodes')
        + ' · sorted by season and episode where known';
    } else if (collection.kind === 'continue') {
      els.collectionMeta.textContent = plural(items.length, 'recording', 'recordings')
        + ' · sorted by latest progress';
    } else {
      els.collectionMeta.textContent = plural(items.length, 'recording', 'recordings')
        + ' · sorted by newest added';
    }
    if (items.length === 0) {
      setCollectionEmpty('Nothing here yet', 'No recordings in this collection right now.', 'card-grid');
      return;
    }
    els.collectionEmpty.hidden = true;
    els.collectionGrid.className = 'card-grid';
    els.collectionGrid.hidden = false;
    els.collectionGrid.innerHTML = items.map((media) => cardHtml(media)).join('');
  }

  /* ---------- Player ---------- */

  function saveProgressNow(keepalive) {
    const id = state.player.mediaId;
    if (!id || playerLoadedId !== id || !playerResumeApplied) {
      return null;
    }
    const position = Number(els.playerVideo.currentTime);
    if (!Number.isFinite(position) || position < 0) {
      return null;
    }
    lastProgressSaved = Date.now();
    const promise = api.progress(id, position, Boolean(keepalive)).then((updated) => {
      T.applyMediaUpdate(updated);
      if (state.player.media && state.player.media.id === updated.id) {
        state.player.media = updated;
      }
      if (state.view === VIEW.LIBRARY) {
        refreshLibraryViews();
      } else if (state.view === VIEW.COLLECTION && state.collection.items.some((item) => item.id === updated.id)) {
        renderCollection();
      }
      return updated;
    }).catch(() => null);
    return promise;
  }

  function playerMetaText(media) {
    const parts = [];
    if (media.release_year) {
      parts.push(String(media.release_year));
    }
    const duration = formatDuration(media.duration);
    if (duration) {
      parts.push(duration);
    }
    if (media.genres && media.genres.length > 0) {
      parts.push(media.genres.join(' · '));
    }
    return parts.join(' · ');
  }

  function renderPlayerDetails(media) {
    els.playerDetails.innerHTML = playerDetailsHtml(media);
  }

  function showPlayerError(message) {
    els.playerErrorText.textContent = message;
    els.playerError.hidden = false;
  }

  function renderPlayer(media) {
    els.playerTitle.textContent = media.title;
    els.playerMeta.textContent = playerMetaText(media);
    renderPlayerDetails(media);
    els.playerBackLabel.textContent = state.player.originView === VIEW.COLLECTION
      ? 'Back to ' + (state.collection.title || 'Collection')
      : 'Back to My Library';
    els.playerError.hidden = true;
    els.playerErrorText.textContent = '';

    const video = els.playerVideo;
    try {
      video.pause();
    } catch (error) {
      /* Media element is not ready yet. */
    }
    playerResumeApplied = false;
    lastProgressSaved = 0;
    video.src = media.video_url || ('/api/media/' + encodeURIComponent(media.id) + '/video');
    video.load();
    state.player.autoplayPending = true;
  }

  function attemptAutoplay() {
    if (!state.player.autoplayPending || state.view !== VIEW.PLAYER) {
      return;
    }
    state.player.autoplayPending = false;
    const result = els.playerVideo.play();
    if (result && typeof result.catch === 'function') {
      result.catch(() => {
        /* Native controls remain available if the browser blocks autoplay. */
      });
    }
  }

  function openPlayer(mediaId) {
    if (!mediaId) {
      return;
    }
    if (state.view !== VIEW.PLAYER) {
      state.player.originView = state.view === VIEW.COLLECTION ? VIEW.COLLECTION : VIEW.LIBRARY;
    }
    if (state.view === VIEW.PLAYER) {
      stopPlayer(true);
    }
    state.player.mediaId = mediaId;
    state.player.media = null;
    playerLoadedId = null;
    els.playerTitle.textContent = 'Loading…';
    els.playerMeta.textContent = '';
    els.playerDetails.innerHTML = '';
    els.playerBackLabel.textContent = state.player.originView === VIEW.COLLECTION
      ? 'Back to ' + (state.collection.title || 'Collection')
      : 'Back to My Library';
    els.playerError.hidden = true;
    els.playerErrorText.textContent = '';
    navigate(VIEW.PLAYER, 0);

    api.media(mediaId).then((media) => {
      if (state.view !== VIEW.PLAYER || state.player.mediaId !== mediaId) {
        return;
      }
      state.player.media = media;
      playerLoadedId = mediaId;
      renderPlayer(media);
    }).catch((error) => {
      if (state.view !== VIEW.PLAYER || state.player.mediaId !== mediaId) {
        return;
      }
      els.playerTitle.textContent = 'Recording unavailable';
      els.playerMeta.textContent = '';
      els.playerDetails.innerHTML = '';
      showPlayerError(error.message || 'This recording is no longer available.');
    });
  }

  function reloadOriginAfterPlayer() {
    if (state.view === VIEW.LIBRARY) {
      T.loadHome().then((home) => {
        state.home = home || { rows: [], counts: {}, collections: {} };
        if (state.view === VIEW.LIBRARY) {
          refreshLibraryViews();
        }
      }).catch(() => {
        /* Keep the current library visible if refresh fails. */
      });
      return;
    }
    if (state.view === VIEW.COLLECTION) {
      const token = ++collectionToken;
      const collection = state.collection;
      const { kind, genre, seriesKey } = collection;
      T.loadCollection(kind, genre, seriesKey, collection).then(() => {
        if (token !== collectionToken || state.view !== VIEW.COLLECTION) {
          return;
        }
        renderCollection();
      }).catch(() => {
        /* Keep the current collection visible if refresh fails. */
      });
    }
  }

  function backFromPlayer() {
    if (state.view !== VIEW.PLAYER) {
      return;
    }
    const origin = state.player.originView === VIEW.COLLECTION ? VIEW.COLLECTION : VIEW.LIBRARY;
    const scroll = origin === VIEW.COLLECTION ? state.collection.scrollY : state.library.scrollY;
    navigate(origin, scroll);
    state.player.mediaId = null;
    state.player.media = null;
    reloadOriginAfterPlayer();
  }

  function isFavoriteAction(action) {
    return action === 'favorite-toggle';
  }

  async function toggleFavorite(button) {
    const id = button.dataset.id;
    const media = T.mediaById(id) || (state.player.media && state.player.media.id === id ? state.player.media : null);
    if (!media) {
      return;
    }
    const active = !Boolean(media.favorite);
    button.disabled = true;
    try {
      const updated = await T.setFavorite(id, active);
      await T.loadHome().catch(() => null);
      if (state.player.media && state.player.media.id === id) {
        state.player.media = updated;
        renderPlayerDetails(updated);
      }
      if (state.view === VIEW.LIBRARY) {
        refreshLibraryViews();
      } else if (state.view === VIEW.COLLECTION) {
        await reloadCurrentCollection();
      }
      showToast(active ? 'Added to Favorites' : 'Removed from Favorites');
    } catch (error) {
      button.disabled = false;
      showToast(error.message || 'Could not update favorite');
    }
  }

  async function regeneratePoster(button) {
    const id = button.dataset.id;
    if (!id || button.disabled) {
      return;
    }
    button.disabled = true;
    try {
      const updated = await api.regeneratePoster(id);
      await T.loadHome().catch(() => null);
      if (state.player.media && state.player.media.id === id) {
        state.player.media = updated;
      }
      if (state.view === VIEW.LIBRARY) {
        refreshLibraryViews();
      } else if (state.view === VIEW.COLLECTION) {
        await reloadCurrentCollection();
      }
      showToast('Poster updated');
    } catch (error) {
      button.disabled = false;
      showToast(error.message || 'Could not update poster');
    }
  }

  /* ---------- TV Guide ---------- */

  function guideZone() {
    return state.settings ? T.timeZone() : state.guide.timezone || T.timeZone();
  }

  function dayDifference(dayKey, todayKey) {
    const toUtc = (key) => {
      const parts = String(key || '').split('-').map(Number);
      if (parts.length !== 3 || parts.some((part) => !Number.isFinite(part))) {
        return NaN;
      }
      return Date.UTC(parts[0], parts[1] - 1, parts[2]);
    };
    const diff = (toUtc(dayKey) - toUtc(todayKey)) / DAY_MS;
    return Number.isFinite(diff) ? Math.round(diff) : 0;
  }

  function guideDayLabel(epoch, dayKey, todayKey, zone) {
    const base = dayLabelInZone(epoch, zone);
    const diff = dayDifference(dayKey, todayKey);
    if (diff === 0) {
      return 'Today · ' + base;
    }
    if (diff === 1) {
      return 'Tomorrow · ' + base;
    }
    return base;
  }

  function guideDayChoices() {
    const zone = guideZone();
    const now = Number(state.guide.now) || (Date.now() / 1000);
    const todayKey = dayKeyInZone(now, zone);
    const [year, month, day] = todayKey.split('-').map(Number);
    const midnight = Date.UTC(year, month - 1, day);
    const days = [{ value: LIVE_DAY, label: 'Today · Live now' }];
    for (let offset = 0; offset < 7; offset += 1) {
      const epoch = (midnight + offset * DAY_MS) / 1000;
      const value = dayKeyInZone(epoch, 'UTC');
      days.push({ value, label: guideDayLabel(epoch, value, todayKey, 'UTC') });
    }
    return days;
  }

  function buildGuideChannelOptions() {
    const channels = (state.channels.available || []).filter((channel) => {
      return channel.enabled !== false && (state.guide.country === 'all' || channel.country === state.guide.country);
    });
    channels.sort((a, b) => a.name.localeCompare(b.name));
    if (state.guide.channel !== 'all' && !channels.some((channel) => channel.id === state.guide.channel)) {
      state.guide.channel = 'all';
    }
    els.guideChannel.innerHTML = ['<option value="all">All channels</option>'].concat(channels.map((channel) => {
      return '<option value="' + escapeHtml(channel.id) + '">' + escapeHtml(channel.name) + '</option>';
    })).join('');
    els.guideChannel.value = state.guide.channel;
  }

  function buildGuideOptions() {
    const days = guideDayChoices();
    if (state.guide.day !== 'all' && !days.some((day) => day.value === state.guide.day)) {
      state.guide.day = 'all';
    }
    els.guideDay.innerHTML = ['<option value="all">All days</option>'].concat(days.map((day) => {
      return '<option value="' + escapeHtml(day.value) + '">' + escapeHtml(day.label) + '</option>';
    })).join('');
    els.guideDay.value = state.guide.day;

    const channels = (state.channels.available || []).filter((channel) => channel.enabled !== false);
    const countryCodes = Array.from(new Set(channels.map((channel) => channel.country).filter(Boolean)))
      .sort((a, b) => countryName(a).localeCompare(countryName(b)));
    if (state.guide.country !== 'all' && !countryCodes.includes(state.guide.country)) {
      state.guide.country = 'all';
    }
    els.guideCountry.innerHTML = ['<option value="all">All countries</option>'].concat(countryCodes.map((code) => {
      return '<option value="' + escapeHtml(code) + '">' + escapeHtml(countryName(code)) + '</option>';
    })).join('');
    els.guideCountry.value = state.guide.country;

    buildGuideChannelOptions();

    const categories = state.guide.categories || [];
    if (state.guide.genre !== 'all' && !categories.includes(state.guide.genre)) {
      state.guide.genre = 'all';
    }
    els.guideGenre.innerHTML = ['<option value="all">All genres</option>'].concat(categories.map((category) => {
      return '<option value="' + escapeHtml(category) + '">' + escapeHtml(category) + '</option>';
    })).join('');
    els.guideGenre.value = state.guide.genre;
  }

  function guideFiltersDirty() {
    const guide = state.guide;
    return guide.query.trim() !== ''
      || guide.day !== 'all'
      || guide.country !== 'all'
      || guide.channel !== 'all'
      || guide.genre !== 'all'
      || guide.scheduledOnly;
  }

  function syncGuideControls() {
    const guide = state.guide;
    if (els.guideSearch.value !== guide.query) {
      els.guideSearch.value = guide.query;
    }
    if (els.aiQuery.value !== guide.aiQuery) {
      els.aiQuery.value = guide.aiQuery;
    }
    els.guideScheduledOnly.checked = Boolean(guide.scheduledOnly);
    els.guideDay.value = guide.day;
    els.guideCountry.value = guide.country;
    els.guideChannel.value = guide.channel;
    els.guideGenre.value = guide.genre;
    els.guideClear.hidden = !guideFiltersDirty();
  }

  function clearGuideFilters() {
    T.clearGuide();
    buildGuideOptions();
    syncGuideControls();
  }

  function guideItemByEvent(eventId) {
    return (state.guide.items || []).find((item) => item.id === eventId) || null;
  }

  function guideDisplayItems() {
    const zone = guideZone();
    const todayKey = dayKeyInZone(Number(state.guide.now) || (Date.now() / 1000), zone);
    return (state.guide.items || []).map((item) => {
      const dayKey = dayKeyInZone(item.start, zone);
      return {
        item,
        dayKey,
        dayLabel: guideDayLabel(item.start, dayKey, todayKey, zone),
        startLabel: timeInZone(item.start, zone),
        endLabel: timeInZone(item.end, zone),
      };
    });
  }

  function guideActionHtml(item) {
    const id = escapeHtml(item.id);
    if (!item.scheduled) {
      if (!item.stream_available) {
        return '<span class="field-help">Stream unavailable</span>';
      }
      return '<button class="btn-record" type="button" data-action="guide-record-ask" data-event="'
        + id + '">Record</button>';
    }
    const stage = item.job_stage || 'scheduled';
    const label = STAGE_LABELS[stage] || 'Scheduled';
    let html = '<div class="scheduled-controls">'
      + '<span class="status-pill"><svg class="icon" aria-hidden="true"><use href="#icon-check"></use></svg>'
      + escapeHtml(label) + '</span>';
    if (stage === 'scheduled') {
      html += '<button class="btn-cancel" type="button" data-action="guide-cancel" data-event="' + id
        + '" aria-label="Cancel scheduled recording for ' + escapeHtml(item.title) + '">Cancel</button>';
    }
    return html + '</div>';
  }

  function guideDescHtml(item) {
    let html = item.description
      ? '<p>' + escapeHtml(item.description) + '</p>'
      : '<p class="desc-missing">No description available for this programme.</p>';
    if (item.scheduled) {
      const source = item.job_origin === 'manual'
        ? 'Scheduled manually'
        : 'Scheduled automatically from your interests';
      const mode = item.series_rule_id ? 'recurring series' : 'single episode';
      const stage = STAGE_LABELS[item.job_stage || 'scheduled'] || 'Scheduled';
      html += '<p class="schedule-meta"><strong>' + source + '</strong> · ' + mode
        + ' · ' + stage + '</p>';
    }
    return html;
  }

  function guideRowHtml(display) {
    const item = display.item;
    const expanded = state.guide.expandedIds.has(item.id);
    const choiceOpen = state.guide.choiceEventId === item.id;
    const id = escapeHtml(item.id);
    const panelId = 'guide-desc-' + domId(item.id);
    const meta = ['<span>' + escapeHtml(item.channel_name) + '</span>',
      '<span>' + escapeHtml(countryName(item.country)) + '</span>'];
    if (item.categories && item.categories.length > 0) {
      meta.push('<span>' + escapeHtml(item.categories[0]) + '</span>');
    }
    if (item.season != null && item.episode != null) {
      meta.push('<span>S' + String(item.season).padStart(2, '0') + 'E' + String(item.episode).padStart(2, '0') + '</span>');
    }

    return '<article class="guide-row" data-event-id="' + id + '">'
      + '<div class="guide-row-top">'
      + '<div class="guide-time"><strong>' + escapeHtml(display.startLabel) + '</strong>'
      + '<span>' + escapeHtml(display.endLabel) + '</span></div>'
      + '<div class="guide-info">'
      + '<h3 class="guide-title"><button class="guide-title-btn" type="button" data-action="guide-toggle" data-event="'
      + id + '" aria-expanded="' + expanded + '" aria-controls="' + escapeHtml(panelId) + '">'
      + escapeHtml(item.title) + '<svg class="icon" aria-hidden="true"><use href="#icon-chevron-down"></use></svg></button></h3>'
      + '<div class="guide-meta">' + meta.join('') + '</div>'
      + '</div>'
      + '<div class="guide-action">' + guideActionHtml(item) + '</div>'
      + '</div>'
      + '<div class="guide-desc" id="' + escapeHtml(panelId) + '"' + (expanded ? '' : ' hidden') + '>'
      + guideDescHtml(item) + '</div>'
      + '<div class="record-choice"' + (choiceOpen ? '' : ' hidden') + '>'
      + '<p>Record “' + escapeHtml(item.title) + '”? Choose once or recurring episodes.</p>'
      + '<button class="btn btn-primary btn-small" type="button" data-action="guide-record-once" data-event="'
      + id + '">Record once</button>'
      + '<button class="btn btn-secondary btn-small" type="button" data-action="guide-record-series" data-event="'
      + id + '">Record series</button>'
      + '<button class="btn btn-ghost btn-small" type="button" data-action="guide-record-choice-cancel" data-event="'
      + id + '">Cancel</button>'
      + '</div>'
      + '</article>';
  }

  function findGuideRow(eventId) {
    const rows = els.guideList.querySelectorAll('.guide-row');
    for (let index = 0; index < rows.length; index += 1) {
      if (rows[index].dataset.eventId === eventId) {
        return rows[index];
      }
    }
    return null;
  }

  function updateGuideCount(total, shown) {
    const zone = guideZone();
    const live = state.guide.day === LIVE_DAY;
    if (total === 0) {
      els.guideCount.textContent = (live ? 'No live broadcasts' : 'No upcoming broadcasts')
        + ' · times in ' + zone;
      return;
    }
    const noun = live ? ['live broadcast', 'live broadcasts'] : ['upcoming broadcast', 'upcoming broadcasts'];
    if (shown < total) {
      els.guideCount.textContent = 'Showing ' + shown + ' of ' + total
        + ' ' + noun[1] + ' · times in ' + zone;
      return;
    }
    els.guideCount.textContent = plural(total, noun[0], noun[1]) + ' · times in ' + zone;
  }

  function selectedGuideChannel() {
    if (state.guide.channel === 'all') {
      return null;
    }
    return (state.channels.available || []).find((channel) => channel.id === state.guide.channel) || null;
  }

  function guideEmptyHtml(kind) {
    const channel = selectedGuideChannel();
    if (kind === 'missing-guide' && channel) {
      return '<div class="empty-state">'
        + '<svg class="empty-icon" aria-hidden="true"><use href="#icon-calendar"></use></svg>'
        + '<h2>No guide data for ' + escapeHtml(channel.name) + '</h2>'
        + '<p>This channel has no upcoming listings in the current guide. Choose another channel or reset the filter.</p>'
        + '<button class="btn btn-secondary" type="button" data-action="guide-reset-channel">Show all channels</button>'
        + '</div>';
    }
    const detail = state.guide.scheduledOnly
      ? 'No scheduled recordings match these filters. Use Record on a programme to schedule one.'
      : 'Try a different day, country, channel, genre or search phrase.';
    return '<div class="empty-state">'
      + '<svg class="empty-icon" aria-hidden="true"><use href="#icon-search"></use></svg>'
      + '<h2>No programmes match these filters</h2>'
      + '<p>' + detail + '</p>'
      + '<button class="btn btn-secondary" type="button" data-action="guide-clear-filters">Clear filters</button>'
      + '</div>';
  }

  function renderGuideLoading() {
    els.guideList.classList.add('is-empty');
    els.guideList.innerHTML = '<div class="empty-state">'
      + '<svg class="empty-icon" aria-hidden="true"><use href="#icon-calendar"></use></svg>'
      + '<h2>Loading TV Guide…</h2>'
      + '<p>Reading upcoming broadcasts from the local guide.</p></div>';
    els.guideMore.hidden = true;
    els.guideCount.textContent = 'Loading…';
  }

  function renderGuideError(message) {
    els.guideList.classList.add('is-empty');
    els.guideList.innerHTML = '<div class="empty-state">'
      + '<svg class="empty-icon" aria-hidden="true"><use href="#icon-calendar"></use></svg>'
      + '<h2>Guide unavailable</h2><p>' + escapeHtml(message || 'Could not load the TV Guide.') + '</p>'
      + '<button class="btn btn-secondary" type="button" data-action="guide-retry">Try again</button>'
      + '</div>';
    els.guideMore.hidden = true;
    els.guideCount.textContent = '';
  }

  function renderGuideList() {
    const displays = guideDisplayItems();
    const total = Number(state.guide.total || displays.length);
    const channel = selectedGuideChannel();
    let emptyKind = null;
    if (displays.length === 0 && channel && channel.has_guide === false) {
      emptyKind = 'missing-guide';
    } else if (displays.length === 0) {
      emptyKind = 'no-results';
    }
    if (emptyKind) {
      els.guideList.classList.add('is-empty');
      els.guideList.innerHTML = guideEmptyHtml(emptyKind);
      els.guideMore.hidden = true;
      if (emptyKind === 'missing-guide' && channel) {
        els.guideCount.textContent = 'No guide data for ' + channel.name + ' · times in ' + guideZone();
      } else {
        updateGuideCount(0, 0);
      }
      return;
    }

    let html = '';
    let currentDay = null;
    displays.forEach((display) => {
      if (display.dayKey !== currentDay) {
        html += '<h2 class="guide-day-title">' + escapeHtml(display.dayLabel) + '</h2>';
        currentDay = display.dayKey;
      }
      html += guideRowHtml(display);
    });
    els.guideList.classList.remove('is-empty');
    els.guideList.innerHTML = html;
    const hasMore = Boolean(state.guide.hasMore);
    els.guideMore.hidden = !hasMore;
    if (hasMore) {
      els.guideMore.textContent = 'Show more (' + displays.length + ' of ' + total + ')';
    }
    updateGuideCount(total, displays.length);
  }

  async function refreshGuide(reset, options) {
    const opts = options || {};
    const token = ++guideToken;
    state.guide.loading = true;
    if (!state.guide.items || state.guide.items.length === 0) {
      renderGuideLoading();
    } else {
      els.guideCount.textContent = 'Updating…';
    }
    try {
      const response = await T.loadGuide(Boolean(reset));
      if (!response || token !== guideToken) {
        return null;
      }
      state.guide.loading = false;
      if (response.timezone) {
        state.guide.timezone = response.timezone;
      }
      buildGuideOptions();
      syncGuideControls();
      renderGuideList();
      if (opts.focusEventId) {
        focusGuideEvent(opts.focusEventId);
      }
      return response;
    } catch (error) {
      if (token !== guideToken) {
        return null;
      }
      state.guide.loading = false;
      renderGuideError(error.message);
      if (opts.toastError !== false) {
        showToast(error.message || 'Could not load the TV Guide');
      }
      return null;
    }
  }

  async function loadMoreGuideView() {
    if (!state.guide.hasMore || state.guide.loading) {
      return;
    }
    const token = guideToken;
    els.guideMore.disabled = true;
    try {
      const response = await T.loadMoreGuide();
      if (!response || token !== guideToken) {
        return;
      }
      if (response.timezone) {
        state.guide.timezone = response.timezone;
      }
      renderGuideList();
      if (!els.guideMore.hidden) {
        return;
      }
      const buttons = els.guideList.querySelectorAll('.guide-row .guide-title-btn');
      if (buttons.length > 0) {
        buttons[buttons.length - 1].focus({ preventScroll: true });
      }
    } catch (error) {
      showToast(error.message || 'Could not load more programmes');
    } finally {
      els.guideMore.disabled = false;
    }
  }

  function openGuide() {
    buildGuideOptions();
    syncGuideControls();
    renderAiResults();
    if (state.view === VIEW.GUIDE) {
      window.scrollTo({ top: 0, behavior: scrollBehavior() });
      return;
    }
    navigate(VIEW.GUIDE, state.guide.scrollY);
    refreshGuide(true);
    T.loadChannels().then(() => {
      if (state.view === VIEW.GUIDE) {
        buildGuideOptions();
      }
    }).catch(() => null);
  }

  function closeRecordChoice(id, focusAsk) {
    state.guide.choiceEventId = null;
    const row = findGuideRow(id);
    if (!row) {
      return;
    }
    const choice = row.querySelector('.record-choice');
    if (choice) {
      choice.hidden = true;
    }
    if (focusAsk) {
      const record = row.querySelector('[data-action="guide-record-ask"]');
      if (record) {
        record.focus({ preventScroll: true });
      }
    }
  }

  function openRecordChoice(id) {
    const previous = state.guide.choiceEventId;
    if (previous === id) {
      closeRecordChoice(id, true);
      return;
    }
    if (previous) {
      const previousRow = findGuideRow(previous);
      const previousChoice = previousRow ? previousRow.querySelector('.record-choice') : null;
      if (previousChoice) {
        previousChoice.hidden = true;
      }
    }
    state.guide.choiceEventId = id;
    const row = findGuideRow(id);
    const choice = row ? row.querySelector('.record-choice') : null;
    if (!choice) {
      return;
    }
    choice.hidden = false;
    const first = choice.querySelector('.btn');
    if (first) {
      first.focus({ preventScroll: true });
    }
  }

  async function scheduleGuideItem(eventId, mode, button) {
    const item = guideItemByEvent(eventId);
    if (!item) {
      return;
    }
    const row = findGuideRow(eventId);
    const buttons = row ? row.querySelectorAll('.record-choice .btn') : [];
    buttons.forEach((entry) => {
      entry.disabled = true;
    });
    if (button) {
      button.disabled = true;
    }
    try {
      const result = await api.schedule(eventId, mode);
      if (!result || (!result.id && (!result.job_ids || result.job_ids.length === 0))) {
        showToast((result && result.message) || 'Could not schedule recording');
        buttons.forEach((entry) => {
          entry.disabled = false;
        });
        return;
      }
      item.scheduled = true;
      item.job_stage = 'scheduled';
      item.job_origin = 'manual';
      item.series_rule_id = mode === RECORD_MODE.SERIES ? (result.id || '') : '';
      item.job_id = mode === RECORD_MODE.SERIES
        ? ((result.job_ids && result.job_ids[0]) || result.id || '')
        : (result.id || (result.job_ids && result.job_ids[0]) || '');
      state.guide.choiceEventId = null;
      state.guide.expandedIds.add(eventId);
      renderGuideList();
      const fresh = findGuideRow(eventId);
      const cancel = fresh ? fresh.querySelector('.btn-cancel') : null;
      if (cancel) {
        cancel.focus({ preventScroll: true });
      }
      showToast(mode === RECORD_MODE.SERIES ? 'Series recording scheduled' : 'Recording scheduled');
    } catch (error) {
      showToast(error.message || 'Could not schedule recording');
      buttons.forEach((entry) => {
        entry.disabled = false;
      });
      if (button) {
        button.disabled = false;
      }
    }
  }

  async function cancelGuideItem(eventId, button) {
    const item = guideItemByEvent(eventId);
    if (!item || !item.scheduled) {
      return;
    }
    const cancelId = item.series_rule_id || item.job_id;
    if (!cancelId) {
      showToast('No scheduled job to cancel');
      return;
    }
    if (button) {
      button.disabled = true;
    }
    try {
      await api.cancelRecording(cancelId);
      if (item.series_rule_id) {
        await refreshGuide(true);
        showToast('Series recording cancelled');
        return;
      }
      if (state.guide.scheduledOnly) {
        showToast('Recording cancelled');
        await refreshGuide(true);
        return;
      }
      item.scheduled = false;
      item.job_id = '';
      item.job_stage = '';
      item.job_origin = '';
      item.series_rule_id = '';
      state.guide.choiceEventId = null;
      renderGuideList();
      const row = findGuideRow(eventId);
      const record = row ? row.querySelector('[data-action="guide-record-ask"]') : null;
      if (record) {
        record.focus({ preventScroll: true });
      }
      showToast('Recording cancelled');
    } catch (error) {
      if (button) {
        button.disabled = false;
      }
      showToast(error.message || 'Could not cancel recording');
    }
  }

  function renderAiResults() {
    const guide = state.guide;
    if (!guide.aiRan) {
      els.aiResults.innerHTML = '';
      return;
    }
    if (guide.aiBusy) {
      els.aiResults.innerHTML = '<p class="field-help">Searching the guide with AI…</p>';
      return;
    }
    if (guide.aiError) {
      els.aiResults.innerHTML = '<p class="ai-error">' + escapeHtml(guide.aiError) + '</p>';
      return;
    }
    if (guide.aiItems === null) {
      els.aiResults.innerHTML = '<p class="field-help">Enter a short description first, '
        + 'for example “a slow documentary about the sea tonight”.</p>';
      return;
    }
    const label = '<p class="ai-results-label">AI matches from the guide — nothing is scheduled automatically</p>';
    if (guide.aiItems.length === 0) {
      els.aiResults.innerHTML = label
        + '<p class="field-help">No upcoming guide entries matched that description.</p>';
      return;
    }
    const zone = guideZone();
    const todayKey = dayKeyInZone(Number(guide.now) || (Date.now() / 1000), zone);
    els.aiResults.innerHTML = label + guide.aiItems.map((item) => {
      const dayKey = dayKeyInZone(item.start, zone);
      const meta = [
        guideDayLabel(item.start, dayKey, todayKey, zone),
        timeInZone(item.start, zone),
        item.channel_name,
      ];
      if (item.categories && item.categories.length > 0) {
        meta.push(item.categories[0]);
      }
      return '<div class="ai-result">'
        + '<div class="ai-result-main"><span class="ai-result-title">' + escapeHtml(item.title) + '</span>'
        + '<span class="ai-result-meta">' + escapeHtml(meta.join(' · ')) + '</span></div>'
        + '<button class="btn btn-ghost btn-small" type="button" data-action="ai-locate" data-event="'
        + escapeHtml(item.id) + '">Show in guide</button>'
        + '</div>';
    }).join('');
  }

  function handleAiSubmit(event) {
    event.preventDefault();
    state.guide.aiRequest = (state.guide.aiRequest || 0) + 1;
    const query = els.aiQuery.value.trim();
    state.guide.aiQuery = query;
    state.guide.aiRan = true;
    state.guide.aiError = '';
    state.guide.aiItems = null;
    if (!query) {
      state.guide.aiBusy = false;
      renderAiResults();
      return;
    }
    const request = state.guide.aiRequest;
    state.guide.aiBusy = true;
    renderAiResults();
    api.discover(query).then((result) => {
      if (state.guide.aiRequest !== request) {
        return;
      }
      state.guide.aiBusy = false;
      state.guide.aiItems = (result && result.items) || [];
      renderAiResults();
    }).catch((error) => {
      if (state.guide.aiRequest !== request) {
        return;
      }
      state.guide.aiBusy = false;
      state.guide.aiError = error.message || 'AI discovery is unavailable';
      renderAiResults();
    });
  }

  function focusGuideEvent(eventId) {
    const row = findGuideRow(eventId);
    if (!row) {
      return;
    }
    state.guide.expandedIds.add(eventId);
    const desc = row.querySelector('.guide-desc');
    const titleBtn = row.querySelector('.guide-title-btn');
    if (desc) {
      desc.hidden = false;
    }
    if (titleBtn) {
      titleBtn.setAttribute('aria-expanded', 'true');
      titleBtn.focus({ preventScroll: true });
    }
    row.scrollIntoView({ block: 'center', behavior: scrollBehavior() });
  }

  async function locateGuideEvent(eventId) {
    const aiItem = (state.guide.aiItems || []).find((item) => item.id === eventId);
    if (!aiItem) {
      showToast('That programme is no longer in the AI results');
      return;
    }
    const zone = guideZone();
    state.guide.query = '';
    state.guide.day = dayKeyInZone(aiItem.start, zone);
    state.guide.country = 'all';
    state.guide.channel = aiItem.channel_id;
    state.guide.genre = 'all';
    state.guide.scheduledOnly = false;
    state.guide.expandedIds = state.guide.expandedIds || new Set();
    state.guide.expandedIds.add(eventId);
    state.guide.choiceEventId = null;
    buildGuideOptions();
    syncGuideControls();
    const response = await refreshGuide(true);
    if (!response) {
      return;
    }
    let guard = 0;
    while (!findGuideRow(eventId) && state.guide.hasMore && guard < 20) {
      guard += 1;
      const token = guideToken;
      const more = await T.loadMoreGuide();
      if (!more || token !== guideToken) {
        break;
      }
      renderGuideList();
    }
    if (!findGuideRow(eventId)) {
      showToast('That programme is no longer upcoming');
      return;
    }
    focusGuideEvent(eventId);
  }

  function toggleGuideDesc(eventId, button) {
    const panel = document.getElementById('guide-desc-' + domId(eventId));
    if (!panel) {
      return;
    }
    const expanded = state.guide.expandedIds.has(eventId);
    if (expanded) {
      state.guide.expandedIds.delete(eventId);
    } else {
      state.guide.expandedIds.add(eventId);
    }
    button.setAttribute('aria-expanded', String(!expanded));
    panel.hidden = expanded;
  }

  /* ---------- Recording Activity ---------- */

  function isActiveJob(job) {
    return ACTIVE_STAGES.has(job.stage);
  }

  function canStopJob(job) {
    return Boolean(job.can_stop) && (job.stage === 'recording' || job.stage === 'encoding');
  }

  function activityTime(epochSeconds) {
    return T.formatDateTime(epochSeconds);
  }

  function jobStatusClass(stage) {
    return stage === 'ready' ? 'finished' : stage;
  }

  function jobMetaText(job) {
    const parts = [];
    if (job.kind !== 'dedupe') {
      parts.push(job.channel_name || 'Unknown channel');
      if (job.stage === 'encoding' && job.encoder) {
        parts.push(job.encoder);
      }
    }
    const start = job.started || job.broadcast_start || job.updated_at;
    const outcome = job.outcome || job.updated_at;
    if (isActiveJob(job)) {
      if (start) {
        parts.push('Started ' + activityTime(start));
      }
    } else if (job.stage === 'failed') {
      parts.push('Failed ' + activityTime(outcome));
    } else {
      parts.push('Finished ' + activityTime(outcome));
    }
    if (job.kind === 'dedupe' && !isActiveJob(job)) {
      parts.push((job.deleted || []).length + ' deleted');
      if (job.skipped) {
        parts.push(job.skipped + ' skipped');
      }
    }
    return parts.join(' · ');
  }

  function jobStatusHtml(job) {
    const label = STAGE_LABELS[job.stage] || job.label || job.status || job.stage || 'Unknown';
    return '<span class="job-status job-status--' + escapeHtml(jobStatusClass(job.stage)) + '">'
      + '<span class="job-status-dot" aria-hidden="true"></span>'
      + escapeHtml(label) + '</span>';
  }

  function stopConfirmHtml(job) {
    const finish = job.stage === 'recording'
      ? '<button class="btn btn-primary btn-small" type="button" data-action="activity-finish-confirm" data-id="'
        + escapeHtml(job.id) + '">Stop &amp; encode</button>'
      : '';
    const message = job.stage === 'recording'
      ? 'Stop recording early? Stop &amp; encode keeps the recorded part for verification and encoding; Stop job discards it and marks the job Failed.'
      : 'Stop encoding? The job will be marked Failed.';
    return '<div class="confirm-box activity-confirm">'
      + '<p>' + message + '</p>'
      + '<div class="confirm-actions">' + finish
      + '<button class="btn btn-danger btn-small" type="button" data-action="activity-stop-confirm" data-id="'
      + escapeHtml(job.id) + '">Stop job</button>'
      + '<button class="btn btn-secondary btn-small" type="button" data-action="activity-stop-cancel" data-id="'
      + escapeHtml(job.id) + '">Keep running</button>'
      + '</div></div>';
  }

  function activityProgressMode(job) {
    if (job.kind === 'dedupe') {
      if (job.stage === 'fingerprinting') {
        return 'determinate';
      }
      if (job.stage === 'comparing') {
        return 'indeterminate';
      }
      return '';
    }
    if (job.stage === 'verifying' || job.stage === 'enriching') {
      return 'indeterminate';
    }
    return canStopJob(job) ? 'determinate' : '';
  }

  function activityIndeterminateLabel(job) {
    if (job.kind === 'dedupe') {
      return 'Comparing duplicates';
    }
    return job.stage === 'verifying' ? 'Verifying' : 'Finalizing';
  }

  function activityIndeterminateValue(job) {
    if (job.kind === 'dedupe') {
      return 'Searching';
    }
    return job.stage === 'verifying' ? 'Checking' : 'Saving';
  }

  function activityProgressText(job, percent) {
    if (job.kind === 'dedupe' && job.stage === 'fingerprinting' && Number(job.total) > 0) {
      return (Number(job.processed) || 0) + '/' + Number(job.total);
    }
    return percent + '%';
  }

  function resolutionText(width, height) {
    if (!width || !height) {
      return 'unknown';
    }
    return width + 'x' + height;
  }

  function activityDeletedHtml(job) {
    const deleted = Array.isArray(job.deleted) ? job.deleted : [];
    if (job.kind !== 'dedupe' || deleted.length === 0) {
      return '';
    }
    const rows = deleted.map((entry) => {
      const title = escapeHtml(entry.title || entry.media_id || '');
      const resolution = escapeHtml(resolutionText(entry.width, entry.height));
      return '<li>' + title + ' ' + resolution + '</li>';
    }).join('');
    return '<div class="activity-deleted"><p class="activity-deleted-title">Deleted duplicates</p>'
      + '<ul>' + rows + '</ul></div>';
  }

  function activityProgressHtml(job) {
    const mode = activityProgressMode(job);
    if (!mode) {
      return '';
    }
    if (mode === 'indeterminate') {
      const label = activityIndeterminateLabel(job);
      const value = activityIndeterminateValue(job);
      return '<div class="activity-progress">'
        + '<div class="activity-track is-indeterminate" role="progressbar" aria-label="' + escapeHtml(label)
        + ' ' + escapeHtml(job.title) + '"><span class="activity-fill"></span></div>'
        + '<span class="activity-value">' + value + '</span>'
        + '</div>';
    }
    const progress = clamp(Number(job.progress) || 0, 0, PERCENT_MAX);
    const percent = Math.round(progress);
    const confirming = canStopJob(job) && state.activity.confirmStopId === job.id;
    const stopButton = !canStopJob(job) || confirming
      ? ''
      : '<button class="btn btn-secondary btn-small activity-stop" type="button" data-action="activity-stop-ask" data-id="'
        + escapeHtml(job.id) + '">Stop</button>';
    const row = '<div class="activity-progress">'
      + '<div class="activity-track" role="progressbar" aria-label="' + escapeHtml(STAGE_LABELS[job.stage] || 'Active')
      + ' progress for ' + escapeHtml(job.title) + '" aria-valuemin="0" aria-valuemax="' + PERCENT_MAX
      + '" aria-valuenow="' + percent + '">'
      + '<span class="activity-fill" data-job-fill="' + escapeHtml(job.id) + '" style="width:' + progress + '%"></span>'
      + '</div>'
      + '<span class="activity-value" data-job-value="' + escapeHtml(job.id) + '">'
      + escapeHtml(activityProgressText(job, percent)) + '</span>'
      + stopButton
      + '</div>';
    return row + (confirming ? stopConfirmHtml(job) : '');
  }

  function activityJobHtml(job) {
    const logo = job.channel_logo_url
      ? '<img class="activity-logo" src="' + escapeHtml(job.channel_logo_url) + '" alt="" loading="lazy">'
      : '';
    const error = job.stage === 'failed' && job.error
      ? '<p class="activity-error"><svg class="icon" aria-hidden="true"><use href="#icon-info"></use></svg>'
        + '<span>' + escapeHtml(job.error) + '</span></p>'
      : '';
    return '<article class="activity-item' + (isActiveJob(job) ? ' is-active' : '')
      + '" data-job-id="' + escapeHtml(job.id) + '">'
      + '<div class="activity-head"><div class="activity-ident">' + logo
      + '<div class="activity-text"><h2 class="activity-title">' + escapeHtml(job.title) + '</h2>'
      + '<p class="activity-meta">' + escapeHtml(jobMetaText(job)) + '</p></div></div>'
      + jobStatusHtml(job) + '</div>'
      + activityProgressHtml(job)
      + error
      + activityDeletedHtml(job)
      + '</article>';
  }

  function activityElement(html) {
    const template = document.createElement('template');
    template.innerHTML = html;
    return template.content.firstElementChild;
  }

  function updateActivityProgress(node, job) {
    const mode = activityProgressMode(job);
    const current = node.querySelector('.activity-progress');
    if (!mode) {
      if (current) {
        current.remove();
      }
      return;
    }
    const indeterminate = mode === 'indeterminate';
    const currentMode = current && current.querySelector('.activity-track').classList.contains('is-indeterminate');
    if (!current || Boolean(currentMode) !== indeterminate) {
      const fresh = activityElement(activityProgressHtml(job));
      if (current) {
        node.replaceChild(fresh, current);
      } else {
        node.insertBefore(fresh, node.querySelector('.activity-confirm, .activity-error, .activity-deleted'));
      }
      return;
    }
    const track = current.querySelector('.activity-track');
    const progressValue = clamp(Number(job.progress) || 0, 0, PERCENT_MAX);
    const percent = Math.round(progressValue);
    const label = indeterminate
      ? activityIndeterminateLabel(job)
      : (STAGE_LABELS[job.stage] || 'Active');
    const aria = indeterminate
      ? label + ' ' + (job.title || '')
      : label + ' progress for ' + (job.title || '');
    if (track.getAttribute('aria-label') !== aria) {
      track.setAttribute('aria-label', aria);
    }
    const value = current.querySelector('.activity-value');
    if (indeterminate) {
      const text = activityIndeterminateValue(job);
      if (value.textContent !== text) {
        value.textContent = text;
      }
      return;
    }
    if (track.getAttribute('aria-valuenow') !== String(percent)) {
      track.setAttribute('aria-valuenow', String(percent));
    }
    const fill = current.querySelector('.activity-fill');
    const width = progressValue + '%';
    if (fill.style.width !== width) {
      fill.style.width = width;
    }
    const text = activityProgressText(job, percent);
    if (value.textContent !== text) {
      value.textContent = text;
    }
    if (!canStopJob(job)) {
      return;
    }
    const confirming = state.activity.confirmStopId === job.id;
    const stopButton = current.querySelector('.activity-stop');
    if (confirming) {
      if (stopButton) {
        stopButton.remove();
      }
    } else if (!stopButton) {
      current.appendChild(activityElement(
        '<button class="btn btn-secondary btn-small activity-stop" type="button"'
        + ' data-action="activity-stop-ask" data-id="' + escapeHtml(job.id) + '">Stop</button>'
      ));
    }
  }

  function updateActivityDeleted(node, job) {
    const current = node.querySelector('.activity-deleted');
    const html = activityDeletedHtml(job);
    if (!html) {
      if (current) {
        current.remove();
      }
      return;
    }
    const fresh = activityElement(html);
    if (current && current.innerHTML === fresh.innerHTML) {
      return;
    }
    if (current) {
      node.replaceChild(fresh, current);
    } else {
      node.appendChild(fresh);
    }
  }

  function updateActivityNode(node, job) {
    node.className = 'activity-item' + (isActiveJob(job) ? ' is-active' : '');
    const ident = node.querySelector('.activity-ident');
    const logoUrl = job.channel_logo_url || '';
    let logo = ident.querySelector('.activity-logo');
    if (!logoUrl) {
      if (logo) {
        logo.remove();
      }
    } else {
      if (!logo) {
        logo = document.createElement('img');
        logo.className = 'activity-logo';
        logo.alt = '';
        logo.loading = 'lazy';
        ident.insertBefore(logo, ident.firstChild);
      }
      if (logo.getAttribute('src') !== logoUrl) {
        logo.setAttribute('src', logoUrl);
      }
    }
    const title = node.querySelector('.activity-title');
    if (title.textContent !== (job.title || '')) {
      title.textContent = job.title || '';
    }
    const meta = node.querySelector('.activity-meta');
    const metaText = jobMetaText(job);
    if (meta.textContent !== metaText) {
      meta.textContent = metaText;
    }
    const status = node.querySelector('.job-status');
    const statusClass = 'job-status job-status--' + jobStatusClass(job.stage);
    if (status.className !== statusClass) {
      status.className = statusClass;
    }
    const statusLabel = STAGE_LABELS[job.stage] || job.label || job.status || job.stage || 'Unknown';
    const statusText = status.lastChild;
    if (statusText && statusText.nodeType === 3 && statusText.nodeValue !== statusLabel) {
      statusText.nodeValue = statusLabel;
    }
    updateActivityProgress(node, job);
    const confirming = canStopJob(job) && state.activity.confirmStopId === job.id;
    const currentConfirm = node.querySelector('.activity-confirm');
    if (!confirming) {
      if (currentConfirm) {
        currentConfirm.remove();
      }
    } else if (!currentConfirm || currentConfirm.dataset.stage !== job.stage) {
      const fresh = activityElement(stopConfirmHtml(job));
      fresh.dataset.stage = job.stage;
      if (currentConfirm) {
        node.replaceChild(fresh, currentConfirm);
      } else {
        node.insertBefore(fresh, node.querySelector('.activity-error, .activity-deleted'));
      }
    }
    const errorText = job.stage === 'failed' && job.error ? String(job.error) : '';
    let error = node.querySelector('.activity-error');
    if (!errorText) {
      if (error) {
        error.remove();
      }
    } else if (!error) {
      error = activityElement(
        '<p class="activity-error"><svg class="icon" aria-hidden="true"><use href="#icon-info"></use></svg><span></span></p>'
      );
      error.querySelector('span').textContent = errorText;
      node.insertBefore(error, node.querySelector('.activity-deleted'));
    } else {
      const span = error.querySelector('span');
      if (span.textContent !== errorText) {
        span.textContent = errorText;
      }
    }
    updateActivityDeleted(node, job);
  }

  function activitySummaryText() {
    const counts = state.activity.counts || {};
    const jobs = state.activity.jobs || [];
    const active = Number(counts.active != null ? counts.active : jobs.filter(isActiveJob).length);
    const finished = Number(counts.finished != null ? counts.finished : jobs.filter((job) => job.stage === 'ready').length);
    const failed = Number(counts.failed != null ? counts.failed : jobs.filter((job) => job.stage === 'failed').length);
    return active + ' active · ' + finished + ' finished · ' + failed + ' failed';
  }

  function focusedActivitySelector() {
    const active = document.activeElement;
    if (!active || !els.activityList.contains(active) || !active.dataset.action) {
      return null;
    }
    return '[data-action="' + active.dataset.action + '"][data-id="' + active.dataset.id + '"]';
  }

  function renderActivity() {
    const jobs = state.activity.jobs || [];
    const focusSelector = focusedActivitySelector();
    if (!state.activity.loaded && jobs.length === 0) {
      els.activityList.hidden = true;
      els.activityList.innerHTML = '';
      els.activityEmpty.hidden = true;
      els.activitySummary.textContent = 'Loading activity…';
      return;
    }
    if (state.activity.error && jobs.length === 0) {
      els.activityList.hidden = true;
      els.activityList.innerHTML = '';
      els.activityEmpty.hidden = true;
      els.activitySummary.textContent = 'Activity unavailable: ' + state.activity.error;
      return;
    }
    els.activityList.hidden = jobs.length === 0;
    if (jobs.length === 0) {
      els.activityList.innerHTML = '';
    } else {
      const existing = new Map();
      Array.from(els.activityList.children).forEach((child) => {
        const id = child.dataset.jobId;
        if (id) {
          existing.set(id, child);
        } else {
          child.remove();
        }
      });
      const wanted = new Set(jobs.map((job) => job.id));
      existing.forEach((node, id) => {
        if (!wanted.has(id)) {
          node.remove();
          existing.delete(id);
        }
      });
      jobs.forEach((job, index) => {
        let node = existing.get(job.id);
        if (!node) {
          node = activityElement(activityJobHtml(job));
          existing.set(job.id, node);
        }
        updateActivityNode(node, job);
        const current = els.activityList.children[index];
        if (current !== node) {
          els.activityList.insertBefore(node, current || null);
        }
      });
    }
    els.activityEmpty.hidden = jobs.length > 0;
    const summary = activitySummaryText();
    if (els.activitySummary.textContent !== summary) {
      els.activitySummary.textContent = summary;
    }
    if (focusSelector) {
      const target = els.activityList.querySelector(focusSelector);
      if (target) {
        target.focus({ preventScroll: true });
      }
    }
  }

  function stopActivityPolling() {
    if (activityTimer === null) {
      return;
    }
    window.clearInterval(activityTimer);
    activityTimer = null;
  }

  function updateActivityPolling() {
    if (state.view !== VIEW.ACTIVITY) {
      stopActivityPolling();
      return;
    }
    if (activityTimer === null) {
      activityTimer = window.setInterval(() => {
        if (!document.hidden) {
          refreshActivity(true);
        }
      }, ACTIVITY_POLL_MS);
    }
  }

  async function refreshActivity(silent) {
    if (activityLoading) {
      return;
    }
    activityLoading = true;
    try {
      const data = await api.activity();
      state.activity.jobs = data.jobs || [];
      state.activity.counts = data.counts || data.summary || { active: 0, finished: 0, failed: 0 };
      state.activity.loaded = true;
      state.activity.error = '';
      if (state.activity.confirmStopId && !state.activity.jobs.some((job) => {
        return job.id === state.activity.confirmStopId && canStopJob(job);
      })) {
        state.activity.confirmStopId = null;
      }
      if (state.view === VIEW.ACTIVITY) {
        renderActivity();
      }
    } catch (error) {
      state.activity.loaded = true;
      state.activity.error = error.message || 'Cannot reach the Tivu server';
      if (!silent && state.view === VIEW.ACTIVITY) {
        renderActivity();
      }
    } finally {
      activityLoading = false;
    }
  }

  function openActivity() {
    renderActivity();
    navigate(VIEW.ACTIVITY, state.activity.scrollY);
    refreshActivity(state.activity.loaded);
  }

  async function stopActivityJob(id) {
    const job = (state.activity.jobs || []).find((candidate) => candidate.id === id);
    if (!job || !canStopJob(job)) {
      return;
    }
    const stage = job.stage;
    state.activity.confirmStopId = null;
    try {
      await api.stopJob(id);
      showToast(stage === 'recording' ? 'Recording stopped' : 'Encoding stopped');
      await refreshActivity(true);
      focusView(VIEW.ACTIVITY);
    } catch (error) {
      showToast(error.message || 'Could not stop job');
      await refreshActivity(true);
    }
  }

  async function finishActivityJob(id) {
    const job = (state.activity.jobs || []).find((candidate) => candidate.id === id);
    if (!job || job.stage !== 'recording') {
      return;
    }
    state.activity.confirmStopId = null;
    try {
      await api.finishJob(id);
      showToast('Recording finishing for encoding');
      await refreshActivity(true);
    } catch (error) {
      showToast(error.message || 'Could not finish recording');
      await refreshActivity(true);
    }
  }

  function handleActivityClick(event) {
    const actionEl = event.target.closest('[data-action]');
    if (!actionEl || !els.views[VIEW.ACTIVITY].contains(actionEl)) {
      return;
    }
    const action = actionEl.dataset.action;
    const id = actionEl.dataset.id;
    if (action === 'activity-finish-confirm') {
      finishActivityJob(id);
      return;
    }
    if (action === 'activity-stop-ask') {
      state.activity.confirmStopId = id;
      renderActivity();
      const confirm = els.activityList.querySelector('[data-action="activity-stop-confirm"][data-id="' + id + '"]');
      if (confirm) {
        confirm.focus({ preventScroll: true });
      }
      return;
    }
    if (action === 'activity-stop-cancel') {
      state.activity.confirmStopId = null;
      renderActivity();
      const ask = els.activityList.querySelector('[data-action="activity-stop-ask"][data-id="' + id + '"]');
      if (ask) {
        ask.focus({ preventScroll: true });
      }
      return;
    }
    if (action === 'activity-stop-confirm') {
      stopActivityJob(id);
    }
  }

  /* ---------- Settings ---------- */

  function settingsBackLabel(view) {
    if (view === VIEW.LIVE) {
      return 'Live TV';
    }
    if (view === VIEW.GUIDE) {
      return 'TV Guide';
    }
    if (view === VIEW.COLLECTION) {
      return state.collection.title || 'Collection';
    }
    if (view === VIEW.ACTIVITY) {
      return 'Activity';
    }
    return 'Library';
  }

  function getViewScroll(view) {
    if (view === VIEW.LIVE) {
      return liveScroll;
    }
    if (view === VIEW.LIBRARY) {
      return state.library.scrollY;
    }
    if (view === VIEW.COLLECTION) {
      return state.collection.scrollY;
    }
    if (view === VIEW.GUIDE) {
      return state.guide.scrollY;
    }
    if (view === VIEW.ACTIVITY) {
      return state.activity.scrollY;
    }
    return 0;
  }

  function storageMinGb() {
    const options = (state.settings && state.settings.options) || {};
    return Math.max(1, Number(options.storage_min_gb) || 1);
  }

  function storageMaxGb() {
    const options = (state.settings && state.settings.options) || {};
    const storage = (state.settings && state.settings.storage) || {};
    return Math.max(storageMinGb(), Number(options.storage_slider_max_gb || storage.slider_max_gb) || 100);
  }

  function makeDraft(settings) {
    const storageGb = clamp(
      Math.round(Number(settings.storage_cap_bytes) / STORAGE_GB_STEP),
      storageMinGb(),
      storageMaxGb(),
    );
    return {
      revision: settings.revision,
      countries: (settings.countries || []).slice(),
      timezone: settings.timezone || 'UTC',
      autoRecord: Boolean(settings.auto_record),
      preference: settings.query || '',
      storageGb,
      theme: settings.theme || THEME.SYSTEM,
      aiProvider: settings.ai_provider || 'openai-compatible',
      aiModel: settings.ai_model || '',
      aiEndpoint: settings.ai_endpoint || '',
      startPaddingMinutes: Number(settings.start_padding_seconds != null ? settings.start_padding_seconds : 120) / 60,
      endPaddingMinutes: Number(settings.end_padding_seconds != null ? settings.end_padding_seconds : 120) / 60,
      maxParallel: Number(settings.max_parallel != null ? settings.max_parallel : 4),
      aiKeySet: Boolean(settings.ai_api_key_set),
      confirmStorage: false,
    };
  }

  function buildTimezoneOptions() {
    const settings = state.settings || {};
    const options = settings.options || {};
    const systemZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
    const zones = (options.timezones || []).slice();
    if (!zones.includes(systemZone)) {
      zones.push(systemZone);
    }
    if (draft && draft.timezone && !zones.includes(draft.timezone)) {
      zones.push(draft.timezone);
    }
    zones.sort((a, b) => a.localeCompare(b));
    els.timezone.innerHTML = zones.map((zone) => {
      const label = zone === systemZone ? zone + ' — System' : zone;
      return '<option value="' + escapeHtml(zone) + '">' + escapeHtml(label) + '</option>';
    }).join('');
  }

  function ensureSelectOption(select, value, label) {
    if (!value) {
      return;
    }
    const exists = Array.from(select.options).some((option) => option.value === value);
    if (!exists) {
      const option = document.createElement('option');
      option.value = value;
      option.textContent = label || value;
      select.appendChild(option);
    }
  }

  function sourceStatusItem(source) {
    if (!source) {
      return { tone: 'idle', value: 'Not loaded' };
    }
    if (source.error && !source.last_success) {
      return { tone: 'error', value: source.error };
    }
    if (source.last_success) {
      const suffix = source.error ? ' · retrying' : '';
      return { tone: source.error ? 'idle' : 'ok', value: 'Updated ' + T.formatDateTime(source.last_success) + suffix };
    }
    return { tone: 'idle', value: source.last_attempt ? 'Refreshing…' : 'Not loaded' };
  }

  function buildServiceStatus() {
    const status = state.status;
    renderVersion();
    if (!status) {
      els.serviceStatus.innerHTML = '<li><span class="status-label">Service</span>'
        + '<span class="status-value"><span class="status-dot idle" aria-hidden="true"></span>Loading…</span></li>';
      return;
    }
    const sources = status.sources || [];
    const channelsSource = sources.find((source) => source.name === 'channels');
    const epgSource = sources.find((source) => source.name === 'epg');
    const channelsState = sourceStatusItem(channelsSource);
    const epgState = sourceStatusItem(epgSource);
    const guide = status.guide || {};
    let guideValue = guide.last_success ? 'Updated ' + T.formatDateTime(guide.last_success) : 'Not loaded';
    if (guide.refresh_pending) {
      guideValue += ' · refresh pending';
    } else if (guide.error) {
      guideValue += ' · ' + guide.error;
    }
    const ai = status.ai || {};
    let aiStatus = 'Automatic curation off';
    let aiTone = 'idle';
    if (ai.curation_state === 'running') {
      aiStatus = 'Selecting programmes…';
      aiTone = 'busy';
    } else if (ai.curation_state === 'error') {
      aiStatus = ai.curation_error || 'AI provider error';
      aiTone = 'error';
    } else if (ai.curation_state === 'no_preference') {
      aiStatus = 'Enter a persistent preference';
    } else if (ai.curation_state === 'success') {
      aiStatus = 'Last curation ' + T.formatDateTime(ai.curation_last_success);
      aiTone = 'ok';
    } else if (ai.curation_state === 'waiting') {
      aiStatus = 'Waiting for guide';
    }
    const queue = status.queue || {};
    const active = Number(queue.active || 0);
    const scheduled = Number(queue.scheduled || 0);
    const encoding = Number(queue.encoding || 0);
    const encoderLabel = ENCODER_LABELS[status.encoder] || String(status.encoder || '').toUpperCase() || 'Unknown';
    const outputFormat = status.output_format || 'H.264 / AAC / MP4';
    const items = [
      {
        label: 'IPTV-org channels',
        tone: channelsState.tone,
        value: channelsState.value,
      },
      {
        label: 'Guide freshness',
        tone: epgState.tone === 'error' ? 'error' : (epgSource && epgSource.last_success && !guide.refresh_pending ? 'ok' : 'idle'),
        value: guideValue,
      },
      {
        label: 'Automatic curation',
        tone: aiTone,
        value: aiStatus,
      },
      {
        label: 'Recording queue',
        tone: active > 0 || scheduled > 0 ? 'ok' : 'idle',
        value: plural(active, 'active job', 'active jobs') + ' · ' + scheduled + ' scheduled',
      },
      {
        label: 'Encoder',
        tone: encoding > 0 ? 'ok' : 'idle',
        value: encoderLabel + ' · ' + outputFormat + ' · ' + plural(encoding, 'job encoding', 'jobs encoding'),
      },
    ];
    if (status.storage && status.storage.suspended_reason) {
      items.push({ label: 'Storage', tone: 'error', value: status.storage.suspended_reason });
    }
    els.serviceStatus.innerHTML = items.map((item) => {
      const dotClass = 'status-dot' + (item.tone && item.tone !== 'ok' ? ' ' + item.tone : '');
      return '<li><span class="status-label">' + escapeHtml(item.label) + '</span>'
        + '<span class="status-value"><span class="' + dotClass + '" aria-hidden="true"></span>'
        + escapeHtml(item.value) + '</span></li>';
    }).join('');
  }

  function buildCountryOptions() {
    const settings = state.settings || {};
    const options = settings.options || {};
    const countries = options.countries || [];
    els.countryOptions.innerHTML = countries.map((country) => {
      const code = escapeHtml(country.code);
      const name = escapeHtml(country.name);
      const id = 'country-opt-' + code;
      return '<li class="country-option" data-country-item="' + code + '">'
        + '<label for="' + id + '"><input id="' + id + '" type="checkbox" value="' + code
        + '" data-country-option><span>' + name + '</span>'
        + '<span class="country-code">' + code + '</span></label></li>';
    }).join('');
  }

  function allCountryCodes() {
    const settings = state.settings || {};
    return ((settings.options && settings.options.countries) || []).map((country) => country.code);
  }

  function renderCountryChips() {
    els.countryChips.innerHTML = draft.countries.map((code) => {
      const name = escapeHtml(countryName(code));
      return '<span class="chip">' + name
        + '<button type="button" data-action="country-remove" data-code="' + escapeHtml(code)
        + '" aria-label="Remove ' + name + '">'
        + '<svg class="icon" aria-hidden="true"><use href="#icon-close"></use></svg></button></span>';
    }).join('');
  }

  function syncCountryOptions() {
    const query = normalizeText(draftCountrySearch).trim();
    let visible = 0;
    els.countryOptions.querySelectorAll('.country-option').forEach((item) => {
      const code = item.dataset.countryItem;
      const haystack = normalizeText(countryName(code) + ' ' + code);
      const match = query === '' || haystack.includes(query);
      item.hidden = !match;
      if (match) {
        visible += 1;
      }
      const checkbox = item.querySelector('input[type="checkbox"]');
      if (checkbox) {
        checkbox.checked = draft.countries.includes(code);
      }
    });
    els.countryEmpty.hidden = visible > 0;
  }

  function toggleCountry(code, checked) {
    const selected = new Set(draft.countries);
    if (checked) {
      selected.add(code);
    } else {
      selected.delete(code);
    }
    draft.countries = allCountryCodes().filter((item) => selected.has(item));
    renderCountryChips();
    syncCountryOptions();
    clearSavedNote();
  }

  function renderUsage(limitGb) {
    const storage = (state.settings && state.settings.storage) || {};
    const usedBytes = Number(storage.used_bytes || 0);
    const usedGb = usedBytes / STORAGE_GB_STEP;
    const limitBytes = limitGb * STORAGE_GB_STEP;
    const ratio = limitGb > 0 ? clamp(usedGb / limitGb, 0, 1) : 0;
    const percent = limitGb > 0 ? Math.round((usedGb / limitGb) * 100) : 100;
    const over = limitGb > 0 && limitBytes < usedBytes;
    const block = els.usageTrack.closest('.usage-block');

    els.usageSummary.textContent = formatGb(usedBytes) + ' GB used of ' + formatGb(limitBytes) + ' GB limit';
    els.usagePercent.textContent = percent + '%';
    els.usageTrack.setAttribute('aria-valuemin', '0');
    els.usageTrack.setAttribute('aria-valuemax', String(limitGb));
    els.usageTrack.setAttribute('aria-valuenow', String(Math.min(usedGb, limitGb)));
    els.usageTrack.setAttribute('aria-valuetext', formatGb(usedBytes) + ' GB used of ' + formatGb(limitBytes) + ' GB limit');
    els.usageFill.style.width = (ratio * 100).toFixed(1) + '%';
    if (block) {
      block.classList.toggle('is-over', over);
    }
    els.storageWarning.hidden = !over;
    if (!over) {
      els.storageWarning.textContent = '';
      return;
    }
    els.storageWarning.textContent = 'This limit is ' + formatGb(usedBytes - limitBytes)
      + ' GB below the ' + formatGb(usedBytes) + ' GB already used. Saving requires confirmation; '
      + 'rolling storage will remove eligible recordings when retention runs.';
  }

  function setStorage(value) {
    const limit = clamp(Math.round(Number(value) || storageMinGb()), storageMinGb(), storageMaxGb());
    draft.storageGb = limit;
    draft.confirmStorage = false;
    els.storageReductionConfirm.hidden = true;
    els.storageSlider.min = String(storageMinGb());
    els.storageSlider.max = String(storageMaxGb());
    els.storageSlider.value = String(limit);
    els.storageInput.min = String(storageMinGb());
    els.storageInput.max = String(storageMaxGb());
    els.storageInput.value = String(limit);
    renderUsage(limit);
    return limit;
  }

  function credentialHelp(el, saved, description) {
    if (saved) {
      el.textContent = 'Saved on the server and never returned to the browser. Leave blank to keep the current credential.';
      el.classList.add('field-note-ok');
    } else {
      el.textContent = description;
      el.classList.remove('field-note-ok');
    }
  }

  function renderSettings() {
    if (!draft || !state.settings) {
      return;
    }
    els.settingsBackLabel.textContent = settingsBackLabel(state.settingsReturnView);
    buildTimezoneOptions();
    els.timezone.value = draft.timezone;
    els.countrySearch.value = draftCountrySearch;
    renderCountryChips();
    syncCountryOptions();
    els.autoRecord.checked = draft.autoRecord;
    els.preference.maxLength = MAX_QUERY_LENGTH;
    els.preference.value = draft.preference;
    setStorage(draft.storageGb);

    const themeRadio = els.settingsForm.querySelector('input[name="theme"][value="' + draft.theme + '"]');
    if (themeRadio) {
      themeRadio.checked = true;
    }

    ensureSelectOption(els.aiProvider, draft.aiProvider, draft.aiProvider);
    els.aiProvider.value = draft.aiProvider;
    els.aiModel.value = draft.aiModel;
    els.aiEndpoint.value = draft.aiEndpoint;
    els.aiCredential.value = '';
    els.aiCredential.placeholder = draft.aiKeySet ? 'Saved — leave blank to keep' : 'API key';
    credentialHelp(
      els.aiCredentialHelp, draft.aiKeySet,
      'Stored securely on the server and never returned to the browser. Leave blank to keep the current key.',
    );
    els.startPadding.value = String(Math.round(draft.startPaddingMinutes * 10) / 10);
    els.endPadding.value = String(Math.round(draft.endPaddingMinutes * 10) / 10);
    els.simultaneousLimit.value = String(draft.maxParallel);
    const paddingMax = ((state.settings.options && state.settings.options.padding_max_seconds) || 3600) / 60;
    els.startPadding.max = String(paddingMax);
    els.endPadding.max = String(paddingMax);
    const parallelMax = (state.settings.options && state.settings.options.max_parallel_limit) || 16;
    els.simultaneousLimit.max = String(parallelMax);
    buildServiceStatus();
  }

  async function openSettings() {
    if (state.view === VIEW.SETTINGS) {
      window.scrollTo({ top: 0, behavior: scrollBehavior() });
      return;
    }
    const revision = ++navigationRevision;
    let settings = state.settings;
    let status = state.status;
    try {
      const results = await Promise.all([api.settings(), api.status()]);
      settings = results[0];
      status = results[1];
      state.settings = settings;
      state.status = status;
      T.rebuildLookups();
    } catch (error) {
      if (!settings) {
        showToast(error.message || 'Cannot load settings');
        return;
      }
      showToast('Showing last loaded settings; could not refresh from server');
    }
    if (revision !== navigationRevision) {
      return;
    }
    if (state.view === VIEW.PLAYER) {
      state.settingsReturnView = state.player.originView === VIEW.COLLECTION && state.collection.title
        ? VIEW.COLLECTION
        : VIEW.LIBRARY;
    } else {
      state.settingsReturnView = state.view;
    }
    draft = makeDraft(state.settings);
    draftCountrySearch = '';
    els.countrySearch.value = '';
    els.settingsSaved.textContent = '';
    els.storageReductionConfirm.hidden = true;
    buildCountryOptions();
    renderSettings();
    navigate(VIEW.SETTINGS, 0);
  }

  function clearSavedNote() {
    if (els.settingsSaved.textContent !== '') {
      els.settingsSaved.textContent = '';
    }
  }

  function cancelSettingsDraftTheme() {
    if (draft && state.settings && draft.theme !== state.settings.theme) {
      applyTheme(state.settings.theme, true);
    }
  }

  function backFromSettings() {
    const target = state.settingsReturnView || VIEW.LIBRARY;
    cancelSettingsDraftTheme();
    draft = null;
    els.storageReductionConfirm.hidden = true;
    if (target === VIEW.GUIDE) {
      buildGuideOptions();
      syncGuideControls();
      renderGuideList();
    } else if (target === VIEW.ACTIVITY) {
      renderActivity();
      refreshActivity(true);
    } else if (target === VIEW.LIBRARY) {
      refreshLibraryViews();
    } else if (target === VIEW.COLLECTION) {
      renderCollection();
    } else if (target === VIEW.LIVE) {
      refreshLive();
    }
    navigate(target, getViewScroll(target));
  }

  function hideStorageConfirm() {
    draft.confirmStorage = false;
    els.storageReductionConfirm.hidden = true;
  }

  function changeStorageFromSlider() {
    setStorage(els.storageSlider.value);
    clearSavedNote();
  }

  function changeStorageFromInput() {
    const raw = els.storageInput.value;
    if (raw === '') {
      return;
    }
    const parsed = Number(raw);
    if (!Number.isFinite(parsed)) {
      return;
    }
    const limit = clamp(Math.round(parsed), storageMinGb(), storageMaxGb());
    draft.storageGb = limit;
    hideStorageConfirm();
    els.storageSlider.value = String(limit);
    renderUsage(limit);
    clearSavedNote();
  }

  function normalizeStorageInput() {
    setStorage(els.storageInput.value);
    clearSavedNote();
  }

  function handleSettingsChange(event) {
    const target = event.target;
    if (target.name === 'theme' && target.checked) {
      draft.theme = target.value;
      applyTheme(draft.theme, false);
      clearSavedNote();
      return;
    }
    if (target !== els.storageInput) {
      clearSavedNote();
    }
  }

  function settingsFail(message, field) {
    els.settingsSaved.textContent = message;
    if (field) {
      field.focus({ preventScroll: true });
    }
    showToast(message);
    return null;
  }

  function readSettingsPayload(confirmReduction) {
    const options = (state.settings && state.settings.options) || {};
    const paddingMaxMinutes = ((options.padding_max_seconds || 3600) / 60);
    const parallelMax = Number(options.max_parallel_limit || 16);
    const startMinutes = Number(els.startPadding.value);
    if (!Number.isFinite(startMinutes) || startMinutes < 0 || startMinutes > paddingMaxMinutes) {
      return settingsFail('Start padding must be from 0 to ' + paddingMaxMinutes + ' minutes.', els.startPadding);
    }
    const endMinutes = Number(els.endPadding.value);
    if (!Number.isFinite(endMinutes) || endMinutes < 0 || endMinutes > paddingMaxMinutes) {
      return settingsFail('End padding must be from 0 to ' + paddingMaxMinutes + ' minutes.', els.endPadding);
    }
    const maxParallel = Number(els.simultaneousLimit.value);
    if (!Number.isInteger(maxParallel) || maxParallel < 1 || maxParallel > parallelMax) {
      return settingsFail('Simultaneous recordings must be a whole number from 1 to ' + parallelMax + '.', els.simultaneousLimit);
    }
    const model = els.aiModel.value.trim();
    if (model.length > 120) {
      return settingsFail('AI model name is too long.', els.aiModel);
    }
    const endpoint = els.aiEndpoint.value.trim();
    if (endpoint && !/^https?:\/\//i.test(endpoint)) {
      return settingsFail('AI endpoint must start with http:// or https://.', els.aiEndpoint);
    }
    const aiKey = els.aiCredential.value.trim();
    if (aiKey.length > 2000) {
      return settingsFail('Credential value is too long.', els.aiCredential);
    }
    const provider = els.aiProvider.value;
    const query = els.preference.value.slice(0, MAX_QUERY_LENGTH).trim();
    if (els.autoRecord.checked) {
      if (!query) {
        return settingsFail('Enter a persistent preference to record automatically.', els.preference);
      }
      if (!model) {
        return settingsFail('AI model is required to record automatically.', els.aiModel);
      }
      const effectiveEndpoint = (endpoint || DEFAULT_AI_ENDPOINTS[provider] || '').replace(/\/+$/, '');
      if (!effectiveEndpoint) {
        return settingsFail('AI endpoint is required for this provider.', els.aiEndpoint);
      }
      if (AI_KEY_ENDPOINTS.has(effectiveEndpoint) && !draft.aiKeySet && !aiKey) {
        return settingsFail('AI credential is required for this provider.', els.aiCredential);
      }
    }
    const themeInput = els.settingsForm.querySelector('input[name="theme"]:checked');
    const payload = {
      revision: Number(state.settings.revision),
      countries: draft.countries.slice(),
      timezone: els.timezone.value,
      auto_record: els.autoRecord.checked,
      query,
      storage_cap_bytes: Math.round(draft.storageGb * STORAGE_GB_STEP),
      start_padding_seconds: Math.round(startMinutes * 60),
      end_padding_seconds: Math.round(endMinutes * 60),
      max_parallel: maxParallel,
      theme: themeInput ? themeInput.value : draft.theme,
      ai_provider: provider,
      ai_model: model,
      ai_endpoint: endpoint,
    };
    if (aiKey) {
      payload.ai_api_key = aiKey;
    }
    if (confirmReduction) {
      payload.confirm_storage_reduction = true;
    }
    return payload;
  }

  function refreshAfterSettingsSave() {
    Promise.allSettled([
      T.loadHome(),
      T.loadChannels(),
      T.loadStatus().then(() => buildServiceStatus()),
    ]).then(() => {
      if (state.view === VIEW.LIBRARY) {
        refreshLibraryViews();
      }
    });
  }

  async function saveSettings(confirmReduction) {
    if (settingsBusy || !draft || !state.settings) {
      return;
    }
    const payload = readSettingsPayload(Boolean(confirmReduction));
    if (!payload) {
      return;
    }
    const used = Number((state.settings.storage && state.settings.storage.used_bytes) || 0);
    if (payload.storage_cap_bytes < state.settings.storage_cap_bytes
        && payload.storage_cap_bytes < used && !confirmReduction) {
      draft.confirmStorage = true;
      els.storageReductionConfirm.hidden = false;
      els.settingsSaved.textContent = 'Confirm lowering the storage limit below current usage to save.';
      els.storageReductionConfirmBtn.focus({ preventScroll: true });
      return;
    }
    els.storageReductionConfirm.hidden = true;
    settingsBusy = true;
    const submitButton = els.settingsForm.querySelector('button[type="submit"]');
    if (submitButton) {
      submitButton.disabled = true;
    }
    try {
      const updated = await api.saveSettings(payload);
      state.settings = updated;
      T.rebuildLookups();
      draft = makeDraft(updated);
      draftCountrySearch = '';
      els.countrySearch.value = '';
      applyTheme(updated.theme, true);
      buildCountryOptions();
      renderSettings();
      els.settingsSaved.textContent = 'Settings saved.';
      showToast('Settings saved');
      refreshAfterSettingsSave();
    } catch (error) {
      if (error.status === 409) {
        try {
          const latest = await api.settings();
          state.settings = latest;
          T.rebuildLookups();
          draft = makeDraft(latest);
          draftCountrySearch = '';
          els.countrySearch.value = '';
          applyTheme(latest.theme, true);
          buildCountryOptions();
          renderSettings();
          els.settingsSaved.textContent = 'Settings changed on the server. Latest settings loaded; review and save again.';
          showToast('Settings changed elsewhere; latest settings loaded');
        } catch (inner) {
          els.settingsSaved.textContent = error.message || 'Settings changed; reload before saving.';
          showToast(error.message || 'Settings changed; reload before saving.');
        }
      } else {
        els.settingsSaved.textContent = error.message || 'Could not save settings';
        showToast(error.message || 'Could not save settings');
      }
    } finally {
      settingsBusy = false;
      if (submitButton) {
        submitButton.disabled = false;
      }
    }
  }

  /* ---------- Live TV ---------- */

  function showChannelEmpty(title, detail) {
    els.channelGrid.replaceChildren();
    els.channelEmptyTitle.textContent = title;
    els.channelEmptyDetail.textContent = detail;
    els.channelEmpty.hidden = false;
  }

  function renderLive() {
    const raw = els.channelSearch.value;
    const query = normalizeText(raw).trim();
    const country = els.channelCountry.value;
    const matches = liveChannels.filter((channel) =>
      (country === 'all' || channel.country === country)
      && normalizeText(channel.name).includes(query));
    els.channelClear.hidden = !raw && country === 'all';
    els.channelRetry.hidden = true;
    els.channelCount.textContent = plural(matches.length, 'channel', 'channels');
    if (matches.length > 0) {
      els.channelEmpty.hidden = true;
      els.channelGrid.innerHTML = matches.map((channel) => channelCardHtml(channel, true)).join('');
    } else if (liveChannels.length > 0) {
      showChannelEmpty('No matching channels', 'Try another name or country.');
    } else {
      showChannelEmpty('No channels available', 'Select countries in Settings to load channels.');
    }
  }

  async function refreshLive() {
    els.channelCount.textContent = 'Loading channels…';
    els.channelRetry.hidden = true;
    try {
      const { available } = await T.loadChannels();
      liveChannels = available;
      const country = els.channelCountry.value;
      const codes = [...new Set(liveChannels.map((channel) => channel.country).filter(Boolean))]
        .sort((a, b) => countryName(a).localeCompare(countryName(b)));
      els.channelCountry.replaceChildren(
        new Option('All countries', 'all'),
        ...codes.map((code) => new Option(countryName(code), code)),
      );
      els.channelCountry.value = codes.includes(country) ? country : 'all';
      renderLive();
    } catch (error) {
      els.channelCount.textContent = '';
      showChannelEmpty('Could not load channels', error.message);
      els.channelRetry.hidden = false;
    }
  }

  function openLive() {
    if (state.view !== VIEW.LIVE) {
      navigate(VIEW.LIVE, liveScroll);
    }
    refreshLive();
  }

  async function toggleChannel(button) {
    const id = button.dataset.id;
    const currentlyEnabled = button.dataset.enabled === 'true';
    if (!id) {
      return;
    }
    button.disabled = true;
    try {
      await T.setChannelState(id, !currentlyEnabled);
      const [home] = await Promise.all([T.loadHome(), refreshLive()]);
      state.home = home || { rows: [], counts: {}, collections: {} };
      showToast(currentlyEnabled ? 'Channel disabled' : 'Channel enabled');
    } catch (error) {
      button.disabled = false;
      showToast(error.message || 'Could not update channel');
    }
  }

  function handleChannelClick(event) {
    const button = event.target.closest('[data-action="channel-toggle"]');
    if (button) {
      toggleChannel(button);
    }
  }

  function bindLive() {
    els.liveBack.addEventListener('click', goLibrary);
    els.channelSearch.addEventListener('input', renderLive);
    els.channelCountry.addEventListener('change', renderLive);
    els.channelRetry.addEventListener('click', refreshLive);
    els.channelGrid.addEventListener('click', handleChannelClick);
    els.channelClear.addEventListener('click', () => {
      els.channelSearch.value = '';
      els.channelCountry.value = 'all';
      renderLive();
      els.channelSearch.focus();
    });
  }

  /* ---------- Library, collection and player interactions ---------- */

  function askDelete(button) {
    const panel = button.closest('.details-panel');
    const confirm = panel ? panel.querySelector('.confirm-box') : null;
    if (!confirm) {
      return;
    }
    button.hidden = true;
    confirm.hidden = false;
    const remove = confirm.querySelector('[data-action="delete-confirm"]');
    if (remove) {
      remove.focus({ preventScroll: true });
    }
  }

  function cancelDelete(button) {
    const panel = button.closest('.details-panel');
    const confirm = panel ? panel.querySelector('.confirm-box') : null;
    const ask = panel ? panel.querySelector('[data-action="delete-ask"]') : null;
    if (confirm) {
      confirm.hidden = true;
    }
    if (ask) {
      ask.hidden = false;
      ask.focus({ preventScroll: true });
    }
  }

  async function reloadCurrentCollection() {
    const token = ++collectionToken;
    const collection = state.collection;
    const { kind, genre, seriesKey } = collection;
    collection.error = '';
    try {
      await T.loadCollection(kind, genre, seriesKey, collection);
      if (token !== collectionToken) {
        return;
      }
      renderCollection();
    } catch (error) {
      if (token !== collectionToken) {
        return;
      }
      if (error.status === 404 && kind === 'series' && seriesKey) {
        collection.items = [];
        renderCollection();
        return;
      }
      collection.error = error.message || 'Could not refresh collection';
      renderCollection();
    }
  }

  async function confirmDeleteMedia(button, scope) {
    const id = button.dataset.id;
    const media = T.mediaById(id) || (state.player.media && state.player.media.id === id ? state.player.media : null);
    const title = media ? media.title : 'recording';
    const scrollBefore = window.scrollY;
    const originView = state.player.originView === VIEW.COLLECTION ? VIEW.COLLECTION : VIEW.LIBRARY;
    const originScroll = originView === VIEW.COLLECTION ? state.collection.scrollY : state.library.scrollY;
    button.disabled = true;
    if (scope === 'player') {
      stopPlayer(false);
    }
    try {
      await T.deleteMedia(id);
      const home = await T.loadHome();
      state.home = home || { rows: [], counts: {}, collections: {} };
      showToast('Removed “' + title + '”');
      if (scope === 'player') {
        state.player.mediaId = null;
        state.player.media = null;
        navigate(originView, originScroll);
        if (originView === VIEW.COLLECTION) {
          await reloadCurrentCollection();
          focusView(VIEW.COLLECTION);
        } else {
          refreshLibraryViews();
          focusView(VIEW.LIBRARY);
        }
        return;
      }
      if (scope === 'library') {
        refreshLibraryViews();
        window.scrollTo(0, Math.max(0, scrollBefore));
        focusView(VIEW.LIBRARY);
        return;
      }
      await reloadCurrentCollection();
      focusView(VIEW.COLLECTION);
    } catch (error) {
      button.disabled = false;
      showToast(error.message || 'Could not delete recording');
      if (scope === 'player') {
        showPlayerError(error.message || 'Could not delete recording');
      }
    }
  }

  function scrollRow(button) {
    const rowEl = button.closest('.media-row');
    const carousel = rowEl ? rowEl.querySelector('.carousel') : null;
    if (!carousel) {
      return;
    }
    const direction = button.dataset.action === 'row-next' ? 1 : -1;
    const step = Math.round(carousel.clientWidth * CAROUSEL_STEP);
    carousel.scrollBy({ left: direction * step, behavior: scrollBehavior() });
  }

  function handleLibraryClick(event) {
    const actionEl = event.target.closest('[data-action]');
    if (!actionEl || !els.views[VIEW.LIBRARY].contains(actionEl)) {
      return;
    }
    const action = actionEl.dataset.action;
    if (action === 'play') {
      openPlayer(actionEl.dataset.id);
      return;
    }
    if (action === 'poster-reroll') {
      regeneratePoster(actionEl);
      return;
    }
    if (isFavoriteAction(action)) {
      toggleFavorite(actionEl);
      return;
    }
    if (action === 'delete-ask') {
      askDelete(actionEl);
      return;
    }
    if (action === 'delete-cancel') {
      cancelDelete(actionEl);
      return;
    }
    if (action === 'delete-confirm') {
      confirmDeleteMedia(actionEl, 'library');
      return;
    }
    if (action === 'open-collection') {
      openCollection(
        actionEl.dataset.kind,
        actionEl.dataset.genre || null,
        actionEl.dataset.series || null,
        actionEl.dataset.title || '',
      );
      return;
    }
    if (action === 'open-series') {
      openCollection('series', null, actionEl.dataset.series, actionEl.dataset.title || '');
      return;
    }
    if (action === 'row-prev' || action === 'row-next') {
      scrollRow(actionEl);
      return;
    }
    if (action === 'clear-search') {
      clearLibrarySearch();
      return;
    }
    if (action === 'retry-load') {
      loadAppData();
    }
  }

  function handleCollectionClick(event) {
    const actionEl = event.target.closest('[data-action]');
    if (!actionEl || !els.views[VIEW.COLLECTION].contains(actionEl)) {
      return;
    }
    const action = actionEl.dataset.action;
    if (action === 'play') {
      openPlayer(actionEl.dataset.id);
      return;
    }
    if (action === 'poster-reroll') {
      regeneratePoster(actionEl);
      return;
    }
    if (isFavoriteAction(action)) {
      toggleFavorite(actionEl);
      return;
    }
    if (action === 'delete-ask') {
      askDelete(actionEl);
      return;
    }
    if (action === 'delete-cancel') {
      cancelDelete(actionEl);
      return;
    }
    if (action === 'delete-confirm') {
      confirmDeleteMedia(actionEl, 'collection');
      return;
    }
    if (action === 'open-series') {
      openCollection('series', null, actionEl.dataset.series, actionEl.dataset.title || '');
      return;
    }
  }

  function handlePlayerClick(event) {
    const actionEl = event.target.closest('[data-action]');
    if (!actionEl || !els.views[VIEW.PLAYER].contains(actionEl)) {
      return;
    }
    const action = actionEl.dataset.action;
    if (isFavoriteAction(action)) {
      toggleFavorite(actionEl);
      return;
    }
    if (action === 'delete-ask') {
      askDelete(actionEl);
      return;
    }
    if (action === 'delete-cancel') {
      cancelDelete(actionEl);
      return;
    }
    if (action === 'delete-confirm') {
      confirmDeleteMedia(actionEl, 'player');
    }
  }

  /* ---------- Guide interactions ---------- */

  function handleGuideClick(event) {
    const actionEl = event.target.closest('[data-action]');
    if (!actionEl || !els.guideList.contains(actionEl)) {
      return;
    }
    const action = actionEl.dataset.action;
    const id = actionEl.dataset.event;
    if (action === 'guide-toggle') {
      toggleGuideDesc(id, actionEl);
      return;
    }
    if (action === 'guide-record-ask') {
      openRecordChoice(id);
      return;
    }
    if (action === 'guide-record-choice-cancel') {
      closeRecordChoice(id, true);
      return;
    }
    if (action === 'guide-record-once') {
      scheduleGuideItem(id, RECORD_MODE.ONCE, actionEl);
      return;
    }
    if (action === 'guide-record-series') {
      scheduleGuideItem(id, RECORD_MODE.SERIES, actionEl);
      return;
    }
    if (action === 'guide-cancel') {
      cancelGuideItem(id, actionEl);
      return;
    }
    if (action === 'guide-reset-channel') {
      state.guide.channel = 'all';
      state.guide.expandedIds = new Set();
      syncGuideControls();
      refreshGuide(true).then(() => {
        els.guideChannel.focus({ preventScroll: true });
      });
      return;
    }
    if (action === 'guide-clear-filters') {
      clearGuideFilters();
      refreshGuide(true).then(() => {
        els.guideSearch.focus({ preventScroll: true });
      });
      return;
    }
    if (action === 'guide-retry') {
      refreshGuide(true);
    }
  }

  /* ---------- Event binding ---------- */

  function bindHeader() {
    els.wordmark.addEventListener('click', goLibrary);
    els.recordingToggle.addEventListener('click', requestRecordingToggle);
    els.pauseConfirmBtn.addEventListener('click', () => {
      hidePauseConfirm(false);
      toggleRecordingPaused();
    });
    els.pauseConfirmCancel.addEventListener('click', () => {
      hidePauseConfirm(true);
    });
    document.addEventListener('click', (event) => {
      if (els.pauseConfirm.hidden) {
        return;
      }
      if (els.pauseConfirm.contains(event.target) || els.recordingToggle.contains(event.target)) {
        return;
      }
      hidePauseConfirm(false);
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !els.pauseConfirm.hidden) {
        hidePauseConfirm(true);
      }
    });
    els.openGuide.addEventListener('click', openGuide);
    els.openActivity.addEventListener('click', () => {
      if (state.view === VIEW.ACTIVITY) {
        window.scrollTo({ top: 0, behavior: scrollBehavior() });
        return;
      }
      openActivity();
    });
    els.openSettings.addEventListener('click', () => {
      openSettings();
    });
  }

  function bindLibrary() {
    els.searchForm.addEventListener('submit', (event) => {
      event.preventDefault();
      if (searchTimer !== null) {
        window.clearTimeout(searchTimer);
        searchTimer = null;
      }
      runSearch(state.library.query.trim());
    });
    els.librarySearch.addEventListener('input', handleSearchInput);
    els.librarySearch.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape' || els.librarySearch.value === '') {
        return;
      }
      event.preventDefault();
      clearLibrarySearch();
    });
    els.searchClear.addEventListener('click', clearLibrarySearch);
    els.views[VIEW.LIBRARY].addEventListener('click', handleLibraryClick);
  }

  function bindCollection() {
    els.collectionBack.addEventListener('click', backFromCollection);
    els.collectionEmptyBack.addEventListener('click', backFromCollection);
    els.playerBack.addEventListener('click', backFromPlayer);
    els.views[VIEW.PLAYER].addEventListener('click', handlePlayerClick);
    els.views[VIEW.COLLECTION].addEventListener('click', handleCollectionClick);
  }

  function bindGuide() {
    let guideSearchTimer = null;
    const clearGuideTimer = () => {
      if (guideSearchTimer !== null) {
        window.clearTimeout(guideSearchTimer);
        guideSearchTimer = null;
      }
    };
    const refreshFromControls = () => {
      clearGuideTimer();
      state.guide.expandedIds = state.guide.expandedIds || new Set();
      state.guide.choiceEventId = null;
      syncGuideControls();
      refreshGuide(true);
    };

    els.guideBack.addEventListener('click', () => navigate(VIEW.LIBRARY, state.library.scrollY));
    els.aiSearchForm.addEventListener('submit', handleAiSubmit);
    els.aiResults.addEventListener('click', (event) => {
      const button = event.target.closest('[data-action="ai-locate"]');
      if (!button) {
        return;
      }
      locateGuideEvent(button.dataset.event).catch((error) => showToast(error.message));
    });

    els.guideSearch.addEventListener('input', () => {
      state.guide.query = els.guideSearch.value;
      state.guide.choiceEventId = null;
      els.guideClear.hidden = !guideFiltersDirty();
      clearGuideTimer();
      guideSearchTimer = window.setTimeout(() => {
        guideSearchTimer = null;
        refreshGuide(true);
      }, 220);
    });
    els.guideSearch.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape' || els.guideSearch.value === '') {
        return;
      }
      event.preventDefault();
      els.guideSearch.value = '';
      state.guide.query = '';
      refreshFromControls();
    });
    els.guideDay.addEventListener('change', () => {
      state.guide.day = els.guideDay.value;
      refreshFromControls();
    });
    els.guideCountry.addEventListener('change', () => {
      state.guide.country = els.guideCountry.value;
      buildGuideChannelOptions();
      refreshFromControls();
    });
    els.guideChannel.addEventListener('change', () => {
      state.guide.channel = els.guideChannel.value;
      refreshFromControls();
    });
    els.guideGenre.addEventListener('change', () => {
      state.guide.genre = els.guideGenre.value;
      refreshFromControls();
    });
    els.guideScheduledOnly.addEventListener('change', () => {
      state.guide.scheduledOnly = els.guideScheduledOnly.checked;
      refreshFromControls();
    });
    els.guideClear.addEventListener('click', () => {
      clearGuideFilters();
      refreshFromControls();
      els.guideSearch.focus({ preventScroll: true });
    });
    els.guideMore.addEventListener('click', loadMoreGuideView);
    els.guideList.addEventListener('click', handleGuideClick);
  }

  function bindActivity() {
    els.activityBack.addEventListener('click', () => navigate(VIEW.LIBRARY, state.library.scrollY));
    els.activityList.addEventListener('click', handleActivityClick);
  }

  function bindSettings() {
    els.settingsBack.addEventListener('click', backFromSettings);
    els.settingsForm.addEventListener('submit', (event) => {
      event.preventDefault();
      saveSettings(false);
    });
    els.settingsForm.addEventListener('change', handleSettingsChange);
    els.settingsForm.addEventListener('input', (event) => {
      const target = event.target;
      if (target === els.storageSlider || target === els.storageInput) {
        return;
      }
      clearSavedNote();
    });

    els.storageSlider.addEventListener('input', changeStorageFromSlider);
    els.storageInput.addEventListener('input', changeStorageFromInput);
    els.storageInput.addEventListener('change', normalizeStorageInput);
    els.storageReductionConfirmBtn.addEventListener('click', () => {
      saveSettings(true);
    });
    els.storageReductionCancel.addEventListener('click', () => {
      hideStorageConfirm();
      clearSavedNote();
      els.storageInput.focus({ preventScroll: true });
    });

    els.countrySearch.addEventListener('input', () => {
      draftCountrySearch = els.countrySearch.value;
      syncCountryOptions();
    });
    els.countryOptions.addEventListener('change', (event) => {
      const checkbox = event.target.closest('input[data-country-option]');
      if (!checkbox) {
        return;
      }
      toggleCountry(checkbox.value, checkbox.checked);
    });
    els.countryChips.addEventListener('click', (event) => {
      const button = event.target.closest('[data-action="country-remove"]');
      if (!button) {
        return;
      }
      toggleCountry(button.dataset.code, false);
      els.countrySearch.focus({ preventScroll: true });
    });
  }

  function bindPlayer() {
    const video = els.playerVideo;
    video.addEventListener('loadedmetadata', () => {
      const media = state.player.media;
      if (!media || state.view !== VIEW.PLAYER) {
        return;
      }
      els.playerError.hidden = true;
      els.playerErrorText.textContent = '';
      const resume = Number(media.resume_position) || 0;
      const duration = Number(video.duration) || Number(media.duration) || 0;
      if (!playerResumeApplied) {
        playerResumeApplied = true;
        if (resume > 0 && (!duration || resume < duration * 0.95)) {
          try {
            video.currentTime = Math.min(resume, duration ? Math.max(0, duration - 0.5) : resume);
          } catch (error) {
            /* Seek may fail before enough data is buffered; native controls still work. */
          }
        }
      }
      attemptAutoplay();
    });
    video.addEventListener('timeupdate', () => {
      if (state.view !== VIEW.PLAYER || !state.player.mediaId || playerLoadedId !== state.player.mediaId) {
        return;
      }
      if (video.paused || video.seeking) {
        return;
      }
      if (Date.now() - lastProgressSaved < PROGRESS_SAVE_MS) {
        return;
      }
      saveProgressNow(false);
    });
    video.addEventListener('pause', () => {
      if (state.view === VIEW.PLAYER && playerLoadedId) {
        saveProgressNow(false);
      }
    });
    video.addEventListener('ended', () => {
      if (state.view === VIEW.PLAYER && playerLoadedId) {
        saveProgressNow(false);
      }
    });
    video.addEventListener('error', () => {
      if (state.view !== VIEW.PLAYER || !state.player.mediaId || !video.getAttribute('src')) {
        return;
      }
      showPlayerError('This recording cannot be played or its file is unavailable.');
    });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden && state.view === VIEW.PLAYER && playerLoadedId) {
        saveProgressNow(true);
      }
    });
    window.addEventListener('beforeunload', () => {
      if (state.view === VIEW.PLAYER && playerLoadedId) {
        saveProgressNow(true);
      }
    });
  }

  function handleResize() {
    if (!els.views[VIEW.LIBRARY].hidden && !els.homeBrowser.hidden) {
      syncRowArrows();
    }
  }

  /* ---------- Startup ---------- */

  function renderRecordingToggle() {
    const paused = Boolean(state.status && state.status.recording_paused);
    if (paused) {
      hidePauseConfirm(false);
    }
    els.recordingToggle.classList.toggle('is-paused', paused);
    els.recordingToggle.setAttribute('aria-pressed', String(paused));
    const label = paused
      ? 'Recording paused — click to resume'
      : 'Recordings active — click to pause';
    els.recordingToggle.setAttribute('aria-label', label);
    els.recordingToggle.title = label;
  }

  /* Pausing stops active captures, so ask before applying it. */
  function requestRecordingToggle() {
    const paused = Boolean(state.status && state.status.recording_paused);
    if (paused) {
      hidePauseConfirm(false);
      toggleRecordingPaused();
      return;
    }
    if (els.pauseConfirm.hidden) {
      els.pauseConfirm.hidden = false;
      els.recordingToggle.setAttribute('aria-expanded', 'true');
      els.pauseConfirmCancel.focus({ preventScroll: true });
      return;
    }
    hidePauseConfirm(true);
  }

  function hidePauseConfirm(restoreFocus) {
    if (els.pauseConfirm.hidden) {
      return;
    }
    els.pauseConfirm.hidden = true;
    els.recordingToggle.setAttribute('aria-expanded', 'false');
    if (restoreFocus) {
      els.recordingToggle.focus({ preventScroll: true });
    }
  }

  async function toggleRecordingPaused() {
    if (els.recordingToggle.disabled) {
      return;
    }
    hidePauseConfirm(false);
    const paused = Boolean(state.status && state.status.recording_paused);
    els.recordingToggle.disabled = true;
    try {
      const result = await api.setRecordingPaused(!paused);
      if (state.status) {
        state.status.recording_paused = Boolean(result && result.paused);
      }
      await T.loadStatus().catch(() => null);
      renderVersion();
      renderRecordingToggle();
      if (state.view === VIEW.SETTINGS) {
        buildServiceStatus();
      }
      if (state.view === VIEW.ACTIVITY) {
        refreshActivity(true);
      }
    } catch (error) {
      /* Keep the current recording state on failure. */
    } finally {
      els.recordingToggle.disabled = false;
    }
  }

  function renderVersion() {
    const version = state.status && state.status.version;
    if (version) {
      els.version.textContent = 'v' + version;
      els.version.hidden = false;
    }
  }

  function showHomeLoadError(message) {
    els.homeBrowser.hidden = false;
    els.searchResults.hidden = true;
    els.homeBrowser.innerHTML = '<div class="empty-state">'
      + '<svg class="empty-icon" aria-hidden="true"><use href="#icon-film"></use></svg>'
      + '<h2>Cannot load your library</h2>'
      + '<p>' + escapeHtml(message || 'Cannot reach the Tivu server.') + '</p>'
      + '<button class="btn btn-secondary" type="button" data-action="retry-load">Try again</button>'
      + '</div>';
  }

  async function loadAppData() {
    const results = await Promise.allSettled([
      T.loadSettings(),
      T.loadHome(),
      T.loadStatus(),
    ]);
    if (results[0].status === 'fulfilled') {
      applyTheme(state.settings.theme || THEME.SYSTEM, true);
    }
    if (results[1].status === 'fulfilled') {
      renderHome();
    } else {
      const reason = results[1].reason;
      showHomeLoadError(reason && reason.message);
    }
    renderVersion();
    renderRecordingToggle();
    return results;
  }

  function fallbackTheme() {
    let pref = THEME.SYSTEM;
    try {
      pref = localStorage.getItem('tivu:theme') || THEME.SYSTEM;
    } catch (error) {
      pref = THEME.SYSTEM;
    }
    applyTheme(pref, false);
  }

  async function init() {
    fallbackTheme();
    if (typeof darkMedia.addEventListener === 'function') {
      darkMedia.addEventListener('change', handleSystemThemeChange);
    } else if (typeof darkMedia.addListener === 'function') {
      darkMedia.addListener(handleSystemThemeChange);
    }
    bindHeader();
    bindLibrary();
    bindCollection();
    bindPlayer();
    bindGuide();
    bindActivity();
    bindSettings();
    bindLive();
    window.addEventListener('resize', handleResize, { passive: true });
    await loadAppData();
    statusTimer = window.setInterval(() => {
      if (document.hidden) {
        return;
      }
      T.loadStatus().then(() => {
        renderVersion();
        renderRecordingToggle();
        if (state.view === VIEW.SETTINGS) {
          buildServiceStatus();
        }
      }).catch(() => null);
    }, ACTIVITY_POLL_MS);
  }

  init();
}());
