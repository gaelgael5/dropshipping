// Photo en taille réelle au clic (demande de Gael du 21 décembre 2026). Toute image
// d'une carte photo (.photo-card img) s'ouvre dans une fenêtre, à sa taille d'origine,
// avec défilement si elle dépasse l'écran ; un clic ou Échap referme. Délégation sur
// le document : les photos ajoutées ensuite par HTMX en profitent aussi.
(function () {
  function box() {
    let dialog = document.getElementById("lightbox");
    if (dialog) { return dialog; }
    dialog = document.createElement("dialog");
    dialog.id = "lightbox";
    dialog.className = "lightbox";
    dialog.innerHTML = '<p class="lightbox-size small"></p><img alt="">';
    dialog.addEventListener("click", () => dialog.close());
    document.body.appendChild(dialog);
    return dialog;
  }
  document.addEventListener("click", (event) => {
    const img = event.target.closest(".photo-card img");
    if (!img) { return; }
    event.preventDefault();
    const dialog = box();
    const full = dialog.querySelector("img");
    full.src = img.currentSrc || img.src;
    full.alt = img.alt;
    full.onload = () => {
      dialog.querySelector(".lightbox-size").textContent =
        `${full.naturalWidth} × ${full.naturalHeight} px — cliquer pour fermer`;
    };
    dialog.showModal();
  });
})();
