import assert from "node:assert/strict";
import test from "node:test";
import {RecorderService} from "../src/tivu/web/service.js";

const NOW = 1000;
const FILTERS = Object.freeze({channel: "", search: "", genre: ""});
const PROGRAMME = Object.freeze({
  title: "Film", channel: "Cinema", start: NOW - 10, end: NOW + 100,
  categories: ["Film", "Drama"]
});

test("guide filters unfinished programmes without mutating source order", () => {
  const service = new RecorderService({});
  const earlier = {...PROGRAMME, start: PROGRAMME.start - 10, end: null};
  const ended = {...PROGRAMME, end: NOW};
  const rows = [PROGRAMME, ended, earlier];

  assert.deepEqual(service.guideProgrammes(rows, FILTERS, NOW), [earlier, PROGRAMME]);
  assert.deepEqual(rows, [PROGRAMME, ended, earlier]);
});

test("guide combines channel, title search and every programme genre", () => {
  const service = new RecorderService({});
  const rows = [PROGRAMME, {...PROGRAMME, title: "News", channel: "News"}];

  for (const search of ["FILM", "CINEMA"]) {
    assert.deepEqual(service.guideProgrammes(rows, {
      channel: "Cinema", search, genre: "Drama"
    }, NOW), [PROGRAMME]);
  }

  assert.deepEqual(service.guideProgrammes(rows, {...FILTERS, genre: "Sport"}, NOW), []);
  assert.deepEqual(service.guideProgrammes(rows, {
    channel: "News", search: "Film", genre: ""
  }, NOW), []);
});
