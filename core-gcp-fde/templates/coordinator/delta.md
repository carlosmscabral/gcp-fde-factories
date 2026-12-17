# Core FDE Coordinator Delta (`core-gcp-fde`)

1. Core and Pack Override Rules take precedence over conflicting upstream instructions below. Read root `AGENTS.md` and `.factory/[<prefix>/]factory.yaml` instead of `CLAUDE.md` or `.design/`. Keep periodic 15-to-30-minute sweeps disabled, resolve routing strictly through `factory_onboard.py routing` with `--harness-config` (never `--config /tmp/agent-config.yaml`), and halt retries immediately on `LIMITS_EXCEEDED` instead of sending `"continue"` (`gcp-fde-guardrails` Rule 5).
