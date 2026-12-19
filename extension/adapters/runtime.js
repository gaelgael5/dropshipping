// Injecté dans l'onglet actif, au clic seulement (permission activeTab), avant le
// fichier de l'adaptateur. Chaque adaptateur s'inscrit par :
//   globalThis.__atelier.adapters["nom"] = {
//     fields: ["title", "price", ...],            // champs qu'il sait lire
//     extract(doc, loc) -> { fields: {...}, photoUrls: [...], raw: {...} }
//   };
// Les photos sont relues ici, depuis la page : le navigateur les a déjà chargées,
// alors qu'un téléchargement par le serveur buterait sur les protections anti-robot.
globalThis.__atelier = globalThis.__atelier || { adapters: {} };

globalThis.__atelier.run = async (name, maxPhotos) => {
  const adapter = globalThis.__atelier.adapters[name];
  if (!adapter) throw new Error(`adaptateur « ${name} » non chargé`);
  const result = adapter.extract(document, location);
  const fields = result.fields || {};
  const missing = (adapter.fields || []).filter((f) => fields[f] == null || fields[f] === "");
  const photos = [];
  const photoErrors = [];
  const urls = [...new Set(result.photoUrls || [])].slice(0, maxPhotos);
  for (const [i, url] of urls.entries()) {
    try {
      const response = await fetch(url, { credentials: "omit" });
      if (!response.ok) throw new Error(`réponse ${response.status}`);
      const blob = await response.blob();
      const b64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
        reader.onerror = () => reject(reader.error);
        reader.readAsDataURL(blob);
      });
      photos.push({ name: `photo-${i + 1}`, type: blob.type, b64 });
    } catch (err) {
      photoErrors.push({ url, reason: String(err && err.message ? err.message : err) });
    }
  }
  return { fields, missing, raw: { ...(result.raw || {}), photo_errors: photoErrors }, photos };
};
