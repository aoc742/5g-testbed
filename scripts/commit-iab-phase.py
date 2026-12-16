#!/usr/bin/env python3
"""Reusable atomic commit helper for the 3-repo IAB workspace.

Reads .git/iab_commit_plan.json containing a JSON list of commit specs:
  [
    {"repo": ".", "files": ["Makefile", ...], "message": "..."},
    {"repo": "src/ocudu", "files": [...], "message": "..."},
    {"repo": "src/openairinterface5g", "files": [...], "message": "..."}
  ]

Validates all entries before executing any git commit, enforces branch and LF
line-ending hygiene, stages & commits each group atomically, and removes
.git/iab_commit_plan.json only after all commits succeed.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
PLAN_PATH = WORKSPACE_ROOT / ".git" / "iab_commit_plan.json"

EXPECTED_BRANCHES: dict[str, str] = {
    ".": "feat/iab-workspace",
    "src/ocudu": "feat/iab-rel18",
    "src/openairinterface5g": "feat/iab-mt-rel18",
}

LF_SUFFIXES = {".sh", ".py", ".yml", ".yaml", ".conf"}
LF_FILENAMES = {"Makefile"}


def run_git(repo_dir: Path, args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def requires_lf_check(rel_path: str) -> bool:
    p = Path(rel_path)
    return p.suffix in LF_SUFFIXES or p.name in LF_FILENAMES


def validate_plan(plan: object) -> list[dict[str, object]]:
    if not isinstance(plan, list) or not plan:
        raise ValueError("Commit plan must be a non-empty JSON list.")

    # Validate branch state once per referenced repo
    checked_repos: set[str] = set()
    normalized: list[dict[str, object]] = []

    for idx, entry in enumerate(plan):
        if not isinstance(entry, dict):
            raise ValueError(f"Entry {idx} must be a JSON object.")
        repo = entry.get("repo")
        files = entry.get("files")
        message = entry.get("message")

        if repo not in EXPECTED_BRANCHES:
            raise ValueError(
                f"Entry {idx}: invalid repo {repo!r}; expected one of {sorted(EXPECTED_BRANCHES)}."
            )
        if not isinstance(files, list) or not files or not all(isinstance(f, str) and f.strip() for f in files):
            raise ValueError(f"Entry {idx}: 'files' must be a non-empty list of file paths.")
        if not isinstance(message, str) or not message.strip():
            raise ValueError(f"Entry {idx}: 'message' must be a non-empty string.")

        repo_dir = (WORKSPACE_ROOT / repo).resolve()
        if repo not in checked_repos:
            res = run_git(repo_dir, ["symbolic-ref", "--short", "HEAD"], check=False)
            branch = res.stdout.strip()
            expected = EXPECTED_BRANCHES[repo]
            if res.returncode != 0 or branch != expected:
                raise RuntimeError(
                    f"Repo {repo!r} is on branch {branch!r}, expected {expected!r}."
                )
            checked_repos.add(repo)

        for rel_file in files:
            norm = rel_file.replace("\\", "/").lstrip("./")
            if repo == "." and (norm == "src" or norm.startswith("src/")):
                raise ValueError(f"Entry {idx}: forbidden src/ path {rel_file!r} in workspace root commit.")

            target = repo_dir / rel_file
            if target.exists():
                if target.is_dir():
                    raise ValueError(f"Entry {idx}: {rel_file!r} is a directory; specify explicit file paths.")
                if requires_lf_check(rel_file):
                    raw = target.read_bytes()
                    if b"\r" in raw:
                        raise ValueError(f"Entry {idx}: CRLF detected in {repo}/{rel_file}; convert to LF first.")
            else:
                # Allow committing tracked deletions only
                ls_res = run_git(repo_dir, ["ls-files", "--error-unmatch", "--", rel_file], check=False)
                if ls_res.returncode != 0:
                    raise FileNotFoundError(f"Entry {idx}: path does not exist and is not tracked: {repo}/{rel_file}")

        normalized.append({"repo": repo, "files": files, "message": message.strip()})

    return normalized


def main() -> int:
    if not PLAN_PATH.exists():
        print(f"ERROR: Missing commit plan: {PLAN_PATH}", file=sys.stderr)
        return 1

    try:
        raw_plan = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
        entries = validate_plan(raw_plan)
    except Exception as exc:
        print(f"Commit plan validation FAILED: {exc}", file=sys.stderr)
        return 1

    for idx, entry in enumerate(entries, start=1):
        repo = str(entry["repo"])
        files = [str(f) for f in entry["files"]]  # type: ignore[union-attr]
        message = str(entry["message"])
        repo_dir = (WORKSPACE_ROOT / repo).resolve()

        print(f"[{idx}/{len(entries)}] {repo}: staging {len(files)} file(s)...")
        add_res = run_git(repo_dir, ["add", "--", *files], check=False)
        if add_res.returncode != 0:
            print(f"ERROR: git add failed in {repo}: {add_res.stderr.strip()}", file=sys.stderr)
            return 1

        commit_res = run_git(repo_dir, ["commit", "-m", message], check=False)
        if commit_res.returncode != 0:
            print(
                f"ERROR: git commit failed in {repo}:\n{commit_res.stdout.strip()}\n{commit_res.stderr.strip()}",
                file=sys.stderr,
            )
            return 1
        print(f"  OK: {commit_res.stdout.strip().splitlines()[0] if commit_res.stdout.strip() else 'committed'}")

    PLAN_PATH.unlink()
    print(f"All {len(entries)} commit(s) succeeded; removed {PLAN_PATH.relative_to(WORKSPACE_ROOT)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
