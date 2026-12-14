#!/usr/bin/env python3
"""3GPP IAB Requirement Traceability Validator & Matrix Generator.

Validates docs/iab/requirements.yaml, enforces code/test existence rules for
IMPLEMENTED/VERIFIED requirements, and generates or checks:
  - docs/iab/spec_traceability_matrix.md
  - docs/iab/verification/test_plan_matrix.md
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
REQ_FILE = WORKSPACE_ROOT / "docs" / "iab" / "requirements.yaml"
SPEC_MATRIX_FILE = WORKSPACE_ROOT / "docs" / "iab" / "spec_traceability_matrix.md"
TEST_MATRIX_FILE = WORKSPACE_ROOT / "docs" / "iab" / "verification" / "test_plan_matrix.md"

ALLOWED_STATUSES = {"PLANNED", "IN_PROGRESS", "IMPLEMENTED", "VERIFIED"}
ALLOWED_RELEASES = {"Rel-16", "Rel-17", "Rel-18"}
ALLOWED_COMPONENTS = {"ocucp", "ocuup", "odu", "duranta-ue", "workspace"}
REQ_ID_PATTERN = re.compile(r"^REQ-IAB-[A-Z0-9]+-\d{3}$")


def _parse_inline_list(raw: str) -> list[str]:
    inner = raw.strip()[1:-1].strip()
    if not inner:
        return []
    items: list[str] = []
    buf: list[str] = []
    in_quote: str | None = None
    for ch in inner:
        if in_quote:
            if ch == in_quote:
                in_quote = None
            else:
                buf.append(ch)
        elif ch in ("'", '"'):
            in_quote = ch
        elif ch == ",":
            items.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        items.append("".join(buf).strip())
    return [i.strip().strip('"').strip("'") for i in items if i.strip()]


def _fallback_parse_requirements_yaml(text: str) -> dict[str, Any]:
    """Minimal dependency-free parser for docs/iab/requirements.yaml."""
    data: dict[str, Any] = {"requirements": []}
    current_req: dict[str, Any] | None = None
    current_list_key: str | None = None
    in_requirements = False

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        if stripped == "requirements:":
            in_requirements = True
            current_list_key = None
            continue

        if not in_requirements:
            if ":" in stripped and not stripped.startswith("- "):
                k, v = stripped.split(":", 1)
                v = v.strip()
                if v:
                    data[k.strip()] = int(v) if v.isdigit() else v
            continue

        if line.startswith("  - id:"):
            if current_req is not None:
                data["requirements"].append(current_req)
            current_req = {"id": line.split(":", 1)[1].strip()}
            current_list_key = None
            continue

        if current_req is None:
            continue

        if line.startswith("      - ") and current_list_key:
            val = line[8:].strip().strip('"').strip("'")
            current_req[current_list_key].append(val)
            continue

        if line.startswith("    ") and ":" in stripped:
            k, v = stripped.split(":", 1)
            k = k.strip()
            v = v.strip()
            if v.startswith("[") and v.endswith("]"):
                current_req[k] = _parse_inline_list(v)
                current_list_key = None
            elif v == "":
                current_req[k] = []
                current_list_key = k
            else:
                val_clean: Any = v.strip('"').strip("'")
                if k == "phase" and str(val_clean).isdigit():
                    val_clean = int(val_clean)
                current_req[k] = val_clean
                current_list_key = None

    if current_req is not None:
        data["requirements"].append(current_req)
    return data


def load_requirements(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore

        parsed = yaml.safe_load(text)
        if isinstance(parsed, dict):
            return parsed
    except ImportError:
        pass
    return _fallback_parse_requirements_yaml(text)


def validate_requirements(data: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    reqs = data.get("requirements")
    if not isinstance(reqs, list) or not reqs:
        return ["requirements.yaml must contain a non-empty 'requirements' list."]

    seen_ids: set[str] = set()
    required_fields = (
        "id",
        "release",
        "phase",
        "spec",
        "clauses",
        "title",
        "description",
        "components",
        "status",
        "code_refs",
        "unit_tests",
        "integration_tests",
        "pcap_assertions",
    )

    for idx, req in enumerate(reqs):
        prefix = f"requirements[{idx}] ({req.get('id', 'UNKNOWN')})"
        for field in required_fields:
            if field not in req:
                errors.append(f"{prefix}: missing required field '{field}'")

        req_id = str(req.get("id", ""))
        if not REQ_ID_PATTERN.match(req_id):
            errors.append(f"{prefix}: invalid id format '{req_id}' (expected REQ-IAB-<AREA>-<NNN>)")
        if req_id in seen_ids:
            errors.append(f"{prefix}: duplicate requirement id '{req_id}'")
        seen_ids.add(req_id)

        release = req.get("release")
        if release not in ALLOWED_RELEASES:
            errors.append(f"{prefix}: invalid release '{release}'")

        phase = req.get("phase")
        if not isinstance(phase, int) or phase < 0 or phase > 9:
            errors.append(f"{prefix}: phase must be an integer 0..9, got {phase!r}")

        status = req.get("status")
        if status not in ALLOWED_STATUSES:
            errors.append(f"{prefix}: invalid status '{status}'")

        components = req.get("components", [])
        if not components or any(c not in ALLOWED_COMPONENTS for c in components):
            errors.append(f"{prefix}: invalid components {components!r}")

        code_refs = req.get("code_refs", [])
        for ref in code_refs:
            rel_path = ref.split("#", 1)[0]
            target = WORKSPACE_ROOT / rel_path
            if not target.exists():
                errors.append(f"{prefix}: code_ref path does not exist: '{rel_path}'")

        if status in ("IMPLEMENTED", "VERIFIED"):
            if not code_refs:
                errors.append(f"{prefix}: status '{status}' requires non-empty code_refs")
            if not req.get("unit_tests"):
                errors.append(f"{prefix}: status '{status}' requires non-empty unit_tests")

        if status == "VERIFIED":
            if not req.get("integration_tests") and not req.get("pcap_assertions"):
                errors.append(
                    f"{prefix}: status 'VERIFIED' requires integration_tests or pcap_assertions"
                )

    return errors


def _fmt_list(values: list[str], backtick: bool = True) -> str:
    if not values:
        return "—"
    if backtick:
        return ", ".join(f"`{v}`" for v in values)
    return ", ".join(values)


def render_spec_matrix(reqs: list[dict[str, Any]]) -> str:
    status_counts = {s: 0 for s in ("VERIFIED", "IMPLEMENTED", "IN_PROGRESS", "PLANNED")}
    for req in reqs:
        status_counts[req["status"]] = status_counts.get(req["status"], 0) + 1

    lines = [
        "# 3GPP IAB & Mobile IAB Specification Traceability Matrix",
        "",
        "<!-- AUTO-GENERATED by scripts/verify_traceability.py from docs/iab/requirements.yaml. Do not hand-edit. -->",
        "",
        f"**Total Requirements:** {len(reqs)} | "
        f"**VERIFIED:** {status_counts['VERIFIED']} | "
        f"**IMPLEMENTED:** {status_counts['IMPLEMENTED']} | "
        f"**IN_PROGRESS:** {status_counts['IN_PROGRESS']} | "
        f"**PLANNED:** {status_counts['PLANNED']}",
        "",
        "| Req ID | Rel | Phase | 3GPP Spec & Clauses | Title | Components | Code Refs | Tests | Status |",
        "| :--- | :--- | :---: | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for req in reqs:
        clauses = ", ".join(req["clauses"])
        spec_col = f"**{req['spec']}** ({clauses})"
        tests = list(req["unit_tests"]) + list(req["integration_tests"])
        lines.append(
            f"| `{req['id']}` | {req['release']} | P{req['phase']} | {spec_col} | "
            f"{req['title']} | {_fmt_list(req['components'])} | "
            f"{_fmt_list(req['code_refs'])} | {_fmt_list(tests)} | **{req['status']}** |"
        )
    lines.append("")
    return "\n".join(lines)


def render_test_plan_matrix(reqs: list[dict[str, Any]]) -> str:
    lines = [
        "# 3GPP IAB Verification & Test Plan Matrix",
        "",
        "<!-- AUTO-GENERATED by scripts/verify_traceability.py from docs/iab/requirements.yaml. Do not hand-edit. -->",
        "",
        "| Phase | Req ID | 3GPP Spec | Unit Tests (L1) | Integration / ZMQ / OTA Tests (L2–L4) | PCAP Assertions (`tshark`) | Status |",
        "| :---: | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for req in sorted(reqs, key=lambda r: (r["phase"], r["id"])):
        lines.append(
            f"| P{req['phase']} | `{req['id']}` | {req['spec']} | "
            f"{_fmt_list(req['unit_tests'])} | {_fmt_list(req['integration_tests'])} | "
            f"{_fmt_list(req['pcap_assertions'])} | **{req['status']}** |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate 3GPP IAB requirement traceability.")
    parser.add_argument(
        "--generate",
        action="store_true",
        help="Regenerate spec_traceability_matrix.md and verification/test_plan_matrix.md.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if generated matrices are out of sync with requirements.yaml.",
    )
    args = parser.parse_args()

    if not REQ_FILE.exists():
        print(f"ERROR: Missing requirement registry: {REQ_FILE}", file=sys.stderr)
        return 1

    data = load_requirements(REQ_FILE)
    errors = validate_requirements(data)
    if errors:
        print("Traceability validation FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    reqs = data["requirements"]
    spec_md = render_spec_matrix(reqs)
    test_md = render_test_plan_matrix(reqs)

    if args.generate:
        SPEC_MATRIX_FILE.parent.mkdir(parents=True, exist_ok=True)
        TEST_MATRIX_FILE.parent.mkdir(parents=True, exist_ok=True)
        SPEC_MATRIX_FILE.write_text(spec_md, encoding="utf-8", newline="\n")
        TEST_MATRIX_FILE.write_text(test_md, encoding="utf-8", newline="\n")
        print(f"Generated {SPEC_MATRIX_FILE.relative_to(WORKSPACE_ROOT)}")
        print(f"Generated {TEST_MATRIX_FILE.relative_to(WORKSPACE_ROOT)}")

    if args.check:
        drift = False
        for path, expected in ((SPEC_MATRIX_FILE, spec_md), (TEST_MATRIX_FILE, test_md)):
            if not path.exists() or path.read_text(encoding="utf-8") != expected:
                print(
                    f"ERROR: {path.relative_to(WORKSPACE_ROOT)} is out of sync. "
                    "Run: python3 scripts/verify_traceability.py --generate",
                    file=sys.stderr,
                )
                drift = True
        if drift:
            return 1

    print(f"Traceability OK: {len(reqs)} requirements validated.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
