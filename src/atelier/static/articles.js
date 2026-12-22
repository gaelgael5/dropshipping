// Écran Articles : marque la ligne ouverte dans le panneau de droite, et ramène le
// panneau en vue sur téléphone (les deux colonnes y sont empilées : sans ce défilement,
// le détail se chargerait hors de l'écran, sous la liste).
(function () {
  document.addEventListener("click", (event) => {
    const link = event.target.closest(".article-row > a");
    if (!link) { return; }
    document.querySelectorAll(".article-row.is-selected")
      .forEach((row) => row.classList.remove("is-selected"));
    link.parentElement.classList.add("is-selected");
  });
  document.addEventListener("htmx:afterSwap", (event) => {
    if (event.target.id !== "article-detail") { return; }
    if (window.matchMedia("(max-width: 60rem)").matches) {
      event.target.scrollIntoView({ behavior: "smooth", block: "start" });
    } else {
      event.target.scrollTop = 0;
    }
  });
})();
