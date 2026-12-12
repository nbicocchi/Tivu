import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {RecorderAPI} from "../src/tivu/web/api.js";
import {RecorderService, RecordingGroup, RecordingMode, RecordingOrigin, Status, ChannelState, ProgrammeFilter} from "../src/tivu/web/service.js";

const JSON_TYPE = "application/json";
const PROGRAMME = Object.freeze({
  id: 1, title: "Test", url: "https://example.com/live", start: 1000, end: 2000
});

test("guide refresh ends the Stats box", () => {
  const html = readFileSync(new URL("../src/tivu/web/index.html", import.meta.url), "utf8");
  const stats = html.slice(html.indexOf('id="panel-stats"'), html.indexOf('id="panel-channels"'));

  assert.match(stats, /id="storage-usage"[\s\S]*<p><strong>Version<\/strong> · <span id="stats-version"><\/span><\/p>\s*<button id="refresh-guide"[^>]*>Refresh guide<\/button>\s*<button id="reset-guide"[^>]*>Reset guide<\/button>\s*<\/section>/);
  assert.equal((html.match(/id="refresh-guide"/g) || []).length, 1);
});

test("result boxes scroll independently of forms and headings", () => {
  const html = readFileSync(new URL("../src/tivu/web/index.html", import.meta.url), "utf8");
  const css = readFileSync(new URL("../src/tivu/web/style.css", import.meta.url), "utf8");

  for (const id of ["ai-scheduled", "ai-guide-results", "active", "sources",
    "live-channels", "disabled-channels", "history"]) {
    assert.match(html, new RegExp(
      `<div id="${id}" class="results-scroll" role="region" tabindex="0"\\s+aria-label="[^"]+"></div>`
    ));
  }

  assert.match(html, /<pre id="configuration" class="results-scroll" role="region" tabindex="0"\s+aria-label="[^"]+"><\/pre>/);
  assert.match(html, /<div class="results-scroll" role="region" tabindex="0" aria-label="Manual scheduled recordings">\s*<div id="scheduled"><\/div>\s*<div id="series"><\/div>\s*<\/div>/);
  assert.match(html, /<div id="guide" class="results-scroll" role="region" tabindex="0" aria-label="Programme guide results"><\/div>/);
  assert.match(css, /--results-height:\s*80vh;/);
  assert.match(css, /\.results-scroll\s*\{[^}]*max-height:\s*var\(--results-height\);[^}]*overflow-y:\s*auto;/);
});

test("Stats source text does not add nested paragraph spacing", () => {
  const css = readFileSync(new URL("../src/tivu/web/style.css", import.meta.url), "utf8");

  assert.match(css, /#sources p\s*\{\s*margin:\s*0;\s*\}/);
});

test("service resets the database through the API", async context => {
  const fetch = context.mock.method(globalThis, "fetch", async () => ({
    ok: true, json: async () => ({ok: true})
  }));

  await new RecorderService().resetGuide();

  const [path, options] = fetch.mock.calls[0].arguments;
  assert.equal(path, "/api/reset");
  assert.equal(options.method, "POST");
  assert.equal(options.body, "{}");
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

test("service refreshes sources through the API", async context => {
  context.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/refresh");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {});
    return {ok: true, json: async () => ({ok: true})};
  });
  assert.deepEqual(await new RecorderService().refreshSources(), {ok: true});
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

test("service deletes a recurring rule through the API", async context => {
  context.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/series/1/delete");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {});
    return {ok: true, json: async () => ({ok: true})};
  });
  assert.deepEqual(await new RecorderService().deleteSeries(1), {ok: true});
});

test("service clears each recording group through the API", async context => {
  let selected;
  context.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/recordings/clear");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {group: selected});
    return {ok: true, json: async () => ({ok: true})};
  });

  for (const group of Object.values(RecordingGroup)) {
    selected = group;
    assert.deepEqual(await new RecorderService().clearRecordings(group), {ok: true});
  }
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

test("service delegates cancellation", async () => {
  let cancelled;
  const service = new RecorderService({
    cancel: async id => {
      cancelled = id;
    }
  });
  await service.cancel(PROGRAMME.id);
  assert.equal(cancelled, PROGRAMME.id);
});

test("service saves the AI query and runs scheduling through the API", async context => {
  const requests = [];
  context.mock.method(globalThis, "fetch", async (path, options) => {
    requests.push([path, options.method, JSON.parse(options.body)]);
    return {ok: true, json: async () => ({ok: true})};
  });
  const service = new RecorderService();
  await service.saveAiQuery("Classic films\nDocumentaries");
  await service.runAi();
  assert.deepEqual(requests, [
    ["/api/ai/query", "POST", {query: "Classic films\nDocumentaries"}],
    ["/api/ai/run", "POST", {}]
  ]);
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

test("service discovers programmes without saving or scheduling", async context => {
  const requests = [];
  context.mock.method(globalThis, "fetch", async (path, options) => {
    requests.push([path, options.method, JSON.parse(options.body)]);
    return {ok: true, json: async () => ({programmes: [PROGRAMME]})};
  });
  assert.deepEqual(await new RecorderService().discoverAi("Space"), {programmes: [PROGRAMME]});
  assert.deepEqual(requests, [["/api/ai/discover", "POST", {query: "Space"}]]);
});

test("service plays a file through the API", async context => {
  const name = "Recorded programme.ts";
  context.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/play");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {name});
    return {ok: true, json: async () => ({ok: true})};
  });

  assert.deepEqual(await new RecorderService().play(name), {ok: true});
});

test("service plays a live channel through the API", async context => {
  const channel = "Channel One";
  context.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/live");
    assert.equal(options.method, "POST");
    assert.equal(options.headers["Content-Type"], JSON_TYPE);
    assert.deepEqual(JSON.parse(options.body), {channel});
    return {ok: true, json: async () => ({ok: true})};
  });
  assert.deepEqual(await new RecorderService().playLive(channel), {ok: true});
});

test("service changes channel state through the API", async context => {
  const channel = "Channel One";
  context.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/channels/state");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {channel, state: ChannelState.DISABLED});
    return {ok: true, json: async () => ({ok: true})};
  });
  assert.deepEqual(
    await new RecorderService().setChannelState(channel, ChannelState.DISABLED), {ok: true}
  );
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

test("service deletes a file through the API", async context => {
  const name = "Recorded programme.ts";
  context.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/files/delete");
    assert.equal(options.method, "POST");
    assert.equal(options.headers["Content-Type"], JSON_TYPE);
    assert.deepEqual(JSON.parse(options.body), {name});
    return {ok: true, json: async () => ({ok: true})};
  });
  assert.deepEqual(await new RecorderService().deleteFile(name), {ok: true});
});

test("service deletes all files except active recordings", async () => {
  const deleted = [];
  const service = new RecorderService({
    deleteFile: async name => { deleted.push(name); }
  });
  const files = [{name: "Finished.ts"}, {name: "Active.ts"}, {name: "Failed.ts"}];
  const recordings = [
    {file: "Active.ts", status: Status.RECORDING},
    {file: "Finished.ts", status: "completed"}
  ];

  await service.deleteFiles(files, recordings);
  assert.deepEqual(deleted, ["Finished.ts", "Failed.ts"]);
  await service.deleteFiles([], recordings);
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
    '[llm-openai]\nmodel = "<test>&"\n';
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
    sources: [], recordings: [], series: [], files: [],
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
