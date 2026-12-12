import {RecorderService, RecordingGroup, RecordingMode, Status, ChannelState} from "./service.js";
import {initTheme} from "./theme.js";

const GUIDE_PAGE_SIZE = 100;
const REFRESH_INTERVAL_MS = 10_000;
const MILLISECONDS_PER_SECOND = 1000;
const PERCENT_MAX = 100;
const BYTES_PER_GB = 1_000_000_000;
const RESET_MESSAGE = "Delete the entire database, including the guide, schedules, recurring rules and AI preferences? Configuration and video files are kept.";
const TAB_SELECTOR = "[data-tab]";
const ProgrammeSource = Object.freeze({GUIDE: "programme", AI: "ai-programme"});
const TAB_KEYS = Object.freeze({
  LEFT: "ArrowLeft", RIGHT: "ArrowRight", FIRST: "Home", LAST: "End"
});
const SOURCES = Object.freeze([
  {name: "channels", label: "Channels"},
  {name: "epg", label: "EPG"}
]);
const CLEAR_MESSAGES = Object.freeze({
  [RecordingGroup.RECURRING]: "Delete all recurring rules and cancel their scheduled episodes? Running recordings and files are kept.",
  [RecordingGroup.MANUAL]: "Cancel all manual scheduled recordings and delete all recurring rules? Running recordings and files are kept.",
  [RecordingGroup.AI]: "Reset the AI query, scheduled AI recordings and exclusions? Running recordings and files are kept."
});
const clearingGroups = new Set();
const ENTITIES = Object.freeze({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
});
const service = new RecorderService();
const $ = id => document.getElementById(id);
const escape = text => String(text ?? "").replace(/[&<>"']/g, c => ENTITIES[c]);
let state = null;
let limit = GUIDE_PAGE_SIZE;
let selectedProgramme = null;
let aiQueryDirty = false;
let aiQueryBusy = false;
let aiGuideBusy = false;
let aiGuideResults = null;
let deletingFiles = false;
let refreshingSources = false;

// Toggle panels without resetting their filters or forms.
function selectTab(name) {
  for (const tab of document.querySelectorAll(TAB_SELECTOR)) {
    const selected = tab.dataset.tab === name;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    $(tab.getAttribute("aria-controls")).hidden = !selected;
  }
}

function moveTab(event) {
  const tabs = [...document.querySelectorAll(TAB_SELECTOR)];
  const index = tabs.indexOf(event.target);

  if (index < 0 || !Object.values(TAB_KEYS).includes(event.key)) {
    return;
  }

  event.preventDefault();
  let next = (index + (event.key === TAB_KEYS.RIGHT ? 1 : -1) + tabs.length) % tabs.length;

  if (event.key === TAB_KEYS.FIRST) {
    next = 0;
  }

  if (event.key === TAB_KEYS.LAST) {
    next = tabs.length - 1;
  }

  selectTab(tabs[next].dataset.tab);
  tabs[next].focus();
}

function format(seconds) {
  if (seconds == null) {
    return "Unknown";
  }

  return new Intl.DateTimeFormat("en-GB", {
    timeZone: state.timezone, dateStyle: "medium", timeStyle: "short"
  }).format(new Date(seconds * MILLISECONDS_PER_SECOND));
}

function showError(error) {
  $("error").textContent = error.message;
  $("error").hidden = false;
}

function recordingHTML(row) {
  const running = row.status === Status.RECORDING;
  const scheduled = row.status === Status.SCHEDULED;
  const channel = state.channels.find(channel => channel.url === row.url);
  const progress = Math.max(0, Math.min(
    PERCENT_MAX,
    PERCENT_MAX * (Date.now() / MILLISECONDS_PER_SECOND - row.start) / (row.end - row.start)
  ));

  // Match guide rows for scheduled recordings; retain running status and progress.
  return `<div class="item">${scheduled ? `<div class="channel-details">${channelIcon(channel)}` : ""}
    <div class="details"><strong>${escape(row.name)}</strong>
    <div class="meta">${scheduled ? `${escape(channel?.name || "Unknown channel")} · ` : ""}${escape(format(row.start))} → ${escape(format(row.end))}${scheduled ? "" : ` · ${escape(row.status)}`}</div>
    ${row.file ? `<div class="meta">${escape(row.file)}</div>` : ""}
    ${row.error ? `<div class="warning">${escape(row.error)}</div>` : ""}
    ${running ? `<progress max="${PERCENT_MAX}" value="${progress}"></progress>` : ""}
    </div>${scheduled ? "</div>" : ""}<div class="actions">
    ${row.file && !running ? `<a href="/recordings/${row.id}/download">Download</a>` : ""}
    ${service.isPending(row) ? `<button data-cancel="${row.id}">${running ? "Stop" : "Cancel"}</button>` : ""}
    </div></div>`;
}

function programmeHTML(row, source = ProgrammeSource.GUIDE) {
  const scheduled = service.isScheduled(row, state.recordings);
  const channel = state.channels.find(channel => channel.url === row.url);
  let label = "Record";

  if (scheduled) {
    label = "Scheduled";
  } else if (!row.end) {
    label = "End time unavailable";
  }

  return `<div class="item"><div class="channel-details">
    ${channelIcon(channel)}
    <div class="details"><strong>${escape(row.title)}</strong>
    <div class="meta">${escape(row.channel)} · ${escape(format(row.start))} → ${escape(format(row.end))}</div>
    <details><summary>Description</summary><p>${escape(row.description || "No description available.")}</p></details>
    </div></div><button data-${source}="${row.id}" ${scheduled || !row.end ? "disabled" : ""}>${label}</button></div>`;
}

function renderGuide() {
  if (!state) {
    return;
  }

  const channel = $("channel").value;
  const search = $("search").value.toLowerCase();
  const genre = $("genre").value;
  const now = Date.now() / MILLISECONDS_PER_SECOND;

  // Filter unfinished programmes, then sort by start time before pagination.
  const rows = state.programmes.filter(row =>
    (row.end == null || row.end > now) &&
    (!channel || row.channel === channel) &&
    [row.title, row.channel].some(value => (value ?? "").toLowerCase().includes(search)) &&
    service.matchesGenre(row, genre))
    .sort((left, right) => left.start - right.start);

  $("guide").innerHTML = rows.slice(0, limit).map(row => programmeHTML(row)).join("") ||
    "<p>No matching programmes. Source data may still be loading.</p>";
  $("more").hidden = rows.length <= limit;
}

function renderAiGuide() {
  $("ai-guide-section").hidden = !state.ai_enabled;

  if (aiGuideResults === null) {
    return;
  }

  // Keep request-local results across polling, but drop programmes that have ended.
  const now = Date.now() / MILLISECONDS_PER_SECOND;
  const rows = aiGuideResults.filter(row => row.end == null || row.end > now);
  $("ai-guide-results").innerHTML = rows
    .map(row => programmeHTML(row, ProgrammeSource.AI)).join("") ||
    "<p>No matching programmes.</p>";
}

function renderSources() {
  const counts = SOURCES.map(({name, label}) => {
    const count = name === "channels" ? state.channels.length : state.programmes.length;
    return `<strong>${label} (${count})</strong>`;
  }).join(" · ");

  // Show the latest successful source refresh once, retaining source errors.
  const refreshed = state.sources.map(row => row.last_success).filter(value => value != null);
  const latest = refreshed.length ? Math.max(...refreshed) : null;
  const errors = SOURCES.map(({name, label}) => {
    const source = state.sources.find(row => row.name === name);
    return source?.error ? `<br><span class="warning">${label}: ${escape(source.error)}</span>` : "";
  }).join("");
  $("sources").innerHTML = `<p>${counts} · Last successful refresh: ${escape(format(latest))}${errors}</p>`;
}

function renderConfig() {
  // Preserve the original TOML without interpreting it as HTML.
  $("configuration").textContent = state.configuration ?? "";
}

function renderRecordings() {
  // Follow login changes without restarting or exposing credentials.
  $("ai-section").hidden = !state.ai_enabled;
  $("ai-login").hidden = state.ai_enabled;

  // Polling must not overwrite unsaved query edits.
  if (!aiQueryDirty) {
    $("ai-query").value = state.ai_query ?? "";
  }

  // Recurring rules share the channel logos used by single recordings.
  $("series").innerHTML = state.series.map(row => {
    const channel = state.channels.find(channel => channel.name === row.channel);

    return `<div class="item"><div class="channel-details">${channelIcon(channel)}
      <div class="details"><strong>${escape(row.title)}</strong>
      <div class="meta">${escape(row.channel)} · All episodes</div>
      </div></div><button data-series-delete="${row.id}">Delete</button></div>`;
  }).join("");

  const groups = [
    ["active", row => row.status === Status.RECORDING],
    [RecordingGroup.MANUAL, row => service.isSingleScheduled(row)],
    [RecordingGroup.AI, row => service.isAiScheduled(row)]
  ];

  for (const [id, predicate] of groups) {
    const rows = state.recordings.filter(predicate);
    const hasRules = id === RecordingGroup.MANUAL && state.series.length > 0;

    if (id !== "active") {
      rows.sort((a, b) => a.start - b.start);
      $(`clear-${id}`).disabled = (id !== RecordingGroup.AI && !rows.length && !hasRules) ||
        clearingGroups.has(id) || (id === RecordingGroup.AI && aiQueryBusy);
    }

    // The manual box is empty only when both single recordings and rules are absent.
    $(id).innerHTML = rows.map(recordingHTML).join("") ||
      (hasRules ? "" : "<p>No recordings.</p>");
  }

  // Use disk contents so every retained recording attempt is playable.
  $("delete-files").disabled = deletingFiles || !state.files.length;
  $("history").innerHTML = state.files.map(row =>
    `<div class="item"><div class="details"><strong>${escape(row.name)}</strong>
      <div class="meta">${escape(format(row.modified))} · ${row.size} bytes</div>
      </div><div class="actions"><button data-play="${escape(row.name)}">Play</button>
      <button data-file-delete="${escape(row.name)}">Delete</button></div></div>`
  ).join("") || "<p>No recorded files.</p>";
}

function renderChannels() {
  const selected = $("channel").value;
  const names = [...new Set(state.programmes.map(row => row.channel))].sort();
  $("channel").innerHTML = '<option value="">All channels</option>' +
    names.map(name => `<option value="${escape(name)}">${escape(name)}</option>`).join("");
  $("channel").value = names.includes(selected) ? selected : "";
}

// Share optional logos between channel and programme listings.
function channelIcon(channel) {
  if (!channel?.icon) {
    return "";
  }

  return `<img class="channel-icon" src="${escape(channel.icon)}" alt="" loading="lazy" referrerpolicy="no-referrer">`;
}

function renderLive() {
  const rows = service.liveChannels(
    state.channels.filter(row => row.state !== ChannelState.DISABLED),
    state.programmes, Date.now() / MILLISECONDS_PER_SECOND
  );
  const selected = $("live-genre").value;
  const genres = service.genres(rows.flatMap(row =>
    [...(row.programme ? [row.programme] : []), ...row.upcoming]));
  $("live-genre").innerHTML = '<option value="">All genres</option>' +
    genres.map(name => `<option value="${escape(name)}">${escape(name)}</option>`).join("");
  $("live-genre").value = genres.includes(selected) ? selected : "";

  const filtered = service.filterChannels(
    rows, $("live-title").value, $("live-genre").value, $("live-programme").value
  );
  $("live-channels").innerHTML = filtered.map(row =>
    `<div class="item"><div class="channel-details">
      ${channelIcon(row)}
      <div class="details"><strong>${escape(row.name)}</strong>
       <div class="meta">${row.programme
         ? `${escape(row.programme.title)} · ${escape(format(row.programme.start))} → ${escape(format(row.programme.end))}`
         : "Programme unavailable"}</div>
       ${row.upcoming.map(programme => `<div class="meta">Up next: ${escape(programme.title)}
         · ${escape(format(programme.start))} → ${escape(format(programme.end))}</div>`).join("")}
      </div></div><div class="actions">
      <button data-live="${escape(row.name)}" aria-label="Play ${escape(row.name)} live">Play</button>
      <button data-channel="${escape(row.name)}" data-channel-state="${ChannelState.DISABLED}">Disable</button>
      </div></div>`
  ).join("") || "<p>No matching channels. Source data may still be loading.</p>";

  // Keep disabled channels separate and independent of the live filters.
  const disabled = state.channels.filter(row => row.state === ChannelState.DISABLED);
  $("disabled-count").textContent = disabled.length;
  $("disabled-channels").innerHTML = disabled.map(row =>
    `<div class="item"><div class="channel-details">${channelIcon(row)}
      <div class="details"><strong>${escape(row.name)}</strong></div></div>
      <button data-channel="${escape(row.name)}" data-channel-state="${ChannelState.ENABLED}">Enable</button></div>`
  ).join("") || "<p>No disabled channels.</p>";
}

function renderGenres() {
  // Keep the selected genre across periodic guide refreshes.
  const selected = $("genre").value;
  const genres = service.genres(state.programmes);
  $("genre").innerHTML = '<option value="">All genres</option>' +
    genres.map(name => `<option value="${escape(name)}">${escape(name)}</option>`).join("");
  $("genre").value = genres.includes(selected) ? selected : "";
}

async function refresh() {
  try {
    state = await service.refresh();
    // Keep both version labels aligned with the running application.
    for (const id of ["version", "stats-version"]) {
      $(id).textContent = state.version ?? "";
    }

    $("connection").hidden = true;
    const {used, maximum} = state.storage;
    const percent = PERCENT_MAX * used / maximum;
    // Show actual usage, including values above the configured limit.
    $("storage-usage").textContent =
      `${(used / BYTES_PER_GB).toFixed(2)} / ${(maximum / BYTES_PER_GB).toFixed(2)} GB used (${percent.toFixed(1)}%)`;

    // Keep the Stats status aligned with current login availability.
    $("ai-status").textContent = state.ai_enabled ? "Enabled" : "Disabled";

    renderSources();
    renderConfig();
    renderRecordings();
    renderChannels();
    renderLive();
    renderGenres();
    renderGuide();
    renderAiGuide();
  } catch (error) {
    $("connection").textContent = "Disconnected · retrying";
    $("connection").hidden = false;
    showError(error);
  }
}

async function refreshSources() {
  if (refreshingSources) {
    return;
  }

  refreshingSources = true;
  $("refresh-guide").disabled = true;
  $("reset-guide").disabled = true;
  $("refresh-guide").textContent = "Refreshing…";

  try {
    await service.refreshSources();
    $("error").hidden = true;
    await refresh();
  } catch (error) {
    showError(error);
  } finally {
    refreshingSources = false;
    $("refresh-guide").disabled = false;
    $("reset-guide").disabled = false;
    $("refresh-guide").textContent = "Refresh guide";
  }
}

async function resetGuide() {
  if (refreshingSources || !confirm(RESET_MESSAGE)) {
    return;
  }

  refreshingSources = true;
  $("refresh-guide").disabled = true;
  $("reset-guide").disabled = true;

  try {
    await service.resetGuide();

    // Drop local AI results and edits along with the persisted preferences.
    aiGuideResults = null;
    aiQueryDirty = false;
    $("ai-guide-results").innerHTML = "";
    $("error").hidden = true;
    await refresh();
  } catch (error) {
    showError(error);
  } finally {
    refreshingSources = false;
    $("refresh-guide").disabled = false;
    $("reset-guide").disabled = false;
  }
}

function recordProgramme(row) {
  if (!row) {
    return;
  }

  // Keep the selected episode stable while background refreshes replace the guide.
  selectedProgramme = row;
  $("record-details").textContent =
    `${row.title} · ${row.channel}\n${format(row.start)} → ${format(row.end)}`;
  $("record-mode").value = RecordingMode.ONCE;
  $("record-dialog").showModal();
}

async function submitRecording(event) {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;

  try {
    await service.recordProgramme(selectedProgramme, state.padding, $("record-mode").value);
    $("record-dialog").close();
    $("error").hidden = true;
    await refresh();
  } catch (error) {
    $("record-dialog").close();
    showError(error);
  } finally {
    button.disabled = false;
  }
}

async function cancelRecording(id) {
  if (!confirm("Cancel or stop this recording?")) {
    return;
  }

  await service.cancel(id);
  $("error").hidden = true;
  await refresh();
}

async function clearRecordings(button) {
  const group = button.dataset.clear;

  if (clearingGroups.has(group) || (group === RecordingGroup.AI && aiQueryBusy) ||
      !confirm(CLEAR_MESSAGES[group])) {
    return;
  }

  // Keep the action disabled across background renders until the request finishes.
  clearingGroups.add(group);
  button.disabled = true;

  try {
    if (group === RecordingGroup.AI) {
      // Saving an empty query resets the AI queue and exclusions atomically.
      await service.saveAiQuery("");
      $("ai-query").value = "";
      aiQueryDirty = false;
      $("ai-query-status").textContent = "";
    } else {
      await service.clearRecordings(group);
    }
    $("error").hidden = true;
    await refresh();
  } finally {
    clearingGroups.delete(group);
    renderRecordings();
  }
}

async function deleteFiles() {
  if (deletingFiles || !confirm("Permanently delete all recorded files? Active recordings are kept.")) {
    return;
  }

  deletingFiles = true;
  $("delete-files").disabled = true;

  try {
    await service.deleteFiles(state.files, state.recordings);
    $("error").hidden = true;
  } finally {
    // Refresh even after partial failure so removed files disappear.
    await refresh();
    deletingFiles = false;
    renderRecordings();
  }
}

async function submitAiQuery(event) {
  event.preventDefault();

  if (aiQueryBusy || clearingGroups.has(RecordingGroup.AI)) {
    return;
  }

  const query = $("ai-query").value;
  aiQueryBusy = true;
  $("clear-ai-scheduled").disabled = true;
  $("ai-run").disabled = true;
  $("ai-query-status").textContent = "Saving and running…";

  try {
    await service.saveAiQuery(query);
    aiQueryDirty = $("ai-query").value !== query;

    await service.runAi();

    $("ai-query-status").textContent = "AI scheduling complete.";
    $("error").hidden = true;
    await refresh();
  } catch (error) {
    $("ai-query-status").textContent = "";
    showError(error);
  } finally {
    aiQueryBusy = false;
    $("ai-run").disabled = false;
    renderRecordings();
  }
}

function resetAiDiscovery() {
  if (aiGuideBusy || !confirm("Reset the AI guide query and search results?")) {
    return;
  }

  // Clear only local discovery state; scheduling preferences are independent.
  aiGuideResults = null;
  $("ai-guide-query").value = "";
  $("ai-guide-results").innerHTML = "";
  $("ai-guide-status").textContent = "";
}

async function submitAiDiscovery(event) {
  event.preventDefault();

  if (aiGuideBusy) {
    return;
  }

  aiGuideBusy = true;
  $("clear-ai-guide").disabled = true;
  $("ai-guide-search").disabled = true;
  $("ai-guide-status").textContent = "Searching…";

  try {
    const result = await service.discoverAi($("ai-guide-query").value);
    aiGuideResults = result.programmes;
    renderAiGuide();
    $("ai-guide-status").textContent = "Search complete.";
    $("error").hidden = true;
  } catch (error) {
    $("ai-guide-status").textContent = "";
    showError(error);
  } finally {
    aiGuideBusy = false;
    $("clear-ai-guide").disabled = false;
    $("ai-guide-search").disabled = false;
  }
}

async function recordingAction(event) {
  const button = event.target.closest("button");

  if (!button) {
    return;
  }

  try {
    if (button.dataset.filesDelete !== undefined) {
      await deleteFiles();
      return;
    }

    if (button.dataset.clear) {
      await clearRecordings(button);
      return;
    }

    if (button.dataset.channelState) {
      await service.setChannelState(button.dataset.channel, button.dataset.channelState);
      $("error").hidden = true;
      await refresh();
      return;
    }

    if (button.dataset.live) {
      await service.playLive(button.dataset.live);
      $("error").hidden = true;
      return;
    }

    if (button.dataset.fileDelete) {
      if (!confirm(`Permanently delete "${button.dataset.fileDelete}"?`)) {
        return;
      }

      await service.deleteFile(button.dataset.fileDelete);
      $("error").hidden = true;
      await refresh();
      return;
    }

    if (button.dataset.seriesDelete) {
      if (!confirm("Delete this recurring recording and cancel its scheduled episodes? Running recordings and files are kept.")) {
        return;
      }

      await service.deleteSeries(button.dataset.seriesDelete);
      $("error").hidden = true;
      await refresh();
      return;
    }

    if (button.dataset.play) {
      await service.play(button.dataset.play);
      $("error").hidden = true;
      return;
    }

    if (button.dataset.cancel) {
      await cancelRecording(button.dataset.cancel);
      return;
    }

    // AI results retain their own snapshot even if guide IDs change during polling.
    if (button.dataset.aiProgramme) {
      recordProgramme(aiGuideResults?.find(row => row.id === Number(button.dataset.aiProgramme)));
      return;
    }

    if (button.dataset.programme) {
      recordProgramme(state.programmes.find(row => row.id === Number(button.dataset.programme)));
    }
  } catch (error) {
    showError(error);
  }
}

document.querySelector(".tabs").addEventListener("click", event => {
  const tab = event.target.closest(TAB_SELECTOR);

  if (tab) {
    selectTab(tab.dataset.tab);
  }
});
document.querySelector(".tabs").addEventListener("keydown", moveTab);
document.addEventListener("click", recordingAction);
// Hide unavailable logos without leaving a broken-image placeholder.
document.addEventListener("error", event => {
  if (event.target.matches?.(".channel-icon")) {
    event.target.hidden = true;
  }
}, true);
$("record-form").addEventListener("submit", submitRecording);
$("refresh-guide").addEventListener("click", refreshSources);
$("reset-guide").addEventListener("click", resetGuide);
// Track edits separately from server state so background refreshes are safe.
$("ai-query").addEventListener("input", () => { aiQueryDirty = true; });
$("ai-query-form").addEventListener("submit", submitAiQuery);
$("ai-guide-form").addEventListener("submit", submitAiDiscovery);
$("clear-ai-guide").addEventListener("click", resetAiDiscovery);
$("record-dismiss").addEventListener("click", () => $("record-dialog").close());

for (const id of ["channel", "search", "genre"]) {
  $(id).addEventListener("input", () => {
    limit = GUIDE_PAGE_SIZE;
    renderGuide();
  });
}

for (const id of ["live-title", "live-genre", "live-programme"]) {
  $(id).addEventListener("input", () => {
    if (state) {
      renderLive();
    }
  });
}

$("more").addEventListener("click", () => {
  limit += GUIDE_PAGE_SIZE;
  renderGuide();
});

initTheme();
refresh();
setInterval(refresh, REFRESH_INTERVAL_MS);
