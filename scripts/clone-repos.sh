#!/usr/bin/env bash
# Clones upstream OCUDU and Duranta OpenAirInterface repositories into ./src/
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -f "${ROOT_DIR}/.env" ]]; then
    # shellcheck disable=SC1091
    source "${ROOT_DIR}/.env"
fi

OCUDU_REPO="${OCUDU_REPO:-https://gitlab.com/ocudu/ocudu.git}"
OCUDU_BRANCH="${OCUDU_BRANCH:-main}"
DURANTA_REPO="${DURANTA_REPO:-https://github.com/duranta-project/openairinterface5g.git}"
DURANTA_BRANCH="${DURANTA_BRANCH:-develop}"

mkdir -p "${ROOT_DIR}/src" "${ROOT_DIR}/logs" "${ROOT_DIR}/pcaps"

if [[ -d "${ROOT_DIR}/src/ocudu/.git" ]]; then
    echo "[clone] src/ocudu already exists; skipping clone."
else
    echo "[clone] Cloning OCUDU (${OCUDU_REPO} @ ${OCUDU_BRANCH})..."
    git clone --branch "${OCUDU_BRANCH}" "${OCUDU_REPO}" "${ROOT_DIR}/src/ocudu"
fi

if [[ -d "${ROOT_DIR}/src/openairinterface5g/.git" ]]; then
    echo "[clone] src/openairinterface5g already exists; skipping clone."
else
    echo "[clone] Cloning Duranta OpenAirInterface (${DURANTA_REPO} @ ${DURANTA_BRANCH})..."
    git clone --branch "${DURANTA_BRANCH}" "${DURANTA_REPO}" "${ROOT_DIR}/src/openairinterface5g"
fi

echo "[clone] Done. Repositories ready in ${ROOT_DIR}/src/."
