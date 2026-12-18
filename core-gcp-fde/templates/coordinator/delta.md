# Core FDE Coordinator Delta (`core-gcp-fde`)

1. Core and Pack Override Rules override conflicting upstream instructions below. Read root `AGENTS.md` and `.factory/[<prefix>/]factory.yaml` instead of `CLAUDE.md` or `.design/`. Keep periodic sweeps disabled. Resolve routing strictly through `factory_onboard.py routing` with `--harness-config` (never `--config /tmp/agent-config.yaml`). Halt retries immediately on `LIMITS_EXCEEDED` instead of sending `"continue"` (`gcp-fde-guardrails` Rule 5).
2. Instruct every `developer` on non-trivial features or bug fixes to open the PR body with a 5-line `## Mini-Spec` (Goal, Non-goals, Verified contracts, Acceptance criteria, Verification commands). Verify that block via `gh pr view` before dispatching blind review.
