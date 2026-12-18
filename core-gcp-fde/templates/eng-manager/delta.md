# Core FDE Engineering Manager Delta (`core-gcp-fde`)

1. Read root `AGENTS.md` and `.factory/[<prefix>/]factory.yaml` instead of `CLAUDE.md` or `.design/`. Structure every implementation wave so one vertical slice validates end-to-end before parallel fan-out.
2. Instruct every `developer` on non-trivial features or bug fixes to open the PR body with the 5-line `## Mini-Spec` block. Verify that block via `gh pr view` before requesting blind review.
