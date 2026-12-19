// Fenêtre ouverte par le clic : demande l'envoi au service worker, puis affiche
// l'état enregistré de la page (en cours, résultat réel), jamais un succès supposé.
import { loadConfig } from "./lib/config.js";
import { stateKey } from "./lib/dedupe.js";

const statusEl = document.getElementById("status");
const detailsEl = document.getElementById("details");

function show(outcome, extra = []) {
  statusEl.textContent = outcome.text;
  statusEl.className = outcome.ok ? "ok" : "ko";
  const lines = [...(outcome.details || []), ...extra];
  detailsEl.replaceChildren(...lines.map((line) => Object.assign(document.createElement("li"), { textContent: line })));
}

function render(state) {
  if (!state || state.state === "pending") {
    statusEl.textContent = "Capture en cours…";
    statusEl.className = "pending";
    return;
  }
  show(state.outcome, state.repeated ? ["(résultat de l'envoi d'il y a quelques secondes)"] : []);
}

async function main() {
  if (!(await loadConfig(chrome.storage.local))) {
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
  const key = stateKey(tab.url);
  chrome.storage.session.onChanged.addListener((changes) => {
    if (changes[key]) render(changes[key].newValue);
  });
  render(await chrome.runtime.sendMessage({ type: "capture", tab: { id: tab.id, url: tab.url } }));
}

document.getElementById("open-options").addEventListener("click", (event) => {
  event.preventDefault();
  chrome.runtime.openOptionsPage();
});

main().catch((err) => show({ ok: false, text: `Échec de la capture : ${err.message}` }));
