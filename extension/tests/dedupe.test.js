import assert from "node:assert/strict";
import { test } from "node:test";
import { DEDUPE_WINDOW_MS, STALE_PENDING_MS, shouldSend, stateKey } from "../lib/dedupe.js";

const ok = { ok: true, text: "Capture créée." };
const ko = { ok: false, text: "Atelier injoignable" };

test("first click sends", () => {
  assert.equal(shouldSend(undefined, 0), true);
});

test("a click while a send is pending does not send again", () => {
  assert.equal(shouldSend({ state: "pending", at: 0 }, 5_000), false);
});

test("a pending send that never finished is considered lost", () => {
  assert.equal(shouldSend({ state: "pending", at: 0 }, STALE_PENDING_MS + 1), true);
});

test("a recent success is shown, not resent", () => {
  assert.equal(shouldSend({ state: "done", at: 0, outcome: ok }, 1_000), false);
  assert.equal(shouldSend({ state: "done", at: 0, outcome: ok }, DEDUPE_WINDOW_MS + 1), true);
});

test("a failure never blocks a retry", () => {
  assert.equal(shouldSend({ state: "done", at: 0, outcome: ko }, 1), true);
});

test("state key is per page", () => {
  assert.notEqual(stateKey("https://a/p"), stateKey("https://a/q"));
});
