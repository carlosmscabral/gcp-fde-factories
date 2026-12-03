"""Zero-PII detectors, safe identifier hashing, and strict scalar coercers for BigQuery export (ADR-024 H4/L5).

Provides fail-closed PII/secret detection (email, formatted and raw mod-11 CPF, CNPJ, Brazilian
phone numbers, credit cards, bearer/API tokens, PEM blocks, stack traces) plus deterministic
parameter hashing so benign parametrized tests neither leak PII nor trigger false positives.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

INT64_MIN = -(1 << 63)
INT64_MAX = (1 << 63) - 1

_PARAM_BRACKET_RE = re.compile(r"\[([^\[\]]+)\]")
_RAW_11_DIGITS_RE = re.compile(r"(?<!\d)(\d{11})(?!\d)")

PII_AND_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("cpf", re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")),
    ("cnpj", re.compile(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b")),
    ("br_phone", re.compile(r"(?:\+55[\s-]*)?(?:\(?\d{2}\)?[\s-]*)?9?\d{4}-\d{4}\b")),
    ("credit_card", re.compile(r"\b(?:\d{4}[- ]?){3}\d{4}\b")),
    ("bearer_token", re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}", re.I)),
    (
        "secret_prefix",
        re.compile(
            r"\b(?:(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{12,}"
            r"|AIza[0-9A-Za-z_-]{20,}"
            r"|sk-(?:proj-|ant-)?[A-Za-z0-9]{20,}"
            r"|ya2[9]\.[0-9A-Za-z._-]{16,})"
        ),
    ),
    ("pem_block", re.compile(r"-----BEGIN [A-Z ]+-----")),
    ("stack_trace", re.compile(r"Traceback \(most recent call last\)|\bat [A-Za-z0-9_.$]+\([^)]+:\d+\)")),
)


def is_valid_cpf_digits(digits: str) -> bool:
    """Checks Brazilian CPF mod-11 check digits to flag unformatted 11-digit CPFs without flagging timestamps."""
    if len(digits) != 11 or not digits.isdigit() or len(set(digits)) == 1:
        return False
    nums = [int(ch) for ch in digits]
    first = (sum(nums[i] * (10 - i) for i in range(9)) * 10) % 11
    first = 0 if first == 10 else first
    if nums[9] != first:
        return False
    second = (sum(nums[i] * (11 - i) for i in range(10)) * 10) % 11
    second = 0 if second == 10 else second
    return nums[10] == second


def scan_for_pii_or_secrets(text: str) -> str | None:
    """Returns the first matched PII or secret pattern name, or None when clean."""
    for pat_name, pat in PII_AND_SECRET_PATTERNS:
        if pat.search(text):
            return pat_name
    for match in _RAW_11_DIGITS_RE.finditer(text):
        if is_valid_cpf_digits(match.group(1)):
            return "cpf_raw"
    return None


def _hash_param_bracket(match: re.Match[str]) -> str:
    """Replaces parametrized test arguments with a stable 12-char SHA-256 tag before export (H4)."""
    inner = match.group(1)
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", inner) and scan_for_pii_or_secrets(inner) is None:
        return f"[{inner}]"
    digest = hashlib.sha256(inner.encode("utf-8")).hexdigest()[:12]
    return f"[p_{digest}]"


def sanitize_test_identifier(raw: Any, fallback: str, max_len: int = 140) -> str:
    """Hashes parametrized brackets and long suffixes before truncation so PII never leaks and IDs never collide."""
    text = re.sub(r"[\r\n\t]+", " ", str(raw or "").strip())
    if not text:
        return fallback[:max_len]
    hashed = _PARAM_BRACKET_RE.sub(_hash_param_bracket, text)
    # Collapse spaces inside suite/case identifiers to underscores so allowlist regexes reject free-text names.
    normalized = re.sub(r"\s+", "_", hashed)
    if len(normalized) <= max_len:
        return normalized
    suffix = "_" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
    return normalized[: max_len - len(suffix)] + suffix


def strict_bool(value: Any, field_name: str, *, default: bool | None = None) -> bool:
    """Parses a strict boolean without treating non-empty strings like 'false' as True (L5)."""
    if value is None and default is not None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    raise ValueError(f"Column '{field_name}' requires boolean value, got {value!r}.")


def strict_opt_int(value: Any, field_name: str) -> int | None:
    """Parses an optional integer within BigQuery INT64 bounds safely (L5)."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"Column '{field_name}' rejects boolean where INT64 is expected.")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        parsed = int(value.strip())
    else:
        raise ValueError(f"Column '{field_name}' requires integer, got {value!r}.")
    if not (INT64_MIN <= parsed <= INT64_MAX):
        raise ValueError(f"Column '{field_name}' exceeds BigQuery INT64 bounds.")
    return parsed
