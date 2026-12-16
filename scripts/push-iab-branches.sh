#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

check_repo() {
  local repo_rel="$1"
  local expected_branch="$2"
  local repo_dir="${ROOT_DIR}/${repo_rel}"

  if [[ ! -d "${repo_dir}" ]]; then
    echo "ERROR: Missing repository directory: ${repo_dir}" >&2
    exit 1
  fi

  local branch
  branch="$(git -C "${repo_dir}" symbolic-ref --short HEAD 2>/dev/null || true)"
  if [[ -z "${branch}" ]]; then
    echo "ERROR: ${repo_rel} is in detached HEAD state (expected ${expected_branch})." >&2
    exit 1
  fi
  if [[ "${branch}" == "main" || "${branch}" == "develop" ]]; then
    echo "ERROR: Refusing to push protected branch '${branch}' in ${repo_rel}." >&2
    exit 1
  fi
  if [[ "${branch}" != "${expected_branch}" ]]; then
    echo "ERROR: ${repo_rel} is on branch '${branch}', expected '${expected_branch}'." >&2
    exit 1
  fi

  if ! git -C "${repo_dir}" remote get-url origin >/dev/null 2>&1; then
    echo "ERROR: Remote 'origin' is not configured in ${repo_rel}." >&2
    exit 1
  fi

  if [[ "${repo_rel}" == "." ]]; then
    local tracked_src staged_src
    tracked_src="$(git -C "${repo_dir}" ls-files src)"
    staged_src="$(git -C "${repo_dir}" diff --cached --name-only -- src)"
    if [[ -n "${tracked_src}" || -n "${staged_src}" ]]; then
      echo "ERROR: src/ must never be tracked or staged in workspace root (.):" >&2
      printf '%s\n%s\n' "${tracked_src}" "${staged_src}" >&2
      exit 1
    fi
  fi
}

push_repo() {
  local repo_rel="$1"
  local expected_branch="$2"
  local repo_dir="${ROOT_DIR}/${repo_rel}"

  echo "=== Pushing ${repo_rel} -> origin ${expected_branch} ==="
  git -C "${repo_dir}" push origin "${expected_branch}"
}

check_repo "." "feat/iab-workspace"
check_repo "src/ocudu" "feat/iab-rel18"
check_repo "src/openairinterface5g" "feat/iab-mt-rel18"

push_repo "." "feat/iab-workspace"
push_repo "src/ocudu" "feat/iab-rel18"
push_repo "src/openairinterface5g" "feat/iab-mt-rel18"

echo "All 3 IAB feature branches pushed cleanly to origin."
