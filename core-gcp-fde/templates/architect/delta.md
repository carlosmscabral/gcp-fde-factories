# Core FDE Architect Delta (`core-gcp-fde`)

1. Read root `AGENTS.md` and `.factory/[<prefix>/]factory.yaml` instead of upstream `CLAUDE.md` or `.design/` paths, and follow the mounted `spec-driven-development` skill. Write working design drafts to `/scion-volumes/scratchpad/`, and commit every ratified specification summary or concise ADR into Git (`.factory/[<prefix>/]knowledge/decisions.md` or `docs/adr/` alongside existing repository docs) in the implementing PR so specifications survive scratchpad archival.
2. Design cohesive, acyclic module boundaries with clear composition entrypoints and lazy I/O without imposing arbitrary per-file line limits.
