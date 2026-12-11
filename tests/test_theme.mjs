import assert from "node:assert/strict";
import test from "node:test";
import {initTheme} from "../web/theme.js";

function setup(context, saved, system) {
  const listeners = new Map();
  const values = new Map([["tivu-theme", saved]]);
  const select = {
    value: "",
    addEventListener: (name, listener) => listeners.set(`select:${name}`, listener)
  };
  const media = {
    matches: system === "dark",
    addEventListener: (name, listener) => listeners.set(`media:${name}`, listener)
  };
  const storage = {
    getItem: key => values.get(key),
    setItem: (key, value) => values.set(key, value)
  };
  globalThis.document = {
    documentElement: {dataset: {}},
    getElementById: id => {
      assert.equal(id, "theme");
      return select;
    }
  };
  globalThis.window = {
    localStorage: storage,
    matchMedia: query => {
      assert.equal(query, "(prefers-color-scheme: dark)");
      return media;
    }
  };
  context.after(() => {
    delete globalThis.document;
    delete globalThis.window;
  });

  return {select, media, storage, listeners, values};
}

test("theme defaults to the system and follows changes", context => {
  const {select, media, listeners} = setup(context, null, "light");
  initTheme();
  assert.equal(select.value, "light");
  assert.equal(document.documentElement.dataset.theme, "light");

  media.matches = true;
  listeners.get("media:change")();
  assert.equal(select.value, "dark");
  assert.equal(document.documentElement.dataset.theme, "dark");
});

test("saved theme overrides the system", context => {
  const {select, listeners} = setup(context, "light", "dark");
  initTheme();
  assert.equal(select.value, "light");
  listeners.get("media:change")();
  assert.equal(document.documentElement.dataset.theme, "light");
});

test("theme choice is saved and stops following the system", context => {
  const {select, listeners, values} = setup(context, null, "dark");
  initTheme();
  select.value = "light";
  listeners.get("select:change")();
  assert.equal(values.get("tivu-theme"), "light");
  listeners.get("media:change")();
  assert.equal(document.documentElement.dataset.theme, "light");
});

test("invalid saved theme falls back to the system", context => {
  const {select} = setup(context, "invalid", "dark");
  initTheme();
  assert.equal(select.value, "dark");
});

test("theme switching works when storage is blocked", context => {
  const {select, listeners, storage} = setup(context, null, "light");
  storage.getItem = () => { throw new Error("Blocked"); };
  storage.setItem = () => { throw new Error("Blocked"); };
  initTheme();
  select.value = "dark";
  listeners.get("select:change")();
  assert.equal(document.documentElement.dataset.theme, "dark");
});
