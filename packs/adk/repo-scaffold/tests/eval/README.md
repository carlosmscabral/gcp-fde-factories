# Synthetic Evaluation Suite (`tests/eval/`)

Store only synthetic evaluation datasets (`datasets/*.json`) and declarative evaluation configuration (`eval_config.yaml`) here.
Never commit customer PII, real credentials, or production transcripts.
Run evaluations with `agents-cli eval run --dataset tests/eval/datasets/basic-dataset.json --config tests/eval/eval_config.yaml`.
Modifying or deleting files under `tests/eval/` (or adding config or Python metric files) requires a SHA-bound maintainer `APPROVED` review under `adk-verdict-gate.yml`.
