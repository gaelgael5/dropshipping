// Configuration saisie une fois : adresse de l'atelier et jeton personnel du capteur.

export class ConfigError extends Error {}

export function normalizeBaseUrl(raw) {
  let url;
  try {
    url = new URL(String(raw).trim());
  } catch {
    throw new ConfigError("Adresse invalide : exemple https://atelier.exemple.fr");
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") {
    throw new ConfigError("L'adresse doit commencer par https:// (ou http:// en local).");
  }
  // Un identifiant dans l'URL partirait avec chaque envoi, et une requête ou une
  // ancre n'ont pas de sens ici : on les refuse plutôt que de les ignorer.
  if (url.username || url.password || url.search || url.hash) {
    throw new ConfigError("L'adresse ne doit contenir ni identifiant, ni « ? », ni « # ».");
  }
  return `${url.origin}${url.pathname.replace(/\/+$/, "")}`;
}

export function validateConfig({ baseUrl, token }) {
  const clean = String(token ?? "").trim();
  if (!clean) throw new ConfigError("Le jeton est obligatoire (écran Capteurs de l'atelier).");
  return { baseUrl: normalizeBaseUrl(baseUrl), token: clean };
}

// Le seul endroit qui fabrique l'adresse d'envoi : le jeton ne part donc jamais
// ailleurs qu'à l'atelier configuré (critère du ticket).
export function captureEndpoint(baseUrl) {
  return `${normalizeBaseUrl(baseUrl)}/api/capture`;
}

export async function loadConfig(storage) {
  const { baseUrl, token } = await storage.get(["baseUrl", "token"]);
  if (!baseUrl || !token) return null;
  return { baseUrl, token };
}
