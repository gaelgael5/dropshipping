# Extension de capture (Chrome, Edge, Brave)

Sur la page d'un article, un clic sur le bouton de l'extension lit la page et
l'envoie à l'atelier (`POST /api/capture`, contrat : `contracts/capture.openapi.json`).

## Installer en mode développeur

1. `chrome://extensions` → activer « Mode développeur ».
2. « Charger l'extension non empaquetée » → choisir ce dossier `extension/`.
3. Au premier clic, l'écran de configuration s'ouvre : adresse de l'atelier et jeton
   personnel (écran Capteurs de l'atelier, affiché une seule fois).

## Permissions, et pourquoi si peu

`activeTab`, `scripting`, `storage` — aucune permission d'hôte. La page n'est lue
qu'au clic, dans l'onglet actif ; l'atelier est appelé grâce au CORS de l'appel de
capture. Le jeton est gardé dans `storage.local` (jamais synchronisé) et n'est envoyé
qu'à l'adresse configurée.

## Ajouter un site

1. Écrire `adapters/<site>.js` sur le modèle décrit en tête de `adapters/runtime.js`.
2. Ajouter son entrée dans `lib/registry.js` (nom, version, domaines, fichier).

Rien d'autre à toucher. Sans adaptateur, l'extension envoie l'URL seule et le dit.

## Tests

- Unitaires : `cd extension && npm test` (Node ≥ 20, aucune dépendance).
- De bout en bout, sur une machine de test où l'atelier est déployé :
  `extension/e2e/run-e2e.sh http://172.17.0.1:<port> <jeton>` — vrai Chrome piloté
  par Puppeteer, vrai clic sur le bouton, boutique fictive et adaptateur de test.
