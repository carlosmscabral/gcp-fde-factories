# Repository Engineering Rules (`gcp-fde-factories`)

Keep this file under `12 KiB` (enforced by `tests/catalog_governance/test_governance_docs_and_architecture.py`). Promote recurring rules to mechanical gates or move subdomain checklists into [CONTRIBUTING.md](CONTRIBUTING.md) instead of appending long prose here.

## Anti-Overengineering & Cohesion Guardrails

1. **Single source of truth per fact:** Never commit generated outputs (`docs-site/src/content/docs/**/*.md`, compiled HTML snapshots) or duplicate tables across docs and code. Link to the canonical file or enforce parity in tests.
2. **Cohesion over line-count ceilings:** Keep `build.sh` and `scripts/` as thin entrypoints. Group reusable logic into cohesive `scripts/lib/` modules with acyclic imports and lazy I/O. Split a module only when distinct concerns or independent callers benefit.
3. **Security posture is constant, not a toggle:** Keep fail-closed behavior, non-root containers, `@sha256:` image digests, Split-SA isolation, and clean-room sanitization non-optional. Place per-factory knobs in `.factory/factory.yaml` instead of adding CLI flags or Stage 01 booleans.
4. **Governance restraint:** Amend an existing active ADR under `docs/adr/` when refining a subsystem. Add a new `ADR-NNN` only for an orthogonal, hard-to-reverse boundary. Reserve `docs/INVARIANTS.md` for machine-enforced guarantees.
5. **ASD-STE100 engineering notes:** Write "Why"-focused comments in active voice with short sentences and zero semicolons in prose.

## Upstream-First Design Gate

1. Inspect the pinned `scion` binary (`--help` and `scion hub experiments list`), `vendor/agent-team/`, and `vendor/agents-cli/` before implementing any runtime, FinOps, policy, or telemetry feature.
2. Reuse native upstream primitives first. Inspect upstream source code and open PRs before filing issues or adding workarounds, and record any unavoidable gap in the matching ADR.
3. When bumping `scion` in root `compat.yaml`, verify published GHCR harness digests (`scion.harness_base_images`, never assume `:vX.Y.Z`, `Q07-F2`), CLI contracts, Hub startup guards, and `WORKAROUNDS.yaml`. Then run `scripts/render-hillclimbing-report.py`.
4. Before adding any Hub collector or integration, check the 4 upstream runtime semantics (sort/limit order, fallback principals, actor provenance, and caller scope) in [CONTRIBUTING.md](CONTRIBUTING.md#stateful-and-upstream-integration-checks).
5. Before writing stateful code (durable cursors, queues, two-phase acks, or trust-boundary changes), draft a state-transition and trust-boundary table and run one cross-vendor adversarial review on the proposal or ADR first.

## Security and Clean-Room Boundaries

1. Never commit internal links, corporate email addresses, customer identifiers, or Tier-C denylists (`INV-15`).
2. Attach an explicit `source:` field (public URL or `canaries/` test) to every normative domain rule under `packs/*/skills/`.
3. Never commit floating `@main`, `@HEAD`, or unpinned skill URIs. Update `skills.lock` and `compat.yaml` together.
4. Any Python script copied into `/opt/*` in a pack `Dockerfile` must guard `Path(__file__).resolve().parents` depth, pass `--help` during `docker build`, and pass a shallow-directory subprocess test.
5. Never hardcode model IDs or pack versions in code, presets, or scaffolds (`INV-24`). Read tier aliases and `pack_version` from root `compat.yaml`.
6. Every secret reader must strip whitespace, reject CR/LF characters, and redact errors before logging or returning HTTP responses (`Q05-F2`). Audit sibling adapters in the same PR.
7. Treat `/scion-volumes/scratchpad/` as an untrusted, worker-writable mailbox (`ADR-007`). Never read provenance, priority, or suppression signals from it. Follow the private-first atomic write contract in [CONTRIBUTING.md](CONTRIBUTING.md#stateful-and-upstream-integration-checks).
8. Apply `unicodedata.normalize("NFKC", ...)` before stripping invisible characters or HTML comments and before redacting secrets. Add shared credential patterns to `scripts/lib/io_utils.py` and test against the multi-provider corpus.

## Documentation, Dry-Run, and Parity Sync Gate

Update affected canonical docs and dry-run paths proactively before opening or merging a PR:

1. Update only the affected canonical docs and keep `deploy/01-landing-zone/example.tfvars` accurate.
2. **5-surface parity:** For any API, IAM role, SA, Org Policy, runtime, or Terraform toggle change, verify parity across Terraform, `fde-factory prereqs`, `fde-factory doctor`, `factory-onboard/SKILL.md` plus Blueprint Summary, and CLI/docs. Never leave a `scripts/lib/` parameter unwired in `scripts/lib/cli.py`.
3. **Negative least-privilege checks:** For every optional or reuse-existing branch, assert `0` planned skipped resources in Stage 01, omitted bootstrap roles in `prereqs`, and omitted `testIamPermissions` in `doctor --mode pre-hub`.
4. Keep volatile counts (`Q-NN`, ADR/INV totals) strictly in `docs/QUALIFICATION_STATUS.md`, `docs/adr/README.md`, and `docs/INVARIANTS.md`. Verify `docs-site` with `npm run check` and `npm run build`, and run `scripts/sanitize-public-check.py`.

## Verification Gates

1. Run `./build.sh --check` across `packs/{gecx,adk,generic,_template-pack}`, `./build.sh --test --cov`, `ruff check`, and `./scripts/ci-l1-smoke.sh --live-scion` (plus `--containers` with Docker) before spending cloud quota. When a PR changes external CLI or runtime-gate integration (`agents-cli`, `adk`, `cxas`, `scion`, `*_sandbox_gate.py`, or CI workflows), run at least one local probe against the pinned real binary/venv (for example via `uvx` or container) before requesting adversarial review instead of relying only on mocked CLI unit tests.
2. Place new regression tests in `tests/<domain>/test_*.py` tagged with `@pytest.mark.regression("<ID>")` instead of flat `tests/test_hc*.py` files.
3. Run `terraform validate` and `terraform test` across `deploy/01-landing-zone`, `deploy/02-factory-runtime/lite-vm`, and `deploy/modules/delta-watcher` after any Terraform edit.
4. Keep `AGENTS.md` as the single source of truth in `packs/*/repo-scaffold/` (`CLAUDE.md` and `GEMINI.md` import `@AGENTS.md`).
5. After editing `scripts/lib/hillclimbing_*`, `docs/*.html`, or `docs-site/`, run `node --check`, `docs-site` `test`/`check`/`build`, and headless Chrome QA (`1440px` and `390px`) over `python3 -m http.server` mounted at `/gcp-fde-factories/`. Keep PT-BR guides separate from `[EN]` governance pages.
6. Run `scripts/sanitize-public-check.py` before committing. Keep subprocess tests portable without `REPO_ROOT/.venv` (wrap with `exec "$sys.executable"`), and avoid 13-19-digit numbers or `ya29`-style prefixes in fixtures.
7. Test optional Stage 01 outputs end-to-end through `fde-factory doctor` without mocking `check_iam_inventory` (`Q05-F1`). Avoid stacked PRs on this squash-merge repo because `docs.yml` runs only on `main`.
8. Test schema, CLI flag, and Stage 03 toggle changes on fresh setup and Day-2 transitions (`true -> false`, post-squash re-run, `v0.9.0` compatibility), preserving `scripts/lib/`-to-`deploy/03-hub-bootstrap/` parity.
9. Import real formatters and reuse schema defaults instead of duplicating marker strings or `""` fallbacks. For stateful collectors, cursors, or two-phase acks, run the multi-cycle loop checklist in [CONTRIBUTING.md](CONTRIBUTING.md#stateful-and-upstream-integration-checks) and re-trace blast radius after each review fix.
10. **Adversarial review convergence:** Require zero unresolved `CRITICAL`, `HIGH`, or blocking `MEDIUM` findings before `APPROVE`. Keep Round 2+ re-checks scoped to the fixed findings, the inter-round delta diff, and direct regressions of the fixes (skip re-auditing unchanged approved sections or re-running the full repo suite when local gates already passed on the same commit). After Round 2, record non-blocking residual `LOW` findings for follow-up instead of forcing another full round.
