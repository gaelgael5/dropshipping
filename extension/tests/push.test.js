import assert from "node:assert/strict";
import { test } from "node:test";
import { buildPushForm, interpretPushResponse, sendPush } from "../lib/push.js";

const config = { baseUrl: "https://atelier.example.fr", token: "atl_cap_x" };
const collected = {
  url: "https://shein.com/a",
  title: "Robe",
  html: "<html><script>x</script></html>",
  images: [{ src: "https://cdn/a.jpg", type: "image/jpeg", b64: btoa("abc") }],
  failed: [{ src: "https://cdn/b.jpg", reason: "réponse 403" }],
};

test("buildPushForm sends meta, html and one file per image in order", async () => {
  const form = buildPushForm(collected, "0.3.0");
  const meta = JSON.parse(form.get("page"));
  assert.deepEqual(meta, { url: "https://shein.com/a", title: "Robe", extension_version: "0.3.0", images: ["https://cdn/a.jpg"] });
  assert.equal(await form.get("html").text(), collected.html);
  assert.equal(form.getAll("images").length, 1);
});

test("sendPush posts with token only to the configured atelier", async () => {
  let seen;
  const fetchImpl = async (url, init) => {
    seen = { url, init };
    return new Response(JSON.stringify({ page_id: 4, created: true, message: "Page reçue, 1 image(s)", images: { rejected: [] } }), { status: 201 });
  };
  const outcome = await sendPush({ config, collected, extensionVersion: "0.3.0", fetchImpl });
  assert.equal(seen.url, "https://atelier.example.fr/api/pages");
  assert.equal(seen.init.headers["X-Capture-Token"], "atl_cap_x");
  assert.equal(seen.init.credentials, "omit");
  assert.equal(outcome.ok, true);
  assert.equal(outcome.text, "Page reçue, 1 image(s)");
  assert.deepEqual(outcome.details, ["1 image(s) illisible(s) depuis la page"]);
});

test("network failure says unreachable", async () => {
  const outcome = await sendPush({ config, collected, extensionVersion: "0.3.0", fetchImpl: async () => { throw new TypeError("x"); } });
  assert.equal(outcome.kind, "unreachable");
  assert.equal(outcome.ok, false);
});

test("interpretPushResponse: only explicit success is success", () => {
  assert.equal(interpretPushResponse(200, { page_id: 1, created: false, message: "déjà" }).kind, "known");
  assert.match(interpretPushResponse(401, {}).text, /Jeton refusé/);
  for (const [status, body] of [[201, null], [201, {}], [500, null], [413, { error: "trop" }]]) {
    assert.equal(interpretPushResponse(status, body).ok, false, String(status));
  }
  const rejected = interpretPushResponse(201, { page_id: 1, created: true, images: { rejected: [{ index: 0, reason: "svg" }] } });
  assert.deepEqual(rejected.details, ["Image n° 1 refusée : svg"]);
});
