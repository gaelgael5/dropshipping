import assert from "node:assert/strict";
import { test } from "node:test";
import { collectPage } from "../lib/collect.js";

// Page simulée : collectPage s'exécute normalement dans l'onglet (chrome.scripting).
function fakePage({ images = [], ld = [] }) {
  globalThis.document = {
    images: images.map((src) => ({ getAttribute: () => "", currentSrc: src, src })),
    baseURI: "https://fr.shop.test/robe-p-1.html",
    querySelectorAll: () => ld.map((text) => ({ textContent: text })),
    documentElement: { outerHTML: "<html></html>" },
    title: "Robe",
  };
  globalThis.location = { href: "https://fr.shop.test/robe-p-1.html" };
  const fetched = [];
  globalThis.fetch = async (src) => {
    fetched.push(src);
    return new Response(new Blob(["img"], { type: "image/jpeg" }));
  };
  globalThis.FileReader = class {
    readAsDataURL() { this.result = "data:image/jpeg;base64,aW1n"; this.onload(); }
  };
  return fetched;
}

test("product images from JSON-LD are added after the displayed ones, variants skipped", async () => {
  const product = [{
    "@context": "https://schema.org/", "@type": "ProductGroup",
    image: ["//img.cdn.test/g1_900x.webp", "https://img.cdn.test/g2_900x.webp"],
    hasVariant: [{ "@type": "Product", image: ["https://img.cdn.test/g1_405x552.jpg"] }],
  }];
  const fetched = fakePage({
    images: ["https://img.cdn.test/g1_220x293.webp", "https://img.cdn.test/g2_900x.webp"],
    ld: [JSON.stringify(product), JSON.stringify({ "@type": "BreadcrumbList", image: "https://x.test/no.jpg" })],
  });
  const out = await collectPage(10_000_000);
  assert.deepEqual(fetched, [
    "https://img.cdn.test/g1_220x293.webp",
    "https://img.cdn.test/g2_900x.webp", // déjà affichée : pas en double
    "https://img.cdn.test/g1_900x.webp", // adresse relative au protocole résolue
  ]);
  assert.equal(out.images.length, 3);
});

test("broken or missing JSON-LD never breaks the push", async () => {
  const fetched = fakePage({ images: ["https://img.cdn.test/a.jpg"], ld: ["{pas du json", ""] });
  const out = await collectPage(10_000_000);
  assert.deepEqual(fetched, ["https://img.cdn.test/a.jpg"]);
  assert.equal(out.failed.length, 0);
});

test("ImageObject urls and the 20-image cap are honoured", async () => {
  const many = Array.from({ length: 30 }, (_, i) => ({ "@type": "ImageObject", contentUrl: `https://i.test/${i}.jpg` }));
  const fetched = fakePage({ ld: [JSON.stringify({ "@type": "Product", image: many })] });
  await collectPage(10_000_000);
  assert.equal(fetched.length, 20);
  assert.equal(fetched[0], "https://i.test/0.jpg");
});
