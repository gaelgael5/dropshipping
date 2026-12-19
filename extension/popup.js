// Fenêtre ouverte par le clic sur le bouton de l'extension : ce clic est le seul
// déclencheur d'un envoi (interdit du ticket : aucun envoi sans clic).
import { loadConfig } from "./lib/config.js";
import { MAX_PHOTOS, buildCaptureMeta, sendCapture } from "./lib/capture.js";
import { pickAdapter } from "./lib/registry.js";
import { claimCapture, releaseCapture } from "./lib/dedupe.js";

const statusEl = document.getElementById("status");
const detailsEl = document.getElementById("details");
const hintEl = document.getElementById("hint");

function show(outcome, hint) {
  statusEl.textContent = outcome.text;
  statusEl.className = outcome.ok ? "ok" : "ko";
  detailsEl.replaceChildren(
    ...(outcome.details || []).map((line) => Object.assign(document.createElement("li"), { textContent: line })),
  );
  if (hint) Object.assign(hintEl, { textContent: hint, hidden: false });
}

async function extractWith(adapter, tabId) {
  await chrome.scripting.executeScript({ target: { tabId }, files: ["adapters/runtime.js", adapter.file] });
  const [injection] = await chrome.scripting.executeScript({
    target: { tabId },
    func: (name, max) => globalThis.__atelier.run(name, max),
    args: [adapter.name, MAX_PHOTOS],
  });
  return injection.result;
}

async function capture() {
  const config = await loadConfig(chrome.storage.local);
  if (!config) {
    // Sans configuration, on ouvre l'écran de configuration au lieu d'échouer.
    await chrome.runtime.openOptionsPage();
    show({ ok: false, text: "Extension non configurée : renseignez l'adresse et le jeton." });
    return;
  }
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !/^https?:/.test(tab.url || "")) {
    show({ ok: false, text: "Cette page ne peut pas être capturée." });
    return;
  }
  const claim = await claimCapture(chrome.storage.session, tab.url, Date.now());
  if (!claim.claimed) {
    show({ ok: true, text: "Capture déjà envoyée à l'instant pour cette page." });
    return;
  }
  const adapter = pickAdapter(tab.url);
  let extracted = null;
  let hint = null;
  if (adapter) {
    try {
      extracted = await extractWith(adapter, tab.id);
    } catch (err) {
      // Lecture de la page impossible : on envoie l'URL seule plutôt que rien, et on le dit.
      hint = `Lecture de la page impossible (${err.message}) : URL seule envoyée.`;
    }
  } else {
    hint = "Site sans adaptateur : seule l'URL est envoyée.";
  }
  const meta = buildCaptureMeta({
    pageUrl: tab.url,
    extracted,
    adapter: extracted ? adapter : null,
    extensionVersion: chrome.runtime.getManifest().version,
  });
  const outcome = await sendCapture({ config, meta, photos: extracted ? extracted.photos : [] });
  // Un échec libère la page : un nouveau clic doit pouvoir réessayer aussitôt.
  if (!outcome.ok) await releaseCapture(chrome.storage.session, tab.url);
  show(outcome, outcome.ok ? hint : null);
}

document.getElementById("open-options").addEventListener("click", (event) => {
  event.preventDefault();
  chrome.runtime.openOptionsPage();
});

capture().catch((err) => show({ ok: false, text: `Échec de la capture : ${err.message}` }));
