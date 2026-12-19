// Service worker : porte le menu « Pousser sur le site » et mène chaque envoi
// jusqu'au bout, quoi qu'il arrive à la fenêtre de l'icône.
import { collectPage } from "./lib/collect.js";
import { loadConfig } from "./lib/config.js";
import { shouldSend, stateKey } from "./lib/dedupe.js";
import { sendPush } from "./lib/push.js";

const MENU_ID = "push-page";
// Les images voyagent encodées entre la page et le service worker, puis vers
// l'atelier (100 Mo au plus par envoi, page comprise) : 80 Mo laissent la marge.
const MAX_IMAGE_BYTES = 80 * 1024 * 1024;

chrome.runtime.onInstalled.addListener(() => {
  // Seul déclencheur d'un envoi (décision de Gael) : le clic droit sur la page.
  chrome.contextMenus.create({ id: MENU_ID, title: "Pousser sur le site", contexts: ["page", "image", "link", "selection"] });
});

async function save(url, state) {
  await chrome.storage.session.set({ [stateKey(url)]: state });
  return state;
}

async function runPush(tab) {
  const config = await loadConfig(chrome.storage.local);
  if (!config) {
    await chrome.runtime.openOptionsPage();
    return { ok: false, kind: "config", text: "Extension non configurée : renseignez l'adresse et le jeton." };
  }
  // activeTab : l'accès à l'onglet n'existe que parce que la personne vient de choisir
  // « Pousser sur le site » dans le menu.
  const [injection] = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    func: collectPage,
    args: [MAX_IMAGE_BYTES],
  });
  const collected = injection.result;
  return sendPush({ config, collected, extensionVersion: chrome.runtime.getManifest().version });
}

export async function startPush(tab) {
  if (!tab || !/^https?:/.test(tab.url || "")) return null;
  const key = stateKey(tab.url);
  const previous = (await chrome.storage.session.get(key))[key];
  const now = Date.now();
  if (!shouldSend(previous, now)) return { ...previous, repeated: true };
  const pending = await save(tab.url, { state: "pending", at: now, startedAt: now });
  runPush(tab)
    .catch((err) => ({ ok: false, kind: "error", text: `Échec de l'envoi : ${err.message}` }))
    // startedAt conservé : il identifie CET envoi.
    .then((outcome) => save(tab.url, { state: "done", at: Date.now(), startedAt: now, outcome }));
  return pending;
}

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === MENU_ID) startPush(tab);
});

// Point d'entrée de test uniquement : un navigateur piloté ne sait pas cliquer dans
// un menu contextuel. Il n'est joignable que depuis l'extension elle-même.
globalThis.__atelierPushForTest = startPush;
