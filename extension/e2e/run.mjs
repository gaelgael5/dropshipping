// E2E de l'extension : vrai Chrome, page de la boutique fictive poussée vers l'atelier.
// Un navigateur piloté ne sait pas cliquer dans un menu contextuel : le test accorde
// l'accès à l'onglet comme le ferait un geste (bouton de l'extension), puis appelle
// le gestionnaire du menu « Pousser sur le site ».
import puppeteer from "puppeteer";

const EXT = "/ext";
const ATELIER = process.env.ATELIER_URL;
const TOKEN = process.env.CAPTURE_TOKEN;
const RUN = Date.now(); // URL uniques par exécution : la base de test garde les précédentes
const results = [];
const check = (name, ok, info = "") => { results.push({ name, ok }); console.log(`${ok ? "OK " : "KO "} ${name} ${info}`); };

const browser = await puppeteer.launch({ enableExtensions: [EXT], pipe: true, args: ["--no-sandbox"] });
const [extension] = [...(await browser.extensions()).values()];
const swTarget = await browser.waitForTarget((t) => t.type() === "service_worker" && t.url().includes(extension.id));
const worker = await swTarget.worker();
const page = await browser.newPage();

async function grantGesture() {
  await page.bringToFront();
  await page.triggerExtensionAction(extension);
  const popupTarget = await browser.waitForTarget((t) => t.url().startsWith(`chrome-extension://${extension.id}/popup.html`), { timeout: 10000 });
  return popupTarget.asPage();
}

async function push({ gesture = true } = {}) {
  if (gesture) await (await grantGesture()).close();
  const started = await worker.evaluate(async () => {
    const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    // Sans geste, activeTab n'est pas accordé : l'extension ne voit même pas l'adresse
    // de l'onglet, et rien ne part.
    return { sawUrl: Boolean(tab && tab.url), state: await globalThis.__atelierPushForTest(tab) };
  });
  if (!started.sawUrl && started.state === null) return { ok: false, kind: "no-access", text: "aucun accès à la page" };
  const url = page.url();
  for (let i = 0; i < 100; i += 1) {
    const state = await worker.evaluate(async (u) => (await chrome.storage.session.get(`push:${u}`))[`push:${u}`], url);
    if (state && state.state === "done") return state.outcome;
    await new Promise((r) => setTimeout(r, 200));
  }
  return { ok: false, text: "délai dépassé dans le test" };
}

async function configure(baseUrl, token) {
  const options = await browser.newPage();
  await options.goto(`chrome-extension://${extension.id}/options.html`);
  await options.$eval("#baseUrl", (e, v) => { e.value = v; }, baseUrl);
  await options.type("#token", token);
  await options.click("button[type=submit]");
  await options.waitForFunction(() => document.getElementById("status").textContent.length > 0);
  const status = await options.$eval("#status", (e) => e.textContent);
  await options.close();
  return status;
}

// 1. Sans configuration : l'écran de configuration s'ouvre, rien n'est envoyé.
await page.goto(`http://boutique-fictive.test/robe.html?run=${RUN}`);
const unconfigured = await push();
const opened = (await browser.pages()).some((p) => p.url().endsWith("/options.html"));
check("sans configuration : écran de configuration ouvert, rien envoyé", opened && !unconfigured.ok, unconfigured.text);
for (const p of await browser.pages()) if (p.url().endsWith("/options.html")) await p.close();

// 2. Configuration : adresse et jeton.
check("configuration enregistrée", (await configure(ATELIER, TOKEN)).includes("enregistrée"));

// 3. Page avec images : page et images reçues (image répétée dans la page = une seule).
await page.goto(`http://boutique-fictive.test/robe.html?run=${RUN}&v=1`);
const pushed = await push();
check("page poussée avec ses images", pushed.ok && pushed.text === "Page reçue, 2 image(s)", JSON.stringify(pushed));

// 4. L'icône affiche l'état enregistré du dernier envoi.
const popup = await grantGesture();
await popup.waitForFunction(() => document.getElementById("status").textContent.length > 0);
const shown = await popup.$eval("#status", (e) => e.textContent);
await popup.close();
check("l'icône affiche l'état du dernier envoi", shown === pushed.text, shown);

// 5. Second geste immédiat : pas de second envoi.
const again = await push();
const repeated = await worker.evaluate(async (u) => (await chrome.storage.session.get(`push:${u}`))[`push:${u}`].startedAt, page.url());
check("second geste immédiat : même envoi", again.text === pushed.text && typeof repeated === "number", again.text);

// 6. Page sans image, autre site : reçue, 0 image.
await page.goto(`http://autre-site.test/autre.html?run=${RUN}`);
const plain = await push();
check("page d'un autre site, sans image", plain.ok && plain.text === "Page reçue, 0 image(s)", plain.text);

// 7. Sans geste de la personne : aucun accès à la page, donc aucun envoi.
await page.goto(`http://boutique-fictive.test/robe.html?run=${RUN}&v=sans-geste`);
const noGesture = await push({ gesture: false });
check("sans geste : aucun accès à la page, rien envoyé", noGesture.kind === "no-access", noGesture.text);

// 8. Jeton refusé.
await configure(ATELIER, "atl_cap_mauvais");
await page.goto(`http://boutique-fictive.test/robe.html?run=${RUN}&v=2`);
const refused = await push();
check("jeton refusé affiché", refused.text.startsWith("Jeton refusé"), refused.text);

// 9. Atelier injoignable.
await configure("http://172.17.0.1:1", TOKEN);
await page.goto(`http://boutique-fictive.test/robe.html?run=${RUN}&v=3`);
const down = await push();
check("atelier injoignable affiché", down.text.startsWith("Atelier injoignable"), down.text);

await browser.close();
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} vérifications passées`);
process.exit(failed.length ? 1 : 0);
