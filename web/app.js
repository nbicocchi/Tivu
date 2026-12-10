import {RecorderService, RecordingMode, Status, ChannelState} from "./service.js";

const GUIDE_PAGE_SIZE = 100;
const REFRESH_INTERVAL_MS = 10_000;
const MILLISECONDS_PER_SECOND = 1000;
const PERCENT_MAX = 100;
const BYTES_PER_GB = 1_000_000_000;
const TAB_SELECTOR = "[data-tab]";
const TAB_KEYS = Object.freeze({
  LEFT: "ArrowLeft", RIGHT: "ArrowRight", FIRST: "Home", LAST: "End"
});
const SOURCES = Object.freeze([
  {name: "channels", label: "Channels"},
  {name: "epg", label: "EPG"}
]);
const ENTITIES = Object.freeze({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
});
const service = new RecorderService();
const $ = id => document.getElementById(id);
const escape = text => String(text ?? "").replace(/[&<>"']/g, c => ENTITIES[c]);
let state = null;
let limit = GUIDE_PAGE_SIZE;
let selectedProgramme = null;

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

function localValue(seconds) {
  const parts = new Intl.DateTimeFormat("sv-SE", {
    timeZone: state.timezone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23"
  }).formatToParts(new Date(seconds * MILLISECONDS_PER_SECOND));
  const values = Object.fromEntries(parts.map(part => [part.type, part.value]));
  return `${values.year}-${values.month}-${values.day}T${values.hour}:${values.minute}`;
}

function showError(error) {
  $("error").textContent = error.message;
  $("error").hidden = false;
}

function recordingHTML(row) {
  const running = row.status === Status.RECORDING;
  const progress = Math.max(0, Math.min(
    PERCENT_MAX,
    PERCENT_MAX * (Date.now() / MILLISECONDS_PER_SECOND - row.start) / (row.end - row.start)
  ));

  return `<div class="item"><div class="details"><strong>${escape(row.name)}</strong>
    <div class="meta">${escape(format(row.start))} → ${escape(format(row.end))} · ${escape(row.status)}</div>
    ${row.file ? `<div class="meta">${escape(row.file)}</div>` : ""}
    ${row.error ? `<div class="warning">${escape(row.error)}</div>` : ""}
    ${running ? `<progress max="${PERCENT_MAX}" value="${progress}"></progress>` : ""}
    </div><div class="actions">
    ${row.file && !running ? `<a href="/recordings/${row.id}/download">Download</a>` : ""}
    ${service.isPending(row) ? `<button data-cancel="${row.id}">${running ? "Stop" : "Cancel"}</button>` : ""}
    </div></div>`;
}

function programmeHTML(row) {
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
    <div class="meta">${escape((row.categories ?? []).join(" · ") || "Genre unavailable")}</div>
    <details><summary>Description</summary><p>${escape(row.description || "No description available.")}</p></details>
    </div></div><button data-programme="${row.id}" ${scheduled || !row.end ? "disabled" : ""}>${label}</button></div>`;
}

function renderGuide() {
  if (!state) {
    return;
  }

  const channel = $("channel").value;
  const search = $("search").value.toLowerCase();
  const date = $("date").value;
  const genre = $("genre").value;
  // Match either programme titles or channel names.
  const rows = state.programmes.filter(row =>
    (!channel || row.channel === channel) &&
    [row.title, row.channel].some(value => (value ?? "").toLowerCase().includes(search)) &&
    service.matchesGenre(row, genre) &&
    (!date || localValue(row.start).startsWith(date)));

  $("guide-count").textContent = `${rows.length} programmes · showing ${Math.min(limit, rows.length)}`;
  $("guide").innerHTML = rows.slice(0, limit).map(programmeHTML).join("") ||
    "<p>No matching programmes. Source data may still be loading.</p>";
  $("more").hidden = rows.length <= limit;
}

function renderSources() {
  $("sources").innerHTML = SOURCES.map(({name, label}) => {
    const source = state.sources.find(row => row.name === name);
    const count = name === "channels" ? state.channels.length : state.programmes.length;
    return `<p><strong>${label} (${count})</strong> · Last successful refresh:
      ${escape(format(source?.last_success))}${source?.error ? `<br><span class="warning">${escape(source.error)}</span>` : ""}</p>`;
  }).join("");
}

function renderRecordings() {
  $("series").innerHTML = state.series.map(row =>
    `<div class="item"><div class="details"><strong>${escape(row.title)}</strong>
      <div class="meta">${escape(row.channel)} · All episodes</div>
      </div><button data-series-delete="${row.id}">Delete</button></div>`
  ).join("") || "<p>No recurring recordings.</p>";

  const groups = [
    ["active", row => row.status === Status.RECORDING],
    ["scheduled", row => service.isSingleScheduled(row)]
  ];

  for (const [id, predicate] of groups) {
    const rows = state.recordings.filter(predicate);

    if (id === "scheduled") {
      rows.sort((a, b) => a.start - b.start);
    }

    $(id).innerHTML = rows.map(recordingHTML).join("") || "<p>No recordings.</p>";
  }

  // Use disk contents so every retained recording attempt is playable.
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
  const genres = service.genres(rows.flatMap(row => row.programme ? [row.programme] : []));
  $("live-genre").innerHTML = '<option value="">All genres</option>' +
    genres.map(name => `<option value="${escape(name)}">${escape(name)}</option>`).join("");
  $("live-genre").value = genres.includes(selected) ? selected : "";

  const filtered = service.filterChannels(rows, $("live-title").value, $("live-genre").value);
  $("live-channels").innerHTML = filtered.map(row =>
    `<div class="item"><div class="channel-details">
      ${channelIcon(row)}
      <div class="details"><strong>${escape(row.name)}</strong>
      <div class="meta">${escape(row.programme?.title || "Programme unavailable")}</div>
      ${row.programme ? `<div class="meta">${escape(format(row.programme.start))} → ${escape(format(row.programme.end))}</div>` : ""}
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
    $("connection").textContent = "Connected";
    $("recordings-directory").textContent = state.recordings_directory;
    const {used, maximum} = state.storage;
    const percent = PERCENT_MAX * used / maximum;
    $("storage-usage").value = Math.min(PERCENT_MAX, percent);
    $("storage-details").textContent =
      `(${(used / BYTES_PER_GB).toFixed(1)} / ${(maximum / BYTES_PER_GB).toFixed(1)} GB · ${percent.toFixed(1)}%)`;
    renderSources();
    renderRecordings();
    renderChannels();
    renderLive();
    renderGenres();
    renderGuide();
  } catch (error) {
    $("connection").textContent = "Disconnected · retrying";
    showError(error);
  }
}

function recordProgramme(id) {
  const row = state.programmes.find(programme => programme.id === Number(id));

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

async function recordingAction(event) {
  const button = event.target.closest("button");

  if (!button) {
    return;
  }

  try {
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

    if (button.dataset.programme) {
      await recordProgramme(button.dataset.programme);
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
$("record-dismiss").addEventListener("click", () => $("record-dialog").close());

for (const id of ["channel", "search", "date", "genre"]) {
  $(id).addEventListener("input", () => {
    limit = GUIDE_PAGE_SIZE;
    renderGuide();
  });
}

for (const id of ["live-title", "live-genre"]) {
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

refresh();
setInterval(refresh, REFRESH_INTERVAL_MS);
