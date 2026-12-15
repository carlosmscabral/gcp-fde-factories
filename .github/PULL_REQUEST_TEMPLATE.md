## Summary

<!-- Describe what changed and why. Reference any relevant ADR or invariant (INV-XX). -->

## Verification Checklist

- [ ] `./build.sh --check` passed for all affected packs (`gecx`, `adk`, `generic`, `_template-pack`)
- [ ] `./build.sh --test` passed (including `packs/adk/repo-scaffold/tests`)
- [ ] All 3 canaries passed (`canaries/scion`, `canaries/gecx`, `canaries/adk`)
- [ ] `terraform fmt -check -recursive deploy/` and `terraform validate` passed (if Terraform changed)
- [ ] `.venv/bin/python scripts/sanitize-public-check.py` returned `0` violations
- [ ] `CLAUDE.md` and `GEMINI.md` inside `packs/*/repo-scaffold/` import `@AGENTS.md` (single source of truth)
- [ ] Complete documentation, README, IAM/SA, and dry-run (`prereqs`/`doctor`) review finished for any major feature or flag change
- [ ] Non-default / customer-supplied paths (`create_custom_vpc=false`, `ha-gke`, `existing_hub=true`, `no-sandbox`) verified across Terraform, `prereqs`, `doctor`, `factory-onboard/SKILL.md`, and CLI with negative least-privilege assertions
- [ ] Stateful or Hub-collector changes verified with multi-day no-ack crash/retry, realistic upstream `DESC`+`limit` stubs, default-deployment eviction, and untrusted-scratchpad (`symlink`/`dir`/`0644`/private-first) tests (plus design pre-flight review before coding)
- [ ] `docs-site` checked (`npm run check` + `npm run build` — generated `.md` pages stay gitignored) if docs changed
