# Étape à part : lit la branche et le commit dans le dépôt cloné (Komodo, dev-deploy)
# et note l'heure du build. Le .git ne passe pas dans l'image finale, seul le petit
# fichier produit y est copié (page « À propos »). Contexte entier copié plutôt que
# .git seul : un COPY .git échouerait sur un contexte sans dépôt, ici l'information
# devient simplement « inconnue ».
FROM python:3.12-slim AS buildinfo
COPY . /ctx
RUN python /ctx/scripts/build_info.py /ctx/.git /build-info.json

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dépendances d'abord : cette couche reste en cache tant que le verrou ne change pas.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev
# L'extension voyage avec l'atelier : la page « Extension » sert toujours le paquet
# qui correspond au code déployé.
COPY extension ./extension
COPY --from=buildinfo /build-info.json /app/build-info.json

# Le répertoire est créé dans l'image avec le bon propriétaire : un volume
# nommé monté dessus hérite de ces droits à sa création. Sans cela il
# appartiendrait à root et l'atelier refuserait de démarrer (volume non inscriptible).
RUN useradd --system --uid 10001 atelier \
    && mkdir -p /data/images \
    && chown atelier /data/images
USER atelier

EXPOSE 8000
CMD ["/app/.venv/bin/atelier"]
