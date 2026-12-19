// E2E de l'extension : vrai Chrome, vrai clic sur le bouton (triggerExtensionAction).
import puppeteer from "puppeteer";

const EXT = "/ext";
const ATELIER = process.env.ATELIER_URL;
const TOKEN = process.env.CAPTURE_TOKEN;
const RUN = Date.now(); // URL uniques par exécution : la base de test garde les précédentes
const results = [];
const check = (name, ok, info = "") => { results.push({ name, ok, info }); console.log(`${ok ? "OK " : "KO "} ${name} ${info}`); };

const browser = await puppeteer.launch({
  enableExtensions: [EXT],
  pipe: true,
  args: ["--no-sandbox"],
});
const [extension] = [...(await browser.extensions()).values()];
const page = await browser.newPage();

// Heure de départ de l'envoi enregistré pour une page (null si aucun) : identifie l'envoi.
const storedStart = async (url) => {
  const key = `capture:${url}`;
  const state = (await chrome.storage.session.get(key))[key];
  return state ? state.startedAt : null;
};

async function click(expectStatus = true) {
  await page.triggerExtensionAction(extension);
  const target = await browser.waitForTarget((t) => t.url().startsWith(`chrome-extension://${extension.id}/popup.html`), { timeout: 10000 });
  const popup = await target.asPage();
  if (!expectStatus) return popup;
  await popup.waitForFunction(() => !document.getElementById("status").classList.contains("pending") && document.getElementById("status").className !== "pending", { timeout: 20000 });
  const text = await popup.$eval("#status", (e) => e.textContent);
  const details = await popup.$$eval("#details li, #hint:not([hidden])", (els) => els.map((e) => e.textContent));
  const startedAt = await popup.evaluate(storedStart, page.url());
  await popup.close();
  return { text, details, startedAt };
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

// 1. Sans configuration : l'écran de configuration s'ouvre au lieu d'échouer.
await page.goto(`http://boutique-fictive.test/robe.html?run=${RUN}`);
await page.triggerExtensionAction(extension);
const opened = await browser.waitForTarget((t) => t.url().endsWith("/options.html"), { timeout: 10000 }).then(() => true, () => false);
check("sans configuration, l'écran de configuration s'ouvre", opened);
for (const p of await browser.pages()) if (p.url().endsWith("/options.html")) await p.close();

// 2. Configuration.
check("configuration enregistrée", (await configure(ATELIER, TOKEN)).includes("enregistrée"));

// 3. Capture avec l'adaptateur de test.
await page.bringToFront();
const first = await click();
check("capture créée avec l'adaptateur", first.text === "Capture créée.", JSON.stringify(first));
check("photos envoyées (doublon de la page retiré)", first.details.some((d) => d.startsWith("2 photo")), JSON.stringify(first.details));

// 4. Second clic immédiat : pas de second envoi, le VRAI résultat du premier est montré.
const second = await click();
check("second clic : pas de second envoi, vrai résultat affiché",
  second.text === "Capture créée." && second.details.some((d) => d.includes("il y a quelques secondes")), JSON.stringify(second));

// 4 bis. Fenêtre fermée en plein envoi (second clic sur l'icône dans un vrai Chrome) :
// l'envoi va au bout quand même, et le clic suivant affiche son résultat réel.
await page.goto(`http://boutique-fictive.test/robe.html?v=ferme&run=${RUN}`);
await page.bringToFront();
const closedEarly = await click(false);
// On ne ferme qu'une fois l'envoi PRIS EN CHARGE par le service worker (état enregistré) :
// c'est exactement le cas du second clic sur l'icône dans un vrai Chrome.
const started = await (await closedEarly.waitForFunction(storedStart, { timeout: 10000 }, page.url())).jsonValue();
await closedEarly.close();
await new Promise((r) => setTimeout(r, 4000));
const afterClose = await click();
// Même startedAt = c'est le résultat du PREMIER envoi, mené à bout sans fenêtre ; un
// renvoi aurait un autre startedAt (et l'atelier aurait répondu « déjà connu »).
check("fenêtre fermée en plein envoi : l'envoi va au bout et son vrai résultat est affiché",
  afterClose.text === "Capture créée." && afterClose.startedAt === started, JSON.stringify({ started, afterClose }));

// 5. Site sans adaptateur : URL seule, et c'est dit.
await page.goto(`http://autre-site.test/autre.html?run=${RUN}`);
const generic = await click();
check("site sans adaptateur : URL seule, dit à la personne", generic.text === "Capture créée." && generic.details.some((d) => d.includes("sans adaptateur")), JSON.stringify(generic));

// 6. Jeton refusé.
await configure(ATELIER, "atl_cap_mauvais");
await page.goto(`http://boutique-fictive.test/robe.html?v=2&run=${RUN}`);
await page.bringToFront();
const refused = await click();
check("jeton refusé affiché", refused.text.startsWith("Jeton refusé"), refused.text);

// 7. Atelier injoignable.
await configure("http://172.17.0.1:1", TOKEN);
await page.goto(`http://boutique-fictive.test/robe.html?v=3&run=${RUN}`);
await page.bringToFront();
const down = await click();
check("atelier injoignable affiché", down.text.startsWith("Atelier injoignable"), down.text);

await browser.close();
const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} vérifications passées`);
process.exit(failed.length ? 1 : 0);
