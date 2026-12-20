// Identifiant rempli d'après le libellé (demande de Gael du 20 décembre 2026).
// Un champ portant data-slug-source="<id du libellé>" suit le libellé tant que la
// personne ne l'a pas modifié elle-même ; ensuite on ne touche plus à sa saisie.
(function () {
  function slugify(text, max) {
    let s = text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
    s = s.replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
    if (s && !/^[a-z]/.test(s)) { s = "x_" + s; } // l'identifiant commence par une lettre
    return s.slice(0, max).replace(/_+$/, "");
  }
  function wire(target) {
    const source = document.getElementById(target.dataset.slugSource);
    if (!source || target.dataset.slugWired) { return; }
    target.dataset.slugWired = "1";
    const max = Number(target.getAttribute("maxlength")) || 40;
    target.addEventListener("input", () => { target.dataset.slugTouched = "1"; });
    source.addEventListener("input", () => {
      if (!target.dataset.slugTouched) { target.value = slugify(source.value, max); }
    });
  }
  function scan(root) { root.querySelectorAll("[data-slug-source]").forEach(wire); }
  document.addEventListener("DOMContentLoaded", () => scan(document));
  // Les fenêtres (ajout de fournisseur) arrivent par HTMX après le chargement.
  document.addEventListener("htmx:afterSwap", (e) => scan(e.target));
})();
