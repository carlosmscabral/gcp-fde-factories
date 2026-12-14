# Example Coordinator Pack Delta (`packs/_template-pack`)

1. Replace this placeholder delta with domain-specific orchestration rules when copying `packs/_template-pack/`.
2. Before every `scion start`, run `python3 /opt/gcp-fde/factory_onboard.py routing --repo . --role <role>` and pass its `harness`, `model`, and `thinking_level` exactly. If it exits non-zero, spawn nothing. The command enforces the cross-model premise (ADR-025).
