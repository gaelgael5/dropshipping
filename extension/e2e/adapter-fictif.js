// Adaptateur de TEST pour un domaine fictif : prouve qu'ajouter un site ne touche
// que le fichier de l'adaptateur et le registre (critère du ticket Extension).
globalThis.__atelier.adapters["fictif"] = {
  fields: ["title", "price", "currency", "composition"],
  extract(doc) {
    const text = (sel) => doc.querySelector(sel)?.textContent.trim() || null;
    return {
      fields: { title: text("h1"), price: text("[data-price]"), currency: "EUR" },
      photoUrls: [...doc.querySelectorAll(".gallery img")].map((img) => img.src),
      raw: { h1: text("h1") },
    };
  },
};
