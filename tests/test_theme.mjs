import assert from "node:assert/strict";
import test from "node:test";
import {initTheme} from "../src/tivu/web/theme.js";

function setup(context, saved, system) {
  const listeners = new Map();
  const values = new Map([["tivu-theme", saved]]);
  const toggle = {
    checked: false,
    addEventListener: (name, listener) => listeners.set(`toggle:${name}`, listener)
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
      return toggle;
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

  return {toggle, media, storage, listeners, values};
}

test("theme defaults to the system and follows changes", context => {
  const {toggle, media, listeners} = setup(context, null, "light");
  initTheme();
  assert.equal(toggle.checked, false);
  assert.equal(document.documentElement.dataset.theme, "light");

  media.matches = true;
  listeners.get("media:change")();
  assert.equal(toggle.checked, true);
  assert.equal(document.documentElement.dataset.theme, "dark");
});

test("saved theme overrides the system", context => {
  const {toggle, listeners} = setup(context, "light", "dark");
  initTheme();
  assert.equal(toggle.checked, false);
  listeners.get("media:change")();
  assert.equal(document.documentElement.dataset.theme, "light");
});

test("theme choice is saved and stops following the system", context => {
  const {toggle, listeners, values} = setup(context, null, "dark");
  initTheme();
  toggle.checked = false;
  listeners.get("toggle:change")();
  assert.equal(values.get("tivu-theme"), "light");
  listeners.get("media:change")();
  assert.equal(document.documentElement.dataset.theme, "light");
});

test("invalid saved theme falls back to the system", context => {
  const {toggle} = setup(context, "invalid", "dark");
  initTheme();
  assert.equal(toggle.checked, true);
});

test("theme switching works when storage is blocked", context => {
  const {toggle, listeners, storage} = setup(context, null, "light");
  storage.getItem = () => { throw new Error("Blocked"); };
  storage.setItem = () => { throw new Error("Blocked"); };
  initTheme();
  toggle.checked = true;
  listeners.get("toggle:change")();
  assert.equal(document.documentElement.dataset.theme, "dark");
});
