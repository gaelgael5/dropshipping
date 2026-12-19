import { ConfigError, loadConfig, validateConfig } from "./lib/config.js";

const form = document.getElementById("config");
const statusEl = document.getElementById("status");

loadConfig(chrome.storage.local).then((config) => {
  // Le jeton enregistré n'est jamais réaffiché : seule l'adresse est préremplie.
  if (config) form.baseUrl.value = config.baseUrl;
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const config = validateConfig({ baseUrl: form.baseUrl.value, token: form.token.value });
    // storage.local et non storage.sync : le jeton ne part pas vers le compte Google.
    await chrome.storage.local.set(config);
    form.token.value = "";
    statusEl.className = "ok";
    statusEl.textContent = "Configuration enregistrée.";
  } catch (err) {
    statusEl.className = "ko";
    statusEl.textContent = err instanceof ConfigError ? err.message : `Erreur : ${err.message}`;
  }
});
