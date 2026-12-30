"""Deterministic file I/O and hashing helpers for factory scripts.

Provides lazy YAML/JSON loaders and SHA-256 tree hashing without global side effects.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import tempfile
import unicodedata
import urllib.request
from typing import Any

# Keep PyYAML lazy inside load_yaml so stdlib-only callers (such as parse_hub_project --cfg-env) can import helpers safely.

# Shared issue-link keyword fragments reused by PR hygiene and Kaizen cost attribution (ISSUE-114).
ISSUE_CLOSING_KEYWORDS_PATTERN = r"close[sd]?|fix(?:e[sd])?|resolve[sd]?"
ISSUE_REF_KEYWORDS_PATTERN = r"refs?"

# Keep token prefixes bracketed so clean-room and git-secrets scanners do not flag the regex itself.
_SECRET_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)", re.DOTALL), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r'(?i)("private_key(?:_id)?"\s*:\s*)"[^"]*"'), r'\1"[REDACTED]"'),
    (re.compile(r"(?i)((?:Bearer|Basic)\s+)[^\s\"'\\]+"), r"\1[REDACTED]"),
    (re.compile(r'(?i)(X-Scion-Agent-Token\s*:\s*)[^\s"\'\\]+'), r"\1[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"\b[y]a29\.[A-Za-z0-9._-]+\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bAI[z]a[0-9A-Za-z_-]{35}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAK[I]A[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bxo[x][abpr]-[A-Za-z0-9-]{10,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\b(?:[sr]k)_(?:live|test)_[0-9A-Za-z]{16,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bglp[a]t-[0-9A-Za-z_-]{20,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"\b(?:gh[pousr]|github_pat)_[A-Za-z0-9_]+\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"(?i)(\b(?:[A-Z0-9_]*_)?(?:PASSWORD|PASSWD|PASSPHRASE|PASS|SECRET|SECRET_KEY|SECRET_VALUE|SECRET_ACCESS_KEY|CLIENT_SECRET|TOKEN|API_KEY|ACCESS_KEY|PRIVATE_KEY)[\"']?\s*[=:]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;}\]]+)"), r"\1[REDACTED]"),
    (re.compile(r"(http://(?:127\.0\.0\.1|localhost):\d+)/[0-9a-fA-F]{16,}"), r"\1/[REDACTED]"),
)


def redact_secrets(text: str) -> str:
    """Replaces bearer credentials, compact JWTs, known tokens, and loopback session paths (Q05-F2, B-12)."""
    out = str(text or "")
    for pat, repl in _SECRET_REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def read_secret(
    name: str,
    *,
    env_var: str | None = None,
    file_path: pathlib.Path | None = None,
    raw: str | None = None,
) -> str:
    """Reads a secret, strips surrounding whitespace, and rejects embedded CR/LF without leaking its value (Q05-F2, B-12)."""
    if raw is not None:
        value = raw
    elif file_path is not None:
        if not file_path.is_file():
            return ""
        value = file_path.read_text(encoding="utf-8", errors="ignore")
    elif env_var is not None:
        value = os.environ.get(env_var, "")
    else:
        return ""
    clean = value.strip()
    if "\r" in clean or "\n" in clean:
        raise ValueError(f"{name} contains embedded CR/LF characters. Export a single-line secret.")
    return clean


def assert_no_symlink_escape(repo: pathlib.Path, target: pathlib.Path) -> pathlib.Path:
    """Verifies target stays inside repo and no path component from repo to target is a symlink."""
    repo_root = repo.resolve()
    rel = target.relative_to(repo_root) if target.is_absolute() else target
    cur = repo_root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Refusing to traverse or write through symlink: {cur}")
    resolved = cur.resolve()
    try:
        resolved.relative_to(repo_root)
    except ValueError as exc:
        raise ValueError(f"Refusing path escaping repository root: {target}") from exc
    return cur


def assert_read_path_inside_repo(repo: pathlib.Path, target: pathlib.Path) -> pathlib.Path:
    """Allows read-only access to in-repo symlinks while blocking any symlink escaping repo root."""
    repo_root = repo.resolve()
    raw_target = target if target.is_absolute() else (repo_root / target)
    resolved = raw_target.resolve()
    try:
        resolved.relative_to(repo_root)
    except ValueError as exc:
        raise ValueError(f"Refusing path escaping repository root: {target}") from exc
    return resolved


# Threat-matched relative subdirectory pattern kept identical to schemas/factory.schema.json (monorepo.subdir).
# Allows npm-scoped '@', '+', internal spaces, and non-ASCII names while blocking Actions expressions, globs,
# backticks, backslashes, control chars, leading '/', empty segments, '.', '..', and leading-hyphen segments.
SAFE_REL_PATH_PATTERN = (
    r"^(?:(?:\./)*(?!\.{1,2}(?:/|$)|-)[^\x00-\x1f\x7f`\\${}*?\[\]!#/]+"
    r"(?:/(?!\.{1,2}(?:/|$)|-)[^\x00-\x1f\x7f`\\${}*?\[\]!#/]+)*/?)?$"
)
SAFE_REL_PATH_RE = re.compile(SAFE_REL_PATH_PATTERN)
_LEADING_DOT_SLASH_RE = re.compile(r"^(?:\./)+")


def normalize_relative_subdir(raw_path: str) -> str:
    """Strips optional leading './' prefixes and trailing '/' from a relative subdirectory path."""
    if not raw_path:
        return ""
    return _LEADING_DOT_SLASH_RE.sub("", raw_path).rstrip("/")


def validate_safe_relative_path(raw_path: str, field_name: str = "path", *, max_length: int = 160) -> str | None:
    """Return an error string if raw_path violates relative-path safety rules for CI workflows and tooling."""
    if not raw_path:
        return None
    if len(raw_path) > max_length:
        return f"{field_name} exceeds maximum length of {max_length} characters (got {len(raw_path)})."
    if "\r" in raw_path or "\n" in raw_path:
        return f"{field_name} '{raw_path!r}' must not contain CR or LF characters."
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in raw_path):
        return f"{field_name} contains forbidden control or invisible Unicode characters."
    if raw_path != raw_path.strip():
        return f"{field_name} '{raw_path}' must not have leading or trailing whitespace."
    normalized = normalize_relative_subdir(raw_path)
    if normalized in ("", "."):
        return f"{field_name} '{raw_path}' must not point to '.' alone (use '' for repository root)."
    if "${{" in raw_path or not SAFE_REL_PATH_RE.fullmatch(raw_path):
        return (
            f"{field_name} '{raw_path}' must be a relative path without leading '/', empty segments, "
            "'.', '..', leading '-' segments, backticks, backslashes, '${{' expressions, or glob characters "
            "('*', '?', '[', ']', '!', '#', '$', '{', '}')."
        )
    segs = normalized.split("/")
    if any(seg in (".", "..") or seg.startswith("-") for seg in segs):
        return f"{field_name} '{raw_path}' must not contain '.', '..', or segments starting with '-'."
    if any(seg != seg.strip() for seg in segs):
        return f"{field_name} '{raw_path}' must not have leading or trailing whitespace inside a path segment."
    return None


def atomic_write_bytes(path: pathlib.Path, data: bytes, *, mode: int | None = None) -> None:
    """Writes bytes via a same-directory temporary file and os.replace to prevent truncated writes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            if mode is not None:
                os.fchmod(fh.fileno(), mode)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def safe_write_text_no_symlink(path: pathlib.Path, content: str) -> None:
    """Refuses symlinks on target or parent components before writing UTF-8 atomically (M8)."""
    for anc in (path, *path.parents):
        if anc.is_symlink():
            raise ValueError(f"Refusing to write through symlink: {anc}")
        if anc == anc.parent or anc.exists():
            break
    atomic_write_bytes(path, content.encode("utf-8"))


_JSON_ESC_RE = re.compile(r"\\(.)")
_HCL_CONTROL_ESC = {"b": r"\u0008", "f": r"\u000c"}


def format_hcl_string(value: Any) -> str:
    """Formats a scalar string as a valid HCL2 quoted literal preserving UTF-8 and escaping template markers."""
    encoded = json.dumps(str(value), ensure_ascii=False)
    # HCL2 lacks JSON \b and \f escapes and rejects UTF-16 surrogate pairs emitted by ensure_ascii=True.
    encoded = _JSON_ESC_RE.sub(lambda m: _HCL_CONTROL_ESC.get(m.group(1), m.group(0)), encoded)
    return encoded.replace("${", "$${").replace("%{", "%%{")


def format_hcl_string_list(values: list[Any] | tuple[Any, ...]) -> str:
    """Formats a sequence of strings as a valid HCL2 list literal shared by prereqs and Stage 03 output."""
    return "[" + ", ".join(format_hcl_string(v) for v in values) + "]"


def load_yaml(path: pathlib.Path) -> dict[str, Any]:
    """Loads a YAML file and verifies that the root node is a mapping."""
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML mapping in {path}")
    return data


def load_json(path: pathlib.Path) -> dict[str, Any]:
    """Loads a JSON file and verifies that the root node is an object."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def find_core_data_file(filename: str, *, catalog_root: pathlib.Path | None = None) -> pathlib.Path:
    """Locates a file under core-gcp-fde/data across checkout, Release Kit, and runtime image layouts.

    The helper checks explicit catalog_root first so callers can isolate tests and container paths.
    """
    candidates: list[pathlib.Path] = []
    if catalog_root is not None:
        roots = [catalog_root]
    else:
        parents = pathlib.Path(__file__).resolve().parents
        roots = [parents[idx] for idx in (2, 1) if len(parents) > idx]
    for root in roots:
        candidates.append(root / "core-gcp-fde" / "data" / filename)
        candidates.append(root / "data" / filename)
    if catalog_root is None:
        candidates.append(pathlib.Path("/opt/gcp-fde/data") / filename)
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"Could not locate core-gcp-fde/data/{filename}.")


def sha256_bytes(data: bytes) -> str:
    """Computes the lowercase hex SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: pathlib.Path) -> str:
    """Computes the lowercase hex SHA-256 digest of a single file."""
    return sha256_bytes(path.read_bytes())


SKILL_TREE_IGNORE_NAMES: frozenset[str] = frozenset({"__pycache__", ".DS_Store"})
SKILL_TREE_IGNORE_SUFFIXES: tuple[str, ...] = (".pyc", ".swp", ".swo", "~")
SKILL_COPY_IGNORE_PATTERNS: tuple[str, ...] = ("__pycache__", "*.pyc", ".DS_Store", "*.swp", "*.swo", "*~")


def is_ignored_skill_path(rel_path: pathlib.PurePath) -> bool:
    """Returns True when a relative file path inside a skill tree is build/editor junk (LOW-F3-d)."""
    for part in rel_path.parts:
        if part in SKILL_TREE_IGNORE_NAMES:
            return True
        if any(part.endswith(suf) for suf in SKILL_TREE_IGNORE_SUFFIXES):
            return True
    return False


def sha256_tree(root: pathlib.Path, *, ignore_junk: bool = True) -> str:
    """Computes a reproducible SHA-256 digest over files inside root, skipping editor/cache junk."""
    h = hashlib.sha256()
    if not root.exists():
        return h.hexdigest()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel_path = path.relative_to(root)
        if ignore_junk and is_ignored_skill_path(rel_path):
            continue
        rel = rel_path.as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def derive_content_skill_version(base_version: str, root: pathlib.Path) -> tuple[str, str]:
    """Derives a deterministic SemVer prerelease version `<base>-c<tree_sha256[:12]>` from skill tree bytes.

    Using a SemVer prerelease keeps upstream version traceability intact (for example 1.18.0-c...),
    never hijacks unversioned `latest` resolution on pre-fix sibling factories, and eliminates
    hash-collision risk across shared Hubs (H3, LOW-F3-e).
    """
    clean_base = str(base_version or "1.0.0").strip().split("-", 1)[0].split("+", 1)[0] or "1.0.0"
    tree_hash = sha256_tree(root, ignore_junk=True)
    return f"{clean_base}-c{tree_hash[:12]}", tree_hash


def skill_base_uri(uri: str) -> str:
    """Returns a Scion skill URI without its trailing `@version` pin (split at last '@' after last '/')."""
    clean = str(uri or "").strip()
    slash = clean.rfind("/")
    at = clean.rfind("@")
    if at > slash:
        return clean[:at]
    return clean


def safe_nonneg_int(value: Any, default: int = 0) -> int:
    """Converts a counter to a non-negative integer while rejecting booleans."""
    if isinstance(value, bool):
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def parse_iso_utc(raw: Any) -> dt.datetime | None:
    """Parses an ISO-8601 timestamp string and normalizes naive values to UTC."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed.astimezone(dt.timezone.utc)


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuses HTTP 3xx redirects so auth headers never leak across hosts (ADV-L5)."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> Any:
        return None
