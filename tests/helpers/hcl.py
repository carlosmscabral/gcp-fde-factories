"""Lightweight pure-Python Terraform HCL block parser for structural policy tests.

Replaces brittle substring checks with balanced-brace resource and block inspection
after stripping single-line and block comments outside quoted strings.
"""
from __future__ import annotations

import pathlib
import re

_BLOCK_HEAD_RE = re.compile(
    r'^\s*(resource|data|variable|output|module)\s+"([^"]+)"(?:\s+"([^"]+)")?\s*\{',
    re.M,
)


def strip_hcl_comments(text: str) -> str:
    """Strips `#`, `//`, and `/* ... */` comments outside double-quoted HCL strings."""
    out: list[str] = []
    in_str = False
    in_block_comment = False
    escape = False
    idx = 0
    n = len(text)
    while idx < n:
        ch = text[idx]
        nxt = text[idx + 1] if idx + 1 < n else ""
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                idx += 2
                continue
            if ch == "\n":
                out.append("\n")
            idx += 1
            continue
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            idx += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            idx += 1
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            idx += 2
            continue
        if ch == "#" or (ch == "/" and nxt == "/"):
            while idx < n and text[idx] != "\n":
                idx += 1
            continue
        out.append(ch)
        idx += 1
    return "".join(out)


def extract_braced_body(text: str, open_brace_idx: int) -> tuple[str, int]:
    """Extracts the balanced `{ ... }` body starting at `open_brace_idx`."""
    depth = 0
    in_str = False
    escape = False
    idx = open_brace_idx
    while idx < len(text):
        ch = text[idx]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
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
    raise ValueError(f"Unbalanced braces starting at offset {open_brace_idx}.")


def iter_blocks(
    hcl_text: str,
    kind: str = "resource",
    block_type: str | None = None,
) -> list[tuple[str, str, str]]:
    """Returns `(block_type, block_name, body)` tuples for matching top-level HCL blocks."""
    cleaned = strip_hcl_comments(hcl_text)
    results: list[tuple[str, str, str]] = []
    for match in _BLOCK_HEAD_RE.finditer(cleaned):
        if match.group(1) != kind:
            continue
        b_type = match.group(2)
        b_name = match.group(3) or b_type
        if block_type is not None and b_type != block_type:
            continue
        body, _ = extract_braced_body(cleaned, match.end() - 1)
        results.append((b_type, b_name, body))
    return results


def load_tf_tree(dir_path: pathlib.Path, pattern: str = "*.tf") -> str:
    """Reads and concatenates all matching Terraform files excluding `.terraform` caches."""
    files = [
        p for p in sorted(dir_path.glob(pattern))
        if ".terraform" not in p.parts
    ]
    return "\n".join(p.read_text(encoding="utf-8") for p in files)
