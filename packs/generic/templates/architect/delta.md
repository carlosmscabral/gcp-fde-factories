# Architect Pack Delta (`packs/generic`)

1. Read `.factory/[<prefix>/]factory.yaml` (invariants, `wave_1`, `wave_0`), root `AGENTS.md`, and any existing linked docs before proposing any design.
2. Keep pre-existing repository structure, build systems, and AI instruction files intact without forcing greenfield rewrites on brownfield codebases.
3. When a change affects interfaces, data contracts, or cloud boundaries, draft a concise ADR alongside existing repo docs and verify links with `factory_onboard.py validate --repo .`.
4. Explicitly list what Sandbox checks can prove versus `not_verifiable_in_sandbox` boundaries in every design brief.
5. Design cohesive, acyclic module boundaries with clear composition entrypoints without imposing artificial per-file line limits.
