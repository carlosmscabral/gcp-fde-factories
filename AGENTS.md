# Repository Engineering Rules (`gcp-fde-factories`)

## Modularity and Entrypoints

1. Keep `build.sh` and scripts in `scripts/` as thin composition roots focused on argument parsing and dispatch.
2. Place reusable Python logic in cohesive domain modules under `scripts/lib/` with acyclic imports and lazy I/O (prioritize readability and cohesion over artificial line-count ceilings).
3. Store static HTML/CSS/JS bundles under `scripts/lib/assets/` (excluded from customer Release Kits via `ignore_kit_lib` in `scripts/lib/release_kit.py`) instead of embedding long asset strings in `.py` files.
4. Document every module, function, and script with "Why"-focused ASD-STE100 comments (active voice, explicit actor, short sentences, zero semicolons in prose).

## Upstream-First Design Gate

1. Before proposing or implementing any new runtime, FinOps, policy, or telemetry feature, inspect the pinned upstream `scion` binary (`--help` and `scion hub experiments list`), `vendor/agent-team/`, and `vendor/agents-cli/`.
2. Reuse native upstream primitives first and document any unavoidable gap in an ADR before adding custom code.
3. When bumping the pinned `scion` version in `compat.yaml`, verify both CLI contracts (`canaries/scion/check_cli_contract.py --live-scion`) and Hub server startup/API guards (such as `cloud-init.tftpl` base URL rules and cold-project schedule creation), and regenerate `docs/hillclimbing-dashboard.html` via `scripts/render-hillclimbing-report.py`.

## Security and Clean-Room Boundaries

1. Never commit internal Google links (`go/`, `b/`), `@google.com` addresses, customer identifiers, or Tier-C internal denylists to this repository.
2. Attach an explicit `source:` field (public URL or reproducible `canaries/` test) to every normative domain rule added under `packs/*/skills/`.
3. Never commit floating `@main`, `@HEAD`, or unpinned skill URIs. Update `skills.lock` and `compat.yaml` together in planned upgrade windows.
4. Any Python script copied into `/opt/*` in a pack `Dockerfile` must guard `Path(__file__).resolve().parents` depth, pass a `--help` smoke check during `docker build`, and pass a shallow-directory subprocess unit test.
5. Never hardcode model IDs or pack version strings inside code, presets, or repo scaffolds (`INV-09`). Read tier aliases and `pack_version` from `compat.yaml` and confirm any architectural trade-off with the owner before encoding defaults.
6. Every secret or token reader (Secret Manager or environment variable) must strip surrounding whitespace, reject embedded CR/LF characters, and pass error messages through secret redaction before logging or returning HTTP responses (`Q05-F2`). When fixing a secret-handling bug, audit all sibling adapters in the same PR.

## Documentation, Dry-Run, and README Sync Gate

For every major feature, ADR, schema update, CLI flag, or Terraform/IAM/SA change, complete a full documentation and dry-run audit before opening or merging the pull request. Do not wait for the user to request a documentation pass.

1. Audit and update affected READMEs and examples: root `README.md`, `deploy/README.md`, `core-gcp-fde/README.md`, `packs/*/README.md`, `schemas/README.md`, and `deploy/01-landing-zone/example.tfvars`.
2. Audit and update affected guides under `docs/`: `docs/adr/` + `docs/adr/README.md`, `docs/INVARIANTS.md`, `docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md`, `docs/PLATFORM_HUB_SETUP.md`, `docs/AGENT_AUTHORING_AND_OPERATIONS.md`, `docs/HANDS_ON_WALKTHROUGH.md`, `docs/UPGRADE_AND_MAINTENANCE.md`, `docs/HILLCLIMBING_CHARTER.md`, and `docs/gcp-factory-architectures.html`.
3. When APIs, IAM roles, Service Accounts, Org Policies, or optional Terraform toggles change, verify dry-run, prerequisite, and diagnostic parity across `fde-factory prereqs` (`scripts/lib/tf_prereqs_parser.py`, `prereqs_generator.py`, `prereqs_tfvars.py`, `gcp_org_policies.py`), `fde-factory doctor` (`scripts/lib/doctor_gcp.py`), and `factory-onboard` previews for both disabled and enabled configurations.
4. Update hand-written `docs-site/src/content/docs/{index.mdx,referencia/guias-e-adrs.mdx}` when counts change (locked by `tests/catalog_governance/test_docs_parity_guard.py`), verify `docs-site` with `npm run check` and `npm run build` (generated `.md` pages stay gitignored and are built in CI), and run `scripts/sanitize-public-check.py`.

## Verification Gates

1. Run `./build.sh --check` across `packs/gecx`, `packs/adk`, `packs/generic`, and `packs/_template-pack` plus `./build.sh --test --cov` before opening any pull request.
2. Run `./scripts/ci-l1-smoke.sh --live-scion` (and `--containers` when Docker is available) to verify live `scion` CLI flags and non-root images before spending cloud quota.
3. Organize new regression tests inside the matching domain package under `tests/<domain>/test_*.py` marked with `@pytest.mark.regression("<ID>")` instead of creating flat `tests/test_hc*.py` files.
4. Run `terraform validate` across `deploy/01-landing-zone` and `deploy/02-factory-runtime/lite-vm` after any Terraform edit.
5. Keep `AGENTS.md` as the single source of truth inside `packs/*/repo-scaffold/` (`CLAUDE.md` and `GEMINI.md` import `@AGENTS.md`).
6. After editing `scripts/lib/hillclimbing_*` or `docs/*.html`, run `scripts/render-hillclimbing-report.py --check` (regenerate with `scripts/render-hillclimbing-report.py`), verify inline JS with `node --check`, inspect headless Chrome screenshots at `1440px` and `390px`, and rebuild `docs-site/`.
7. Run `scripts/sanitize-public-check.py` before committing any edit to `docs/hillclimbing-runs.jsonl`, docs, or tests.
8. When adding or modifying optional Stage 01 Terraform outputs, add an L0 producer-to-consumer test passing realistic `landing-zone-outputs.json` directly through `fde-factory doctor` without mocking `check_iam_inventory` (`Q05-F1`). Avoid stacked PRs on this squash-merge repository because `docs.yml` runs only against `main`.
