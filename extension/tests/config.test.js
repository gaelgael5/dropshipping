import assert from "node:assert/strict";
import { test } from "node:test";
import { ConfigError, captureEndpoint, loadConfig, normalizeBaseUrl, validateConfig } from "../lib/config.js";

test("normalizeBaseUrl keeps origin and path, drops trailing slashes", () => {
  assert.equal(normalizeBaseUrl(" https://atelier.example.fr/ "), "https://atelier.example.fr");
  assert.equal(normalizeBaseUrl("http://10.0.0.5:8110/atelier//"), "http://10.0.0.5:8110/atelier");
});

for (const bad of ["atelier.fr", "ftp://a.fr", "javascript:alert(1)", "https://u:p@a.fr", "https://a.fr/?x=1", "https://a.fr/#t"]) {
  test(`normalizeBaseUrl refuses ${bad}`, () => {
    assert.throws(() => normalizeBaseUrl(bad), ConfigError);
  });
}

test("validateConfig requires a token", () => {
  assert.throws(() => validateConfig({ baseUrl: "https://a.fr", token: "  " }), ConfigError);
  assert.deepEqual(validateConfig({ baseUrl: "https://a.fr/", token: " t " }), { baseUrl: "https://a.fr", token: "t" });
});

test("captureEndpoint only ever targets the configured atelier", () => {
  assert.equal(captureEndpoint("https://a.fr/sous"), "https://a.fr/sous/api/capture");
});

test("loadConfig returns null when incomplete", async () => {
  const storage = (values) => ({ get: async () => values });
  assert.equal(await loadConfig(storage({ baseUrl: "https://a.fr" })), null);
  assert.deepEqual(await loadConfig(storage({ baseUrl: "https://a.fr", token: "t" })), { baseUrl: "https://a.fr", token: "t" });
});
