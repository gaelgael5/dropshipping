// Photo en taille réelle au clic (demande de Gael du 21 décembre 2026). Toute image
// d'une carte photo (.photo-card img) s'ouvre dans une fenêtre, à sa taille d'origine,
// avec défilement si elle dépasse l'écran ; un clic ou Échap referme. Délégation sur
// le document : les photos ajoutées ensuite par HTMX en profitent aussi.
// Bouton « Copier l'image » : met l'image dans le presse-papiers pour la coller
// ailleurs (Vinted, messagerie…).
(function () {
  function box() {
    let dialog = document.getElementById("lightbox");
    if (dialog) { return dialog; }
    dialog = document.createElement("dialog");
    dialog.id = "lightbox";
    dialog.className = "lightbox";
    dialog.innerHTML =
      '<div class="lightbox-bar">'
      + '<span class="lightbox-size small"></span>'
      + '<button type="button" class="lightbox-copy">Copier l\'image</button>'
      + '<span class="lightbox-status small" role="status"></span>'
      + "</div><img alt=\"\">";
    dialog.addEventListener("click", (event) => {
      // La barre ne ferme pas : on doit pouvoir cliquer « Copier » sans perdre la photo.
      if (!event.target.closest(".lightbox-bar")) { dialog.close(); }
    });
    dialog.querySelector(".lightbox-copy").addEventListener("click", () => copy(dialog));
    document.body.appendChild(dialog);
    return dialog;
  }

  // Le presse-papiers des navigateurs n'accepte de façon fiable QUE le PNG : un JPEG
  // ou un WebP est donc redessiné en PNG (même taille, aucune perte supplémentaire).
  async function asPng(img) {
    const blob = await (await fetch(img.src, { credentials: "same-origin" })).blob();
    if (blob.type === "image/png") { return blob; }
    const canvas = document.createElement("canvas");
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    canvas.getContext("2d").drawImage(img, 0, 0);
    return new Promise((resolve, reject) => {
      canvas.toBlob((png) => (png ? resolve(png) : reject(new Error("conversion"))), "image/png");
    });
  }

  async function copy(dialog) {
    const status = dialog.querySelector(".lightbox-status");
    const img = dialog.querySelector("img");
    if (!navigator.clipboard || !window.ClipboardItem) {
      status.textContent = "Copie non prise en charge par ce navigateur : clic droit › Copier l'image.";
      return;
    }
    status.textContent = "Copie…";
    try {
      // Promesse passée directement à ClipboardItem : Safari exige que l'écriture parte
      // dans le geste de l'utilisateur, avant toute attente.
      await navigator.clipboard.write([new ClipboardItem({ "image/png": asPng(img) })]);
      status.textContent = "Image copiée ✓ — collez-la avec Ctrl+V";
    } catch (err) {
      status.textContent = "Échec de la copie : clic droit › Copier l'image.";
    }
  }

  document.addEventListener("click", (event) => {
    const img = event.target.closest(".photo-card img");
    if (!img) { return; }
    event.preventDefault();
    const dialog = box();
    const full = dialog.querySelector("img");
    dialog.querySelector(".lightbox-status").textContent = "";
    full.src = img.currentSrc || img.src;
    full.alt = img.alt;
    full.onload = () => {
      dialog.querySelector(".lightbox-size").textContent =
        `${full.naturalWidth} × ${full.naturalHeight} px — cliquer sur la photo pour fermer`;
    };
    dialog.showModal();
  });
})();
