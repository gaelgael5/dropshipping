// Fenêtre de l'icône : n'envoie rien. Elle affiche l'état ENREGISTRÉ du dernier
// envoi de l'onglet (en cours, reçu, erreur) et donne accès à la configuration.
import { loadConfig } from "./lib/config.js";
import { stateKey } from "./lib/dedupe.js";

const statusEl = document.getElementById("status");
const detailsEl = document.getElementById("details");

function render(state) {
  if (!state) {
    statusEl.textContent = "Aucun envoi pour cette page.";
    statusEl.className = "";
    detailsEl.replaceChildren();
    return;
  }
  if (state.state === "pending") {
    statusEl.textContent = "Envoi en cours…";
    statusEl.className = "pending";
    return;
  }
  const { outcome } = state;
  statusEl.textContent = outcome.text;
  statusEl.className = outcome.ok ? "ok" : "ko";
  detailsEl.replaceChildren(
    ...(outcome.details || []).map((line) => Object.assign(document.createElement("li"), { textContent: line })),
  );
}

async function main() {
  if (!(await loadConfig(chrome.storage.local))) {
    statusEl.textContent = "Extension non configurée : renseignez l'adresse et le jeton.";
    statusEl.className = "ko";
    return;
  }
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.url) return render(null);
  const key = stateKey(tab.url);
  chrome.storage.session.onChanged.addListener((changes) => {
    if (changes[key]) render(changes[key].newValue);
  });
  render((await chrome.storage.session.get(key))[key]);
}

document.getElementById("open-options").addEventListener("click", (event) => {
  event.preventDefault();
  chrome.runtime.openOptionsPage();
});

main().catch((err) => {
  statusEl.textContent = `Erreur : ${err.message}`;
  statusEl.className = "ko";
});
