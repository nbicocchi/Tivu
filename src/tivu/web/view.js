import {RecordingGroup, RecordingMode, Status, ChannelState, EncodingPhase} from "./service.js";

const MILLISECONDS_PER_SECOND = 1000;
const PERCENT_MAX = 100;
const BYTES_PER_GB = 1_000_000_000;
const BYTES_PER_MB = 1_000_000;
const BYTES_PER_KB = 1_000;
const ProgrammeSource = Object.freeze({GUIDE: "programme", AI: "ai-programme"});
const PHASE_LABEL = Object.freeze({
  [Status.RECORDING]: "Downloading",
  [EncodingPhase.VERIFYING]: "Verifying",
  [EncodingPhase.ENCODING]: "Encoding"
});
const Choice = Object.freeze({CANCEL: "", CONFIRM: "confirm", DISCARD: "discard", KEEP: "keep"});
const STOP_TEXT = Object.freeze({
  [Status.RECORDING]: {
    title: "Stop recording?", details: "A kept recording continues to verification.",
    discard: "Stop and delete", keep: "Stop and keep"
  },
  [EncodingPhase.ENCODING]: {
    title: "Stop encoding?", details: "Keeping the original moves it to the recordings library.",
    discard: "Stop and delete original", keep: "Stop and keep original"
  }
});
const SOURCES = Object.freeze([
  {name: "channels", label: "Channels"},
  {name: "epg", label: "EPG"}
]);
const ENTITIES = Object.freeze({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
});
const $ = id => document.getElementById(id);
const escape = text => String(text ?? "").replace(/[&<>"']/g, c => ENTITIES[c]);

// Pick a unit that keeps small recordings from rounding to zero.
function formatSize(bytes) {
  if (bytes >= BYTES_PER_GB) {
    return `${(bytes / BYTES_PER_GB).toFixed(2)} GB`;
  }

  if (bytes >= BYTES_PER_MB) {
    return `${(bytes / BYTES_PER_MB).toFixed(2)} MB`;
  }

  if (bytes >= BYTES_PER_KB) {
    return `${(bytes / BYTES_PER_KB).toFixed(2)} kB`;
  }

  return `${bytes} B`;
}

// Read controller snapshots without owning requests or workflow state.
export function createView(service, snapshot) {
  let choicePending = false;

  function format(seconds) {
    if (seconds == null) {
      return "Unknown";
    }

    return new Intl.DateTimeFormat("en-GB", {
      timeZone: snapshot().state.timezone, dateStyle: "medium", timeStyle: "short"
    }).format(new Date(seconds * MILLISECONDS_PER_SECOND));
  }

  function channelIcon(channel) {
    if (!channel?.icon) {
      return "";
    }

    return `<img class="channel-icon" src="${escape(channel.icon)}" alt="" loading="lazy" referrerpolicy="no-referrer">`;
  }

  function recordingDetails(row, extra = "") {
    const {state} = snapshot();
    const channel = state.channels.find(channel => channel.url === row.url);
    const times = row.start != null && row.end != null
      ? `<div class="meta">${escape(channel?.name || "Unknown channel")} · ${escape(format(row.start))} → ${escape(format(row.end))}</div>` : "";

    return `<div class="channel-details">${channelIcon(channel)}
      <div class="details"><strong>${escape(row.name || row.source)}</strong>
      ${times}${extra}
      ${row.error ? `<div class="warning">${escape(row.error)}</div>` : ""}
      </div></div>`;
  }

  function recordingHTML(row) {
    const file = row.file ? `<div class="meta">${escape(row.file)}</div>` : "";

    return `<div class="item">${recordingDetails(row, file)}
      <div class="actions"><button data-cancel="${row.id}">Cancel</button></div>
      </div>`;
  }

  function programmeHTML(row, source = ProgrammeSource.GUIDE) {
    const {state} = snapshot();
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

  function activityHTML(row) {
    const label = PHASE_LABEL[row.phase];
    const progress = Number.isFinite(row.progress)
      ? Math.max(0, Math.min(PERCENT_MAX, row.progress)) : null;
    const phase = `<div class="meta">${label}${progress !== null ? ` · ${Math.round(progress)}%` : ""}</div>`;
    const encoder = row.encoder ? `<div class="meta">${escape(row.encoder)} · quality ${escape(row.quality)}</div>` : "";
    let stop = "";

    if (row.phase === Status.RECORDING) {
      stop = `<button data-stop="${escape(row.file ?? "")}" data-recording-id="${row.id}">Stop</button>`;
    } else if (row.can_stop || row.phase === EncodingPhase.ENCODING) {
      stop = `<button data-stop="${escape(row.source)}">Stop</button>`;
    }

    return `<div class="item">${recordingDetails(row, phase + encoder)}
      <div class="actions">${stop}</div>
      <progress class="${row.phase}-progress" max="${PERCENT_MAX}"${progress === null ? "" : ` value="${progress}"`}
        aria-label="${label} · ${escape(row.name || row.source)}"></progress></div>`;
  }

  function renderActivity(state) {
    const now = Date.now() / MILLISECONDS_PER_SECOND;
    const downloads = state.recordings.filter(row => row.status === Status.RECORDING).map(row => ({
      ...row, phase: Status.RECORDING, progress: PERCENT_MAX * (now - row.start) / (row.end - row.start)
    }));
    const processing = state.encoding.filter(row =>
      row.phase === EncodingPhase.VERIFYING || row.phase === EncodingPhase.ENCODING);

    $("activity").innerHTML = [...downloads, ...processing].map(activityHTML).join("") ||
      "<p>No activity.</p>";
  }

  function renderGuide() {
    const {state, limit} = snapshot();

    if (!state) {
      return;
    }

    const rows = service.guideProgrammes(state.programmes, {
      channel: $("channel").value, search: $("search").value, genre: $("genre").value
    }, Date.now() / MILLISECONDS_PER_SECOND);

    $("guide").innerHTML = rows.slice(0, limit).map(row => programmeHTML(row)).join("") ||
      "<p>No matching programmes. Source data may still be loading.</p>";
    $("more").hidden = rows.length <= limit;
  }

  function renderAiGuide() {
    const {state, aiGuideResults} = snapshot();
    $("ai-guide-section").hidden = !state.ai_enabled;

    if (aiGuideResults === null) {
      return;
    }

    // Request-local discovery results survive polling until their programmes end.
    const now = Date.now() / MILLISECONDS_PER_SECOND;
    const rows = aiGuideResults.filter(row => row.end == null || row.end > now);
    $("ai-guide-results").innerHTML = rows
      .map(row => programmeHTML(row, ProgrammeSource.AI)).join("") ||
      "<p>No matching programmes.</p>";
  }

  function renderSources() {
    const {state} = snapshot();
    const counts = SOURCES.map(({name, label}) => {
      const count = name === "channels" ? state.channels.length : state.programmes.length;
      return `<strong>${label} (${count})</strong>`;
    }).join(" · ");

    // Retain errors while showing the latest successful refresh once.
    const refreshed = state.sources.map(row => row.last_success).filter(value => value != null);
    const latest = refreshed.length ? Math.max(...refreshed) : null;
    const errors = SOURCES.map(({name, label}) => {
      const source = state.sources.find(row => row.name === name);
      return source?.error ? `<br><span class="warning">${label}: ${escape(source.error)}</span>` : "";
    }).join("");
    $("sources").innerHTML = `<p>${counts} · Last successful refresh: ${escape(format(latest))}${errors}</p>`;
  }

  function renderRecordings() {
    const {state, aiQueryDirty, aiQueryBusy, deletingFiles, clearingGroups} = snapshot();
    $("ai-section").hidden = !state.ai_enabled;
    $("ai-login").hidden = state.ai_enabled;

    // Polling must not overwrite unsaved query edits.
    if (!aiQueryDirty) {
      $("ai-query").value = state.ai_query ?? "";
    }

    $("series").innerHTML = state.series.map(row => {
      const channel = state.channels.find(channel => channel.name === row.channel);

      return `<div class="item"><div class="channel-details">${channelIcon(channel)}
        <div class="details"><strong>${escape(row.title)}</strong>
        <div class="meta">${escape(row.channel)} · All episodes</div>
        </div></div><button data-series-delete="${row.id}">Delete</button></div>`;
    }).join("");

    const groups = [
      [RecordingGroup.MANUAL, row => service.isSingleScheduled(row)],
      [RecordingGroup.AI, row => service.isAiScheduled(row)]
    ];

    for (const [id, predicate] of groups) {
      const rows = state.recordings.filter(predicate);
      const hasRules = id === RecordingGroup.MANUAL && state.series.length > 0;

      rows.sort((a, b) => a.start - b.start);
      $(`clear-${id}`).disabled = (id !== RecordingGroup.AI && !rows.length && !hasRules) ||
        clearingGroups.has(id) || (id === RecordingGroup.AI && aiQueryBusy);

      $(id).innerHTML = rows.map(recordingHTML).join("") ||
        (hasRules ? "" : "<p>No recordings.</p>");
    }

    renderActivity(state);
    // Keep inputs and published outputs protected until their job leaves the queue.
    const protectedFiles = service.protectedFiles(state.recordings, state.encoding);
    $("delete-files").disabled = deletingFiles || !state.files.some(row => !protectedFiles.has(row.name));
    $("history").innerHTML = state.files.map(row =>
      `<div class="item"><div class="details"><strong>${escape(row.name)}</strong>
        <div class="meta">${escape(format(row.modified))} · ${formatSize(row.size)}</div>
        </div><div class="actions"><button data-play="${escape(row.name)}">Play</button>
        <button data-file-delete="${escape(row.name)}"${protectedFiles.has(row.name) ? " disabled" : ""}>Delete</button></div></div>`
    ).join("") || "<p>No recorded files.</p>";
  }

  function renderChannels() {
    const {state} = snapshot();
    const selected = $("channel").value;
    const names = [...new Set(state.programmes.map(row => row.channel))].sort();
    $("channel").innerHTML = '<option value="">All channels</option>' +
      names.map(name => `<option value="${escape(name)}">${escape(name)}</option>`).join("");
    $("channel").value = names.includes(selected) ? selected : "";
  }

  function renderLive() {
    const {state} = snapshot();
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

    // Disabled channels remain independent of live filters.
    const disabled = state.channels.filter(row => row.state === ChannelState.DISABLED);
    $("disabled-count").textContent = disabled.length;
    $("disabled-channels").innerHTML = disabled.map(row =>
      `<div class="item"><div class="channel-details">${channelIcon(row)}
        <div class="details"><strong>${escape(row.name)}</strong></div></div>
        <button data-channel="${escape(row.name)}" data-channel-state="${ChannelState.ENABLED}">Enable</button></div>`
    ).join("") || "<p>No disabled channels.</p>";
  }

  function renderGenres() {
    const {state} = snapshot();
    const selected = $("genre").value;
    const genres = service.genres(state.programmes);
    $("genre").innerHTML = '<option value="">All genres</option>' +
      genres.map(name => `<option value="${escape(name)}">${escape(name)}</option>`).join("");
    $("genre").value = genres.includes(selected) ? selected : "";
  }

  function showRecording(row) {
    $("record-details").textContent =
      `${row.title} · ${row.channel}\n${format(row.start)} → ${format(row.end)}`;
    $("record-mode").value = RecordingMode.ONCE;
    $("record-dialog").showModal();
  }

  async function showChoice(title, details, primary, secondary) {
    // Keep an open prompt tied to its original action.
    if (choicePending) {
      return Choice.CANCEL;
    }

    const dialog = $("choice-dialog");
    const primaryButton = $("choice-primary");
    const secondaryButton = $("choice-secondary");
    $("choice-title").textContent = title;
    $("choice-details").textContent = details;
    primaryButton.textContent = primary.label;
    primaryButton.value = primary.value;
    secondaryButton.textContent = secondary?.label ?? "";
    secondaryButton.value = secondary?.value ?? Choice.CANCEL;
    secondaryButton.hidden = !secondary;

    // Reset the choice so Escape cancels even after a previous confirmation.
    dialog.returnValue = Choice.CANCEL;
    choicePending = true;

    try {
      dialog.showModal();
      return await new Promise(resolve => {
        dialog.addEventListener("close", () => resolve(dialog.returnValue), {once: true});
      });
    } finally {
      choicePending = false;
    }
  }

  async function confirmAction(label, details) {
    const choice = await showChoice(`${label}?`, details, {label, value: Choice.CONFIRM});
    return choice === Choice.CONFIRM;
  }

  function chooseStop(phase) {
    const {title, details, discard, keep} = STOP_TEXT[phase];
    return showChoice(title, details, {label: discard, value: Choice.DISCARD}, {label: keep, value: Choice.KEEP});
  }

  function render() {
    const {state} = snapshot();

    for (const id of ["version", "stats-version"]) {
      $(id).textContent = state.version ?? "";
    }

    $("connection").hidden = true;
    const {used, maximum} = state.storage;
    const percent = PERCENT_MAX * used / maximum;
    $("storage-usage").textContent =
      `${(used / BYTES_PER_GB).toFixed(2)} / ${(maximum / BYTES_PER_GB).toFixed(2)} GB used (${percent.toFixed(1)}%)`;
    $("ai-status").textContent = state.ai_enabled ? "Enabled" : "Disabled";
    $("configuration").textContent = state.configuration ?? "";

    renderSources();
    renderRecordings();
    renderChannels();
    renderLive();
    renderGenres();
    renderGuide();
    renderAiGuide();
  }

  return Object.freeze({
    render, renderGuide, renderLive, renderRecordings, renderAiGuide, showRecording, confirmAction, chooseStop
  });
}
