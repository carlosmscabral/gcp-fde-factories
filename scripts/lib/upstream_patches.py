"""Anchored compile-time patches for vendored upstream agent-team templates (F-09, F-10).

Applies deterministic, fail-closed replacements to upstream template files before
Release Kit composition, eager-byte budgeting, and G1 skill-name closure run.
If an upstream bump shifts any anchored block, compilation fails immediately so
silent instruction drift never reaches customer templates.
"""
from __future__ import annotations

from dataclasses import dataclass
import pathlib


@dataclass(frozen=True)
class UpstreamTemplatePatch:
    """Declares one exact-match compile-time replacement on an upstream template file."""

    patch_id: str
    base_role: str
    filename: str
    anchor: str
    replacement: str
    reason: str


# Every anchor must appear exactly once in vendor/agent-team/templates/<base_role>/<filename>.
UPSTREAM_TEMPLATE_PATCHES: tuple[UpstreamTemplatePatch, ...] = (
    UpstreamTemplatePatch(
        patch_id="COORD-MODEL-OVERRIDE",
        base_role="coordinator",
        filename="agents.md",
        anchor=(
            "## Model Override\n\n"
            "To start an agent with a specific model (overriding the harness default), use `--config` with a YAML file containing the `model` key:\n\n"
            "```bash\n"
            "printf 'model: MODEL_NAME\\n' > /tmp/agent-config.yaml\n"
            "scion start <name> --non-interactive --config /tmp/agent-config.yaml --type <template> \"task\"\n"
            "```\n\n"
            "Do NOT use `--harness-config` for model overrides — that expects a named harness config registered in the hub, not a model name."
        ),
        replacement=(
            "## Model Override\n\n"
            "Resolve every child agent's harness config, model, and thinking level through "
            "`python3 /opt/gcp-fde/factory_onboard.py routing --repo . --role <role>` and pass "
            "`--harness-config <harness_config> --model <model> --thinking-level <N>` to `scion start` (ADR-025). "
            "Never create `/tmp/agent-config.yaml` or pick models manually."
        ),
        reason="Eliminate contradictory /tmp/agent-config.yaml and --harness-config ban (ADR-025, F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="COORD-PERIODIC-SWEEPS-SECTION",
        base_role="coordinator",
        filename="agents.md",
        anchor=(
            "- **Periodic active sweeps:** During active work sessions, sweep all running agents every 15-30 minutes. "
            "For each agent: `scion look <agent>` — is it progressing or spinning? If spinning/confused: nudge with "
            "\"continue\" or context clear. If token error: see **Recovery Triage** — a message may unstick the agent, "
            "but it does not refresh its token. Key indicator of a stuck agent: same task state across two consecutive "
            "sweeps with no new tool calls or messages."
        ),
        replacement=(
            "- **Event-driven checks (no periodic sweeps):** Do not schedule 15-to-30-minute polling sweeps "
            "(`gcp-fde-guardrails` Rule 1). Inspect active agents via `scion look <agent>` when woken by "
            "completion/stall notifications, External Delta Watcher events, scheduled `daily-kaizen`, or human messages."
        ),
        reason="Remove upstream 15-30m periodic sweep instruction that contradicts gcp-fde-guardrails Rule 1 (F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="COORD-LIMITS-EXCEEDED-ROW",
        base_role="coordinator",
        filename="agents.md",
        anchor='| `LIMITS_EXCEEDED` state | `scion message <agent> "continue"` |',
        replacement=(
            "| `LIMITS_EXCEEDED` state | Halt retries immediately and escalate to the customer operator "
            "(`gcp-fde-guardrails` Rule 5) |"
        ),
        reason="Remove upstream LIMITS_EXCEEDED retry instruction that contradicts FinOps Rule 5 (F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="COORD-PERIODIC-SWEEPS-RULE4",
        base_role="coordinator",
        filename="agents.md",
        anchor="4. **Proactive monitoring** — sweep all running agents every 15-30 minutes during active sessions.",
        replacement=(
            "4. **Event-driven monitoring** — respond to completion/stall notifications and external triggers "
            "rather than periodic polling sweeps."
        ),
        reason="Remove duplicate periodic sweep rule in Coordinator Rules summary (F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="DEV-PROJECT-CONTEXT",
        base_role="developer",
        filename="agents.md",
        anchor=(
            "- **CLAUDE.md**: project root — build commands, architecture notes, coding conventions\n"
            "- **Design Docs**: `.design/` — architecture, research, and planning documents"
        ),
        replacement=(
            "- **AGENTS.md**: project root — build commands, architecture notes, and coding conventions "
            "(`CLAUDE.md` and `GEMINI.md` import `@AGENTS.md`)\n"
            "- **Factory Config & Knowledge Plane**: `.factory/[<prefix>/]factory.yaml` and `knowledge-plane/` "
            "(plus `.design/` if present)"
        ),
        reason="Align developer project context pointers with root AGENTS.md and .factory/ (F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="DEV-VERIFY-AGENTS-MD",
        base_role="developer",
        filename="agents.md",
        anchor="consult `CLAUDE.md` for the project's build and test commands.",
        replacement="consult root `AGENTS.md` and `.factory/[<prefix>/]factory.yaml` for the project's build and test commands.",
        reason="Align developer verification command lookup with root AGENTS.md and factory.yaml (F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="DEV-REMOVE-USING-AGENT-SKILLS",
        base_role="developer",
        filename="agents.md",
        anchor=(
            "## Skills\n\n"
            "Engineering workflow skills are automatically loaded into your environment. "
            "When starting a non-trivial task, use the `using-agent-skills` skill to identify which skills apply. "
            "Skills are workflows with verification checkpoints — follow the steps, don't skip verification."
        ),
        replacement=(
            "## Skills\n\n"
            "Follow the project-attached guardrail skills and role-mounted skills in your harness skills directory. "
            "Skills are workflows with verification checkpoints — follow the steps, don't skip verification."
        ),
        reason="Remove phantom unvendored using-agent-skills reference in developer base template (F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="EM-PROJECT-CONTEXT",
        base_role="eng-manager",
        filename="agents.md",
        anchor=(
            "- **Project Plan**: `.design/` — specs, research, and planning documents\n"
            "- **CLAUDE.md**: project root — build commands, architecture notes, coding conventions"
        ),
        replacement=(
            "- **Factory Config & Knowledge Plane**: `.factory/[<prefix>/]factory.yaml` and `knowledge-plane/` "
            "(plus `.design/` if present)\n"
            "- **AGENTS.md**: project root — build commands, architecture notes, and coding conventions "
            "(`CLAUDE.md` and `GEMINI.md` import `@AGENTS.md`)"
        ),
        reason="Align eng-manager project context pointers with root AGENTS.md and .factory/ (F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="EM-START-WORK-DESIGN-POINTER",
        base_role="eng-manager",
        filename="agents.md",
        anchor="3. Consult `.design/` for the overall plan and workstream dependencies",
        replacement="3. Consult `.factory/[<prefix>/]factory.yaml`, `knowledge-plane/`, and `.design/` (if present) for the overall plan and workstream dependencies",
        reason="Align eng-manager starting-work pointer with .factory/ and knowledge-plane/ (PR3-14).",
    ),
    UpstreamTemplatePatch(
        patch_id="EM-RULE7-DESIGN-POINTER",
        base_role="eng-manager",
        filename="agents.md",
        anchor="Consult the relevant `.design/` spec (or write one if it doesn't exist), then create well-scoped agent tasks.",
        replacement="Consult the relevant `knowledge-plane/` or `.design/` spec (or write one if it does not exist), then create well-scoped agent tasks.",
        reason="Align eng-manager Rule 7 spec pointer with knowledge-plane/ (PR3-14).",
    ),
    UpstreamTemplatePatch(
        patch_id="CR-AGENTS-MD-POINTER",
        base_role="code-reviewer",
        filename="agents.md",
        anchor="Consult\n  `CLAUDE.md` for the commands and for project-specific patterns.",
        replacement="Consult\n  root `AGENTS.md` and `.factory/[<prefix>/]factory.yaml` for the commands and project-specific patterns.",
        reason="Align code-reviewer project context pointer with root AGENTS.md and factory.yaml (PR3-14).",
    ),
    UpstreamTemplatePatch(
        patch_id="SA-AGENTS-MD-POINTER",
        base_role="security-auditor",
        filename="agents.md",
        anchor="Consult `CLAUDE.md` for project-specific security patterns, authentication flows, and infrastructure requirements that must be verified during audits.",
        replacement="Consult root `AGENTS.md`, `.factory/[<prefix>/]factory.yaml`, and `knowledge-plane/` for project-specific security patterns, authentication flows, and infrastructure requirements.",
        reason="Align security-auditor project context pointer with root AGENTS.md and factory.yaml (PR3-14).",
    ),
    UpstreamTemplatePatch(
        patch_id="TE-TESTING-PATTERNS-POINTER",
        base_role="test-engineer",
        filename="agents.md",
        anchor="Follow the project's established testing patterns (see `CLAUDE.md` and existing tests).",
        replacement="Follow the project's established testing patterns (see root `AGENTS.md`, `.factory/[<prefix>/]factory.yaml`, and existing tests).",
        reason="Align test-engineer testing pattern pointer with root AGENTS.md and factory.yaml (PR3-14).",
    ),
    UpstreamTemplatePatch(
        patch_id="TE-PROJECT-GUIDANCE-POINTER",
        base_role="test-engineer",
        filename="agents.md",
        anchor="Consult `CLAUDE.md` for project-specific testing patterns, reference implementations, and verification commands.",
        replacement="Consult root `AGENTS.md` and `.factory/[<prefix>/]factory.yaml` for project-specific testing patterns, reference implementations, and verification commands.",
        reason="Align test-engineer project guidance pointer with root AGENTS.md and factory.yaml (PR3-14).",
    ),
    UpstreamTemplatePatch(
        patch_id="RN-REMOVE-BACKFILL",
        base_role="release-notes",
        filename="agents.md",
        anchor=(
            "\n\nIf your task is to fill a large gap of missing days (a week or more), you are likely\n"
            "being orchestrated by a parallel-backfill workflow — in that case the orchestrator\n"
            "will use **`changelog-parallel-backfill`** and your job is to handle just one day at\n"
            "a time."
        ),
        replacement="",
        reason="Remove phantom unvendored changelog-parallel-backfill reference in release-notes template (F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="WB-REMOVE-CHRONICLER-STEP",
        base_role="web-builder",
        filename="agents.md",
        anchor="6. **Communicate**: Send progress summaries to stakeholders and milestone updates to the project chronicler.",
        replacement="6. **Communicate**: Send progress summaries and key artifacts to the dispatching coordinator and stakeholders.",
        reason="Remove phantom chronicler role reference in web-builder workflow step 6 (F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="WB-REMOVE-CHRONICLER-PATTERN",
        base_role="web-builder",
        filename="agents.md",
        anchor="- **Chronicler Updates**: Send brief summaries of accomplishments and key artifacts to the `chronicler` agent at significant project milestones.\n",
        replacement="",
        reason="Remove phantom chronicler role reference in web-builder communication patterns (F-10).",
    ),
    UpstreamTemplatePatch(
        patch_id="WB-REMOVE-UNVENDORED-SKILLS",
        base_role="web-builder",
        filename="agents.md",
        anchor=(
            "## Skills\n\n"
            "You have access to specialized skills for publishing and securing your web content:\n"
            "- **gcs-static-site**: Workflows for publishing static sites to GCS buckets with correct headers and verification steps.\n"
            "- **gcs-auth-proxy**: Architecture and deployment patterns for serving GCS content behind IAP authentication using a Cloud Run reverse proxy.\n\n"
            "Refer to the `using-agent-skills` skill to determine when to apply these specialized workflows."
        ),
        replacement=(
            "## Skills\n\n"
            "Follow the project-attached guardrail skills and role-mounted skills in your harness skills directory "
            "(including `artifact-durability`)."
        ),
        reason="Remove unvendored gcs-static-site, gcs-auth-proxy, and using-agent-skills references in web-builder (F-10).",
    ),
)


def apply_upstream_patches(base_role: str, filename: str, text: str) -> str:
    """Applies all anchored compile-time patches for (base_role, filename), failing closed on drift."""
    patched = text
    for patch in UPSTREAM_TEMPLATE_PATCHES:
        if patch.base_role != base_role or patch.filename != filename:
            continue
        occurrences = patched.count(patch.anchor)
        if occurrences != 1:
            raise ValueError(
                f"Upstream template patch '{patch.patch_id}' failed on "
                f"vendor/agent-team/templates/{base_role}/{filename}: "
                f"expected anchor exactly once, found {occurrences}. "
                "Update scripts/lib/upstream_patches.py after inspecting the upstream agent-team change."
            )
        patched = patched.replace(patch.anchor, patch.replacement, 1)
    return patched


def load_patched_upstream_template(
    repo_root: pathlib.Path,
    base_role: str,
    filename: str,
    *,
    include_upstream_base: bool = True,
) -> tuple[str, bool]:
    """Reads and patches one vendored upstream template file, returning (text, found)."""
    if not include_upstream_base:
        return "", True
    target = repo_root / "vendor" / "agent-team" / "templates" / base_role / filename
    if not target.is_file():
        return "", False
    raw = target.read_text(encoding="utf-8")
    return apply_upstream_patches(base_role, filename, raw), True
