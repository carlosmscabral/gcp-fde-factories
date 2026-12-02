# Repository Engineering Rules (`gcp-fde-factories`)

## Modularity and Entrypoints

1. Keep `build.sh` and scripts in `scripts/` as thin composition roots (`<= 150` lines).
2. Place reusable Python logic in single-responsibility modules under `scripts/lib/` (`<= 250` lines per module) with acyclic imports and lazy I/O.
3. Store static HTML/CSS/JS bundles under `scripts/lib/assets/` (excluded from customer Release Kits via `ignore_kit_lib` in `scripts/lib/release_kit.py`) instead of embedding long asset strings in `.py` files.
4. Document every module, function, and script with "Why"-focused ASD-STE100 comments (active voice, explicit actor, short sentences, zero semicolons in prose).

## Upstream-First Design Gate

1. Before proposing or implementing any new runtime, FinOps, policy, or telemetry feature, inspect the pinned upstream `scion` binary (`--help` and `scion hub experiments list`), `vendor/agent-team/`, and `vendor/agents-cli/`.
2. Reuse native upstream primitives first and document any unavoidable gap in an ADR before adding custom code.
3. When bumping the pinned `scion` version in `compat.yaml`, verify both CLI contracts (`canaries/scion/check_cli_contract.py --live-scion`) and Hub server startup/API guards (such as `cloud-init.tftpl` base URL rules and cold-project schedule creation).

## Security and Clean-Room Boundaries

1. Never commit internal Google links (`go/`, `b/`), `@google.com` addresses, customer identifiers, or Tier-C internal denylists to this repository.
2. Attach an explicit `source:` field (public URL or reproducible `canaries/` test) to every normative domain rule added under `packs/*/skills/`.
3. Never commit floating `@main`, `@HEAD`, or unpinned skill URIs. Update `skills.lock` and `compat.yaml` together in planned upgrade windows.
4. Any Python script copied into `/opt/*` in a pack `Dockerfile` must guard `Path(__file__).resolve().parents` depth, pass a `--help` smoke check during `docker build`, and pass a shallow-directory subprocess unit test.

## Verification Gates

1. Run `./build.sh --check packs/gecx` and `./build.sh --test` before opening any pull request.
2. Run `terraform validate` across `deploy/01-landing-zone` and `deploy/02-factory-runtime/*` after any Terraform edit.
3. Keep `AGENTS.md`, `CLAUDE.md`, and `GEMINI.md` byte-identical inside `packs/*/repo-scaffold/`.
4. After editing `scripts/lib/hillclimbing_*` or `docs/*.html`, run `scripts/render-hillclimbing-report.py`, verify inline JS with `node --check`, inspect headless Chrome screenshots at `1440px` and `390px`, and rebuild `docs-site/`.
5. Run `scripts/sanitize-public-check.py` before committing any edit to `docs/hillclimbing-runs.jsonl`, docs, or tests.
