import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {RecorderAPI} from "../src/tivu/web/api.js";
import {RecorderService, RecordingGroup, RecordingMode, RecordingOrigin, Status, ChannelState, ProgrammeFilter} from "../src/tivu/web/service.js";

const JSON_TYPE = "application/json";
const PROGRAMME = Object.freeze({
  id: 1, title: "Test", url: "https://example.com/live", start: 1000, end: 2000
});

test("service sends API commands with their payloads", async context => {
  const result = {ok: true, programmes: [PROGRAMME]};
  const requests = [];
  context.mock.method(globalThis, "fetch", async (path, options) => {
    requests.push([path, options.method, options.headers["Content-Type"], JSON.parse(options.body)]);
    return {ok: true, json: async () => result};
  });
  const service = new RecorderService();
  const name = "Recorded programme.ts";
  const channel = "Channel One";
  const query = "Classic films\nDocumentaries";
  const commands = [
    ["resetGuide", [], "/api/reset", {}],
    ["refreshSources", [], "/api/refresh", {}],
    ["schedule", [PROGRAMME], "/api/recordings", PROGRAMME],
    ["deleteSeries", [1], "/api/series/1/delete", {}],
    ["cancel", [1], "/api/recordings/1/cancel", {}],
    ["stopRecording", [{source: name}], "/api/recordings/stop", {source: name}],
    ["saveAiQuery", [query], "/api/ai/query", {query}],
    ["runAi", [], "/api/ai/run", {}],
    ["discoverAi", [query], "/api/ai/discover", {query}],
    ["play", [name], "/api/play", {name}],
    ["playLive", [channel], "/api/live", {channel}],
    ["setChannelState", [channel, ChannelState.DISABLED], "/api/channels/state",
      {channel, state: ChannelState.DISABLED}],
    ["deleteFile", [name], "/api/files/delete", {name}],
    ...Object.values(RecordingGroup).map(group =>
      ["clearRecordings", [group], "/api/recordings/clear", {group}])
  ];

  // Check routing once per command; workflow tests below cover side effects.
  for (const [method, args, path, payload] of commands) {
    requests.length = 0;
    assert.deepEqual(await service[method](...args), result, method);
    assert.deepEqual(requests, [[path, "POST", JSON_TYPE, payload]], method);
  }
});

test("API reads state", async context => {
  const state = {recordings: []};
  const fetch = context.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/state");
    assert.equal(options.method, "GET");
    return {ok: true, json: async () => state};
  });

  assert.deepEqual(await new RecorderAPI().state(), state);
  assert.equal(fetch.mock.callCount(), 1);
});

test("API sends JSON and reports errors", async context => {
  context.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/recordings");
    assert.equal(options.method, "POST");
    assert.equal(options.headers["Content-Type"], JSON_TYPE);
    assert.deepEqual(JSON.parse(options.body), PROGRAMME);
    return {ok: false, json: async () => ({error: "Invalid schedule"})};
  });

  await assert.rejects(new RecorderAPI().schedule(PROGRAMME), /Invalid schedule/);
});

test("service applies programme padding", async () => {
  let scheduled;
  const api = {
    schedule: async payload => {
      scheduled = payload;
      return {id: 1};
    }
  };
  const service = new RecorderService(api);
  await service.recordProgramme(PROGRAMME, {start: 60, end: 120});
  assert.deepEqual(scheduled, {
    name: PROGRAMME.title, url: PROGRAMME.url, start: 940, end: 2120
  });
});

test("service schedules all episodes on the selected channel", async () => {
  let scheduled;
  const service = new RecorderService({
    schedule: async payload => { scheduled = payload; }
  });
  await service.recordProgramme(
    {...PROGRAMME, channel: "Channel One"}, {start: 60, end: 120}, RecordingMode.SERIES
  );
  assert.deepEqual(scheduled, {
    name: PROGRAMME.title, url: PROGRAMME.url, start: 940, end: 2120,
    mode: RecordingMode.SERIES, channel: "Channel One"
  });
});

test("service recognizes pending programmes", () => {
  const service = new RecorderService({});
  const scheduled = {...PROGRAMME, status: Status.SCHEDULED};
  assert.equal(service.isScheduled(PROGRAMME, [scheduled]), true);
  assert.equal(service.isPending({...scheduled, status: Status.RECORDING}), true);
  assert.equal(service.isPending({...scheduled, status: "completed"}), false);
  assert.equal(service.isScheduled(PROGRAMME, [{...scheduled, url: "https://other.example/live"}]), false);
});

test("scheduled list includes only one-off recordings", () => {
  const service = new RecorderService({});
  const scheduled = {...PROGRAMME, status: Status.SCHEDULED};
  assert.equal(service.isSingleScheduled(scheduled), true);
  assert.equal(service.isSingleScheduled({...scheduled, series_id: null}), true);
  assert.equal(service.isSingleScheduled({...scheduled, series_id: 1}), false);
  assert.equal(service.isSingleScheduled({...scheduled, status: Status.RECORDING}), false);
  assert.equal(service.isSingleScheduled({...scheduled, status: "completed"}), false);
});

test("AI schedules appear only in their own scheduled group", () => {
  const service = new RecorderService({});
  const row = {...PROGRAMME, status: Status.SCHEDULED, origin: RecordingOrigin.AI};
  assert.equal(service.isSingleScheduled(row), false);
  assert.equal(service.isAiScheduled(row), true);
  assert.equal(service.isAiScheduled({...row, origin: RecordingOrigin.MANUAL}), false);
  assert.equal(service.isAiScheduled({...row, status: Status.RECORDING}), false);
  assert.equal(service.isAiScheduled({...row, status: "cancelled"}), false);
});

test("live channels show current and upcoming programmes and keep every channel", () => {
  const service = new RecorderService({});
  const channels = [
    {name: "Channel One", url: PROGRAMME.url},
    {name: "No guide", url: "https://example.com/no-guide"}
  ];
  const programmes = [
    {...PROGRAMME, start: 500, end: PROGRAMME.start},
    {...PROGRAMME, start: 900, end: null},
    {...PROGRAMME, title: "Future", start: PROGRAMME.end, end: 3000},
    PROGRAMME
  ];
  assert.deepEqual(service.liveChannels(channels, programmes, PROGRAMME.start), [
    {...channels[0], programme: PROGRAMME, upcoming: [programmes[2]]},
    {...channels[1], programme: undefined, upcoming: []}
  ]);
  assert.deepEqual(service.liveChannels(channels, [PROGRAMME], PROGRAMME.end), [
    {...channels[0], programme: undefined, upcoming: []},
    {...channels[1], programme: undefined, upcoming: []}
  ]);
  assert.deepEqual(service.liveChannels([], programmes, PROGRAMME.start), []);
});

test("upcoming programmes include the one-hour boundary and sort by start", () => {
  const service = new RecorderService({});
  const hour = 60 * 60;
  const now = PROGRAMME.start;
  const channel = {name: "Channel One", url: PROGRAMME.url};
  const boundary = {...PROGRAMME, start: now + hour, end: null, categories: ["Film"]};
  const next = {...PROGRAMME, start: now + 1};
  const later = {...PROGRAMME, start: now + hour + 1};
  const rows = service.liveChannels([channel], [later, boundary, next, PROGRAMME], now);

  assert.equal(rows[0].programme, PROGRAMME);
  assert.deepEqual(rows[0].upcoming, [next, boundary]);
  assert.deepEqual(service.filterChannels(rows, "", "Film"), rows);
  assert.deepEqual(service.filterChannels(rows, "", "Sport"), []);
});

test("service keeps files protected by recording or encoding", async () => {
  const deleted = [];
  const service = new RecorderService({
    deleteFile: async name => { deleted.push(name); }
  });
  const files = [
    {name: "Finished.ts"}, {name: "Active.ts"}, {name: "Failed.ts"},
    {name: "Encoding.ts"}, {name: "Encoded.mkv"}
  ];
  const recordings = [
    {file: "Active.ts", status: Status.RECORDING},
    {file: "Finished.ts", status: "completed"}
  ];

  const encoding = [{source: "Encoding.ts", output: "Encoded.mkv"}];
  await service.deleteFiles(files, recordings, encoding);
  assert.deepEqual(deleted, ["Finished.ts", "Failed.ts"]);
  await service.deleteFiles([], recordings, encoding);
  assert.equal(deleted.length, 2);
});

test("channel filters search names and displayed programme titles", () => {
  const service = new RecorderService({});
  const channels = [
    {name: "Cinema One", programme: {title: "Evening news", categories: ["Film", "Drama"]}},
    {name: "News", programme: {title: "Cinema show", categories: ["News"]}},
    {name: "No guide"},
    {name: "Documentaries", upcoming: [{title: "Cinema history", categories: ["Film"]}, {}]}
  ];

  assert.deepEqual(service.filterChannels(channels, " CINEMA ", ""), [
    channels[0], channels[1], channels[3]
  ]);
  assert.deepEqual(service.filterChannels(channels, " EVENING ", ""), [channels[0]]);
  assert.deepEqual(service.filterChannels(channels, " HISTORY ", ""), [channels[3]]);
  assert.deepEqual(service.filterChannels(channels, "missing", ""), []);
  assert.deepEqual(service.filterChannels(channels, "", "Drama"), [channels[0]]);
  assert.deepEqual(service.filterChannels(channels, "Cinema", "News"), [channels[1]]);
  assert.deepEqual(service.filterChannels(channels, "No guide", ""), [channels[2]]);
  assert.deepEqual(service.filterChannels(channels, "", "Film"), [channels[0], channels[3]]);
  assert.deepEqual(service.filterChannels(channels, "history", "", ProgrammeFilter.WITH), [channels[3]]);
  assert.deepEqual(service.filterChannels(channels, "history", "", ProgrammeFilter.WITHOUT), []);
  assert.deepEqual(service.filterChannels(channels, "", ""), channels);
});

test("channel filters match displayed programme availability", () => {
  const service = new RecorderService({});
  const channels = [
    {name: "Current", programme: PROGRAMME, upcoming: []},
    {name: "Upcoming", upcoming: [{...PROGRAMME, categories: ["Film"]}]},
    {name: "No guide", upcoming: []},
    {name: "Missing guide"}
  ];

  assert.deepEqual(service.filterChannels(channels, "", "", ProgrammeFilter.ALL), channels);
  assert.deepEqual(service.filterChannels(channels, "", "", ProgrammeFilter.WITH), channels.slice(0, 2));
  assert.deepEqual(service.filterChannels(channels, "", "", ProgrammeFilter.WITHOUT), channels.slice(2));
  assert.deepEqual(service.filterChannels(channels, "Upcoming", "Film", ProgrammeFilter.WITH), [channels[1]]);
  assert.deepEqual(service.filterChannels(channels, "", "Film", ProgrammeFilter.WITHOUT), []);
});

test("service lists unique sorted EPG genres", () => {
  const service = new RecorderService({});
  assert.deepEqual(service.genres([
    {categories: ["Sport", "Film"]}, {categories: ["Film", "Commedia"]}, {}
  ]), ["Commedia", "Film", "Sport"]);
  assert.deepEqual(service.genres([]), []);
});

test("service matches every programme genre", () => {
  const service = new RecorderService({});
  const programme = {categories: ["Film", "Commedia"]};
  assert.equal(service.matchesGenre(programme, "Film"), true);
  assert.equal(service.matchesGenre(programme, "Commedia"), true);
  assert.equal(service.matchesGenre(programme, "Sport"), false);
  assert.equal(service.matchesGenre(programme, ""), true);
  assert.equal(service.matchesGenre({}, ""), true);
  assert.equal(service.matchesGenre({}, "Film"), false);
});

let dashboardCount = 0;

async function dashboard(context) {
  const elements = new Map();
  const listeners = new Map();
  const element = id => {
    if (!elements.has(id)) {
      elements.set(id, {
        value: "", innerHTML: "",
        addEventListener: (name, listener) => listeners.set(`${id}:${name}`, listener)
      });
    }

    return elements.get(id);
  };
  globalThis.document = {
    documentElement: {dataset: {}},
    getElementById: element,
    querySelector: element,
    addEventListener: (name, listener) => listeners.set(name, listener)
  };
  context.after(() => { delete globalThis.document; });
  globalThis.window = {
    localStorage: {getItem: () => null},
    matchMedia: () => ({matches: true, addEventListener: () => {}})
  };
  context.after(() => { delete globalThis.window; });
  const now = 1500;
  const millisecondsPerSecond = 1000;
  context.mock.method(Date, "now", () => now * millisecondsPerSecond);
  let poll;
  const configText = '# Keep comments\n[storage]\nrecordings_directory = "recordings"\n' +
    '[llm]\n[[llm.endpoints]]\ndriver = "openai"\nmodel = "<test>&"\n';
  const state = {
    channels: [
      {name: "Logo channel", url: PROGRAMME.url, icon: 'https://example.com/logo.png?a=1&b="2"'},
      {name: "No logo", url: "https://example.com/no-logo"},
      {name: "Disabled channel", state: ChannelState.DISABLED}
    ],
    programmes: [
      {...PROGRAMME, channel: "Logo channel"},
      {...PROGRAMME, id: 2, title: "No logo programme", url: "https://example.com/no-logo"},
      {...PROGRAMME, id: 3, title: "Finished programme", url: "", end: now - 1},
      {...PROGRAMME, id: 4, title: "Just ended programme", url: "", end: now},
      {...PROGRAMME, id: 5, title: "Future programme", url: "https://example.com/no-logo", start: now + 1},
      {...PROGRAMME, id: 6, title: "Earlier programme", url: "", start: PROGRAMME.start - 1}
    ],
    sources: [], recordings: [], series: [], files: [], encoding: [],
    ai_query: "Classic films", ai_enabled: false,
    storage: {used: 25_000_000_000, maximum: 100_000_000_000}, timezone: "UTC",
    configuration: configText, version: "0.1.0"
  };
  const response = {ok: true, json: async () => state};
  context.mock.method(globalThis, "setInterval", callback => { poll = callback; });
  context.mock.method(globalThis, "fetch", async () => response);
  globalThis.confirm = () => true;
  context.after(() => { delete globalThis.confirm; });

  // Reload controller state for each scenario; imported service/view code stays shared.
  await import(`../src/tivu/web/app.js?test=${dashboardCount++}`);
  await new Promise(resolve => setImmediate(resolve));
  return {elements, element, listeners, state, response, poll: () => poll(), now, configText};
}

test("dashboard follows login changes and preserves unsaved queries", async context => {
  const {element, listeners, state, poll, configText} = await dashboard(context);
  assert.equal(element("ai-section").hidden, true);
  assert.equal(element("ai-login").hidden, false);
  assert.equal(element("ai-status").textContent, "Disabled");
  assert.equal(element("configuration").textContent, configText);
  assert.equal(element("version").textContent, "0.1.0");
  assert.equal(element("stats-version").textContent, "0.1.0");
  assert.equal(element("ai-guide-section").hidden, true);
  state.ai_enabled = true;
  await poll();
  assert.equal(element("ai-status").textContent, "Enabled");
  assert.equal(element("ai-section").hidden, false);
  assert.equal(element("ai-guide-section").hidden, false);
  assert.equal(element("ai-login").hidden, true);
  state.ai_enabled = false;
  await poll();
  assert.equal(element("ai-status").textContent, "Disabled");
  assert.equal(element("ai-section").hidden, true);
  assert.equal(element("ai-guide-section").hidden, true);
  assert.equal(element("ai-login").hidden, false);
  assert.equal(element("ai-query").value, state.ai_query);
  element("ai-query").value = "Unsaved query";
  listeners.get("ai-query:input")();
  await poll();
  assert.equal(element("ai-query").value, "Unsaved query");
});

test("dashboard shows encoding and verification progress", async context => {
  const {elements, element, state, poll} = await dashboard(context);
  state.encoding = [
    {source: "<video>.ts", output: "<video>.ts.encoded.mkv",
      encoder: "libx264", quality: 26, phase: "encoding", progress: 35.5},
    {source: "next.ts", output: "next.ts.encoded.mkv",
      encoder: "hevc_nvenc", quality: 26, phase: "pending", progress: null}
  ];
  await poll();
  assert.equal(elements.has("encoding-section"), false);
  assert.equal(elements.has("encoding"), false);
  let html = element("active").innerHTML;
  assert.match(html, /&lt;video&gt;\.ts/);
  assert.doesNotMatch(html, /<video>/);
  assert.match(html, /Encoding · 36%/);
  assert.match(html, /libx264 · quality 26/);
  assert.match(html, /<progress[^>]*value="35.5"/);
  assert.match(html, /class="encoding-progress"/);
  assert.doesNotMatch(html, /No recordings/);
  assert.match(html, /Queued/);
  assert.equal((html.match(/<progress/g) ?? []).length, 1);
  state.encoding[0].phase = "verifying";
  state.encoding[0].progress = 12;
  await poll();
  html = element("active").innerHTML;
  assert.match(html, /Verifying · 12%/);
  assert.match(html, /class="verification-progress"/);
  assert.doesNotMatch(html, /class="encoding-progress"/);
  assert.match(html, /<progress[^>]*value="12"/);
  state.files = [{name: "<video>.ts", modified: 1500, size: 100}];
  await poll();
  assert.match(element("history").innerHTML, /data-file-delete="&lt;video&gt;\.ts" disabled/);
  assert.equal(element("delete-files").disabled, true);
  state.encoding = [];
  await poll();
  assert.equal(element("active").innerHTML, "<p>No recordings.</p>");
});

test("recording progress resets for encoding in the same section", async context => {
  const {element, state, poll} = await dashboard(context);
  state.recordings = [{
    ...PROGRAMME, name: "Test recording", status: Status.RECORDING, file: "test.ts"
  }];
  await poll();
  assert.match(element("active").innerHTML, /Recording · 50%/);
  assert.match(element("active").innerHTML, /data-stop="test.ts" data-recording-id="1">Stop/);
  assert.doesNotMatch(element("active").innerHTML, /encoding-progress/);
  state.recordings = [];
  state.encoding = [{
    source: "test.ts", output: "test.ts.encoded.mkv",
    encoder: "libx264", quality: 26, phase: "encoding", progress: 0
  }];
  await poll();
  const active = element("active").innerHTML;
  assert.match(active, /Encoding · 0%/);
  assert.match(active, /data-stop="test.ts">Stop/);
  assert.match(active, /class="encoding-progress"[^>]*value="0"/);
  assert.equal((active.match(/class="item"/g) ?? []).length, 1);
  state.encoding[0].phase = "verifying";
  await poll();
  assert.match(element("active").innerHTML, /Verifying · 0%/);
  assert.match(element("active").innerHTML, /data-stop="test.ts">Stop/);
  assert.match(element("active").innerHTML, /class="verification-progress"/);
  state.recordings = [{
    ...PROGRAMME, id: 2, name: "Another recording", status: Status.RECORDING
  }];
  await poll();
  assert.match(element("active").innerHTML, /Another recording/);
  assert.match(element("active").innerHTML, /Verifying · 0%/);
});

test("dashboard renders logos, programme filters and expired guide rows", async context => {
  const {elements, element, listeners, poll} = await dashboard(context);
  const html = element("live-channels").innerHTML;
  assert.match(html, /src="https:\/\/example.com\/logo.png\?a=1&amp;b=&quot;2&quot;"/);
  assert.ok(html.indexOf('class="channel-icon"') < html.indexOf("<strong>Logo channel</strong>"));
  assert.equal((html.match(/<img /g) ?? []).length, 1);
  assert.match(html, /<strong>No logo<\/strong>/);
  assert.match(html, /Test · 1 Jan 1970, 00:16 → 1 Jan 1970, 00:33<\/div>/);
  assert.match(html, /Up next: Future programme/);
  assert.doesNotMatch(html, /Up next: Finished programme/);
  assert.match(html, /data-channel-state="disabled">Disable<\/button>/);
  assert.doesNotMatch(html, /Disabled channel/);
  assert.match(element("disabled-channels").innerHTML, /<strong>Disabled channel<\/strong>/);
  assert.match(element("disabled-channels").innerHTML, /data-channel-state="enabled">Enable<\/button>/);
  assert.equal(element("disabled-count").textContent, 1);
  assert.equal(element("delete-files").disabled, true);

  // Availability changes rerender immediately and survive polling.
  element("live-programme").value = ProgrammeFilter.WITHOUT;
  listeners.get("live-programme:input")();
  assert.match(element("live-channels").innerHTML, /No matching channels/);
  await poll();
  assert.match(element("live-channels").innerHTML, /No matching channels/);
  assert.equal(element("live-programme").value, ProgrammeFilter.WITHOUT);
  assert.match(element("disabled-channels").innerHTML, /Disabled channel/);

  element("live-programme").value = ProgrammeFilter.WITH;
  listeners.get("live-programme:input")();
  assert.equal(element("live-channels").innerHTML, html);
  element("live-programme").value = ProgrammeFilter.ALL;
  listeners.get("live-programme:input")();

  const guide = element("guide").innerHTML;
  assert.equal(elements.has("date"), false);
  assert.equal(element("sources").innerHTML,
    "<p><strong>Channels (3)</strong> · <strong>EPG (6)</strong> · Last successful refresh: Unknown</p>");
  assert.equal(element("storage-usage").textContent, "25.00 / 100.00 GB used (25.0%)");
  assert.equal((guide.match(/<img /g) ?? []).length, 1);
  assert.ok(guide.indexOf('class="channel-icon"') < guide.indexOf("<strong>Test</strong>"));
  assert.match(guide, /<strong>No logo programme<\/strong>/);
  assert.doesNotMatch(guide, /<strong>Finished programme<\/strong>/);
  assert.doesNotMatch(guide, /<strong>Just ended programme<\/strong>/);
  assert.match(guide, /<strong>Future programme<\/strong>/);
  assert.equal(elements.has("guide-count"), false);
  assert.ok(guide.indexOf("<strong>Earlier programme</strong>") < guide.indexOf("<strong>Test</strong>"));
  assert.ok(guide.indexOf("<strong>Test</strong>") < guide.indexOf("<strong>Future programme</strong>"));

  // Search matches either title or channel while retaining the channel filter.
  element("search").value = "LOGO CHANNEL";
  listeners.get("search:input")();
  assert.match(element("guide").innerHTML, /<strong>Test<\/strong>/);
  assert.doesNotMatch(element("guide").innerHTML, /<strong>No logo programme<\/strong>/);

  element("search").value = "NO LOGO PROGRAMME";
  listeners.get("search:input")();
  assert.match(element("guide").innerHTML, /<strong>No logo programme<\/strong>/);
  assert.doesNotMatch(element("guide").innerHTML, /<strong>Test<\/strong>/);

  element("channel").value = "Logo channel";
  listeners.get("channel:input")();
  assert.match(element("guide").innerHTML, /No matching programmes/);

  element("channel").value = "";
  element("search").value = "";
  listeners.get("search:input")();
  assert.equal(element("guide").innerHTML, guide);

  const image = {matches: selector => selector === ".channel-icon", hidden: false};
  listeners.get("error")({target: image});
  assert.equal(image.hidden, true);
});

test("channel search retains channels matching live or upcoming titles", async context => {
  const {element, listeners, poll} = await dashboard(context);

  // Keep the whole channel card when either displayed programme matches.
  for (const search of [" NO LOGO PROGRAMME ", " FUTURE PROGRAMME "]) {
    element("live-title").value = search;
    listeners.get("live-title:input")();
    await poll();

    const html = element("live-channels").innerHTML;
    assert.match(html, /<strong>No logo<\/strong>/);
    assert.match(html, /No logo programme/);
    assert.match(html, /Up next: Future programme/);
    assert.doesNotMatch(html, /<strong>Logo channel<\/strong>/);
  }
});

test("recording groups render rules, schedules and channel fallbacks", async context => {
  const {element, state, poll} = await dashboard(context);
  for (const group of [RecordingGroup.MANUAL, RecordingGroup.AI]) {
    assert.equal(element(`clear-${group}`).disabled, group === RecordingGroup.MANUAL);
  }
  assert.equal(element("scheduled").innerHTML, "<p>No recordings.</p>");
  assert.equal(element("series").innerHTML, "");

  // Recurring rules alone must enable cancellation for the manual box.
  state.series = [{id: 1, title: "Series", channel: "Logo channel"}];
  await poll();
  assert.equal(element("clear-scheduled").disabled, false);
  assert.equal(element("clear-ai-scheduled").disabled, false);
  assert.doesNotMatch(element("scheduled").innerHTML, /No recordings/);
  assert.doesNotMatch(element("series").innerHTML, /No recordings/);

  Object.assign(state, {
    series: [],
    recordings: [{...PROGRAMME, name: "Manual", status: Status.SCHEDULED}]
  });
  await poll();
  assert.doesNotMatch(element("scheduled").innerHTML, /No recordings/);
  assert.equal(element("series").innerHTML, "");

  Object.assign(state, {
    series: [{id: 1, title: "Series", channel: "Logo channel"}],
    recordings: [
      {...PROGRAMME, name: "Manual", status: Status.SCHEDULED},
      {...PROGRAMME, id: 2, name: "AI", status: Status.SCHEDULED, origin: RecordingOrigin.AI}
    ]
  });
  await poll();

  assert.match(element("series").innerHTML, /class="channel-details"/);
  assert.match(element("series").innerHTML, /src="https:\/\/example.com\/logo.png\?a=1&amp;b=&quot;2&quot;"/);

  for (const group of [RecordingGroup.MANUAL, RecordingGroup.AI]) {
    assert.equal(element(`clear-${group}`).disabled, false);
  }

  // Scheduled rows share guide logos and show channel names before their dates.
  for (const id of [RecordingGroup.MANUAL, RecordingGroup.AI]) {
    const scheduled = element(id).innerHTML;
    assert.match(scheduled, /class="channel-details"/);
    assert.match(scheduled, /src="https:\/\/example.com\/logo.png\?a=1&amp;b=&quot;2&quot;"/);
    assert.match(scheduled, /Logo channel · 1 Jan 1970, 00:16 → 1 Jan 1970, 00:33/);
    assert.doesNotMatch(scheduled, /· scheduled/);
  }

  state.recordings.push(
    {...PROGRAMME, id: 3, name: "No logo", url: "https://example.com/no-logo", status: Status.SCHEDULED},
    {...PROGRAMME, id: 4, name: "Missing channel", url: "https://example.com/missing", status: Status.SCHEDULED}
  );
  await poll();
  assert.equal((element("scheduled").innerHTML.match(/<img /g) ?? []).length, 1);
  assert.match(element("scheduled").innerHTML, /No logo · 1 Jan 1970/);
  assert.match(element("scheduled").innerHTML, /Unknown channel · 1 Jan 1970/);
});

test("recorded files display sizes in GB", async context => {
  const {element, state, poll, now} = await dashboard(context);
  state.files = [{name: "Saved.ts", modified: now, size: 2_500_000_000}];
  await poll();

  assert.match(element("history").innerHTML, /2\.50 GB/);
  assert.doesNotMatch(element("history").innerHTML, /bytes/);
});

test("active recordings share scheduled channel details and retain controls", async context => {
  const {element, state, poll} = await dashboard(context);
  state.recordings = [{
    ...PROGRAMME, name: "Running", status: Status.RECORDING,
    file: "running.ts", error: "Capture warning"
  }];
  await poll();

  const active = element("active").innerHTML;
  assert.match(active, /class="channel-details"/);
  assert.match(active, /src="https:\/\/example.com\/logo.png\?a=1&amp;b=&quot;2&quot;"/);
  assert.match(active, /<strong>Running<\/strong>/);
  assert.match(active, /Logo channel · 1 Jan 1970, 00:16 → 1 Jan 1970, 00:33/);
  assert.match(active, /<progress max="100" value="50"><\/progress>/);
  assert.match(active, /data-stop="running.ts" data-recording-id="1">Stop<\/button>/);
  assert.doesNotMatch(active, /<div class="meta">running\.ts/);
  assert.match(active, /<div class="warning">Capture warning<\/div>/);
  assert.doesNotMatch(active, /Download/);

  // Missing channel metadata must not hide active captures or their controls.
  state.recordings.push(
    {...PROGRAMME, id: 2, name: "No logo", url: "https://example.com/no-logo", status: Status.RECORDING},
    {...PROGRAMME, id: 3, name: "Missing channel", url: "https://example.com/missing", status: Status.RECORDING}
  );
  await poll();

  const fallback = element("active").innerHTML;
  assert.equal((fallback.match(/<img /g) ?? []).length, 1);
  assert.match(fallback, /No logo · 1 Jan 1970/);
  assert.match(fallback, /Unknown channel · 1 Jan 1970/);
  assert.equal((fallback.match(/>Stop<\/button>/g) ?? []).length, state.recordings.length);
});

test("manual queue clearing requires confirmation and leaves AI schedules", async context => {
  const {elements, element, listeners, state, poll, response} = await dashboard(context);
  state.series = [{id: 1, title: "Series", channel: "Logo channel"}];
  state.recordings = [
    {...PROGRAMME, name: "Manual", status: Status.SCHEDULED},
    {...PROGRAMME, id: 2, name: "AI", status: Status.SCHEDULED, origin: RecordingOrigin.AI}
  ];
  await poll();
  // Bulk actions require confirmation; rejected confirmations never send requests.
  globalThis.confirm = () => false;
  let requested = false;
  context.mock.method(globalThis, "fetch", async (path, options) => {
    if (path === "/api/state") {
      return response;
    }

    requested = true;
    assert.equal(path, "/api/recordings/clear");
    assert.deepEqual(JSON.parse(options.body), {group: RecordingGroup.MANUAL});
    assert.equal(element("clear-scheduled").disabled, true);
    state.recordings = state.recordings.filter(row => row.origin === RecordingOrigin.AI);
    state.series = [];
    return {ok: true, json: async () => ({ok: true})};
  });
  const clearButton = element("clear-scheduled");
  clearButton.dataset = {clear: RecordingGroup.MANUAL};
  await listeners.get("click")({
    target: {closest: () => clearButton}
  });
  assert.equal(requested, false);

  globalThis.confirm = () => true;
  await listeners.get("click")({target: {closest: () => clearButton}});
  assert.equal(requested, true);
  assert.equal(clearButton.disabled, true);
  assert.equal(element("clear-ai-scheduled").disabled, false);
  assert.equal(elements.has("clear-series"), false);
});

test("Stop confirms deletion and targets only the selected recording", async context => {
  const {element, listeners, state, response, poll} = await dashboard(context);
  const requests = [];
  const button = {dataset: {stop: "capture.ts", recordingId: "7"}, disabled: false};
  context.mock.method(globalThis, "fetch", async (path, options) => {
    if (path === "/api/state") {
      return response;
    }

    assert.equal(path, "/api/recordings/stop");
    assert.equal(button.disabled, true);
    requests.push(JSON.parse(options.body));
    return {ok: true, json: async () => ({ok: true})};
  });
  globalThis.confirm = message => {
    assert.match(message, /permanently delete/);
    return false;
  };
  await listeners.get("click")({target: {closest: () => button}});
  assert.deepEqual(requests, []);
  assert.equal(button.disabled, false);

  globalThis.confirm = () => true;
  await listeners.get("click")({target: {closest: () => button}});
  assert.deepEqual(requests, [{source: "capture.ts", id: 7}]);
  assert.equal(button.disabled, false);

  for (const phase of ["pending", "encoding", "verifying", "ready", "paused"]) {
    button.dataset = {stop: `${phase}.ts`};
    await listeners.get("click")({target: {closest: () => button}});
    assert.deepEqual(requests.at(-1), {source: `${phase}.ts`});
  }

  state.encoding = [{
    source: "pending.ts", encoder: "libx264", quality: 26, phase: "cancelling", progress: null
  }];
  await poll();
  assert.match(element("active").innerHTML, /Stopping/);
  assert.match(element("active").innerHTML, /data-stop="pending.ts" disabled>Stop/);
});

test("Stop failures restore controls and report the error", async context => {
  const {element, listeners} = await dashboard(context);
  const button = {dataset: {stop: "video.ts"}, disabled: false};
  context.mock.method(globalThis, "fetch", async () => ({
    ok: false, json: async () => ({error: "Cannot stop process"})
  }));
  await listeners.get("click")({target: {closest: () => button}});
  assert.equal(button.disabled, false);
  assert.equal(element("error").hidden, false);
  assert.equal(element("error").textContent, "Cannot stop process");
});

test("file deletion requires confirmation and refreshes the library", async context => {
  const {element, listeners, state, poll, response, now} = await dashboard(context);
  state.files = [{name: "Saved.ts", modified: now, size: 100}];
  await poll();
  assert.equal(element("delete-files").disabled, false);
  const deletedFiles = [];
  context.mock.method(globalThis, "fetch", async (path, options) => {
    if (path === "/api/state") {
      return response;
    }

    assert.equal(path, "/api/files/delete");
    assert.equal(element("delete-files").disabled, true);
    deletedFiles.push(JSON.parse(options.body).name);
    state.files = [];
    return {ok: true, json: async () => ({ok: true})};
  });
  const deleteButton = {dataset: {filesDelete: ""}};
  globalThis.confirm = () => false;
  await listeners.get("click")({target: {closest: () => deleteButton}});
  assert.deepEqual(deletedFiles, []);

  globalThis.confirm = () => true;
  await listeners.get("click")({target: {closest: () => deleteButton}});
  assert.deepEqual(deletedFiles, ["Saved.ts"]);
  assert.equal(element("delete-files").disabled, true);
  assert.match(element("history").innerHTML, /No recorded files/);
});

test("saving AI preferences runs scheduling and restores the controls", async context => {
  const {elements, element, listeners, state, response} = await dashboard(context);
  element("ai-query").value = "Unsaved query";
  listeners.get("ai-query:input")();
  const aiRequests = [];
  context.mock.method(globalThis, "fetch", async (path, options) => {
    if (path === "/api/state") {
      return response;
    }

    aiRequests.push(path);
    assert.equal(element("ai-run").disabled, true);

    if (path === "/api/ai/query") {
      state.ai_query = JSON.parse(options.body).query;
    }

    return {ok: true, json: async () => ({ok: true})};
  });
  const submitAi = () => listeners.get("ai-query-form:submit")({
    preventDefault: () => {}
  });
  await submitAi();
  assert.deepEqual(aiRequests, ["/api/ai/query", "/api/ai/run"]);
  assert.equal(state.ai_query, "Unsaved query");
  assert.equal(elements.has("ai-save"), false);
  assert.equal(element("ai-query-status").textContent, "AI scheduling complete.");
  assert.equal(element("ai-run").disabled, false);
});

test("guide refresh blocks duplicate requests and reports failures", async context => {
  const {element, listeners, response} = await dashboard(context);
  let finishRefresh;
  const refreshRequests = [];
  context.mock.method(globalThis, "fetch", async path => {
    refreshRequests.push(path);

    if (path === "/api/state") {
      return response;
    }

    assert.equal(path, "/api/refresh");
    return new Promise(resolve => { finishRefresh = resolve; });
  });
  const refreshSources = listeners.get("refresh-guide:click");
  const refreshing = refreshSources();
  assert.equal(element("refresh-guide").disabled, true);
  assert.equal(element("refresh-guide").textContent, "Refreshing…");
  await refreshSources();
  assert.deepEqual(refreshRequests, ["/api/refresh"]);
  finishRefresh({ok: true, json: async () => ({ok: true})});
  await refreshing;
  assert.deepEqual(refreshRequests, ["/api/refresh", "/api/state"]);
  assert.equal(element("refresh-guide").disabled, false);
  assert.equal(element("refresh-guide").textContent, "Refresh guide");
  context.mock.method(globalThis, "fetch", async () => ({
    ok: false, json: async () => ({error: "Refresh unavailable"})
  }));
  await refreshSources();
  assert.equal(element("error").textContent, "Refresh unavailable");
  assert.equal(element("refresh-guide").disabled, false);
  assert.equal(element("refresh-guide").textContent, "Refresh guide");
});

test("AI discovery retains its snapshot across polling and reports failures", async context => {
  const {element, listeners, state, poll, response} = await dashboard(context);
  const discovery = {...PROGRAMME, title: "Discovered <film>", channel: "Cinema"};
  const discoveryRequests = [];
  context.mock.method(globalThis, "fetch", async (path, options) => {
    if (path === "/api/state") {
      return response;
    }

    discoveryRequests.push(path);
    assert.equal(path, "/api/ai/discover");
    assert.equal(element("ai-guide-search").disabled, true);
    assert.equal(element("clear-ai-guide").disabled, true);
    assert.deepEqual(JSON.parse(options.body), {query: "Temporary preferences"});
    return {ok: true, json: async () => ({programmes: [discovery]})};
  });
  element("ai-guide-query").value = "Temporary preferences";
  const discover = () => listeners.get("ai-guide-form:submit")({preventDefault: () => {}});
  await discover();
  assert.deepEqual(discoveryRequests, ["/api/ai/discover"]);
  assert.match(element("ai-guide-results").innerHTML, /Discovered &lt;film&gt;/);
  assert.match(element("ai-guide-results").innerHTML, /data-ai-programme="1"/);
  assert.equal(element("ai-guide-search").disabled, false);
  await poll();
  assert.match(element("ai-guide-results").innerHTML, /Discovered &lt;film&gt;/);
  assert.equal(element("ai-guide-query").value, "Temporary preferences");
  assert.equal(state.ai_query, "Classic films");

  element("record-dialog").showModal = () => {};
  await listeners.get("click")({
    target: {closest: () => ({dataset: {aiProgramme: String(discovery.id)}})}
  });
  assert.match(element("record-details").textContent, /Discovered <film> · Cinema/);

  context.mock.method(globalThis, "fetch", async () => ({
    ok: false, json: async () => ({error: "Discovery unavailable"})
  }));
  await discover();
  assert.equal(element("error").textContent, "Discovery unavailable");
  assert.equal(element("ai-guide-search").disabled, false);
  assert.equal(element("ai-guide-status").textContent, "");
});

test("discovery reset remains local and respects confirmation", async context => {
  const {element, listeners, state, poll, response} = await dashboard(context);
  element("ai-guide-query").value = "Temporary preferences";
  context.mock.method(globalThis, "fetch", async path => path === "/api/state" ? response : ({
    ok: true, json: async () => ({programmes: [{...PROGRAMME, title: "Discovered <film>"}]})
  }));
  await listeners.get("ai-guide-form:submit")({preventDefault: () => {}});
  // Guide reset stays local and survives polling without changing scheduling preferences.
  const resetDiscovery = listeners.get("clear-ai-guide:click");
  assert.equal(element("clear-ai-guide").disabled, false);
  globalThis.confirm = () => false;
  resetDiscovery();
  assert.equal(element("ai-guide-query").value, "Temporary preferences");
  assert.match(element("ai-guide-results").innerHTML, /Discovered &lt;film&gt;/);

  globalThis.confirm = () => true;
  context.mock.method(globalThis, "fetch", async path => {
    assert.equal(path, "/api/state");
    return response;
  });
  element("ai-guide-status").textContent = "Search complete.";
  resetDiscovery();
  assert.equal(element("ai-guide-query").value, "");
  assert.equal(element("ai-guide-status").textContent, "");
  assert.equal(element("ai-guide-results").innerHTML, "");
  await poll();
  assert.equal(element("ai-guide-results").innerHTML, "");
  assert.equal(state.ai_query, "Classic films");
});

test("AI scheduling failure restores controls and reports the error", async context => {
  const {element, listeners} = await dashboard(context);
  context.mock.method(globalThis, "fetch", async path => ({
    ok: path !== "/api/ai/run", json: async () => ({error: "AI unavailable"})
  }));
  await listeners.get("ai-query-form:submit")({preventDefault: () => {}});
  assert.equal(element("error").textContent, "AI unavailable");
  assert.equal(element("ai-query-status").textContent, "");
  assert.equal(element("ai-run").disabled, false);
});

test("AI query reset clears saved and unsaved preferences without scheduling", async context => {
  const {element, listeners, state, response} = await dashboard(context);
  state.recordings = [{...PROGRAMME, origin: RecordingOrigin.AI, status: Status.SCHEDULED}];
  // Query reset clears saved and unsaved preferences without running AI.
  const queryResets = [];
  context.mock.method(globalThis, "fetch", async (path, options) => {
    if (path === "/api/state") {
      return response;
    }

    queryResets.push(path);
    assert.equal(path, "/api/ai/query");
    assert.deepEqual(JSON.parse(options.body), {query: ""});
    state.ai_query = "";
    state.recordings = state.recordings.filter(row => row.origin !== RecordingOrigin.AI);
    return {ok: true, json: async () => ({ok: true})};
  });
  const resetQuery = element("clear-ai-scheduled");
  resetQuery.dataset = {clear: RecordingGroup.AI};
  element("ai-query").value = "Discard this query";
  listeners.get("ai-query:input")();
  globalThis.confirm = () => false;
  await listeners.get("click")({target: {closest: () => resetQuery}});
  assert.deepEqual(queryResets, []);
  assert.equal(element("ai-query").value, "Discard this query");
  globalThis.confirm = () => true;
  await listeners.get("click")({target: {closest: () => resetQuery}});
  assert.deepEqual(queryResets, ["/api/ai/query"]);
  assert.equal(element("ai-query").value, "");
  assert.equal(element("ai-query-status").textContent, "");
  assert.equal(resetQuery.disabled, false);
});

test("database reset respects confirmation and clears local edits", async context => {
  const {element, listeners, state, response} = await dashboard(context);
  // Reset requires confirmation and drops local preferences and discovery results.
  const resetRequests = [];
  context.mock.method(globalThis, "fetch", async path => {
    if (path === "/api/state") {
      return response;
    }

    resetRequests.push(path);
    assert.equal(element("reset-guide").disabled, true);
    assert.equal(element("refresh-guide").disabled, true);
    Object.assign(state, {ai_query: "", recordings: [], series: []});
    return {ok: true, json: async () => ({ok: true})};
  });
  globalThis.confirm = () => false;
  await listeners.get("reset-guide:click")();
  assert.deepEqual(resetRequests, []);

  element("ai-query").value = "Discard this edit";
  listeners.get("ai-query:input")();
  globalThis.confirm = () => true;
  await listeners.get("reset-guide:click")();
  assert.deepEqual(resetRequests, ["/api/reset"]);
  assert.equal(element("ai-query").value, "");
  assert.equal(element("ai-guide-results").innerHTML, "");
  assert.equal(element("reset-guide").disabled, false);
  assert.equal(element("refresh-guide").disabled, false);
});
