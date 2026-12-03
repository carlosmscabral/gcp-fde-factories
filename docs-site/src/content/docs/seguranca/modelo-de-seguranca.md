---
title: "Segurança: 4 Eixos, Zero-Key & Split-SA"
description: "Os 4 Eixos Ortogonais, AK1 Kernel No-Escalation, emissão de tokens curtos sem chaves JSON (assign + Policy Troubleshooter) e matriz Split-SA no GCP."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Dar permissão de administrador a um agente de IA é um risco clássico: se uma issue maliciosa ou um arquivo do repositório injetar instruções (*prompt injection*), o agente poderia criar recursos caros, exfiltrar segredos ou mexer em produção.

O Scion + `gcp-fde-factories` neutralizam esse risco combinando **quatro fronteiras independentes** — chamadas de **Os 4 Eixos Ortogonais** — mais a segregação de Service Accounts no GCP (**Split-SA**).

![Landing Zone GCP, 4 Eixos Ortogonais e Isolamento Split-SA Zero-PII](/gcp-fde-factories/assets/gcp_landing_zone_and_split_sa.png)

### 10.1 Os 4 Eixos Ortogonais na Prática (`loja-pagamentos`)

| Eixo | O Que Controla | Exemplo Concreto |
| :--- | :--- | :--- |
| **1. `Template` (`-t`)** | *Como o agente pensa* (prompt + skills). **Não concede nenhuma permissão** na API do Hub nem no GCP. | `-t sw-developer` |
| **2. `--role` (API do Hub)** | Escopos do JWT no Scion Hub: `none`, `readonly`, `baseline` (workers) ou `full` (só `coordinator` e `eng-manager`). | `--role baseline` (não pode criar filhos nem ler secrets!) |
| **3. `--service-account`** | Identidade GCP real injetada via metadata interceptor (tokens curtos, **zero chave JSON**). | `--service-account factory-worker` (só Vertex AI Predict) |
| **4. `--message-mode`** | Com quem o agente pode conversar: `project` (time todo), `branch` (só pai↔filho), `lineage` (só humano), `none` (selado) ou `hub`. | `--message-mode branch` (no deployer) |

Veja como os 4 eixos se combinam em 4 agentes reais da mesma fábrica:

| Agente Vivo | Template | `--role` Hub | SA no Hub (`--service-account`) | `--message-mode` | Efeito Real em Caso de Prompt Injection |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`sw-coordinator`** | `sw-coordinator` | **`full`** | `factory-coordinator` | `project` | Pode criar workers e delegar SAs permitidas, mas recebe **`403`** se tentar fazer deploy no Sandbox. |
| **`dev-pix`** | `sw-developer` | **`baseline`** | `factory-worker` | `project` | Só chama Vertex AI Predict. Recebe **`403`** ao tentar criar filhos, ler secrets ou alterar qualquer recurso GCP. |
| **`dep-pr42`** | `sw-generic-deployer` | **`baseline`** | **`sw-deployer`** | `branch` | Pode subir um Cloud Run efêmero `[CI]` no Sandbox, mas tem **zero** poder para criar agentes no Hub ou aprovar o próprio Veredito. |
| **`eval-pr42`** *(packs ADK/GECX)* | `adk-eval-tester` | **`baseline`** | **`adk-evaluator`** | `branch` | Só executa testes/evals read-only no Sandbox; recebe **`403`** em qualquer operação de escrita ou deleção. |

### 10.2 AK1 Kernel, Regra *No-Escalation* e 2 Pegadinhas Reais do `v0.4.0-preview.5`

- **Fórmula *No-Escalation*:** um agente pai nunca pode criar um filho com mais poder do que ele mesmo (`min(--role, role_do_pai, scion.io/max-agent-role)`). Tentativas de escalação retornam `HTTP 403`.
- **Posse Humana (*Provenance Claims*):** o JWT grava `creator_user_id`. Sempre inicie o Coordinator raiz com um **usuário do cliente** (nunca um consultor temporário), pois se o criador perder acesso ao projeto, o Scion restringe os agentes daquela sub-árvore.
- **Pegadinha #1 (`default_agent_role`):** é read-only via API `scion hub settings set`. Nosso Stage 02 já grava `default_agent_role: "baseline"` e `default_gcp_identity_mode: "block"` direto no `settings.yaml` da VM (`INV-14`).
- **Pegadinha #2 (`gcp_iam_deny_unknown_policy`):** em clientes sem `roles/iam.denyReviewer` na org, usamos `fail-open` mantendo `gcp_iam_check_mode: enforce` (assim o Policy Troubleshooter valida os *Allows* sem falso bloqueio). Se a org conceder `denyReviewer` e você quiser `fail-closed`, ajuste tanto a var Terraform no Stage 02 quanto `export GCP_IAM_DENY_UNKNOWN_POLICY=fail-closed` no Stage 03.

### 10.3 Fluxo Zero-Key (`assign`) e Matriz Split-SA no GCP

Quando `dev-pix` chama a API do Vertex AI dentro do container:
1. O SDK pede um token ao endpoint de metadados local (interceptado pelo Scion).
2. O **Scion Hub** verifica o JWT do agente e consulta o **GCP Policy Troubleshooter** (`gcp_iam_check_mode=enforce`).
3. Confirmada a política, o Hub chama a **IAM Service Account Credentials API** (`serviceAccountTokenCreator`) e devolve um **token OAuth curto (1 h)** para a SA atribuída — nenhuma chave JSON jamais toca o disco ou a imagem Docker.

**Segregação completa das SAs no Stage 01 (`deploy/01-landing-zone`):**
- **Inferência (`inference_project_id`):** `coordinator` (predict + `actAs` estrito nas SAs filhas), `worker` (somente custom role `vertexInferencePredict` — recebe `403` até para criar ReasoningEngine!) e `kaizen-viewer` (opcional, somente leitura de Logs/Metrics).
- **Sandbox (`sandbox_project_id`, quando ativo):** `sandbox_builder` (única que constrói `Dockerfile.customer` no AR do Sandbox, isolando o Hub!), `sandbox_deployer` (escrita efêmera `[CI]`), `sandbox_evaluator` (execução read-only) e **`sandbox_janitor`** (**nunca registrada no Hub** — roda apenas via GitHub Actions WIF keyless em `if: always()` para varrer recursos `[CI]`).
- **External Delta Watcher (`hub_project_id`, opcional):** Cloud Run + Cloud Scheduler (usando `roles/iam.serviceAccountOpenIdTokenCreator` mínimo) com a role customizada `delta-watcher-messenger` no Hub contendo apenas 2 permissões (`agent.message`, `agent.read`).
- **Plano Analítico BigQuery (`hub_project_id`, opt-in, `ADR-024`, `INV-23`):** só a SA dedicada `<prefix>-bq-writer@` escreve, com a Custom Role `factoryAnalyticsWriter` de 3 permissões (zero `tables.delete` e zero `tables.update`) nas 4 tabelas core e `roles/bigquery.dataEditor` apenas no dataset efêmero `<dataset>_staging`. Ela **nunca é registrada no Hub** e só pode ser impersonada pelo GitHub Actions WIF do Verdict Gate ou por operadores humanos (`analytics_writer_operator_members`, só `user:`/`group:`). `worker`, `coordinator`, `deployer`, `eval`, `janitor`, `adk-runtime`, `delta-watcher` e `kaizen-viewer` não têm escrita no BigQuery nem impersonação dessa SA. Com `enable_kaizen_gcp_obs = true`, `kaizen-viewer` apenas lê o dataset (`roles/bigquery.dataViewer`). Em Hub compartilhado, essa leitura cobre as métricas Zero-PII de **todas** as fábricas do Hub. Se o cliente exigir isolamento de leitura por repositório, use Authorized Views filtradas por `repo_slug`.
- **Barreira absoluta (`INV-03`, `INV-04`):** ambientes **`DEV`, `HML` e `PRD` nunca entram no Hub**. Promoções acontecem somente no pipeline de CI/CD após PR aprovado por humano e **Verdict Gate** validando que o `.factory/verdicts/pr-N.json` corresponde ao `commit_sha` exato do PR.
