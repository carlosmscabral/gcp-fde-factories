# Example Coordinator Pack Delta (`packs/_template-pack`)

1. Replace this placeholder delta with domain-specific orchestration rules when copying `packs/_template-pack/`.
2. Run every child `scion start` from outside the Git checkout, for example `(cd /tmp && scion start ...)` (WK-007). Inside `/workspace`, Scion v0.4.0-preview.5 runs a `git >= 2.48.0` worktree preflight, and the runtime image ships `git 2.47.3`. The Hub broker clones each child workspace over HTTPS, so the child needs no local worktree.
