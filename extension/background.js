// Service worker : reçoit la demande de la fenêtre (ouverte par le clic) et mène
// l'envoi jusqu'au bout, même si la fenêtre se ferme entre-temps.
import { shouldSend, stateKey } from "./lib/dedupe.js";
import { runCapture } from "./lib/run.js";

async function save(url, state) {
  await chrome.storage.session.set({ [stateKey(url)]: state });
  return state;
}

async function startCapture(tab) {
  const key = stateKey(tab.url);
  const previous = (await chrome.storage.session.get(key))[key];
  const now = Date.now();
  if (!shouldSend(previous, now)) return { ...previous, repeated: true };
  const pending = await save(tab.url, { state: "pending", at: now, startedAt: now });
  runCapture(tab)
    .catch((err) => ({ ok: false, kind: "error", text: `Échec de la capture : ${err.message}` }))
    // startedAt conservé : il identifie CET envoi (et permet de vérifier qu'un clic
    // ultérieur montre bien son résultat, pas celui d'un renvoi).
    .then((outcome) => save(tab.url, { state: "done", at: Date.now(), startedAt: now, outcome }));
  return pending;
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  // Seule la fenêtre de l'extension envoie ce message, et elle ne s'ouvre que sur
  // un clic : aucun envoi ne part sans geste de la personne (interdit du ticket).
  if (!message || message.type !== "capture" || !message.tab) return false;
  startCapture(message.tab).then(sendResponse);
  return true;
});
