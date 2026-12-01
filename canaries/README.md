# `canaries/` — Upstream CLI & API Drift Protection

Every external CLI flag or REST payload that the factory depends on is locked inside a machine-checked canary snapshot. When an upstream release (`scion`, `cxas-scrapi`, or Discovery Engine `v1alpha`) renames a flag or alters a schema, CI fails immediately before a broken Release Kit reaches any customer.

---

## 1. Canary Pipeline

```mermaid
flowchart LR
    UP1["GoogleCloudPlatform/scion<br/>v0.4.0-preview.5"] --> C1["canaries/scion/check_cli_contract.py<br/>scion_v0.4.0-preview.5_cli_contract.json"]
    UP2["GoogleCloudPlatform/cxas-scrapi<br/>v1.11.0"] --> C2["canaries/gecx/check_cli_contract.py<br/>cxas_1.11.0_cli_contract.json"]
    UP3["Discovery Engine v1alpha<br/>& A2A v0.3.0"] --> C3["canaries/adk/check_ge_contract.py<br/>ge_export_contract.json"]

    C1 --> GATE["Catalog CI (.github/workflows/ci.yml)<br/>& ./scripts/hands-on-walkthrough.sh --step 5"]
    C2 --> GATE
    C3 --> GATE
```

---

## 2. Active Canaries

| Canary | Upstream Surface | What It Locks | How to Run |
| :--- | :--- | :--- | :--- |
| **`canaries/scion/check_cli_contract.py`** | `scion v0.4.0-preview.5` | Exact JSON flags (`--format json list`, `artifact list --all`, `decisions list --all --json`, `schedule list --show recurring`, `harness-config sync --scope global`, `hub env set --always`, `usage --since --by --json`, `doctor --format json`, `scion message`) and forbidden legacy flags | `.venv/bin/python canaries/scion/check_cli_contract.py` (add `--live-scion $(which scion)` for live binary checks) |
| **`canaries/gecx/check_cli_contract.py`** | `cxas-scrapi==1.11.0` | Verified subcommands (`lint`, `push`, `push-eval`, `test-tools`, `run --eval-type all --wait`) and blocked upstream pitfalls (`WK-001`, `WK-002`) | `.venv/bin/python canaries/gecx/check_cli_contract.py` |
| **`canaries/adk/check_ge_contract.py`** | Discovery Engine `v1alpha` + A2A `v0.3.0` | `adkAgentDefinition.provisionedReasoningEngine` (zero `toolSettings`), `a2aAgentDefinition.jsonAgentCard`, `authorizationConfig`, and endpoint routing | `.venv/bin/python canaries/adk/check_ge_contract.py` |
