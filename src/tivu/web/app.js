import {RecorderService, RecordingGroup, Status, EncodingPhase} from "./service.js";
import {initTheme} from "./theme.js";
import {createView} from "./view.js";

const GUIDE_PAGE_SIZE = 100;
const REFRESH_INTERVAL_MS = 10_000;
const PLAYLIST_EXTENSION = ".m3u";
const RESET_MESSAGE = "Clear the guide, schedules, recurring rules and AI preferences? Configuration, video files and encoding jobs are kept.";
const TAB_SELECTOR = "[data-tab]";
const TAB_KEYS = Object.freeze({
  LEFT: "ArrowLeft", RIGHT: "ArrowRight", FIRST: "Home", LAST: "End"
});
const CLEAR_MESSAGES = Object.freeze({
  [RecordingGroup.RECURRING]: ["Delete recurring rules", "Delete all recurring rules and cancel their scheduled episodes. Running recordings and files are kept."],
  [RecordingGroup.MANUAL]: ["Clear manual queue", "Cancel all manual scheduled recordings and delete all recurring rules. Running recordings and files are kept."],
  [RecordingGroup.AI]: ["Reset AI scheduling", "Reset the AI query, scheduled AI recordings and exclusions. Running recordings and files are kept."]
});
const CLEAR_ICONS = Object.freeze({
  [RecordingGroup.RECURRING]: "trash",
  [RecordingGroup.MANUAL]: "listX",
  [RecordingGroup.AI]: "trash"
});
const clearingGroups = new Set();
const service = new RecorderService();
const $ = id => document.getElementById(id);
let state = null;
let limit = GUIDE_PAGE_SIZE;
let selectedProgramme = null;
let aiQueryDirty = false;
let aiQueryBusy = false;
let aiGuideBusy = false;
let aiGuideResults = null;
let deletingFiles = false;
let refreshingSources = false;
const view = createView(service, () => ({
  state, limit, aiQueryDirty, aiQueryBusy, aiGuideResults, deletingFiles, clearingGroups
}));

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

function showError(error) {
  $("error").textContent = error.message;
  $("error").hidden = false;
}

function downloadPlaylist(playlist, name) {
  const url = URL.createObjectURL(playlist);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${name}${PLAYLIST_EXTENSION}`;
  link.click();
  URL.revokeObjectURL(url);
}

async function refresh() {
  try {
    state = await service.refresh();
    view.render();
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
  }
}

async function resetGuide() {
  if (refreshingSources || !await view.confirmAction("Reset guide", RESET_MESSAGE, "trash")) {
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
  view.showRecording(row);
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
  if (!await view.confirmAction("Cancel recording", "Remove this recording from the schedule.", "cancel")) {
    return;
  }

  await service.cancel(id);
  $("error").hidden = true;
  await refresh();
}

async function stopRecording(button) {
  const payload = {};

  if (button.dataset.stop) {
    payload.source = button.dataset.stop;
  }

  if (button.dataset.recordingId) {
    payload.id = Number(button.dataset.recordingId);
  }

  payload.action = await view.chooseStop(payload.id ? Status.RECORDING : EncodingPhase.ENCODING);

  if (!payload.action) {
    return;
  }

  button.disabled = true;

  try {
    await service.stopRecording(payload);
    $("error").hidden = true;
    await refresh();
  } finally {
    button.disabled = false;
  }
}

async function clearRecordings(button) {
  const group = button.dataset.clear;

  if (clearingGroups.has(group) || (group === RecordingGroup.AI && aiQueryBusy) ||
      !await view.confirmAction(...CLEAR_MESSAGES[group], CLEAR_ICONS[group])) {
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
    view.renderRecordings();
  }
}

async function deleteFiles() {
  // Keep the list of files the user saw while the library continues refreshing.
  const {files, recordings, encoding} = state;
  if (deletingFiles || !await view.confirmAction("Delete all files", "Permanently delete recorded files. Active recordings are kept.", "trash")) {
    return;
  }

  deletingFiles = true;
  $("delete-files").disabled = true;

  try {
    await service.deleteFiles(files, recordings, encoding);
    $("error").hidden = true;
  } finally {
    // Refresh even after partial failure so removed files disappear.
    await refresh();
    deletingFiles = false;
    view.renderRecordings();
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
    view.renderRecordings();
  }
}

async function resetAiDiscovery() {
  if (aiGuideBusy || !await view.confirmAction("Reset AI search", "Clear the AI guide query and search results.", "trash")) {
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
    view.renderAiGuide();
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

    if (button.dataset.fileDelete) {
      if (!await view.confirmAction("Delete file", `Permanently delete "${button.dataset.fileDelete}".`, "trash")) {
        return;
      }

      await service.deleteFile(button.dataset.fileDelete);
      $("error").hidden = true;
      await refresh();
      return;
    }

    if (button.dataset.seriesDelete) {
      if (!await view.confirmAction("Delete series", "Delete this recurring recording and cancel its scheduled episodes. Running recordings and files are kept.", "trash")) {
        return;
      }

      await service.deleteSeries(button.dataset.seriesDelete);
      $("error").hidden = true;
      await refresh();
      return;
    }

    if (button.dataset.play) {
      const name = button.dataset.play;
      downloadPlaylist(await service.playlist(button.dataset.playKind, name), name);
      $("error").hidden = true;
      return;
    }

    if (button.dataset.cancel) {
      await cancelRecording(button.dataset.cancel);
      return;
    }

    if (button.dataset.stop !== undefined) {
      await stopRecording(button);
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
    view.renderGuide();
  });
}

for (const id of ["live-title", "live-genre", "live-programme"]) {
  $(id).addEventListener("input", () => {
    if (state) {
      view.renderLive();
    }
  });
}

$("more").addEventListener("click", () => {
  limit += GUIDE_PAGE_SIZE;
  view.renderGuide();
});

initTheme();
refresh();
setInterval(refresh, REFRESH_INTERVAL_MS);
