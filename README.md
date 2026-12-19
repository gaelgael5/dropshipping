# Atelier d'annonces candidates

De l'URL d'achat à l'annonce prête. Application autonome : FastAPI + Jinja2 + HTMX
(servi localement, sans étape de build), PostgreSQL dédiée via asyncpg.

## Lancer

```bash
cp .env.example .env   # puis renseigner les valeurs
docker compose up --build
```

L'application écoute sur <http://localhost:8000> (port côté hôte réglable par
`ATELIER_PUBLISHED_PORT`), santé sur `/api/health`
(200 si la base répond, 503 sinon).

## Configuration (variables d'environnement)

| Variable | Rôle |
|---|---|
| `ATELIER_DATABASE_URL` | chaîne de connexion PostgreSQL (obligatoire) |
| `ATELIER_IMAGES_ROOT` | racine du volume d'images, doit être inscriptible (obligatoire) |
| `ATELIER_CAPTURE_TOKEN` | jeton d'origine du capteur « Gael », lu tant qu'il n'a pas de jeton ; ensuite géré sur l'écran Capteurs (facultatif) |
| `ATELIER_PUBLIC_URL` | adresse publique annoncée aux clients OAuth/MCP, sans `/` final (facultative) |
| `ATELIER_SECRETS_KEY` | clef maîtresse du coffre de secrets, 64 caractères hexadécimaux (obligatoire ; à sauvegarder à part de la base) |
| `ATELIER_HTTP_HOST` / `ATELIER_HTTP_PORT` | adresse d'écoute (défaut `127.0.0.1:8000`) |
| `ATELIER_DB_CONNECT_TIMEOUT_S` | délai de connexion à la base au démarrage (défaut 10 s) |

Au démarrage, l'atelier vérifie le volume, se connecte à la base, puis applique les
migrations manquantes (`src/atelier/migrations/NNNN_nom.sql`, jamais modifiées une fois
appliquées). Tout échec s'affiche en une ligne explicite et le processus sort en code 1.

## Appel de capture

`POST /api/capture`, authentifié par l'en-tête `X-Capture-Token` (jeton personnel
d'un capteur). Deux formes : JSON `{"url": …}` (raccourci du téléphone), ou envoi
multipart avec une partie `capture` (le même JSON, enrichi des champs lus sur la page)
et des fichiers `photos` (extension navigateur). Le contrat fait foi :
[`contracts/capture.openapi.json`](contracts/capture.openapi.json).

L’extension navigateur (clic droit → « Pousser sur le site ») est dans [`extension/`](extension/README.md) ; les pages poussées sont dans le menu Pages.

## Développement

```bash
uv sync
export ATELIER_TEST_ADMIN_DSN=postgresql://postgres@localhost/postgres  # serveur de test
uv run pytest --cov=src
uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src
```

Les tests PostgreSQL créent une base jetable par exécution sur le serveur désigné par
`ATELIER_TEST_ADMIN_DSN` ; sans cette variable, ils sont ignorés.

## Déployer sur une machine de test

Toujours par `dev-deploy.sh`, depuis un clone de la branche `dev` sur la machine :

```bash
git clone -b dev https://github.com/gaelgael5/dropshipping.git && cd dropshipping
ATELIER_PUBLISHED_PORT=8110 ./dev-deploy.sh     # premier passage : choisir un port libre
PORTAL_TOKEN=<login>:<code> ./dev-deploy.sh --exposer-seulement   # déclaration à l'annuaire
```

Le script se met à jour depuis `origin/dev`, génère les secrets manquants dans `.env`
(sans jamais écraser l'existant), construit, relance, vérifie le schéma et la santé,
puis déclare le service au portail si un code TOTP est fourni.

## Connecteurs MCP

Le serveur MCP de l'atelier répond sur `POST /mcp` (HTTP, sans état). Deux façons de s'y
authentifier, gérées sur la page **Connecteurs** :

- **Claude web** : connecteur personnalisé claude.ai, en OAuth 2.1 (inscription dynamique,
  PKCE S256). L'autorisation exige un code d'appairage à usage unique généré sur la page.
  claude.ai doit pouvoir joindre l'atelier depuis Internet à l'adresse `ATELIER_PUBLIC_URL`.
- **Agents** : clef d'API créée sur la page (affichée une seule fois), passée dans
  `Authorization: Bearer …` ou `X-Api-Key: …` (ce dernier traverse le portail, qui retire
  `Authorization`).

## Fournisseurs d'IA (Gemini, OpenAI)

La page **Fournisseurs** règle, pour Google Gemini et OpenAI, le modèle texte et le modèle
image, et propose un test de connexion : il lit la fiche des deux modèles (rien de facturé)
et dit si la clef manque, est refusée, ou si un modèle est inconnu. Les clefs se rangent dans
le coffre (page **Secrets**) sous `ia/gemini_api_key` et `ia/openai_api_key` — pour OpenAI,
une clef de l'API de la plateforme : un abonnement ChatGPT ne donne pas accès à l'API.
