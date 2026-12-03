---
title: "Operação & Triage Dia 2"
description: "Painel de bolso do Dia 2, tabela empírica de troubleshooting (HC-01 a Q-02) e checklist de teardown bottom-up até $0."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
:::note[Importante]
**Regra #1 de Triage:** nunca delete e recrie um agente travado como primeira reação (você pode perder alterações não enviadas). Inspecione sempre com `scion look <agente>` e `scion logs <agente>` primeiro.
:::

| Sintoma | Causa Mais Provável | Ação Correta |
| :--- | :--- | :--- |
| **`403 Permission denied` no Vertex AI (3 projetos)** | Faltou `GOOGLE_CLOUD_QUOTA_PROJECT=<inf_proj>` (`ADR-013`) ou cota/role `vertexInferencePredict`. | Exporte `SCION_HUB_TOKEN`, rode `bootstrap-hub-project.sh apply --landing-zone ...` e confirme `SET PROJECT ENV:`. |
| **`403` no Cloud Run / Agent Engine ao anexar SA** | Org policy `disableCrossProjectServiceAccountUsage` bloqueou SA de outro projeto. | Use `<name_prefix>-adk-runtime@<sbx>` (`ADR-013`) ou topologia de 1 projeto. |
| **`PREFLIGHT FAILED: lifecycle.never_suspend`** | Experimento desligado em Hub compartilhado (`existing_hub: true`). | Rode Phase A `platform-init` (ou passe `--allow-hub-experiment-enable` como admin do Hub). |
| **`APPLY FAILED: Hub project slug already exists`** | Proteção contra vínculo silencioso em Hub compartilhado (`H2`). | Confirme explicitamente passando `--project <slug>` (e `--broker <id>` se houver múltiplos brokers). |
| **`LIMITS_EXCEEDED`** | Agente bateu `default_max_turns`, `default_max_model_calls` ou `default_max_duration`. | Revise progresso com `scion look`, ajuste o teto se fizer sentido e envie `scion message <agente> "continue"`. |
| **Prompt `y/n` travado no TTY** | Ferramenta interativa aguardando confirmação. | Envie `scion keys <agente> "Enter"` (uma tecla por chamada; nunca `--raw`). |
| **`error (crashed)` / exit `137`** | OOM ou falha de processo pesado. | Tente `scion resume --force <agente>` ou isole builds pesados em `Dockerfile.customer-tester`. |
| **`no_runtime_broker` (422)** | Reconexão temporária após restart da VM. | Aguarde 30–60 s e confira `scion runtime-broker status`. |
| **`skill_resolution_failed`** | Skill ausente no Skill Bank ou symlink proibido. | Confira `scion skills list` e re-execute `bootstrap-hub-project.sh apply`. |
| **Workers deletados caem em `unattributed_overhead`** | `server.hub.soft_delete_retention` não configurado no Hub (`Q02-F2`). | Rode `scion hub settings set server.hub.soft_delete_retention 168h` (ou Phase A `platform-init`). |
| **`unit_economics` exibe `calls_only` e tokens `null`** | Harness degradou para contagem de chamadas (ex.: `agy 1.5.20`) ou modelo sem preço público GA. | Comportamento esperado e honesto (`INV-22`): use `model_calls` / `phase_calls` e nunca trate `null` como `0`. |

**Teardown *bottom-up* (até `$0`, `INV-16`):** confirme `git push` de todas as branches → encerre workers → `eng-manager` → `<prefix>-coordinator` → faça backup opcional (`bootstrap-hub-project.sh backup`) → destrua Stage 02 primeiro, depois Stage 01.
