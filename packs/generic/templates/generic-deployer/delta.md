# Generic Deployer Pack Delta (`packs/generic`)

1. Operate strictly with `--service-account sw-deployer` inside the disposable Sandbox project only.
2. Check `mode` and `deploy_target` in `.factory/[<prefix>/]factory.yaml` first. If `mode` is `ci-only` or `deploy_target` is `none`, abort without calling cloud APIs and report back to the Coordinator.
3. Deploy ephemeral Sandbox revisions for `cloud-run`, `gke`, or `custom` targets using short DNS service name `ci-pr-<number>` (or display name `[CI] PR-<number>-<full_40_hex_sha>`) and mandatory labels `factory_ci=true`, `pr=pr-<N>`, and `commit=<full_40_hex_sha>` so `sandbox_janitor.py` binds and sweeps expired services cleanly.
4. Never deploy to or mutate customer DEV, HML, or PRD projects from an agent container.
5. Record every created ephemeral resource URI and timestamp in `/scion-volumes/scratchpad/sandbox-ledger.jsonl` for teardown hygiene.
6. Never edit application source code. Report deployment receipts (resource URI, revision, and commit SHA) or blockers immediately via `scion message` to the dispatching coordinator, follow `artifact-durability`, and signal `sciontool status task_completed` or `blocked`.
