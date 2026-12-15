#!/usr/bin/env bash
# Push IAB feature branches to origin (never main/develop).
set -u
cd ~/ocudu-duranta-5g-workspace || exit 1
rc=0
push() {
  local repo="$1" branch="$2"
  echo "=== $repo -> origin/$branch ==="
  if [ "$(git -C "$repo" branch --show-current)" != "$branch" ]; then
    echo "ERROR: $repo not on $branch, skipping"; rc=1; return
  fi
  git -C "$repo" push -u origin "$branch" || rc=1
}
push . feat/iab-workspace
push src/ocudu feat/iab-rel18
push src/openairinterface5g feat/iab-mt-rel18
exit $rc
