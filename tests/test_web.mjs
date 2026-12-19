import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {RecorderAPI} from "../src/tivu/web/api.js";
import {RecorderService, RecordingGroup, RecordingMode, RecordingOrigin, PlaylistKind, Status, ChannelState, ProgrammeFilter} from "../src/tivu/web/service.js";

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
    ["stopRecording", [{source: name, action: "discard"}], "/api/recordings/stop",
      {source: name, action: "discard"}],
    ["saveAiQuery", [query], "/api/ai/query", {query}],
    ["runAi", [], "/api/ai/run", {}],
    ["resetAi", [], "/api/ai/reset", {}],
    ["discoverAi", [query], "/api/ai/discover", {query}],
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

test("playlists are downloaded for live channels and recorded files", async context => {
  const blob = {type: "audio/x-mpegurl"};
  const requests = [];
  context.mock.method(globalThis, "fetch", async (path, options) => {
    requests.push([path, options.method, options.headers["Content-Type"], JSON.parse(options.body)]);
    return {ok: true, blob: async () => blob};
  });
  const service = new RecorderService();

  assert.equal(await service.playlist(PlaylistKind.LIVE, "Channel One"), blob);
  assert.equal(await service.playlist(PlaylistKind.FILE, "Saved.ts"), blob);
  assert.deepEqual(requests, [
    ["/api/playlist", "POST", JSON_TYPE, {kind: "live", name: "Channel One"}],
    ["/api/playlist", "POST", JSON_TYPE, {kind: "file", name: "Saved.ts"}]
  ]);
});

test("play buttons save the returned playlist", async context => {
  const {element, listeners, response} = await dashboard(context);
  const blob = {type: "audio/x-mpegurl"};
  const saved = [];
  const link = {download: "", click() { saved.push([link.href, link.download]); }};
  globalThis.document.createElement = () => link;
  context.mock.method(globalThis.URL, "createObjectURL", () => "blob:playlist");
  context.mock.method(globalThis.URL, "revokeObjectURL", () => {});
  const requests = [];
  context.mock.method(globalThis, "fetch", async (path, options) => {
    if (path === "/api/state") {
      return response;
    }

    requests.push([path, JSON.parse(options.body)]);
    return {ok: true, blob: async () => blob};
  });
  const cases = [
    [{play: "Logo channel", playKind: PlaylistKind.LIVE}, {kind: "live", name: "Logo channel"},
      "Logo channel.m3u"],
    [{play: 'Saved show "1".mkv', playKind: PlaylistKind.FILE},
      {kind: "file", name: 'Saved show "1".mkv'}, 'Saved show "1".mkv.m3u']
  ];

  for (const [dataset, payload, filename] of cases) {
    requests.length = 0;
    saved.length = 0;
    await listeners.get("click")({target: {closest: () => ({dataset})}});
    assert.deepEqual(requests, [["/api/playlist", payload]]);
    assert.deepEqual(saved, [["blob:playlist", filename]]);
    assert.equal(element("error").hidden, true);
  }
});

test("play buttons render an accessible green triangle icon", async context => {
  const {element, state, poll} = await dashboard(context);
  state.files = [{name: "Saved.ts", modified: 1500, size: 100}];
  await poll();

  const buttons = [
    [element("live-channels").innerHTML,
      /data-play="Logo channel" data-play-kind="live"[^>]*aria-label="Play Logo channel live"/],
    [element("history").innerHTML,
      /data-play="Saved\.ts" data-play-kind="file"[^>]*aria-label="Play Saved\.ts"/]
  ];

  for (const [html, button] of buttons) {
    assert.match(html, /class="play-button"/);
    assert.match(html, /class="play-icon"[^>]*><path d="M8 5v14l11-7z"\/>/);
    assert.match(html, button);
    assert.doesNotMatch(html, />Play<\/button>/);
  }
});

test("API reports server errors", async context => {
  context.mock.method(globalThis, "fetch", async () => ({
    ok: false, json: async () => ({error: "Invalid schedule"})
  }));

  await assert.rejects(new RecorderAPI().schedule(PROGRAMME), /Invalid schedule/);
});

test("recordings send programme times without applying padding", () => {
  const service = new RecorderService({schedule: payload => payload});
  const programme = {...PROGRAMME, channel: "Channel One"};
  const expected = {
    name: PROGRAMME.title, url: PROGRAMME.url, start: PROGRAMME.start, end: PROGRAMME.end
  };

  assert.deepEqual(service.recordProgramme(programme), expected);
  assert.deepEqual(service.recordProgramme(programme, RecordingMode.SERIES), {
    ...expected, mode: RecordingMode.SERIES, channel: programme.channel
  });
});

test("service recognizes pending programmes", () => {
  const service = new RecorderService({});
  const scheduled = {...PROGRAMME, status: Status.SCHEDULED};
  const cases = [
    [scheduled, true],
    [{...scheduled, status: Status.RECORDING}, true],
    [{...scheduled, status: "completed"}, false],
    [{...scheduled, url: "https://other.example/live"}, false]
  ];

  for (const [row, expected] of cases) {
    assert.equal(service.isScheduled(PROGRAMME, [row]), expected);
  }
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
    {name: "Finished.mkv"}, {name: "Active.mkv"}, {name: "Archived.mkv"},
    {name: "Encoding.mkv"}
  ];
  const recordings = [
    {file: "Active.mkv", status: Status.RECORDING}
  ];

  const encoding = [{source: "Encoding.mkv", output: "Encoding.mkv"}];
  await service.deleteFiles(files, recordings, encoding);
  assert.deepEqual(deleted, ["Finished.mkv", "Archived.mkv"]);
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

let dashboardCount = 0;

async function dashboard(context) {
  const elements = new Map();
  const listeners = new Map();
  const element = id => {
    if (!elements.has(id)) {
      elements.set(id, {
        value: "", innerHTML: "",
        setAttribute(name, value) { this[name] = value; },
        addEventListener: (name, listener) => listeners.set(`${id}:${name}`, listener)
      });
    }

    return elements.get(id);
  };
  const choiceDialog = Object.assign(new EventTarget(), {
    showModal() { this.open = true; },
    close(value) {
      this.open = false;
      if (value !== undefined) {
        this.returnValue = value;
      }
      this.dispatchEvent(new Event("close"));
    }
  });
  elements.set("choice-dialog", choiceDialog);
  const choose = (pending, value) => {
    assert.equal(choiceDialog.open, true);
    choiceDialog.close(value);
    return pending;
  };

  globalThis.document = {
    documentElement: {dataset: {}},
    getElementById: element,
    querySelector: element,
    createElement: () => ({click() {}}),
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
  // Reload controller state for each scenario; imported service/view code stays shared.
  await import(`../src/tivu/web/app.js?test=${dashboardCount++}`);
  await new Promise(resolve => setImmediate(resolve));
  return {elements, element, listeners, state, response, poll: () => poll(), now, configText, choose};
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

test("Stats updates server uptime on refresh", async context => {
  const {element, state, poll} = await dashboard(context);

  state.uptime_seconds = 0;
  await poll();
  assert.equal(element("stats-uptime").textContent, "00:00:00");

  state.uptime_seconds = 90_061;
  await poll();
  assert.equal(element("stats-uptime").textContent, "1d 01:01:01");
});

test("activity shows active processing", async context => {
  const {element, state, poll} = await dashboard(context);
  state.encoding = [
    {source: "<video>.mkv", output: "<video>.mkv",
      encoder: "libx264", quality: 26, phase: "encoding", progress: 35.5}
  ];
  await poll();
  const html = element("activity").innerHTML;
  assert.match(html, /&lt;video&gt;\.mkv/);
  assert.doesNotMatch(html, /<video>/);
  assert.match(html, /Encoding · 36%/);
  assert.match(html, /libx264 · quality 26/);
  assert.match(html, /<progress[^>]*value="35.5"/);
  assert.match(html, /class="encoding-progress"/);
  assert.doesNotMatch(html, /No recordings/);
  assert.match(html, /data-stop="&lt;video&gt;\.mkv"\s+aria-label="Stop"/);
  assert.equal((html.match(/<progress/g) ?? []).length, 1);
  state.files = [{name: "<video>.mkv", modified: 1500, size: 100}];
  await poll();
  assert.match(element("history").innerHTML, /data-file-delete="&lt;video&gt;\.mkv" disabled/);
  assert.equal(element("delete-files").disabled, true);
  state.encoding = [];
  await poll();
  assert.equal(element("activity").innerHTML, "<p>No activity.</p>");
});

test("archive shows nonempty file sizes without rounding to zero", async context => {
  const {element, state, poll} = await dashboard(context);
  state.files = [
    {name: "empty.mkv", size: 0},
    {name: "small.mkv", size: 1},
    {name: "preview.mkv", size: 12_345},
    {name: "test.mkv", size: 1_586_777},
    {name: "large.mkv", size: 1_500_000_000}
  ];
  await poll();

  const html = element("history").innerHTML;
  for (const [name, size] of [
    ["empty", "0 B"], ["small", "1 B"], ["preview", "12.35 kB"],
    ["test", "1.59 MB"], ["large", "1.50 GB"]
  ]) {
    assert.ok(html.includes(`${name}.mkv</strong>\n        <div class="meta">Unknown · ${size}</div>`));
  }
});

test("activity lists concurrent downloads, verification and encoding", async context => {
  const {element, state, poll} = await dashboard(context);
  state.recordings = [{
    ...PROGRAMME, name: "Test recording", status: Status.RECORDING, file: "test.mkv"
  }];
  state.encoding = [
    {...PROGRAMME, name: "Film to check", source: "verify.mkv", phase: "verifying", progress: null},
    {...PROGRAMME, name: "Film to encode", source: "encode.mkv", output: "encode.mkv",
      encoder: "libx264", quality: 26, phase: "encoding", progress: 0}
  ];
  await poll();
  const html = element("activity").innerHTML;
  assert.match(html, /Downloading · 50%/);
  assert.match(html, /Film to check/);
  assert.match(html, /Film to encode/);
  assert.match(html, /Encoding · 0%/);
  assert.match(html, /data-stop="test\.mkv" data-recording-id="1"\s+aria-label="Stop"/);
  assert.match(html, /data-stop="encode\.mkv"\s+aria-label="Stop"/);
  assert.match(html, /<progress class="verifying-progress" max="100"\s+aria-label="Verifying · Film to check">/);
  assert.match(html, /class="encoding-progress"[^>]*value="0"/);
  assert.equal((html.match(/Logo channel · 1 Jan 1970/g) ?? []).length, 3);
  assert.equal((html.match(/<progress/g) ?? []).length, 3);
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
  assert.match(html, /data-channel-state="disabled"\s+aria-label="Disable Logo channel" title="Disable"/);
  assert.doesNotMatch(html, /Disabled channel/);
  assert.match(element("disabled-channels").innerHTML, /<strong>Disabled channel<\/strong>/);
  assert.match(element("disabled-channels").innerHTML,
    /data-channel-state="enabled"\s+aria-label="Enable Disabled channel" title="Enable"/);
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

test("downloads show channel, times and progress", async context => {
  const {element, state, poll} = await dashboard(context);
  state.recordings = [{
    ...PROGRAMME, name: "Running", status: Status.RECORDING,
    file: "running.ts", error: "Capture warning"
  }];
  await poll();

  const active = element("activity").innerHTML;
  assert.match(active, /class="channel-details"/);
  assert.match(active, /src="https:\/\/example.com\/logo.png\?a=1&amp;b=&quot;2&quot;"/);
  assert.match(active, /<strong>Running<\/strong>/);
  assert.match(active, /Logo channel · 1 Jan 1970, 00:16 → 1 Jan 1970, 00:33<\/div>/);
  assert.match(active, /<progress class="recording-progress" max="100" value="50"\s+aria-label="Downloading · Running">/);
  assert.match(active, /data-stop="running.ts" data-recording-id="1"\s+aria-label="Stop"/);
  assert.doesNotMatch(active, /<div class="meta">running\.ts/);
  assert.match(active, /<div class="warning">Capture warning<\/div>/);

  // Missing channel metadata must not hide active captures or their controls.
  state.recordings.push(
    {...PROGRAMME, id: 2, name: "No logo", url: "https://example.com/no-logo", status: Status.RECORDING},
    {...PROGRAMME, id: 3, name: "Missing channel", url: "https://example.com/missing", status: Status.RECORDING}
  );
  await poll();

  const fallback = element("activity").innerHTML;
  assert.equal((fallback.match(/<img /g) ?? []).length, 1);
  assert.match(fallback, /No logo · 1 Jan 1970, 00:16 → 1 Jan 1970, 00:33<\/div>/);
  assert.match(fallback, /Unknown channel · 1 Jan 1970, 00:16 → 1 Jan 1970, 00:33<\/div>/);
  assert.equal((fallback.match(/title="Stop"/g) ?? []).length, state.recordings.length);
});

test("manual queue clearing requires confirmation and leaves AI schedules", async context => {
  const {elements, element, listeners, state, poll, response, choose} = await dashboard(context);
  state.series = [{id: 1, title: "Series", channel: "Logo channel"}];
  state.recordings = [
    {...PROGRAMME, name: "Manual", status: Status.SCHEDULED},
    {...PROGRAMME, id: 2, name: "AI", status: Status.SCHEDULED, origin: RecordingOrigin.AI}
  ];
  await poll();
  // Bulk actions require confirmation; rejected confirmations never send requests.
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
  const clickClear = () => listeners.get("click")({target: {closest: () => clearButton}});
  await choose(clickClear(), "");
  assert.equal(requested, false);

  await choose(clickClear(), "confirm");
  assert.equal(requested, true);
  assert.equal(clearButton.disabled, true);
  assert.equal(element("clear-ai-scheduled").disabled, false);
  assert.equal(elements.has("clear-series"), false);
});

test("Stop offers cancel, keep and discard for recording and encoding", async context => {
  const {element, listeners, response} = await dashboard(context);
  const requests = [];
  const button = {disabled: false};
  context.mock.method(globalThis, "fetch", async (path, options) => {
    if (path === "/api/state") {
      return response;
    }

    assert.equal(path, "/api/recordings/stop");
    assert.equal(button.disabled, true);
    requests.push(JSON.parse(options.body));
    return {ok: true, json: async () => ({ok: true})};
  });
  const dialog = element("choice-dialog");
  const cases = [
    [{stop: "capture.mkv", recordingId: "7"}, "Stop recording?", {source: "capture.mkv", id: 7}],
    [{stop: "video.mkv"}, "Stop encoding?", {source: "video.mkv"}]
  ];

  for (const [dataset, title, target] of cases) {
    button.dataset = dataset;
    for (const choice of ["", "keep", undefined, "discard"]) {
      requests.length = 0;
      const click = listeners.get("click")({target: {closest: () => button}});
      assert.equal(dialog.open, true);
      assert.equal(element("choice-title").textContent, title);
      assert.equal(element("choice-secondary").hidden, false);
      dialog.close(choice);
      await click;
      assert.deepEqual(requests, choice ? [{...target, action: choice}] : []);
      assert.equal(button.disabled, false);
    }
  }
});

test("Stop failures restore controls and report the error", async context => {
  const {element, listeners, choose} = await dashboard(context);
  const button = {dataset: {stop: "video.mkv"}, disabled: false};
  context.mock.method(globalThis, "fetch", async () => ({
    ok: false, json: async () => ({error: "Cannot stop process"})
  }));
  await choose(listeners.get("click")({target: {closest: () => button}}), "discard");
  assert.equal(button.disabled, false);
  assert.equal(element("error").hidden, false);
  assert.equal(element("error").textContent, "Cannot stop process");
});

test("file deletion requires confirmation and refreshes the library", async context => {
  const {element, listeners, state, poll, response, now, choose} = await dashboard(context);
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
    const {name} = JSON.parse(options.body);
    deletedFiles.push(name);
    state.files = state.files.filter(file => file.name !== name);
    return {ok: true, json: async () => ({ok: true})};
  });
  const deleteButton = {dataset: {filesDelete: ""}};
  const clickDelete = () => listeners.get("click")({target: {closest: () => deleteButton}});
  await choose(clickDelete(), "");
  assert.deepEqual(deletedFiles, []);

  const pending = clickDelete();
  state.files = [...state.files, {name: "New.mkv", modified: now, size: 100}];
  await poll();
  await choose(pending, "confirm");
  assert.deepEqual(deletedFiles, ["Saved.ts"]);
  assert.equal(element("delete-files").disabled, false);
  assert.match(element("history").innerHTML, /New\.mkv/);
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
  await refreshSources();
  assert.deepEqual(refreshRequests, ["/api/refresh"]);
  finishRefresh({ok: true, json: async () => ({ok: true})});
  await refreshing;
  assert.deepEqual(refreshRequests, ["/api/refresh", "/api/state"]);
  assert.equal(element("refresh-guide").disabled, false);
  context.mock.method(globalThis, "fetch", async () => ({
    ok: false, json: async () => ({error: "Refresh unavailable"})
  }));
  await refreshSources();
  assert.equal(element("error").textContent, "Refresh unavailable");
  assert.equal(element("refresh-guide").disabled, false);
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
  const {element, listeners, state, poll, response, choose} = await dashboard(context);
  element("ai-guide-query").value = "Temporary preferences";
  context.mock.method(globalThis, "fetch", async path => path === "/api/state" ? response : ({
    ok: true, json: async () => ({programmes: [{...PROGRAMME, title: "Discovered <film>"}]})
  }));
  await listeners.get("ai-guide-form:submit")({preventDefault: () => {}});
  // Guide reset stays local and survives polling without changing scheduling preferences.
  const resetDiscovery = listeners.get("clear-ai-guide:click");
  assert.equal(element("clear-ai-guide").disabled, false);
  await choose(resetDiscovery(), "");
  assert.equal(element("ai-guide-query").value, "Temporary preferences");
  assert.match(element("ai-guide-results").innerHTML, /Discovered &lt;film&gt;/);

  context.mock.method(globalThis, "fetch", async path => {
    assert.equal(path, "/api/state");
    return response;
  });
  element("ai-guide-status").textContent = "Search complete.";
  await choose(resetDiscovery(), "confirm");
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
  const {element, listeners, state, response, choose} = await dashboard(context);
  state.recordings = [{...PROGRAMME, origin: RecordingOrigin.AI, status: Status.SCHEDULED}];
  // Query reset clears saved and unsaved preferences without running AI.
  const queryResets = [];
  context.mock.method(globalThis, "fetch", async (path, options) => {
    if (path === "/api/state") {
      return response;
    }

    queryResets.push(path);
    assert.equal(path, "/api/ai/reset");
    assert.deepEqual(JSON.parse(options.body), {});
    state.ai_query = "";
    state.recordings = state.recordings.filter(row => row.origin !== RecordingOrigin.AI);
    return {ok: true, json: async () => ({ok: true})};
  });
  const resetQuery = element("clear-ai-scheduled");
  resetQuery.dataset = {clear: RecordingGroup.AI};
  element("ai-query").value = "Discard this query";
  listeners.get("ai-query:input")();
  const clickReset = () => listeners.get("click")({target: {closest: () => resetQuery}});
  await choose(clickReset(), "");
  assert.deepEqual(queryResets, []);
  assert.equal(element("ai-query").value, "Discard this query");
  await choose(clickReset(), "confirm");
  assert.deepEqual(queryResets, ["/api/ai/reset"]);
  assert.equal(element("ai-query").value, "");
  assert.equal(element("ai-query-status").textContent, "");
  assert.equal(resetQuery.disabled, false);
});

test("database reset respects confirmation and clears local edits", async context => {
  const {element, listeners, state, response, choose} = await dashboard(context);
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
  const resetGuide = listeners.get("reset-guide:click");
  await choose(resetGuide(), "");
  assert.deepEqual(resetRequests, []);

  element("ai-query").value = "Discard this edit";
  listeners.get("ai-query:input")();
  await choose(resetGuide(), "confirm");
  assert.deepEqual(resetRequests, ["/api/reset"]);
  assert.equal(element("ai-query").value, "");
  assert.equal(element("ai-guide-results").innerHTML, "");
  assert.equal(element("reset-guide").disabled, false);
  assert.equal(element("refresh-guide").disabled, false);
});
