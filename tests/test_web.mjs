import assert from "node:assert/strict";
import test from "node:test";
import {RecorderAPI} from "../web/api.js";
import {RecorderService, RecordingMode, Status, ChannelState} from "../web/service.js";

const JSON_TYPE = "application/json";
const PROGRAMME = Object.freeze({
  id: 1, title: "Test", url: "https://example.com/live", start: 1000, end: 2000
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

test("service deletes a recurring rule through the API", async context => {
  context.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/series/1/delete");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {});
    return {ok: true, json: async () => ({ok: true})};
  });
  assert.deepEqual(await new RecorderService().deleteSeries(1), {ok: true});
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

test("live channels show only current programmes and keep every channel", () => {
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
    {...channels[0], programme: PROGRAMME},
    {...channels[1], programme: undefined}
  ]);
  assert.deepEqual(service.liveChannels(channels, [PROGRAMME], PROGRAMME.end), [
    {...channels[0], programme: undefined},
    {...channels[1], programme: undefined}
  ]);
  assert.deepEqual(service.liveChannels([], programmes, PROGRAMME.start), []);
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

test("channel filters combine channel title and current programme genre", () => {
  const service = new RecorderService({});
  const channels = [
    {name: "Cinema One", programme: {title: "Evening news", categories: ["Film", "Drama"]}},
    {name: "News", programme: {title: "Cinema show", categories: ["News"]}},
    {name: "No guide"}
  ];

  assert.deepEqual(service.filterChannels(channels, " CINEMA ", ""), [channels[0]]);
  assert.deepEqual(service.filterChannels(channels, "", "Drama"), [channels[0]]);
  assert.deepEqual(service.filterChannels(channels, "Cinema", "News"), []);
  assert.deepEqual(service.filterChannels(channels, "No guide", ""), [channels[2]]);
  assert.deepEqual(service.filterChannels(channels, "", "Film"), [channels[0]]);
  assert.deepEqual(service.filterChannels(channels, "", ""), channels);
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

test("Channels and guide render optional logos and hide failed images", async context => {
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
    getElementById: element,
    querySelector: element,
    addEventListener: (name, listener) => listeners.set(name, listener)
  };
  context.after(() => { delete globalThis.document; });
  context.mock.method(globalThis, "setInterval", () => {});
  context.mock.method(globalThis, "fetch", async () => ({
    ok: true,
    json: async () => ({
      channels: [
        {name: "Logo channel", url: PROGRAMME.url, icon: 'https://example.com/logo.png?a=1&b="2"'},
        {name: "No logo", url: "https://example.com/no-logo"},
        {name: "Disabled channel", state: ChannelState.DISABLED}
      ],
      programmes: [
        {...PROGRAMME, channel: "Logo channel"},
        {...PROGRAMME, id: 2, title: "No logo programme", url: "https://example.com/no-logo"}
      ],
      sources: [], recordings: [], series: [], files: [],
      storage: {used: 0, maximum: 100}, timezone: "UTC"
    })
  }));

  await import("../web/app.js");
  await new Promise(resolve => setImmediate(resolve));

  const html = element("live-channels").innerHTML;
  assert.match(html, /src="https:\/\/example.com\/logo.png\?a=1&amp;b=&quot;2&quot;"/);
  assert.ok(html.indexOf('class="channel-icon"') < html.indexOf("<strong>Logo channel</strong>"));
  assert.equal((html.match(/<img /g) ?? []).length, 1);
  assert.match(html, /<strong>No logo<\/strong>/);
  assert.match(html, /data-channel-state="disabled">Disable<\/button>/);
  assert.doesNotMatch(html, /Disabled channel/);
  assert.match(element("disabled-channels").innerHTML, /<strong>Disabled channel<\/strong>/);
  assert.match(element("disabled-channels").innerHTML, /data-channel-state="enabled">Enable<\/button>/);
  assert.equal(element("disabled-count").textContent, 1);

  const guide = element("guide").innerHTML;
  assert.equal((guide.match(/<img /g) ?? []).length, 1);
  assert.ok(guide.indexOf('class="channel-icon"') < guide.indexOf("<strong>Test</strong>"));
  assert.match(guide, /<strong>No logo programme<\/strong>/);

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
