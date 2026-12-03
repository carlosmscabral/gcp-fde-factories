"""Terminal-safe brownfield unified diff previewer and hunk statistics parser (Issue #19).

Sanitizes untrusted repository bytes against ANSI/OSC terminal escape injection (H4) before
applying optional TTY color styling, and tracks unified-diff hunk state so `-- ` and `++ `
content lines are never misclassified as file headers (L2).
"""
from __future__ import annotations

import os
import re
import sys
from typing import Any

ANSI_RESET, ANSI_BOLD, ANSI_DIM = "\033[0m", "\033[1m", "\033[2m"
ANSI_CYAN, ANSI_GREEN, ANSI_RED, ANSI_YELLOW = "\033[36m", "\033[32m", "\033[31m", "\033[33m"
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1a\x1c-\x1f\x7f-\x9f]")


def sanitize_terminal_text(text: Any) -> str:
    """Neutralizes ESC and C0/C1 terminal control sequences from untrusted repo text (H4)."""
    raw = str(text).replace("\r\n", "\n").replace("\r", "\n")
    raw = raw.replace("\x1b", "^[")
    return _CTRL_RE.sub("\uFFFD", raw)


def supports_ansi_color(stream: Any = None, *, force: bool | None = None) -> bool:
    """Determines whether ANSI escape sequences should be emitted to the target stream."""
    if force is not None:
        return force
    if os.environ.get("NO_COLOR") is not None or os.environ.get("TERM") == "dumb":
        return False
    target = stream if stream is not None else sys.stdout
    return bool(hasattr(target, "isatty") and target.isatty())


def _paint(text: str, code: str, enabled: bool) -> str:
    """Wraps already-sanitized text in an ANSI color sequence when color output is active."""
    return f"{code}{text}{ANSI_RESET}" if enabled else text


def summarize_diff_stats(diffs: dict[str, str]) -> list[dict[str, Any]]:
    """Computes CREATE, MODIFY, or DELETE actions and accurate hunk line deltas (L2)."""
    rows: list[dict[str, Any]] = []
    for rel, diff_text in diffs.items():
        lines = diff_text.splitlines()
        from_hdr = lines[0] if len(lines) >= 1 and lines[0].startswith("--- ") else ""
        to_hdr = lines[1] if len(lines) >= 2 and lines[1].startswith("+++ ") else ""
        action = "CREATE" if from_hdr == "--- /dev/null" else ("DELETE" if to_hdr == "+++ /dev/null" else "MODIFY")
        added, removed, in_hunk = 0, 0, False
        for idx, ln in enumerate(lines):
            if idx < 2 and ln.startswith(("--- ", "+++ ")):
                continue
            if ln.startswith("@@"):
                in_hunk = True
                continue
            if not in_hunk:
                continue
            if ln.startswith("+"):
                added += 1
            elif ln.startswith("-"):
                removed += 1
        rows.append({"path": rel, "action": action, "added": added, "removed": removed})
    return rows


def render_diff_preview(dry_report: dict[str, Any], *, color: bool = False) -> str:
    """Renders a dry-run emit report into a terminal-safe file table and unified diffs (H4, L2)."""
    diffs = dry_report.get("diffs") or {}
    stats = summarize_diff_stats(diffs)
    cfg_path = sanitize_terminal_text(dry_report.get("config_path", ".factory/factory.yaml"))
    coord = sanitize_terminal_text(dry_report.get("coordinator_agent", "coordinator"))
    out: list[str] = [
        _paint("=== Brownfield Overlay Diff Preview (Dry-Run) ===", ANSI_BOLD + ANSI_CYAN, color),
        f"Config target: {cfg_path} | Coordinator: {coord}",
        "",
    ]
    if stats:
        out.append("Planned File Changes:")
        for row in stats:
            badge_color = ANSI_GREEN if row["action"] == "CREATE" else (ANSI_RED if row["action"] == "DELETE" else ANSI_YELLOW)
            safe_path = sanitize_terminal_text(row["path"])
            out.append(f"  [{_paint(row['action'].ljust(6), badge_color, color)}] {safe_path} (+{row['added']} / -{row['removed']})")
    else:
        out.append("Planned File Changes: none (repository overlay is already up to date).")

    preserved = [sanitize_terminal_text(p) for p in list(dry_report.get("preserved_knowledge_files") or []) + list(dry_report.get("preserved_custom_dockerfiles") or [])]
    if preserved:
        out.append(f"Preserved existing files ({len(preserved)}): {', '.join(preserved)}")
    skipped = [sanitize_terminal_text(s) for s in (dry_report.get("skipped_bridges") or [])]
    if skipped:
        out.append(f"Skipped bridges: {', '.join(skipped)}")

    hazards = list(dry_report.get("blocking_hazards") or [])
    if hazards:
        digests = dry_report.get("hazard_digests") or {}
        out.extend(["", _paint("WARNING: Blocking workspace hazards require explicit review:", ANSI_BOLD + ANSI_RED, color)])
        out.extend(f"  - {sanitize_terminal_text(digests.get(item, item))}" for item in hazards)

    for rel, diff_text in diffs.items():
        out.extend(["", _paint(f"--- Diff: {sanitize_terminal_text(rel)} ---", ANSI_BOLD + ANSI_CYAN, color)])
        in_hunk = False
        for idx, line in enumerate(diff_text.splitlines()):
            safe = sanitize_terminal_text(line)
            if idx < 2 and line.startswith(("--- ", "+++ ")):
                out.append(_paint(safe, ANSI_BOLD, color))
            elif line.startswith("@@"):
                in_hunk = True
                out.append(_paint(safe, ANSI_CYAN, color))
            elif in_hunk and line.startswith("+"):
                out.append(_paint(safe, ANSI_GREEN, color))
            elif in_hunk and line.startswith("-"):
                out.append(_paint(safe, ANSI_RED, color))
            else:
                out.append(_paint(safe, ANSI_DIM, color))
    return "\n".join(out) + "\n"
