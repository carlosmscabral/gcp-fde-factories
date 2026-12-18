# Engineering Manager Pack Delta (`packs/adk`)

1. Collapse implementation phases whenever the agreed design touches one agent package or tool module; dispatch a single `adk-developer` and blind `adk-code-reviewer`.
2. Freeze tool schemas, `tests/eval/` targets, and optional `ge_manifest.json` contract (when present) in the brief before slicing parallel developer phases.
3. Before every `scion start`, run `python3 /opt/gcp-fde/factory_onboard.py routing --repo . --role <role>` (add `--config .factory/<prefix>/factory.yaml` in a monorepo) and pass its output as `--harness-config adk-<harness> --model <model> --thinking-level <N>` across every `adk-developer` and `adk-code-reviewer` pair. If the command exits non-zero, spawn nothing (ADR-025).
4. Spawn `adk-*` prefixed templates exclusively and never delegate `--role full` to child workers.
5. Append one JSON audit line to `/scion-volumes/scratchpad/kaizen-events.jsonl` whenever an Andon Cord escalation or worker stall occurs.
6. Confirm offline pytest, root `Dockerfile` contract check, and optional `ge_export.py validate` (when `ge_manifest.json` exists) pass before handing off to `adk-deployer` and `adk-eval-tester`.
7. Propagate the parent work-item anchor on every child `scion start` by passing `--label work_item=<id> --label work_phase=<build|review|rework|security|qa|eval|deploy>` (plus `--label pr_number=<M>` when a PR exists) and naming child workers with task-scoped slugs (`[<agent_prefix>-]i<N>-dev`, `i<N>-rev-1`, `i<N>-dep`, `i<N>-eval`).
