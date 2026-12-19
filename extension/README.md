# Extension « Pousser une page » (Chrome, Edge, Brave)

Clic droit sur une page → **« Pousser sur le site »** : l'extension envoie la page
telle qu'elle est affichée, avec toutes ses images, à l'atelier. L'atelier la stocke
(menu **Pages**) ; il ne crée pas d'annonce à ce moment-là. Contrat :
`contracts/capture.openapi.json` (`POST /api/pages`).

## Installer (mode développeur)

1. Récupérer le dossier `extension/` (copie du dépôt, branche `dev`).
2. `chrome://extensions` → activer **Mode développeur** (en haut à droite).
3. **Charger l'extension non empaquetée** → choisir le dossier `extension/`.
4. Épingler l'icône (pièce de puzzle → punaise).

## Configurer

Clic sur l'icône → **Configuration** (s'ouvre aussi seule au premier envoi) :

- **Adresse de l'atelier** : celle qui reçoit les pages, par exemple
  `http://host-test-37:8110` pour test1 (réseau Tailscale).
- **Jeton personnel** : à créer dans l'atelier, page **Capteurs** → « Ajouter un
  capteur ». Il n'est affiché qu'une fois.

## Utiliser

- Sur la page d'un article : clic droit → **« Pousser sur le site »**.
- Un clic sur l'icône affiche l'état du dernier envoi de l'onglet : en cours, reçu
  (avec le nombre d'images), ou l'erreur et sa raison.

## Permissions, et pourquoi si peu

`activeTab`, `contextMenus`, `scripting`, `storage` — aucune permission d'hôte. La
page n'est lue qu'au moment du geste, dans l'onglet concerné ; l'atelier est appelé
grâce au CORS de ses routes d'extension. Le jeton reste dans `storage.local` (jamais
synchronisé) et n'est envoyé qu'à l'adresse configurée.

## Tests

- Unitaires : `cd extension && npm test` (Node ≥ 20, aucune dépendance).
- De bout en bout, sur une machine de test où l'atelier est déployé :
  `extension/e2e/run-e2e.sh http://172.17.0.1:<port> <jeton>` — vrai Chrome piloté par
  Puppeteer, boutique fictive.
