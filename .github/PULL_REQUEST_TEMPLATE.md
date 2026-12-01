## Summary

<!-- Describe what changed and why. Reference any relevant ADR or invariant (INV-01..INV-21). -->

## Verification Checklist

- [ ] `./build.sh --check` passed for all affected packs (`gecx`, `adk`, `generic`, `_template-pack`)
- [ ] `./build.sh --test` passed (including `packs/adk/repo-scaffold/tests`)
- [ ] All 3 canaries passed (`canaries/scion`, `canaries/gecx`, `canaries/adk`)
- [ ] `terraform fmt -check -recursive deploy/` and `terraform validate` passed (if Terraform changed)
- [ ] `.venv/bin/python scripts/sanitize-public-check.py` returned `0` violations
- [ ] `AGENTS.md`, `CLAUDE.md`, and `GEMINI.md` remain byte-identical inside `packs/*/repo-scaffold/`
- [ ] `docs-site` regenerated and checked (`astro check` + `astro build`) if docs changed
