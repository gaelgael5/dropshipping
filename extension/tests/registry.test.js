import assert from "node:assert/strict";
import { test } from "node:test";
import { pickAdapter } from "../lib/registry.js";

const ADAPTERS = [{ name: "shein", version: "1", domains: ["shein.com"], file: "adapters/shein.js" }];

test("pickAdapter matches domain and subdomains", () => {
  assert.equal(pickAdapter("https://fr.shein.com/x-p-1.html", ADAPTERS).name, "shein");
  assert.equal(pickAdapter("https://shein.com/", ADAPTERS).name, "shein");
});

test("pickAdapter does not match look-alike domains", () => {
  assert.equal(pickAdapter("https://notshein.com/", ADAPTERS), null);
  assert.equal(pickAdapter("https://shein.com.evil.io/", ADAPTERS), null);
});

test("pickAdapter returns null for unknown site or bad url", () => {
  assert.equal(pickAdapter("https://temu.com/", ADAPTERS), null);
  assert.equal(pickAdapter("pas une url", ADAPTERS), null);
});
