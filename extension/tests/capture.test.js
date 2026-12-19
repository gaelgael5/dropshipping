import assert from "node:assert/strict";
import { test } from "node:test";
import { buildCaptureMeta, interpretResponse, sendCapture } from "../lib/capture.js";

const config = { baseUrl: "https://atelier.example.fr", token: "atl_cap_x" };

test("interpretResponse: created and known are successes", () => {
  const created = interpretResponse(201, { created: true, photos: { accepted: [{}], rejected: [] }, ignored_fields: [] });
  assert.equal(created.kind, "created");
  const known = interpretResponse(200, { created: false, first_captured_by: "Lina" });
  assert.equal(known.kind, "known");
  assert.match(known.text, /Lina/);
});

test("interpretResponse: 401 says token refused", () => {
  const outcome = interpretResponse(401, { error: "jeton de capture absent ou invalide" });
  assert.equal(outcome.ok, false);
  assert.match(outcome.text, /[Jj]eton refusé/);
});

test("interpretResponse: anything unexpected is a failure", () => {
  for (const [status, body] of [[201, null], [200, { created: true }], [500, null], [413, { error: "trop" }], [302, {}]]) {
    assert.equal(interpretResponse(status, body).ok, false, `${status}`);
  }
});

test("sendCapture: network failure says unreachable", async () => {
  const outcome = await sendCapture({ config, meta: { url: "u" }, photos: [], fetchImpl: async () => { throw new TypeError("Failed to fetch"); } });
  assert.equal(outcome.kind, "unreachable");
  assert.equal(outcome.ok, false);
});

test("sendCapture posts token header and multipart only to the atelier", async () => {
  let seen;
  const fetchImpl = async (url, init) => {
    seen = { url, init };
    return new Response(JSON.stringify({ created: true, photos: { accepted: [], rejected: [] } }), { status: 201 });
  };
  const photos = [{ name: "photo-1", type: "image/png", b64: btoa("abc") }];
  const outcome = await sendCapture({ config, meta: { url: "https://shein.com/a" }, photos, fetchImpl });
  assert.equal(outcome.kind, "created");
  assert.equal(seen.url, "https://atelier.example.fr/api/capture");
  assert.equal(seen.init.headers["X-Capture-Token"], "atl_cap_x");
  assert.equal(seen.init.credentials, "omit");
  assert.equal(JSON.parse(seen.init.body.get("capture")).url, "https://shein.com/a");
  assert.equal(seen.init.body.getAll("photos").length, 1);
});

test("buildCaptureMeta: generic capture carries versions and url only", () => {
  const meta = buildCaptureMeta({ pageUrl: "https://temu.com/p", extracted: null, adapter: null, extensionVersion: "0.1.0" });
  assert.deepEqual(meta, { url: "https://temu.com/p", extension_version: "0.1.0", adapter_name: "generique", adapter_version: "0.1.0" });
});

test("buildCaptureMeta: adapter fields, missing and raw are sent", () => {
  const meta = buildCaptureMeta({
    pageUrl: "https://shein.com/p",
    extracted: { fields: { title: "Robe" }, missing: ["price"], raw: { a: 1 } },
    adapter: { name: "shein", version: "2" },
    extensionVersion: "0.1.0",
  });
  assert.equal(meta.title, "Robe");
  assert.deepEqual(meta.missing_fields, ["price"]);
  assert.equal(meta.adapter_version, "2");
});
