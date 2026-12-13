# Repository Engineering Rules (`gcp-fde-factories`)

## Anti-Overengineering & Cohesion Guardrails

1. **Single source of truth per fact:** Never commit generated outputs (`docs-site/src/content/docs/**/*.md`, compiled HTML snapshots) or duplicate tables across READMEs, guides, and code. Link to the canonical file or enforce parity in tests.
2. **Cohesion over line-count ceilings:** Keep `build.sh` and `scripts/` as thin entrypoints and group reusable logic into cohesive domain modules under `scripts/lib/` with acyclic imports and lazy I/O. Never split files to satisfy an artificial LOC cap. Split a module only when distinct concerns or independent callers benefit.
3. **Security posture is constant, not a toggle:** Keep fail-closed behavior, non-root containers, `@sha256:` image digests, Split-SA isolation, and clean-room sanitization non-optional. Resist CLI flag and Terraform toggle sprawl: place per-factory knobs in `.factory/factory.yaml` instead of adding new `fde-factory` flags or Stage 01 booleans unless strictly necessary.
4. **Governance restraint (ADRs and Invariants):** Amend an existing active ADR under `docs/adr/` when refining a subsystem instead of opening incremental amendment files. Add a new `ADR-NNN` only for an orthogonal, hard-to-reverse architectural boundary, and reserve `docs/INVARIANTS.md` for machine-enforced platform guarantees rather than optional conventions.
5. **ASD-STE100 engineering notes:** Document modules, functions, and scripts with "Why"-focused comments in active voice, short sentences, and zero semicolons in prose.

## Upstream-First Design Gate

1. Before implementing any runtime, FinOps, policy, or telemetry feature, inspect the pinned upstream `scion` binary (`--help` and `scion hub experiments list`), `vendor/agent-team/`, and `vendor/agents-cli/`.
2. Reuse native upstream primitives first, inspect upstream source code and open PRs before filing upstream issues or designing workarounds for pinned-binary gaps, and document any unavoidable gap in the relevant ADR before adding custom code.
3. When bumping the pinned `scion` version in root `compat.yaml`, verify published GHCR harness base image digests (`scion.harness_base_images`, never assuming a `:vX.Y.Z` tag exists — `Q07-F2`), CLI contracts (`canaries/scion/check_cli_contract.py` offline and `./scripts/ci-l1-smoke.sh --live-scion` for live binary checks), Hub startup/API guards (`cloud-init.tftpl`, cold-project schedules), and active `WORKAROUNDS.yaml` entries, then regenerate `docs/QUALIFICATION_STATUS.md` via `scripts/render-hillclimbing-report.py`.

## Security and Clean-Room Boundaries

1. Never commit internal Google links (`go/`, `b/`), `@google.com` addresses, customer identifiers, or Tier-C internal denylists.
2. Attach an explicit `source:` field (public URL or reproducible `canaries/` test) to every normative domain rule under `packs/*/skills/`.
3. Never commit floating `@main`, `@HEAD`, or unpinned skill URIs. Update `skills.lock` and `compat.yaml` together in planned upgrade windows.
4. Any Python script copied into `/opt/*` in a pack `Dockerfile` must guard `Path(__file__).resolve().parents` depth, pass a `--help` smoke check during `docker build`, and pass a shallow-directory subprocess unit test.
5. Never hardcode model IDs or pack version strings inside code, presets, or repo scaffolds (`INV-24`). Read tier aliases and `pack_version` from root `compat.yaml` and confirm architectural trade-offs with the owner before encoding defaults.
6. Every secret or token reader (Secret Manager or environment variable) must strip surrounding whitespace, reject embedded CR/LF characters, and pass error messages through secret redaction before logging or returning HTTP responses (`Q05-F2`). Audit sibling adapters in the same PR.

## Documentation, Dry-Run, and Parity Sync Gate

Before opening or merging a PR that changes features, schemas, CLI flags, or Terraform APIs/IAM/SAs, update the affected canonical docs and dry-run paths proactively (do not wait for a reminder):

1. Update only the affected canonical docs/READMEs (avoid mirroring identical prose across unrelated files) and keep `deploy/01-landing-zone/example.tfvars` accurate.
2. **5-Surface Vertical-Slice & Customer-Supplied Parity:** Whenever an API, IAM role, Service Account, Org Policy, runtime (`lite-vm`, `ha-gke`), or Terraform toggle/escape hatch (`create_custom_vpc`, `existing_subnet_self_link`, `existing_inference_predict_role_id`, `existing_hub`, `enable_sandbox_project`, CMEK) is added or modified, verify parity across all five surfaces: (a) Terraform/runtime, (b) `fde-factory prereqs` (`gcp-access-request.md` + `tfvars`), (c) `fde-factory doctor` (`pre-hub` IAM/Org-Policy probes + `post-hub`), (d) `core-gcp-fde/skills/factory-onboard/SKILL.md` + compact Blueprint Summary, and (e) CLI flags + canonical docs. Never leave a customer-facing runtime or brownfield parameter in `scripts/lib/` unwired in `scripts/lib/cli.py`.
3. **Negative Least-Privilege Verification:** For every optional or customer-supplied branch (`false` / reuse-existing), assert in L0/Terraform tests that Stage 01 plans `0` skipped resources, `prereqs` omits unneeded bootstrap executor roles and prints the customer-supplied contract checklist, and `doctor --mode pre-hub` omits `testIamPermissions` for skipped resources.
4. Keep volatile campaign counts, `Q-NN` labels, and ADR/INV totals strictly inside their canonical single sources (`docs/QUALIFICATION_STATUS.md`, `docs/adr/README.md`, `docs/INVARIANTS.md`) instead of mirroring them in landing pages (locked by `tests/catalog_governance/test_docs_parity_guard.py`), verify `docs-site` with `npm run check` and `npm run build`, and run `scripts/sanitize-public-check.py`.

## Verification Gates

1. Run `./build.sh --check` across `packs/{gecx,adk,generic,_template-pack}` plus `./build.sh --test --cov` before opening a PR.
2. Run `./scripts/ci-l1-smoke.sh --live-scion` (and `--containers` when Docker is available) before spending cloud quota.
3. Place new regression tests inside the matching domain package under `tests/<domain>/test_*.py` marked with `@pytest.mark.regression("<ID>")` instead of flat `tests/test_hc*.py` files.
4. Run `terraform validate` and `terraform test` across `deploy/01-landing-zone`, `deploy/02-factory-runtime/lite-vm`, and `deploy/modules/delta-watcher` after any Terraform edit.
5. Keep `AGENTS.md` as the single source of truth inside `packs/*/repo-scaffold/` (`CLAUDE.md` and `GEMINI.md` import `@AGENTS.md`).
6. After editing `scripts/lib/hillclimbing_*`, `docs/*.html`, or `docs-site/`, verify inline JS with `node --check`, run `npm --prefix docs-site run test`, rebuild `docs-site/`, serve `docs-site/dist` under a local `python3 -m http.server` mounted at `/gcp-fde-factories/` (never `file://` or racing `npm run preview`) to inspect headless Chrome screenshots (`1440px` + `390px`, including clicked HTML tooltips and rendered portal tables/Mermaid), and keep `PT-BR` guides cleanly separated from `[EN]` governance pages.
7. Run `scripts/sanitize-public-check.py` before committing any edit to `docs/hillclimbing-runs.jsonl`, docs, or tests.
8. When adding or modifying optional Stage 01 Terraform outputs, add an L0 producer-to-consumer test passing realistic `landing-zone-outputs.json` directly through `fde-factory doctor` without mocking `check_iam_inventory` (`Q05-F1`). Avoid stacked PRs on this squash-merge repository because `docs.yml` runs only against `main`.
9. When changing schemas, CLI flags, or Stage 03 toggles (`kaizen.enabled`, `intake.enabled`, `existing_hub`, `--pr`), test both fresh setup and Day-2 transitions (`true -> false` cleanup, re-run after squash-merge, backward compatibility with existing `v0.9.0` profiles) and enforce single-source-of-truth parity across `scripts/lib/` and `deploy/03-hub-bootstrap/`.
10. Keep subprocess tests portable across CI runners without `REPO_ROOT/.venv` (stage an isolated temp repo with an `exec "$sys.executable"` wrapper) and avoid 13-19-digit numeric strings or Google OAuth token prefixes (`ya29`-style) in test fixtures (flagged by `sanitize-public-check.py` and `git-secrets`).
