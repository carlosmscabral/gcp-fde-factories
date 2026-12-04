---
title: "Glossário, Prefixos & Ledger HC-01–16 & Q-01–02"
description: "Convenção dos 3 prefixos (GCP, Hub e Templates), glossário alfabético, histórico das 18 campanhas live (6/6 S1–S6 FRESH) e referências oficiais do Scion."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Esta seção fica no final de propósito: consulte apenas quando precisar decifrar uma sigla, conferir o nome exato de um recurso ou consultar o histórico de provas reais no GCP.

### A.1 Convenção dos 3 Prefixos (GCP vs. Scion Hub vs. Templates)

| Onde Aparece | Convenção Real | Exemplo (`packs/generic`) |
| :--- | :--- | :--- |
| **E-mail da SA no GCP (Terraform)** | `<name_prefix>-<papel>@<proj>.iam.gserviceaccount.com` | `gecx-factory-worker@...` *(default `name_prefix = "gecx-factory"`)* |
| **Label da SA no Hub (`--service-account`)** | **`factory-worker`** (fixo em todos os packs) · `factory-coordinator` · `<pack_prefix>-deployer` · `<pack_prefix>-evaluator` | `factory-worker` · `sw-deployer` |
| **Template & Coordinator (`-t`, `@...`)** | Template `<pack_prefix>-<papel>` · Coordinator `<prefix>-coordinator` | `sw-coordinator` · `@sw-coordinator` *(confira com `scion list`)* |

### A.2 Glossário Rápido (Ordem Alfabética)

| Termo | Significado Direto |
| :--- | :--- |
| **AK1 Kernel & Provenance Claims** | Motor de autorização do Scion Hub que impõe regras monotônicas (*No-Escalation*) e grava o criador humano (`creator_user_id`) no JWT. |
| **`[CI]`, Verdict & Janitor** | Recursos efêmeros de teste levam prefixo `[CI]` ou label `factory_ci=true`. O **Verdict** (`.factory/verdicts/pr-N.json`) prova o teste no `commit_sha`. O **Janitor** apaga recursos `[CI]` expirados. |
| **CriticMarkup** | Sintaxe leve usada pelo editor gráfico de Track Changes dos Artifacts do Scion (`{~~antigo~>novo~~}`, `{>>comentário<<}`). |
| **Depth-1 / Depth-2 / Depth-3** | Escala SEP de delegação: tarefas pequenas (`Depth-1`), médias (`Depth-2`) ou grandes (`Depth-3`, com *Dedicated Issue Owner* coordenando `investigator`, `architect` e `eng-manager`). |
| **Durability Push** | Regra de enviar commits ao branch remoto continuamente para nada se perder se o container for removido. |
| **L0 / L1 / L2 / L3** | As 4 camadas do catálogo: **L0** upstream vendored, **L1** core compartilhado, **L2** packs de domínio, **L3** overlay do repo cliente (`.factory/`). |
| **Level 1 / Level 2** | **Level 1:** testes determinísticos offline sem credenciais GCP. **Level 2:** validação real em recursos `[CI]` no Sandbox GCP. |
| **Mode Spine** | Os 3 modos oficiais do Scion `v0.4`: `Workstation`, `Single-node Hosted` e `HA Hosted`. |
| **Modo `assign` (GCP SA)** | Modo do Scion onde o Hub intercepta metadados do container e emite tokens OAuth curtos da Service Account atribuída (zero chave JSON). |
| **Plano Analítico BigQuery (`ADR-024`, `INV-23`)** | Camada opt-in (`enable_bigquery_analytics`, padrão `false`) que guarda 12 meses de Unit Economics, Vereditos, casos de teste/eval e ciclo de vida do Kaizen no `hub_project_id`. Só a SA `<prefix>-bq-writer@` escreve, via `MERGE` idempotente, e o Git JSON continua como fonte de verdade (seção 12.5). |
| **Prove-It** | Prática de escrever testes que falham sem a correção e validam comportamento real em vez de mocks vazios. |
| **`sandbox-direct` vs. `ci-only`** | `sandbox-direct` registra SAs de Sandbox no Hub; `ci-only` omite SAs de Sandbox (toda verificação ocorre no CI). |
| **SEP** (*Software Engineering Process*) | Metodologia multi-agente upstream (`scion-frontiers/agent-team`): design direto ao humano, auditoria pré-PR de segurança e revisão de código cega. |
| **Tier A / Tier B (Kaizen)** | **Tier A:** coleta 0-token local (Hub, Git, verdicts). **Tier B:** leitura opcional de Cloud Monitoring/Logging via SA `kaizen-viewer`. |
| **WIF & DRS** | **WIF:** *Workload Identity Federation* (OIDC keyless no GitHub Actions). **DRS:** *Domain Restricted Sharing* (`constraints/iam.allowedPolicyMemberDomains`). |
| **Work-Item Anchoring & Unit Economics (`INV-22`)** | Regra que ancora cada entrega de código a um `work_item` (`issue-<N>`/`pr-<M>`/`wave-<W>-<K>`) via `--label` no `scion start` e atribui `scion usage` por PR/fase a 0 tokens (`public_list_estimate_not_invoice`). |

### A.3 Ledger de Qualificação Live no GCP (`HC-01`–`HC-16` & `Q-01`–`Q-05`)

Todas as decisões deste guia foram validadas em **21 campanhas reais** (**6/6 suítes `S1`–`S6` `FRESH`** em `scion v0.4.0-preview.5`) sobre projetos GCP efêmeros com teardown verificado a `$0` ([HILLCLIMBING_CHARTER.md](/gcp-fde-factories/guias/hillclimbing-charter/), [hillclimbing-dashboard.html](/gcp-fde-factories/interactive/hillclimbing-dashboard.html)):

| Campanha | Marco / Release | O Que Foi Provado ao Vivo |
| :--- | :--- | :--- |
| **`HC-01`–`HC-03`** | `acém v0.4.0` | Lite VM + GKE, 3 projetos (`hub/inf/sbx`), `ADR-013` (`GOOGLE_CLOUD_QUOTA_PROJECT`, `adk_runtime`), brownfield zero-clobber, WIF keyless. |
| **`HC-04`–`HC-06`** | `acém` | Upgrade/rollback de Hub, `max_model_calls` (`exitCode=10`), `ADR-014` (ADK `agents-cli`), `ADR-015` (onboarding cognitivo), endurance soak contínuo de **11,68 h**. |
| **`HC-07`** | **`bife v0.5.0`** | Dual-runtime cold-start sanity gate (Lite VM + GKE) com `0` showstoppers e `5/5` gates PASS. |
| **`HC-08`–`HC-09`** | **`contra-filé v0.6.0`** | 2 projetos **sem Sandbox** + `packs/generic` (`sw-*`); **5 repos públicos brownfield em paralelo no mesmo Hub VM**. |
| **`HC-10`–`HC-12`** | **`costela v0.7.0`** | Delegação 4-SA 100% autônoma, multi-pack GKE/VM, isolamento `sandbox_builder`, `46/46` probes Policy Troubleshooter e `INV-18` Zero-Silent-403. |
| **`HC-13`–`HC-15`** | **`costela` + Wave 1 & 2** | Scion `v0.4.0-preview.4`, External Delta Watcher (`M3.7`), `daily-kaizen`, hardening de containers, lean onboarding (`factory.yaml`, `lean` 5 papéis, 2-block `/grill-me`, Blueprint Summary sign-off) e `1 Hub → N Factories` (`platform-init` vs. `apply`). |
| **`HC-16`** | **`cupim v0.8.0`** | Scion `v0.4.0-preview.5`, `fde-factory doctor` + CLI unificada, FinOps upstream-first (`tokenomics.usage_ledger` + `scion usage`, zero billing kill-switch) e Scheduled Out-of-Band Sandbox Janitor (`ADR-021`, `INV-21`). |
| **`Q-2026-12-03-01`** | **`cupim v0.8.0+q01` (Ledger v2)** | Estreia completa do Ledger Schema v2 (`ADR-022`): `S2` ADK + benchmark Fase 2 `BM-ADK-01` (**Pass@1 em 4,1 min**, `0` rounds de revisão, `7/7` pytest, H3 `sandbox_builder`, Agent Engine + Agent Registry + `VERDICT PASS`), `S3` GECX/CES `v1beta` (`runSession` + `GOLDEN` `evaluationRuns`), `S4` HA GKE `1.36.4` WI/Filestore CSI (`4/4` pods), `S6` (`8/8` `403` + `8/8` PT + `INV-18` `0` denials), `fde-factory prereqs`/`doctor` live (`Q01-F1`/`Q01-F2` corrigidos) e **6/6 suítes `S1`–`S6` `FRESH`**. |
| **`Q-2026-12-03-02`** | **`cupim v0.8.0+q02` (Issue `#22`)** | Qualificação completa de Ancoragem de Work-Item & Tokenomics por PR (`ADR-023`, `INV-22`): `S1` Generic + **`BM-GENERIC-01` Pass@1 autônomo em 10,5 min** (`@sw-coordinator` acordado via Delta Watcher privado `[work_item=issue-1]` spawnou `i1-dev` com `--label work_item=issue-1 --label work_phase=build` abrindo PR `#2` com `Closes #1` + `6/6` pytest, e `i1-rev-1` cross-model com `pr_number=2` aprovando com `4/4` mutation probes mortos), `VERDICT PASS` com `issue_number` & `tokenomics_summary` (SHA forjado rejeitado), `S5` (`INV-19` zero loop de eco + join real `usage`/`list --deleted` no host e dentro do container `--role baseline` como `USER scion` + fixtures *golden* `v0.4.0-preview.5`), `S6` (`HTTP 403` em `--role baseline`, `10/10` PT, `/opt/*` RO, `INV-18` `0` denials), `Q02-F1`–`Q02-F4` corrigidos e **6/6 suítes `S1`–`S6` `FRESH`**. |
| **`Q-2026-12-03-03`** | **`cupim v0.8.0+q03` (Issue `#30`)** | Plano Analítico BigQuery opt-in (`ADR-024`, `INV-23`) em 2 projetos efêmeros: Stage 01 com drift zero, ingestão dupla com `0` chaves `MERGE` duplicadas, views lidas como `kaizen_viewer`, reconciliação de billing via Authorized View, `6/6` probes Split-SA com HTTP `403`, `INV-18` com `0` negações inesperadas e `Q03-F1`..`Q03-F3` corrigidos (auditoria passou a contar o status code `7` do BigQuery). |
| **`Q-2026-12-03-04`** | **`cupim v0.8.0+q04` (L0–L3)** | Matriz completa em 2 topologias paralelas: `S1`–`S6` requalificadas com a auditoria `INV-18` corrigida, `BM-ADK-01` (Pass@1 em 1,6 min) e `BM-GENERIC-01` (Pass@1 em 14,6 min), trilha BigQuery com exportação real via WIF no CI, 9 escapes corrigidos e `Q04-B-F3` (preset `cross-model` na mesma família Gemini) em aberto. |
| **`Q-2026-12-04-05`** | **`cupim v0.8.0+q05` (ADR-025 Live)** | Prova live `cross-vendor` completa (`S1`–`S6` 6/6 `FRESH`) em 2 topologias paralelas compartilhando 1 projeto de Inferência persistente com Claude habilitado (`existing_inference_predict_role_id`): `BM-GENERIC-01` (Pass@1, 18,8 min, 8/8 mutantes mortos) e `BM-ADK-01` (Pass@1, 7,05 min, 4/4 mutantes mortos) com autores Google `gemini-4-neon-high` e revisores cegos Anthropic `claude-opus-5-5`, zero model IDs hardcoded, preflight `$0` de Claude no `doctor`, `INV-18` com `0` negações inesperadas e `Q05-F1`..`Q05-F3` corrigidos. |

A partir do **`ADR-022`**, o ledger evoluiu para o modelo **Schema v2** com pirâmide em 4 camadas (`L0` testes de domínio + cobertura, `L1` `scripts/ci-l1-smoke.sh` para containers e `scion` CLI a `$0`, `L2` smoke GCP direcionado, `L3` matriz completa + benchmarks Phase 2 em `canaries/benchmarks/tasks.yaml`) e matriz de frescor sobre as 6 suítes permanentes **`S1`–`S6`** com estado explícito `NOT_RUN`.

### A.4 Referências Oficiais & Roadmap

- **Scion `v0.4.0-preview.5` (Upstream):** [Overview](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/overview.md), [Choosing a Mode](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/choosing-a-mode.md), [Core Concepts](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/concepts.md), [Workspaces](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/local/workspace.md), [Artifacts](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/hosted/user/artifacts.md), [Messaging & Decisions](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/hosted/user/messaging.md), [Permissions & Roles](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/hosted/ha/permissions.md), [Custom Images](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/local/custom-images.md), [Lifecycle & Triage](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/local/agent-lifecycle.md) e [Coding Agent CLI](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/hosted/user/coding-agent-cli.md).
- **SEP (`scion-frontiers/agent-team`):** [Repositório @ `94e4161`](https://github.com/scion-frontiers/agent-team/tree/94e41614c8a679b4e59b1967f7a5c53229506556) e [SEP `SKILL.md`](https://github.com/scion-frontiers/agent-team/blob/94e41614c8a679b4e59b1967f7a5c53229506556/skills/software-engineering-process/SKILL.md).
- **ADK & `google/agents-cli`:** [google/agents-cli](https://github.com/google/agents-cli) e [ADK Docs](https://google.github.io/adk-docs/).
- **Guias Irmãos deste Repositório:** [HANDS_ON_WALKTHROUGH.md](/gcp-fde-factories/guias/hands-on-walkthrough/), [PLATFORM_HUB_SETUP.md](/gcp-fde-factories/guias/platform-hub-setup/), [UPGRADE_AND_MAINTENANCE.md](/gcp-fde-factories/guias/upgrade-and-maintenance/), [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md](/gcp-fde-factories/guias/landing-zone-requirements/), [INVARIANTS.md](/gcp-fde-factories/guias/invariantes/), [docs/adr/README.md](/gcp-fde-factories/guias/adrs/), [deploy/ENTERPRISE_PREREQUISITES.md](/gcp-fde-factories/guias/enterprise-prerequisites/) e [gcp-factory-architectures.html](/gcp-fde-factories/interactive/gcp-factory-architectures.html).
- **Roadmap Público (Issues Abertas):** Issue `#3` (integração opt-in do CodeMender na camada de segurança) e Issue `#5` (harnesses plugáveis OpenCode/Grok). *(Issues `#1` sync automatizado de upstreams + Drift Watch, `#6` `fde-factory prereqs`/`doctor` multi-modo, `#19` `factory_onboard.py wizard` + diff preview e `#22` ancoragem em work-item + Tokenomics por PR já entregues e validados.)*
