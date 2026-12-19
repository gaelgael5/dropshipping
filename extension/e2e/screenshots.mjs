// Captures d'écran du guide d'installation (page Extension de l'atelier), prises dans
// un vrai Chrome. Usage : voir screenshots.sh. Écrit les PNG dans /out.
import puppeteer from "puppeteer";

const browser = await puppeteer.launch({ enableExtensions: ["/ext"], pipe: true, args: ["--no-sandbox", "--lang=fr-FR"], defaultViewport: { width: 1100, height: 650 } });
const [extension] = [...(await browser.extensions()).values()];
const page = await browser.newPage();

// 1. chrome://extensions, mode développeur activé, extension chargée.
await page.goto("chrome://extensions");
await page.evaluate(() => {
  const manager = document.querySelector("extensions-manager");
  const toolbar = manager.shadowRoot.querySelector("extensions-toolbar");
  const toggle = toolbar.shadowRoot.querySelector("#devMode");
  if (!toggle.checked) toggle.click();
});
await new Promise((r) => setTimeout(r, 800));
await page.screenshot({ path: "/out/1-extensions.png" });

// 2. Écran de configuration rempli (jeton masqué).
const options = await browser.newPage();
await options.setViewport({ width: 700, height: 520 });
await options.goto(`chrome-extension://${extension.id}/options.html`);
await options.$eval("#baseUrl", (e) => { e.value = "http://host-test-37:8110"; });
await options.type("#token", "atl_cap_exemple_non_valide");
await options.screenshot({ path: "/out/2-configuration.png" });

// 3. Résultat affiché par l'icône après un envoi (état simulé dans le stockage de session).
const popup = await browser.newPage();
await popup.setViewport({ width: 380, height: 220 });
await popup.goto(`chrome-extension://${extension.id}/popup.html`);
await popup.evaluate(async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  await chrome.storage.local.set({ baseUrl: "http://host-test-37:8110", token: "x" });
  await chrome.storage.session.set({ [`push:${tab.url}`]: { state: "done", at: Date.now(), outcome: { ok: true, text: "Page reçue, 7 image(s)", details: [] } } });
});
await popup.reload();
await new Promise((r) => setTimeout(r, 500));
await popup.screenshot({ path: "/out/3-resultat.png" });
await browser.close();
