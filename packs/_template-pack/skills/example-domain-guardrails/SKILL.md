---
name: example-domain-guardrails
description: Starter domain guardrail skill demonstrating required source citations and concise rules. Use when testing or adapting the example-pack skeleton into a new domain pack.
---

# Example Domain Guardrails

## 1. Ephemeral Sandbox Discipline
- Deploy automated PR verification strictly to disposable `[CI]` resources inside `sandbox_project_id`.
- Never target customer `DEV`, `HML`, or `PRD` environments from automated factory workflows.
- source: https://cloud.google.com/architecture/framework/security

## 2. Deterministic Verification Before Pull Request Creation
- Run Level 1 offline checks (`pytest -q`) before requesting human code review.
- Record every reproducible verification verdict under `.factory/verdicts/`.
- source: https://github.com/GoogleCloudPlatform/scion
