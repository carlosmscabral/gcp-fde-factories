# Contributing to `gcp-fde-factories`

Thank you for contributing. This repository follows an **upstream-first, clean-room, and empirically validated** engineering workflow ([ADR-001](docs/adr/ADR-001-four-layer-architecture-and-vendoring.md)).

> **Disclaimer:** This is not an officially supported Google product.

## Development Setup

```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"
```

## Engineering Standards

1. **Upstream-First (`ADR-001`):** Never fork upstream `GoogleCloudPlatform/scion` Go code or duplicate native Scion features. Put reusable GCP/FDE glue in `core-gcp-fde/`, domain packs in `packs/<domain>/`, and pin upstream commits in `compat.yaml` and `skills.lock`.
2. **Modularity (`AGENTS.md`):** Keep CLI entrypoints (`build.sh`, `bootstrap-hub-project.sh`, `scripts/*.py`) as thin composition roots and organize reusable logic in cohesive domain modules with acyclic imports (prioritize clarity over rigid line caps).
3. **Clean-Room Boundaries (`INV-15`):** Never commit internal Google links, corporate email domains, customer names, credentials, or Tier-C denylists. Attach an explicit `- source: <https://...|canaries/...>` line to every H2 section in `packs/*/skills/` and `core-gcp-fde/skills/`.
4. **Scaffold Parity:** Keep `AGENTS.md` as the single source of truth inside every `packs/*/repo-scaffold/` (`CLAUDE.md` and `GEMINI.md` import `@AGENTS.md`).
5. **Formal Specifications & ADRs:** Write `docs/adr/ADR-*.md` and `docs/INVARIANTS.md` in controlled ASD-STE100 technical English (active voice, short sentences, zero semicolons in prose).
6. **Tiered Testing & Domain Suites (`ADR-022`):** Place unit and regression tests inside the matching domain package under `tests/<domain>/test_*.py` using `@pytest.mark.regression("<ID>")`. Verify L0 (`./build.sh --test --cov`) and L1 (`./scripts/ci-l1-smoke.sh --live-scion`, plus `--containers` when Docker is available) at `$0` before requesting live GCP runs (`S1`–`S6`).

## Mandatory Pre-PR Verification Gates

```bash
for p in packs/gecx packs/adk packs/generic packs/_template-pack; do
  ./build.sh --check "$p"
done
./build.sh --test --cov
./scripts/ci-l1-smoke.sh --live-scion
.venv/bin/python canaries/scion/check_cli_contract.py
.venv/bin/python canaries/gecx/check_cli_contract.py
.venv/bin/python canaries/adk/check_ge_contract.py
.venv/bin/python canaries/benchmarks/check_benchmark_catalog.py
.venv/bin/python -m scripts.lib.cli bump --check --component scion
.venv/bin/python scripts/render-hillclimbing-report.py --check
terraform fmt -check -recursive deploy/
for d in deploy/01-landing-zone deploy/02-factory-runtime/lite-vm deploy/modules/delta-watcher; do
  terraform -chdir="$d" init -backend=false -input=false && terraform -chdir="$d" validate && terraform -chdir="$d" test
done
ruff check scripts core-gcp-fde/scripts canaries deploy/03-hub-bootstrap packs tests
.venv/bin/python scripts/sanitize-public-check.py
```

If you modify `docs/` or `docs-site/`, verify the Starlight build (generated `.md` pages stay gitignored and are rebuilt in CI):

```bash
cd docs-site
npm test
npm run check
npm run build
```

## Stateful and Upstream Integration Checks

Apply this checklist whenever adding or modifying a Hub collector, durable cursor, queue, two-phase acknowledgement, or shared scratchpad writer (referenced by [AGENTS.md](AGENTS.md)):

1. **Upstream runtime semantics (inspect source beyond `--help` and JSON keys):**
   - Sort order (`ASC` vs `DESC`) and whether `limit` runs before client filtering.
   - Default or fallback principals (`user:unknown`, empty IDs, brokers, federated visitors, and issuer-verified fields such as `AnsweredByEmail`).
   - Which actor writes each provenance or text field (human vs agent).
   - Caller scope (project-wide vs calling agent only) and whether filtered-out rows count toward `--limit`.
2. **Design pre-flight:** Draft a short state-transition and trust-boundary table covering fresh start, repeated failures without ack, default-deployment eviction, and untrusted paths. Run one cross-vendor adversarial review on the proposal or ADR before coding.
3. **Untrusted scratchpad write contract (`ADR-007`):** Write Coordinator-private history and state before writing shared handoff files under `/scion-volumes/scratchpad/`. Replace symlinks at the target path atomically with explicit `mode=0o644` (refusing symlinked parent directories). Fall back to a per-run filename when a directory or unwritable entry blocks the target path.
4. **Multi-cycle loop tests (`collect -> write -> [skip ack | ack] -> collect`):** Cover (a) fresh install and Day-2 upgrade across 2 to 3 consecutive failed runs without ack, (b) the default deployment write path so queued items resolve or evict without optional overrides, (c) stale-tail and active-tail truncation above `--limit`, (d) persistent single-stream failure, recovery, and timeouts (`rc=124` vs `127`), (e) realistic upstream `DESC` ordering with server-side `limit`, and (f) empty or missing registry merge without wiping persisted state.
5. **Brownfield and customer-supplied parity examples:** When adding or changing `create_custom_vpc`, `existing_subnet_self_link`, `existing_inference_predict_role_id`, `existing_hub`, `enable_sandbox_project`, or CMEK, verify all 5 surfaces listed in `AGENTS.md` plus `prereqs` customer-supplied contract checklists.
