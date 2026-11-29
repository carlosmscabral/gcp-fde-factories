# Generic Software Factory Repository Contract (`packs/generic`)

This repository runs under the Google Cloud FDE Generic Software Factory (`sw-*`) built on `scion-frontiers/agent-team` (SEP).

## Operating Rules
- Read `.factory/[<prefix>/]factory.yaml` (or legacy `.factory/hub-project.yaml` / `.factory/factory-profile.yaml`), `wave_1` / `wave_0`, and any linked docs before planning or coding.
- Follow every invariant in `.factory/[<prefix>/]factory.yaml` and `skills/<slug>-repo-conventions/SKILL.md`.
- Run `python3 /opt/generic-factory/generic_sandbox_gate.py --level 1` and `python3 /opt/gcp-fde/factory_onboard.py validate --repo .` before requesting pull request review.
- Require independent `sw-code-reviewer` and `sw-security-auditor` sign-off plus explicit human approval before merging to `main`.
