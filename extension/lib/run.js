// Une capture complète : lecture de la page (si un adaptateur existe) puis envoi.
// Exécuté dans le service worker, qui survit à la fermeture de la fenêtre.
import { MAX_PHOTOS, buildCaptureMeta, sendCapture } from "./capture.js";
import { loadConfig } from "./config.js";
import { pickAdapter } from "./registry.js";

async function extractWith(adapter, tabId) {
  // activeTab : l'accès à l'onglet n'existe que parce que la personne vient de cliquer.
  await chrome.scripting.executeScript({ target: { tabId }, files: ["adapters/runtime.js", adapter.file] });
  const [injection] = await chrome.scripting.executeScript({
    target: { tabId },
    func: (name, max) => globalThis.__atelier.run(name, max),
    args: [adapter.name, MAX_PHOTOS],
  });
  return injection.result;
}

export async function runCapture(tab) {
  const config = await loadConfig(chrome.storage.local);
  if (!config) return { ok: false, kind: "config", text: "Extension non configurée." };
  const adapter = pickAdapter(tab.url);
  let extracted = null;
  let hint = null;
  if (adapter) {
    try {
      extracted = await extractWith(adapter, tab.id);
    } catch (err) {
      // Lecture impossible : l'URL seule vaut mieux que rien, et on le dit.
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
  if (outcome.ok && hint) outcome.details = [...(outcome.details || []), hint];
  return outcome;
}
