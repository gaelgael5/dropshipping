// Exécuté DANS la page, au geste de la personne (menu « Pousser sur le site ») :
// la permission activeTab ne donne accès à l'onglet qu'à ce moment-là.
// Cette fonction est sérialisée par chrome.scripting : elle doit se suffire à
// elle-même (aucune variable extérieure).
export async function collectPage(maxImageBytes) {
  // Meilleure résolution proposée : le plus grand descripteur de srcset, sinon
  // l'image effectivement affichée.
  const best = (img) => {
    const candidates = (img.getAttribute("srcset") || "")
      .split(",")
      .map((part) => part.trim().split(/\s+/))
      .filter(([url]) => url)
      .map(([url, size]) => [url, parseFloat(size) || 1]);
    if (candidates.length) {
      candidates.sort((a, b) => b[1] - a[1]);
      return new URL(candidates[0][0], document.baseURI).href;
    }
    return img.currentSrc || img.src;
  };
  const sources = [];
  const add = (src) => {
    if (src && /^(https?|data):/.test(src) && !sources.includes(src)) sources.push(src);
  };
  for (const img of document.images) add(best(img));
  // Photos du produit déclarées dans les données schema.org (JSON-LD) de la page :
  // beaucoup de sites (Shein…) n'affichent la galerie qu'en vignettes, alors que ces
  // données donnent les grandes versions. Elles servent de modèles pour reproduire
  // fidèlement le vêtement (décision de Gael, 20 décembre 2026). Générique : aucun site
  // nommé. Seules les images du produit lui-même (pas celles de ses variantes, qui
  // répètent souvent la première en petit), et au plus MAX_LD_IMAGES.
  const MAX_LD_IMAGES = 20;
  const ldImages = [];
  const imageUrls = (value) => {
    const list = Array.isArray(value) ? value : [value];
    return list
      .map((v) => (typeof v === "string" ? v : v && (v.contentUrl || v.url)))
      .filter((v) => typeof v === "string" && v);
  };
  const visit = (node, depth) => {
    if (!node || typeof node !== "object" || depth > 6) return;
    if (Array.isArray(node)) { node.forEach((n) => visit(n, depth + 1)); return; }
    const types = [].concat(node["@type"] || []);
    if (types.some((t) => t === "Product" || t === "ProductGroup")) {
      for (const u of imageUrls(node.image)) ldImages.push(u);
    }
    for (const [key, child] of Object.entries(node)) {
      if (key !== "hasVariant" && key !== "image") visit(child, depth + 1);
    }
  };
  for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
    try { visit(JSON.parse(script.textContent || ""), 0); } catch (_) { /* JSON-LD illisible : ignoré */ }
  }
  for (const u of ldImages.slice(0, MAX_LD_IMAGES)) {
    try { add(new URL(u, document.baseURI).href); } catch (_) { /* adresse invalide : ignorée */ }
  }
  const images = [];
  const failed = [];
  let total = 0;
  for (const src of sources) {
    try {
      // Relue par la page elle-même : le navigateur l'a déjà chargée, alors qu'un
      // téléchargement par le serveur buterait sur les protections anti-robot.
      const response = await fetch(src, { credentials: "omit" });
      if (!response.ok) throw new Error(`réponse ${response.status}`);
      const blob = await response.blob();
      if (total + blob.size > maxImageBytes) {
        failed.push({ src, reason: "limite de taille de l'envoi atteinte" });
        continue;
      }
      total += blob.size;
      const b64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
        reader.onerror = () => reject(reader.error);
        reader.readAsDataURL(blob);
      });
      images.push({ src, type: blob.type, b64 });
    } catch (err) {
      failed.push({ src, reason: String((err && err.message) || err) });
    }
  }
  // La page telle qu'affichée (après rendu), scripts compris : décision de Gael.
  const html = `<!DOCTYPE html>\n${document.documentElement.outerHTML}`;
  return { url: location.href, title: document.title, html, images, failed };
}
