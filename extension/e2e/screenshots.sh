#!/usr/bin/env bash
# Régénère les captures du guide : extension/e2e/screenshots.sh <dossier-de-sortie>
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="$(cd "$1" && pwd)"
docker run --rm -v "$HERE/..:/ext:ro" -v "$HERE/screenshots.mjs:/home/pptruser/s.mjs:ro" -v "$OUT:/out" \
  --user "$(id -u):$(id -g)" ghcr.io/puppeteer/puppeteer:latest node /home/pptruser/s.mjs
