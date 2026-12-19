// État d'envoi par page, tenu par le service worker dans storage.session : l'envoi
// vit dans le service worker (rien ne l'interrompt), et la fenêtre de l'icône
// n'affiche que l'état ENREGISTRÉ — jamais un succès supposé.
export const DEDUPE_WINDOW_MS = 10_000;
// Un envoi « en cours » plus vieux que ceci a été interrompu (service worker arrêté) :
// on le considère comme perdu et un nouveau clic renvoie.
export const STALE_PENDING_MS = 120_000;

export const stateKey = (pageUrl) => `push:${pageUrl}`;

// Décide si un clic doit envoyer, ou montrer l'état déjà connu pour cette page.
export function shouldSend(previous, now) {
  if (!previous) return true;
  if (previous.state === "pending") return now - previous.at > STALE_PENDING_MS;
  // Seul un SUCCÈS récent dispense de renvoyer : après un échec, on réessaie aussitôt.
  return !(previous.outcome && previous.outcome.ok && now - previous.at < DEDUPE_WINDOW_MS);
}
