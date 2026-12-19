import assert from "node:assert/strict";
import { test } from "node:test";
import { DEDUPE_WINDOW_MS, claimCapture, releaseCapture } from "../lib/dedupe.js";

function memoryStorage() {
  const data = {};
  return {
    get: async (key) => (key in data ? { [key]: data[key] } : {}),
    set: async (values) => Object.assign(data, values),
    remove: async (key) => { delete data[key]; },
  };
}

test("second click within the window is not sent", async () => {
  const s = memoryStorage();
  assert.equal((await claimCapture(s, "https://a/p", 1000)).claimed, true);
  assert.equal((await claimCapture(s, "https://a/p", 1500)).claimed, false);
  assert.equal((await claimCapture(s, "https://a/q", 1500)).claimed, true);
});

test("after the window or a release, the page can be sent again", async () => {
  const s = memoryStorage();
  await claimCapture(s, "https://a/p", 0);
  assert.equal((await claimCapture(s, "https://a/p", DEDUPE_WINDOW_MS + 1)).claimed, true);
  await releaseCapture(s, "https://a/p");
  assert.equal((await claimCapture(s, "https://a/p", DEDUPE_WINDOW_MS + 2)).claimed, true);
});
