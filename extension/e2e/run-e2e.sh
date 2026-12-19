#!/usr/bin/env bash
# E2E de l'extension sur une machine de test, contre l'atelier déployé par dev-deploy.sh.
# Usage : extension/e2e/run-e2e.sh <url-atelier-vue-des-conteneurs> <jeton-capteur>
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ATELIER_URL="$1"; CAPTURE_TOKEN="$2"
WORK="$(mktemp -d)"; NET="atelier-e2e-$$"
cleanup() { docker rm -f "shop-$$" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

# Copie de l'extension + adaptateur de test : SEULS le fichier de l'adaptateur et le
# registre sont touchés, ce qui vérifie le critère « ajouter un site ».
mkdir "$WORK/ext" && cp -r "$HERE/../." "$WORK/ext/" && rm -rf "$WORK/ext/e2e" "$WORK/ext/tests"
cp "$HERE/adapter-fictif.js" "$WORK/ext/adapters/fictif.js"
sed -i 's#^export const ADAPTERS = \[#&\n  { name: "fictif", version: "e2e-1", domains: ["boutique-fictive.test"], file: "adapters/fictif.js" },#' "$WORK/ext/lib/registry.js"
grep -q boutique-fictive "$WORK/ext/lib/registry.js"

docker network create "$NET" >/dev/null
docker run -d --rm --name "shop-$$" --network "$NET" \
  --network-alias boutique-fictive.test --network-alias autre-site.test \
  -v "$HERE/shop:/srv:ro" -w /srv python:3.12-slim python -m http.server 80 >/dev/null
docker run --rm --network "$NET" --add-host=host.docker.internal:host-gateway \
  -e ATELIER_URL="$ATELIER_URL" -e CAPTURE_TOKEN="$CAPTURE_TOKEN" \
  -v "$WORK/ext:/ext:ro" -v "$HERE/run.mjs:/home/pptruser/run.mjs:ro" \
  ghcr.io/puppeteer/puppeteer:latest node /home/pptruser/run.mjs
