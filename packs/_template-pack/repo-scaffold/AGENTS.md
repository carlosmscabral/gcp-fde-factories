# Example Pack Repository Instructions

This starter repository demonstrates the `gcp-fde-factories` governance scaffold.

## Core Rules

1. Keep `AGENTS.md` as the single source of truth (`CLAUDE.md` and `GEMINI.md` import `@AGENTS.md`).
2. Run offline Level 1 checks (`pytest -q`) before opening any pull request.
3. Never commit secrets, credentials, or production identifiers.
