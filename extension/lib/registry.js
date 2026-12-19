// Registre des adaptateurs : un par site d'achat, choisi selon le domaine de la page.
// Ajouter un site = ajouter son fichier dans adapters/ et UNE entrée ici, rien d'autre
// (critère du ticket). Aucun domaine n'est déclaré dans le manifeste : l'extension
// ne lit la page qu'au clic, par la permission activeTab.
export const ADAPTERS = [
  // { name: "shein", version: "1", domains: ["shein.com"], file: "adapters/shein.js" },
];

export function pickAdapter(pageUrl, adapters = ADAPTERS) {
  let host;
  try {
    host = new URL(pageUrl).hostname.toLowerCase();
  } catch {
    return null;
  }
  return (
    adapters.find((a) => a.domains.some((d) => host === d || host.endsWith(`.${d}`))) ?? null
  );
}
