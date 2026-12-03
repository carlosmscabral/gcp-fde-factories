"""Deterministic Terraform HCL parser for Stage 01 and Stage 02 prerequisite extraction.

Reads variables, project APIs, Service Accounts, and Custom Roles directly from
`deploy/01-landing-zone/*.tf` and `deploy/02-factory-runtime/*/*.tf` using Python stdlib only.
"""
from __future__ import annotations

import pathlib
import re
from typing import Any

_VAR_BLOCK_RE = re.compile(r'^variable\s+"([^"]+)"\s*\{', re.M)
_RES_BLOCK_RE = re.compile(r'^resource\s+"(google_service_account|google_project_iam_custom_role)"\s+"([^"]+)"\s*\{', re.M)
_LOCAL_LIST_RE = re.compile(r'^\s*([a-z0-9_]+)\s*=\s*\[(.*?)\]', re.M | re.S)
_QUOTED_STR_RE = re.compile(r'"([^"]*)"')
_TOKEN_RE = re.compile(r'\s*(?:(\|\||&&|[()!])|(length\s*\(\s*trimspace\s*\(\s*var\.([a-z0-9_]+)\s*\)\s*\)\s*>\s*0)|(var\.([a-z0-9_]+))|([01]))')


def _extract_braced_body(text: str, open_brace_idx: int) -> tuple[str, int]:
    """Extracts balanced `{ ... }` body starting at `open_brace_idx` while skipping strings."""
    depth, in_str, escape, idx = 0, False, False, open_brace_idx
    while idx < len(text):
        ch = text[idx]
        if in_str:
            escape = False if escape else (ch == "\\")
            if not escape and ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace_idx + 1 : idx], idx + 1
        idx += 1
    return text[open_brace_idx + 1 :], len(text)


def _strip_hcl_comments(text: str) -> str:
    """Strips `#`, `//`, and `/* ... */` comments outside double-quoted HCL strings."""
    pattern = re.compile(r'("(?:\\.|[^"\\])*")|(/\*.*?\*/|//[^\n]*|#[^\n]*)', re.S)
    return pattern.sub(lambda m: m.group(1) if m.group(1) is not None else ("\n" * m.group(2).count("\n")), text)


def _parse_variables_file(path: pathlib.Path) -> dict[str, dict[str, Any]]:
    """Parses Terraform `variable` blocks into `{name: {type, default, description}}`."""
    if not path.is_file():
        return {}
    text = _strip_hcl_comments(path.read_text(encoding="utf-8"))
    result: dict[str, dict[str, Any]] = {}
    for match in _VAR_BLOCK_RE.finditer(text):
        body, _ = _extract_braced_body(text, match.end() - 1)
        desc_m = re.search(r'^\s*description\s*=\s*"([^"]*)"', body, re.M)
        type_m = re.search(r"^\s*type\s*=\s*(.+)$", body, re.M)
        def_m = re.search(r"^\s*default\s*=\s*(.+)$", body, re.M)
        result[match.group(1)] = {
            "type": type_m.group(1).strip() if type_m else "string",
            "default": def_m.group(1).strip() if def_m else None,
            "required": def_m is None,
            "description": desc_m.group(1).strip() if desc_m else "",
        }
    return result


def evaluate_tf_condition(expr: str, flags: dict[str, Any]) -> bool:
    """Evaluates simple Terraform `count` boolean expressions safely without `eval()`."""
    cleaned = re.sub(r"\?\s*1\s*:\s*0\s*$", "", expr.strip()).strip()
    if not cleaned or cleaned == "1":
        return True
    if cleaned == "0":
        return False
    tokens: list[tuple[str, Any]] = []
    pos = 0
    while pos < len(cleaned):
        match = _TOKEN_RE.match(cleaned, pos)
        if not match:
            raise ValueError(f"Unsupported Terraform condition syntax near: {cleaned[pos:pos + 32]!r}")
        pos = match.end()
        if match.group(1):
            tokens.append(("OP", match.group(1)))
        elif match.group(2):
            tokens.append(("BOOL", bool(str(flags.get(match.group(3), "") or "").strip())))
        elif match.group(4):
            tokens.append(("BOOL", bool(flags.get(match.group(5), False))))
        elif match.group(6):
            tokens.append(("BOOL", match.group(6) == "1"))
    cursor = [0]

    def parse_or() -> bool:
        """Parses logical OR (`||`) expressions."""
        val = parse_and()
        while cursor[0] < len(tokens) and tokens[cursor[0]] == ("OP", "||"):
            cursor[0] += 1
            rhs = parse_and()
            val = val or rhs
        return val

    def parse_and() -> bool:
        """Parses logical AND (`&&`) expressions."""
        val = parse_unary()
        while cursor[0] < len(tokens) and tokens[cursor[0]] == ("OP", "&&"):
            cursor[0] += 1
            rhs = parse_unary()
            val = val and rhs
        return val

    def parse_unary() -> bool:
        """Parses negation (`!`), parenthesized groups, and boolean literals."""
        if cursor[0] < len(tokens) and tokens[cursor[0]] == ("OP", "!"):
            cursor[0] += 1
            return not parse_unary()
        if cursor[0] < len(tokens) and tokens[cursor[0]] == ("OP", "("):
            cursor[0] += 1
            val = parse_or()
            if cursor[0] >= len(tokens) or tokens[cursor[0]] != ("OP", ")"):
                raise ValueError(f"Unbalanced parentheses in Terraform condition: {expr!r}")
            cursor[0] += 1
            return val
        if cursor[0] < len(tokens) and tokens[cursor[0]][0] == "BOOL":
            val = bool(tokens[cursor[0]][1])
            cursor[0] += 1
            return val
        raise ValueError(f"Unexpected token in Terraform condition: {expr!r}")

    out = parse_or()
    if cursor[0] != len(tokens):
        raise ValueError(f"Trailing tokens in Terraform condition: {expr!r}")
    return out


def safe_evaluate_tf_condition(expr: str, flags: dict[str, Any]) -> tuple[bool, bool]:
    """Evaluates a Terraform condition and keeps unsupported syntax included without crashing."""
    try:
        return evaluate_tf_condition(expr, flags), True
    except ValueError:
        return True, False


def _parse_apis_file(path: pathlib.Path) -> dict[str, dict[str, Any]]:
    """Extracts unconditional and flag-gated GCP APIs from `deploy/01-landing-zone/apis.tf`."""
    if not path.is_file():
        return {}
    text = _strip_hcl_comments(path.read_text(encoding="utf-8"))
    loc_idx = text.find("locals {")
    if loc_idx < 0:
        return {}
    locals_body, _ = _extract_braced_body(text, text.index("{", loc_idx))
    parsed: dict[str, dict[str, Any]] = {}
    for key in ("hub_apis", "inference_apis", "sandbox_apis"):
        m = re.search(rf"^\s*{key}\s*=\s*", locals_body, re.M)
        if not m:
            parsed[key] = {"base": [], "conditional": []}
            continue
        start = m.end()
        next_m = re.search(r"^\s*(?:hub_apis|inference_apis|sandbox_apis|project_api_pairs)\s*=", locals_body[start:], re.M)
        chunk = locals_body[start : start + next_m.start()] if next_m else locals_body[start:]
        base_m = re.search(r"\[([^\]]+)\]", chunk, re.S)
        base = list(dict.fromkeys(_QUOTED_STR_RE.findall(base_m.group(1)))) if base_m else []
        conds = [
            {"flag": cm.group(1), "apis": _QUOTED_STR_RE.findall(cm.group(2))}
            for cm in re.finditer(r"var\.([a-z0-9_]+)\s*\?\s*\[([^\]]+)\]\s*:\s*\[\]", chunk, re.S)
        ]
        parsed[key] = {"base": base, "conditional": conds}
    return parsed


def _extract_count_expr(body: str) -> str:
    """Extracts a single-line or multi-line parenthesized `count = ...` expression."""
    lines = body.splitlines()
    for idx, line in enumerate(lines):
        m = re.match(r"^\s*count\s*=\s*(.+)$", line)
        if not m:
            continue
        parts = [m.group(1).strip()]
        balance = parts[0].count("(") - parts[0].count(")")
        j = idx + 1
        while j < len(lines) and (balance > 0 or parts[-1].endswith(("&&", "||", "?", ":", "(", "!"))):
            nxt = lines[j].strip()
            parts.append(nxt)
            balance += nxt.count("(") - nxt.count(")")
            j += 1
        return " ".join(parts).strip()
    return "1"


def _parse_iam_locals(stage01_dir: pathlib.Path) -> dict[str, list[str]]:
    """Extracts shared permission list locals from `deploy/01-landing-zone/iam.tf`."""
    iam_path = stage01_dir / "iam.tf"
    if not iam_path.is_file():
        return {}
    text = _strip_hcl_comments(iam_path.read_text(encoding="utf-8"))
    return {m.group(1): _QUOTED_STR_RE.findall(m.group(2)) for m in _LOCAL_LIST_RE.finditer(text)}


def _resolve_permissions(body: str, iam_locals: dict[str, list[str]]) -> list[str]:
    """Resolves literal or `concat(local.*)` permission lists from a custom role resource."""
    conc_m = re.search(r"^\s*permissions\s*=\s*distinct\(concat\(([^)]+)\)\)", body, re.M)
    if conc_m:
        perms: list[str] = []
        for local_ref in re.findall(r"local\.([a-z0-9_]+)", conc_m.group(1)):
            for perm in iam_locals.get(local_ref, []):
                if perm not in perms:
                    perms.append(perm)
        return perms
    list_m = re.search(r"^\s*permissions\s*=\s*\[(.*?)\]", body, re.M | re.S)
    return _QUOTED_STR_RE.findall(list_m.group(1)) if list_m else []


def parse_terraform_catalog(repo_root: pathlib.Path) -> dict[str, Any]:
    """Parses Stage 01 and Stage 02 Terraform files into a normalized GCP catalog."""
    stage01_dir = repo_root / "deploy" / "01-landing-zone"
    stage02_dir = repo_root / "deploy" / "02-factory-runtime"
    iam_locals = _parse_iam_locals(stage01_dir)
    service_accounts: list[dict[str, Any]] = []
    custom_roles: list[dict[str, Any]] = []
    for tf_path in sorted(stage01_dir.glob("*.tf")):
        text = _strip_hcl_comments(tf_path.read_text(encoding="utf-8"))
        match = _RES_BLOCK_RE.finditer(text)
        for m in match:
            res_type, res_name = m.group(1), m.group(2)
            body, _ = _extract_braced_body(text, m.end() - 1)
            proj_m = re.search(r"^\s*project\s*=\s*var\.([a-z0-9_]+)", body, re.M)
            title_m = re.search(r'^\s*(?:display_name|title)\s*=\s*"([^"]*)"', body, re.M)
            desc_m = re.search(r'^\s*description\s*=\s*"([^"]*)"', body, re.M)
            count_expr = _extract_count_expr(body)
            project_var = proj_m.group(1) if proj_m else "unknown"
            if res_type == "google_service_account":
                acc_m = re.search(r'^\s*account_id\s*=\s*"([^"]*)"', body, re.M)
                service_accounts.append({"resource_name": res_name, "tf_file": tf_path.name, "project_var": project_var, "account_id": acc_m.group(1) if acc_m else res_name, "display_name": title_m.group(1) if title_m else "", "count_expr": count_expr})
            else:
                role_m = re.search(r'^\s*role_id\s*=\s*"([^"]*)"', body, re.M)
                perms = _resolve_permissions(body, iam_locals)
                custom_roles.append({"resource_name": res_name, "tf_file": tf_path.name, "project_var": project_var, "role_id": role_m.group(1) if role_m else res_name, "title": title_m.group(1) if title_m else "", "description": desc_m.group(1) if desc_m else "", "count_expr": count_expr, "permissions": perms, "permission_count": len(perms)})
    return {
        "stage01_variables": _parse_variables_file(stage01_dir / "variables.tf"),
        "stage02_variables": {"lite-vm": _parse_variables_file(stage02_dir / "lite-vm" / "variables.tf"), "ha-gke": _parse_variables_file(stage02_dir / "ha-gke" / "variables.tf")},
        "apis": _parse_apis_file(stage01_dir / "apis.tf"),
        "service_accounts": service_accounts,
        "custom_roles": custom_roles,
    }
