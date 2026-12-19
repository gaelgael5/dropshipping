// Deux clics rapprochés sur la même page ne produisent qu'un envoi. Le serveur ne
// créerait de toute façon qu'une candidate, mais le second clic afficherait
// « déjà connu » et ferait croire à un doublon.
export const DEDUPE_WINDOW_MS = 10_000;

export async function claimCapture(storage, pageUrl, now) {
  const key = `sent:${pageUrl}`;
  const previous = (await storage.get(key))[key];
  if (previous && now - previous < DEDUPE_WINDOW_MS) return { claimed: false };
  await storage.set({ [key]: now });
  return { claimed: true };
}

export async function releaseCapture(storage, pageUrl) {
  await storage.remove(`sent:${pageUrl}`);
}
