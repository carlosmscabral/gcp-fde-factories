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
for d in deploy/01-landing-zone deploy/02-factory-runtime/lite-vm; do
  terraform -chdir="$d" init -backend=false -input=false && terraform -chdir="$d" validate
done
.venv/bin/python scripts/sanitize-public-check.py
```

If you modify `docs/` or `docs-site/`, verify the Starlight build (generated `.md` pages stay gitignored and are rebuilt in CI):

```bash
cd docs-site
npm test
npm run check
npm run build
```
