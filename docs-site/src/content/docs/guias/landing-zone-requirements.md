---
title: "Landing Zone & Org Policies"
description: "Requisitos de Landing Zone GCP, topologias 3/2/1 projetos, APIs, Custom Roles e Split-SA."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md"
---
**Versão:** `v0.8.0` (Release `cupim` — 01/12/2026 BRT)
**Audiência:** Times de Plataforma GCP, SecOps, IAM, FinOps e Engenharia de IA do Cliente
**Escopo:** Piloto e operação controlada de fábricas autônomas **GECX (`packs/gecx`)**, **ADK + Gemini Enterprise (`packs/adk`)** e **Software Genérico (`packs/generic`, `sw-*`)** dentro do Google Cloud do cliente

:::tip
**Separação de Documentos e Ferramentas:** Este guia é a **especificação canônica** de APIs, Service Accounts, Custom Roles, Org Policies e FinOps. Para o catálogo empírico de sintomas e troubleshooting (`HC-01` a `HC-16`), consulte [deploy/ENTERPRISE_PREREQUISITES.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/deploy/ENTERPRISE_PREREQUISITES.md). Para gerar um pedido de acesso mínimo sob medida e `stage01.suggested.tfvars` a partir do seu perfil `/grill-me`, execute `fde-factory prereqs --profile <draft.yaml> --out-dir ./prereqs` e audite os projetos com `fde-factory doctor`.

**Walkthrough Interativo de Arquitetura GCP:** Abra [gcp-factory-architectures.html](/gcp-fde-factories/interactive/gcp-factory-architectures.html) no navegador para inspecionar passo a passo **onde roda o Scion Hub, o Runtime Broker e os containers/pods de harness**, filtrar **Scion Core vs. Inovações FDE vs. GCP** e comparar as 5 visões (**0 · Scion Core + FDE X-Ray**, **1 · 2-Project Lite VM (CI-Only)**, **2 · 3-Project Lite VM + Sandbox**, **3 · 3-Project Enterprise HA GKE** e **4 · FinOps & BigQuery (ADR-023/24)**).
:::

---

## 1. Visão Geral e Separação de Responsabilidades

A fábrica roda integralmente dentro da organização Google Cloud do cliente. Nenhum código de produção, conversa real ou dado pessoal (PII) sai do perímetro do cliente.

```mermaid
flowchart LR
    P1["Estágio 01: Landing Zone<br/>(Plataforma / SecOps)<br/>VPC, AR, 5-15 SAs, Custom Roles, WIF"] -->|"landing-zone-outputs.json"| P2["Estágio 02: Factory Runtime<br/>(lite-vm Shielded ou ha-gke Bridge)"]
    P2 -->|"Hub saudável via IAP"| P3["Estágio 03: Hub Bootstrap<br/>(Principal do Cliente + FDE)<br/>stage-release-kit -> apply"]
    P3 -->|"PR + Veredito verificado"| CI["GitHub Actions do Cliente<br/>(WIF -> Verdict Gate -> DEV/HML/PRD)"]
```

| Estágio | Executor Recomendado | O que Provisiona | Privilégio Necessário |
| :--- | :--- | :--- | :--- |
| **01 — `01-landing-zone`** | Plataforma / SecOps do Cliente | Rede (VPC nova ou Shared VPC), Artifact Registry, **5 a 15 SAs** (5 base sem Sandbox, 8 base com Sandbox, até 15 com `gke-node`, `adk-runtime`, `sbx-builder`, `kaizen`, `delta-watcher`, `dw-invoker` e `jan-invoker`), **Custom Roles explícitas sem curingas**, opcional GitHub WIF (requer Sandbox ativo), bucket efêmero e Budget Alert + tópico Pub/Sub. | `Owner` temporário nos projetos alvo (ou `Project IAM Admin` + `Service Account Admin` + `Role Administrator` + `Service Usage Admin` + `Compute Network Admin` + `Artifact Registry Admin` + `Storage Admin` + `Pub/Sub Admin` + `Workload Identity Pool Admin`) + `Billing Budgets Admin` na conta de faturamento |
| **02 — `02-factory-runtime`** | Plataforma ou FDE | Perfil **`lite-vm`** (Shielded VM sem IP público, SHA-256 pinado do binário Scion) **ou** **`ha-gke`** *(Validated Contract Bridge com 0 recursos TF — valida inputs e emite parâmetros para o módulo Terraform/Helm upstream do Scion)*. | Compute Admin (sem IAM Admin) |
| **03 — `03-hub-bootstrap`** | **Principal do Cliente** (+ FDE) | Rebuild/espelhamento de imagens por `@sha256:`, Phase A `platform-init` (1× por Hub: governança global, `web.decisions`, `hub.artifacts`, `lifecycle.never_suspend`) + Phase B `apply` (N× por fábrica: registro de SAs, skills, harness-configs Vertex AI globais, templates filtrados por `roster`, agenda `daily-kaizen` às `00:00 BRT` e start do `<prefix>-coordinator` sob posse do cliente). | Hub Admin + `roles/iam.serviceAccountUser` nas SAs atribuíveis + `cloudbuild.builds.editor` (modo `rebuild`) |

:::note[Importante]
**Posse obrigatória no Dia 1:** Um **principal do cliente** (nunca um FDE temporário) deve iniciar o agente raiz (`<prefix>-coordinator`). Quando o criador perde acesso ao projeto, o Scion restringe os agentes dele na varredura de standing.
:::

---

## 2. Topologia de Projetos Suportada (Mesmo Código Terraform)

```mermaid
flowchart TB
    subgraph HUB["Hub Project (hub_project_id)"]
        VM["Scion Hub Runtime<br/>(SA: prefix-hub)"]
        AR["Artifact Registry<br/>factory-images"]
        CB["Cloud Build Rebuild<br/>(SA: prefix-builder)"]
    end

    subgraph INF["Inference Project (inference_project_id)"]
        VTX["Vertex AI Models<br/>(SA: prefix-worker)<br/>TPM Quotas + Scion Token Budgets"]
        KZ["Opcional: prefix-kaizen<br/>(Monitoring/Logging Viewer)"]
    end

    subgraph SBX["Disposable Sandbox Project (sandbox_project_id)"]
        DEP["Deployer SA (prefix-deployer)<br/>gecxSandboxDeployer / adkSandboxDeployer"]
        EVL["Evaluator SA (prefix-eval)<br/>gecxSandboxEvaluator / adkSandboxEvaluator<br/>+ sandboxEvaluatorPredict"]
        JAN["Janitor SA (prefix-janitor)<br/>NUNCA no Hub (CI / Cloud Scheduler)"]
    end

    VM -->|"Impersonação curta (0 JSON keys)"| VTX
    VM -->|"Impersonação (modo sandbox-direct)"| DEP
    VM -->|"Impersonação (modo sandbox-direct)"| EVL
    CB -->|"Push @sha256"| AR
    EVL -.->|"Pull imagem CI (WIF)"| AR
```

O módulo [deploy/01-landing-zone](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/deploy/01-landing-zone) aceita `hub_project_id`, `inference_project_id`, `sandbox_project_id` e `enable_sandbox_project` (padrão `true`), suportando quatro topologias sem alteração de código:

![Landing Zone GCP, Topologias Flexíveis & Isolamento Split-SA Zero-PII](/gcp-fde-factories/assets/gcp_landing_zone_and_split_sa.png)

| Topologia | Recomendado Para | Isolamento Obtido |
| :--- | :--- | :--- |
| **3 Projetos (Padrão Produção)** | Pilotos corporativos e produção | Hub/AR isolados, faturamento e cotas TPM de Vertex AI em Projeto de Inferência dedicado, apps e agentes `[CI]` em Sandbox descartável. |
| **2 Projetos (Piloto Ágil)** | Pilotos rápidos | `hub_project_id == inference_project_id` + `sandbox_project_id` descartável separado. |
| **2 ou 1 Projeto Sem Sandbox (Exceção CI-Only)** | `enable_sandbox_project = false` (`mode: ci-only` ou `deploy_target: none`) | Omite SAs/roles de Sandbox e roteia o bucket de staging do Cloud Build para `hub_project_id` (qualificado em `HC-08`). |
| **1 Projeto Com Sandbox (Restrito)** | Laboratório ou `disableCrossProjectServiceAccountUsage` | Todas as variáveis apontam para o mesmo projeto, mantendo separação lógica por SA e Custom Roles. |

Ambientes superiores (**DEV / HML / PRD**) **nunca** recebem Service Accounts registradas no Scion Hub. Promoções ocorrem exclusivamente pelo CI/CD do cliente após aprovação humana obrigatória no Pull Request.

---

## 3. APIs Google Cloud Obrigatórias por Projeto

| Projeto Alvo | APIs Obrigatórias | Motivo Técnico |
| :--- | :--- | :--- |
| **Hub (`hub_project_id`)** | `compute`, `oslogin`, `run`, `iap`, `artifactregistry`, `secretmanager`, `cloudbuild`, `storage`, `iam`, `policytroubleshooter`, `cloudresourcemanager`, `iamcredentials`, `logging`, `monitoring`, `cloudtrace`, `telemetry`, `apphub` *(+ `container` se `enable_gke_api=true`, + `cloudscheduler` se `enable_delta_watcher=true`, + `bigquery` se `enable_bigquery_analytics=true`)* — fonte única: `deploy/01-landing-zone/apis.tf` | VM/GKE, IAP SSH (`oslogin` é obrigatório com `enable-oslogin=TRUE`), `policytroubleshooter` (obrigatório em `gcp_iam_check_mode=enforce`), Artifact Registry, Cloud Build + staging bucket fallback, telemetria nativa GCP, App Hub e plano analítico BigQuery opt-in (`ADR-024`, `ADR-026`). |
| **Inferência (`inference_project_id`)** | `aiplatform`, `serviceusage`, `logging`, `monitoring` | Chamadas Vertex AI (Gemini 1P e Claude opt-in no Model Garden) e observabilidade de inferência. |
| **Sandbox (`sandbox_project_id`, se `enable_sandbox_project=true`)** | **Base:** `aiplatform`, `storage`, `serviceusage`, `iamcredentials`, `logging`, `apphub`, `agentregistry` • **Se `enable_gecx_sandbox_roles=true`:** `ces`, `texttospeech` • **Se `enable_adk_sandbox_roles=true`:** `discoveryengine`, `run`, `cloudbuild`, `artifactregistry`, `telemetry`, `cloudtrace`, `monitoring` • **Se `enable_generic_sandbox_roles=true`:** `run`, `cloudbuild`, `artifactregistry` • **Se `enable_scheduled_janitor=true`:** `run`, `cloudscheduler` | Apps efêmeros CES (`[CI]`), áudio sintético (`BidiRunSession`), Vertex AI Agent Engine (`reasoningEngines`), registro Gemini Enterprise (`discoveryengine`), Agent Registry / App Hub, serviços e builds efêmeros (`[CI]`), telemetria OTLP e Janitor agendado. |

---

## 4. Identidade, IAM e Isolamento Zero-PII (Zero Chaves JSON)

A arquitetura proíbe chaves estáticas JSON de Service Account. O Scion Hub emite tokens curtos via impersonação (`roles/iam.serviceAccountTokenCreator`) com `gcp_iam_check_mode: enforce`, `default_gcp_identity_mode: block`, `default_agent_role: baseline` (em `settings.yaml`) e `gcp_iam_deny_unknown_policy: fail-open` para Hub SAs com escopo de projeto (ou `fail-closed` quando a organização concede `roles/iam.denyReviewer` — defina de forma coerente tanto a var TF `gcp_iam_deny_unknown_policy` no Stage 02 quanto `GCP_IAM_DENY_UNKNOWN_POLICY` em todo `apply` do Stage 03, `INV-14`).

### 4.1 Custom Roles Explícitas Sem Curingas (Inferência e Sandbox)

1. **Por que os 11 papéis pré-definidos `roles/ces.*` são proibidos:** todos herdam **79 permissões de `contactcenterinsights.*` e `ces.conversations.*`** (violando zero-PII), enquanto `roles/ces.appEditor` omite `ces.agents.*`, `ces.tools.*`, `ces.toolsets.*` e `ces.guardrails.*`.
2. **Por que `roles/aiplatform.user` é proibido em `worker` e `evaluator` (`INV-03`):** ele permite criar/mutar `reasoningEngines`. Substituímos pelas Custom Roles explícitas **`vertexInferencePredict`** (no `inference_project_id`) e **`sandboxEvaluatorPredict`** (no `sandbox_project_id`), contendo exclusivamente `aiplatform.endpoints.predict`.
3. **Atenção ao default de `enable_gecx_sandbox_roles`:** em `variables.tf`, `enable_gecx_sandbox_roles` vem `true` por padrão para manter compatibilidade retroativa com `packs/gecx`. Para `packs/adk` ou `packs/generic`, passe explicitamente **`enable_gecx_sandbox_roles = false`** (gerado automaticamente por `fde-factory prereqs`) para não conceder 65 permissões CES desnecessárias.

| Custom Role | Projeto & Gatilho | Permissões Explícitas | Finalidade |
| :--- | :--- | :--- | :--- |
| **`vertexInferencePredict`** | `inference_project_id` (`iam_inference.tf`) | `aiplatform.endpoints.predict` (**1** perm) | Permite inferência Vertex AI para `coordinator`, `worker`, `deployer`, `eval`, `kaizen` e `adk-runtime` sem poder criar `reasoningEngines` (`INV-03`). |
| **`sandboxEvaluatorPredict`** | `sandbox_project_id` (`enable_sandbox_project=true`, `iam_inference.tf`) | `aiplatform.endpoints.predict` (**1** perm) | Permite predição de modelos na avaliação no Sandbox sem poder criar ou alterar `reasoningEngines`. |
| **`gecxSandboxDeployer`** | Sandbox (`enable_gecx_sandbox_roles=true`, `iam_gecx.tf`) | **65** perms explícitas de metadados + escrita CES | Cria, importa, atualiza e remove apps `[CI]` no Sandbox (zero conversas/Insights). |
| **`gecxSandboxEvaluator`** | Sandbox (`enable_gecx_sandbox_roles=true`, `iam_gecx.tf`) | **38** perms explícitas de leitura + `runEvaluation` + `bidiRunSession` | Roda avaliações e áudio sintético; retorna HTTP 403 em escrita de app e `ces.conversations.list`. |
| **`gecxSandboxJanitor`** | Sandbox (`enable_gecx_sandbox_roles=true`, `iam_gecx.tf`) | **7** perms explícitas (`apps.list/get/delete`, `locations`, `operations`) | Limpa apps `[CI]` expirados (`> 4h`). |
| **`adkSandboxDeployer`** | Sandbox (`enable_adk_sandbox_roles=true`, `iam_adk_roles.tf`) | **26** perms explícitas (`aiplatform.reasoningEngines.*`, `discoveryengine.agents.*`, `licenseConfigs.list`, `userStores.get`, Cloud Run/Build) | Implanta `reasoningEngines` / Cloud Run e registra agentes `[CI]` no Gemini Enterprise Sandbox. |
| **`adkSandboxEvaluator`** | Sandbox (`enable_adk_sandbox_roles=true`, `iam_adk_roles.tf`) | **8** perms somente leitura/execução (`reasoningEngines.get/list/query`, `discoveryengine.agents.get/list`, `run.routes.invoke`, `run.services.get/list`) | Executa `adk eval`, smoke A2A e leitura independente de proveniência no CI sem mutar recursos. |
| **`adkSandboxJanitor`** | Sandbox (`enable_adk_sandbox_roles=true`, `iam_adk_roles.tf`) | **10** perms explícitas de listagem e deleção (`reasoningEngines`, `discoveryengine.agents`, `run.services`) | Varre e remove `reasoningEngines`, agentes GE `[CI]` e serviços Cloud Run órfãos (`factory_ci=true`, `HC-06`). |
| **`adkSandboxRuntime`** | Sandbox (`enable_adk_sandbox_roles=true`, `iam_adk_roles.tf`) | **17** perms explícitas (`aiplatform.sessions.*`, `sessionEvents.*`, `memories.*`, telemetria OTLP) | Permite ao container ADK persistir sessões, Memory Bank e traces OTLP sem poder mutar `reasoningEngines` ou IAM. |
| **`genericSandboxDeployer`** | Sandbox (`enable_generic_sandbox_roles=true`, `iam_generic.tf`) | **11** perms (`cloudbuild.builds.*`, `run.services.*`, `run.revisions.*`, `run.operations.get`) | Compila e implanta serviços Cloud Run `[CI]` para `packs/generic` sem permissões ADK/CES (`ADR-016`). |
| **`genericSandboxEvaluator`** | Sandbox (`enable_generic_sandbox_roles=true`, `iam_generic.tf`) | **3** perms (`run.routes.invoke`, `run.services.get/list`) | Invoca e valida serviços efêmeros Cloud Run sem escrita. |
| **`genericSandboxJanitor`** | Sandbox (`enable_generic_sandbox_roles=true`, `iam_generic.tf`) | **3** perms (`run.services.list/get/delete`) | Remove serviços Cloud Run `[CI]` expirados. |
| **`factoryAnalyticsWriter`** | Hub (`enable_bigquery_analytics=true`, `bigquery_analytics.tf`) | **3** perms (`bigquery.tables.get`, `tables.getData`, `tables.updateData`) | Permite `MERGE` idempotente nas 4 tabelas core do Plano Analítico BigQuery sem permissão `tables.delete` ou `tables.update` (`ADR-024`, `INV-23`). |

### 4.2 Matriz Completa de Service Accounts (5 a 16 SAs conforme Toggles)

| Service Account | Projeto | Registrada no Hub? | Permissões Mínimas |
| :--- | :--- | :--- | :--- |
| `<prefix>-hub@` | Hub (`iam.tf`) | Runtime do Hub | `roles/iam.securityReviewer` nos projetos alvo + `roles/iam.serviceAccountTokenCreator` apenas nas SAs atribuíveis (`coordinator`, `worker`, e se ativos: `deployer`, `eval`, `kaizen`) + `artifactregistry.reader` + `logging.logWriter` + `monitoring.viewer`/`metricWriter` + `cloudtrace.agent`. |
| `<prefix>-iap@` | Hub (`iam.tf`) | Não (Proxy IAP) | Zero roles de projeto (invocação interna do backend apenas). |
| `<prefix>-builder@` | Hub (`iam.tf`) | Não (Cloud Build) | `artifactregistry.writer`, `logging.logWriter`, `storage.objectViewer` (usada no `--mode rebuild`). |
| `<prefix>-coordinator@` | Inferência (`iam.tf`, `iam_inference.tf`) | **Sim (Label: `factory-coordinator`)** | `vertexInferencePredict`, `serviceusage.serviceUsageConsumer`, `logging.logWriter`, `monitoring.metricWriter` + `roles/iam.serviceAccountUser` (`actAs` apenas, nunca `TokenCreator`) em `worker`, `deployer`, `eval` e `kaizen` (`ADR-017`). |
| `<prefix>-worker@` | Inferência (`iam.tf`, `iam_inference.tf`) | **Sim (Label: `factory-worker`)** | **`vertexInferencePredict`** (nunca `roles/aiplatform.user`, zero `actAs`), `serviceusage.serviceUsageConsumer`, `logging.logWriter`, `monitoring.metricWriter`. |
| `<prefix>-gke-node@` *(se `enable_gke_api=true`)* | Hub (`iam_hub.tf`) | Não (Nós GKE) | `roles/container.defaultNodeServiceAccount` + `artifactregistry.reader` (`ADR-013`). |
| `<prefix>-delta-watcher@` *(se `enable_delta_watcher=true`)* | Hub (`delta_watcher.tf`) | Usuário RBAC 2 perms | `roles/storage.objectUser` restrita ao bucket/prefixo `delta-watcher/`, `logging.logWriter`, `secretmanager.secretAccessor` no secret do token + role `delta-watcher-messenger` no Hub (`agent.message`, `agent.read`). |
| `<prefix>-dw-invoker@` *(se `enable_delta_watcher=true`)* | Hub (`delta_watcher.tf`) | Não (OIDC Scheduler) | `roles/run.invoker` estrita no serviço Cloud Run do Delta Watcher. |
| `<prefix>-deployer@` *(se Sandbox ativo)* | Sandbox (`iam.tf`) | **Sim** (`sandbox-direct`) | Custom Role Deployer do pack + `vertexInferencePredict` na Inferência + `serviceusage.serviceUsageConsumer` + `storage.objectAdmin` / `storage.bucketViewer` no bucket de staging + `artifactregistry.reader` no Hub; em ADK/Generic também recebe `cloudbuild.builds.editor` no Sandbox, `roles/logging.viewer` e `iam.serviceAccountUser` em `sbx-builder`, `adk-runtime` e `worker` (em ADK). |
| `<prefix>-eval@` *(se Sandbox ativo)* | Sandbox (`iam.tf`) | **Sim** (`sandbox-direct`) | Custom Role Evaluator do pack + **`sandboxEvaluatorPredict`** + `vertexInferencePredict` na Inferência + `serviceusage.serviceUsageConsumer` + `storage.objectViewer` + **`artifactregistry.reader` no Hub**. |
| `<prefix>-janitor@` *(se Sandbox ativo)* | Sandbox (`iam.tf`) | **NUNCA** (`INV-04`) | Custom Role Janitor do pack + `serviceusage.serviceUsageConsumer` (usada apenas via WIF no CI `if: always()` e pelo Job agendado `enable_scheduled_janitor`). |
| `<prefix>-jan-invoker@` *(se `enable_scheduled_janitor=true`)* | Sandbox (`scheduled_janitor.tf`) | Não (OAuth Scheduler) | `roles/run.jobsExecutor` no Job Cloud Run v2 do Scheduled Sandbox Janitor (`ADR-021`). |
| `<prefix>-sbx-builder@` *(se `enable_adk_sandbox_roles` ou `enable_generic_sandbox_roles`)* | Sandbox (`iam_hub.tf`) | Não (Cloud Build PR) | `artifactregistry.writer` no repositório `sandbox_images`, `artifactregistry.reader` no Hub, `logging.logWriter`, `serviceUsageConsumer` (`ADR-017`). |
| `<prefix>-adk-runtime@` *(se `enable_adk_sandbox_roles=true`)* | Sandbox (`iam_adk_bindings.tf`) | Não (Runtime ADK) | Same-project SA (`ADR-013`): `adkSandboxRuntime` + `vertexInferencePredict` + `sandboxEvaluatorPredict` + `serviceUsageConsumer` + observabilidade + `artifactregistry.reader`; **zero escrita** de `reasoningEngines` ou IAM. |
| `<prefix>-kaizen@` *(se `enable_kaizen_gcp_obs=true`)* | Inferência (`iam_kaizen_wif.tf`) | **Sim** *(se `kaizen.enable_gcp_obs: true`)* | `roles/monitoring.viewer` (Inferência) + `roles/logging.viewer` (Sandbox se ativo) + `vertexInferencePredict` + `serviceUsageConsumer` (`HC-04 F5`); quando `enable_bigquery_analytics=true`, recebe leitura aditiva (`roles/bigquery.dataViewer` no dataset + `roles/bigquery.jobUser` + `serviceUsageConsumer` no Hub). |
| `<prefix>-bq-writer@` *(se `enable_bigquery_analytics=true`)* | Hub (`bigquery_analytics.tf`) | **NUNCA** (`INV-23`) | Escritora dedicada Zero-PII: Custom Role **`factoryAnalyticsWriter`** (3 perms sem delete) nas 4 tabelas core + `roles/bigquery.dataEditor` apenas no dataset efêmero `<dataset>_staging` (TTL 1h) + `roles/bigquery.metadataViewer` + `roles/bigquery.jobUser` + `serviceUsageConsumer` no Hub. Impersonada via GitHub Actions WIF (opcionalmente fixada por `bigquery_wif_workflow_refs`) ou operadores humanos (`analytics_writer_operator_members`). Zero permissões em Inferência ou Sandbox. |
| `service-<SBX_NUM>@gcp-sa-ces...` | Sandbox (`enable_gecx_sandbox_roles=true`) | Nativa GCP | `roles/storage.objectUser` no bucket efêmero de staging (evita falha no `cxas push`). |

- **Operadores Humanos (`var.factory_operator_members`):** recebem `roles/iam.serviceAccountUser` nas SAs atribuíveis e na `<prefix>-builder@`, `roles/cloudbuild.builds.editor` no Hub para rodar `stage-release-kit.sh --mode rebuild` sem precisar de Editor/Owner, e `roles/iam.serviceAccountTokenCreator` na `<prefix>-bq-writer@` quando `enable_bigquery_analytics = true` (apenas entradas `user:`/`group:` e só quando `var.analytics_writer_operator_members` estiver vazia, pois essa lista dedicada tem precedência).
- **GitHub Actions WIF (`var.enable_github_wif = true` + `var.github_repository` / `var.github_repositories`):** provisiona pool + provider OIDC restrito por `assertion.repository.lowerAscii()` (`iam_kaizen_wif.tf`) com `roles/iam.workloadIdentityUser` em `<prefix>-eval@`, `<prefix>-janitor@` e (quando `enable_bigquery_analytics = true`) `<prefix>-bq-writer@`. **Requer `enable_sandbox_project = true`** (`iam_kaizen_wif.tf` omite o pool quando o Sandbox está desligado).
- **Viewers Analíticos (`var.analytics_viewer_members` quando `enable_bigquery_analytics = true`):** recebem `roles/bigquery.jobUser` no Hub e `roles/bigquery.dataViewer` aditivo no dataset `factory_analytics` (Looker Studio, Connected Sheets e BigQuery Conversational Analytics). Nenhuma SA autônoma (`worker`, `coordinator`, `deployer`, `eval`, `janitor`, `adk-runtime`, `delta-watcher`, `kaizen`) nem a `hub` recebe escrita no BigQuery ou impersonação da `<prefix>-bq-writer@` (`INV-23`). Em Hub compartilhado (`1 Hub → N Fábricas`), viewers e `kaizen` leem as métricas Zero-PII de todas as fábricas do Hub. Para isolamento de leitura por repositório, troque o `dataViewer` do dataset por Authorized Views filtradas por `repo_slug`.
- **Cotas de consulta BigQuery (opcional):** `var.bigquery_query_quota_mib_per_user_per_day` e `var.bigquery_query_quota_mib_per_project_per_day` criam limites no `hub_project_id` e exigem `serviceusage.quotas.update` para o principal que executa o Terraform.
- **Jobs agendados fora do Hub:** o Scheduled Out-of-Band Sandbox Janitor (`enable_scheduled_janitor = true`, detalhado na Seção 7 e `ADR-021`) provisiona Cloud Run v2 Job + Cloud Scheduler horário rodando `sandbox_janitor.py` sob `<prefix>-janitor@` (ou roda no CI via `if: always()`). O External Delta Watcher (`scripts/delta-watcher/`) é implantado opcionalmente via `enable_delta_watcher = true` em Cloud Run privado + Cloud Scheduler + Direct VPC Egress (`ADR-018`).

---

## 5. Rede, Acesso, Entrega de Imagens, GitHub e Modelos Vertex AI

1. **Rede sem VPC `default`:** Stage 01 cria VPC customizada + Private Google Access + Cloud NAT ou conecta a uma **Shared VPC** existente (`create_custom_vpc = false`). A VM `lite-vm` é Shielded e possui **zero IP público**.
2. **Acesso de Controle (IAP):** acesso administrativo exclusivamente via IAP TCP forwarding (`35.235.240.0/20`, porta 22) no perfil `lite-vm`, ou proxy HTTPS protegido por IAP restrito à organização do cliente.
3. **Entrega Híbrida do Release Kit (`stage-release-kit.sh`):**
   - **Modo `rebuild` (padrão — SecOps / Binary Authorization):** reconstrói a imagem lean de CI (`<pack>-runtime`) e, quando `--antigravity-base-image` / `--claude-base-image` são informados, reconstrói também as imagens completas de agente Scion com `sciontool` e carimba os `@sha256:` reais no `manifest.json` e nos `harness-configs/*/config.yaml`.
   - **Modo `mirror`:** espelha imagens já construídas por `@sha256:` via `crane`/`gcrane` (recusa placeholders `REPLACE_` ou digests zerados).
4. **GitHub (Pré-Requisito da v1):** proteção de branch em `main` (aprovação humana obrigatória, zero auto-merge), labels `eval-change-approved` e `no-verdict-approved` (para PRs docs-only), e variáveis de repositório (`GCP_WIF_PROVIDER`, `<PACK>_RUNTIME_IMAGE_DIGEST`, `<PACK>_SANDBOX_PROJECT_ID`, `<PACK>_EVALUATOR_SA_EMAIL`, `<PACK>_JANITOR_SA_EMAIL`).
5. **Modelos Ativos na Vertex AI (Padrão Vertex-First + Tiers Genéricos + Opt-In Manual de Claude):**
   - **Padrão recomendado (`cross-vendor`, zero strings de modelo chumbadas):** Gemini (`antigravity-vertex · extra-large`) escreve e Anthropic Claude (`claude-vertex · large`, `CLOUD_ML_REGION=global`) revisa no **Vertex AI Model Garden** em `inference_project_id`. O cliente aceita os termos do Claude uma única vez no Model Garden, libera `constraints/vertexai.allowedModels` (`publishers/anthropic/models/*`) + `allowedPartnerModelFeatures` se houver restrição na org, valida a custo `$0` com `fde-factory doctor --mode pre-hub --inference-project <INF>` e ativa `harnesses.claude_model_garden_enabled: true`. O bootstrap e o onboarding falham fechado (`INV-10`) com checklist explícito caso `cross-vendor` seja solicitado sem esse aceite.
   - **Alternativa 100% 1P Gemini (`cross-model`, zero hardcode):** caso a organização restrinja modelos de parceiros ou prefira ficar só em Gemini 1P, `cross-model` usa `antigravity-vertex · extra-large` para autores e `medium` (`thinking_level: 100`) para revisores (famílias distintas, com gate *fail-closed* `ADR-025` / `INV-24` e suporte a override explícito em `model_routing`). Os scaffolds offline do repositório iniciam em `cross-model` para validar sem Model Garden.
   - **Projeto de Inferência Compartilhado/Persistente:** se várias fábricas compartilharem um mesmo `inference_project_id` corporativo (com Claude já habilitado uma única vez), crie a Custom Role `vertexInferencePredict` (`aiplatform.endpoints.predict`) uma vez nesse projeto e passe `existing_inference_predict_role_id = "vertexInferencePredict"` no Stage 01 para evitar colisões `409` ou janela de soft-delete de 7 dias.

---

## 6. Organization Policies (`constraints/*`) e Controles de Perímetro (VPC-SC)

:::note
Esta matriz cobre os principais bloqueios Enterprise observados em Landing Zones Google Cloud, mas não é exaustiva. Execute o comando read-only da Seção 6.3 no Dia 0 antes de rodar o Terraform.
:::

### 6.1 Org Policies Já Compatíveis por Design (Zero Exceção Necessária)

| Constraint | Status na Fábrica | Como a Arquitetura Atende |
| :--- | :--- | :--- |
| `constraints/iam.disableServiceAccountKeyCreation` / `disableServiceAccountKeyUpload` | **100% Compatível** | Zero chaves JSON estáticas (apenas tokens curtos via impersonação e WIF). |
| `constraints/compute.vmExternalIpAccess` | **100% Compatível** | VM `lite-vm` sem IP externo (`access_config` omitido); egress via Cloud NAT. |
| `constraints/compute.requireShieldedVm` | **100% Compatível** | Secure Boot, vTPM e Integrity Monitoring ativos na `lite-vm`. |
| `constraints/compute.requireOsLogin` | **100% Compatível** | `enable-oslogin=TRUE` e `oslogin.googleapis.com` habilitada no Stage 01. |
| `constraints/compute.skipDefaultNetworkCreation` | **100% Compatível** | Stage 01 nunca usa VPC `default` (VPC customizada ou Shared VPC). |
| `constraints/storage.uniformBucketLevelAccess` e `publicAccessPrevention` | **100% Compatível** | Bucket efêmero do Sandbox usa Uniform Bucket-Level Access e acesso privado. |
| `constraints/cloudbuild.disableCreateDefaultServiceAccount` e `useComputeServiceAccount` | **100% Compatível** | Stage 01 provisiona `<prefix>-builder@` dedicada. |
| `constraints/run.managed.requireInvokerIam` e `allowedIngress` | **100% Compatível** | Proxy IAP e Delta Watcher exigem autenticação IAM e ingress restrito. |

### 6.2 Org Policies que Podem Exigir Allowlist ou Adaptação no Projeto/Folder

| Constraint / Controle | O que Quebra se Estiver Travada | Exceção Mínima Segura (Folder/Projeto) | Alternativa sem Relaxar a Policy |
| :--- | :--- | :--- | :--- |
| `constraints/gcp.restrictServiceUsage` | Bloqueia APIs da Seção 3 (`ces`, `discoveryengine`, `aiplatform`, `texttospeech`, `oslogin`, `iap`, `iamcredentials`). | Liberar apenas as APIs da Seção 3 nos projetos da fábrica. | Não aplicável (APIs obrigatórias). |
| `constraints/gcp.resourceLocations` | Bloqueia CES multi-region `us`, bucket `US` ou endpoints Vertex AI `global`. | Permitir `in:us-locations` e `global` nos projetos de Inferência e Sandbox. | Ajustar `harnesses.vertex_gemini_location` / `vertex_claude_region` para região aprovada (`us`/`eu`/`us-east5`). |
| `constraints/iam.disableCrossProjectServiceAccountUsage` | Bloqueia acoplar SA de outro projeto em Cloud Run ou Vertex AI Agent Engine. | Isentar apenas o Folder da fábrica para vínculos customizados entre projetos. | Compatível desde a `ADR-013` no ADK (`adk-runtime@` no Sandbox). Manter **topologia de 3 projetos** ou usar **1 projeto** se necessário. |
| `constraints/iam.allowedPolicyMemberDomains` | Bloqueia contas externas ao domínio do cliente no IAM/Hub. | **Compatível por design (`ADR-026`).** Conceda identidades do domínio do cliente aos FDEs em `factory_operator_members` e `analytics_viewer_members` (o Stage 01 não cria vínculos de Billing Budget Pub/Sub). | Operação 100% por principal do domínio do cliente + token budgets nativos do Scion. |
| `constraints/iam.workloadIdentityPoolProviders` | Bloqueia provedor OIDC `https://token.actions.githubusercontent.com`. | Liberar o issuer GitHub do cliente no Sandbox com `attribute_condition` travada em `owner/repo`. | Runner CI self-hosted dentro do GCP do cliente. |
| `constraints/compute.trustedImageProjects` | Bloqueia `ubuntu-os-cloud/ubuntu-2204-lts` na `lite-vm`. | Liberar `projects/ubuntu-os-cloud` no projeto do Hub. | Passar a Golden Image corporativa em `var.boot_image`. |
| `constraints/cloudbuild.allowedWorkerPools` | Bloqueia `gcloud builds submit` no pool padrão. | Autorizar pool privado corporativo no Hub. | Usar `--mode mirror` ou definir `options.pool.name`. |
| `constraints/gcp.restrictNonCmekServices` | Bloqueia disco/storage/BigQuery sem Cloud KMS. | Configurar `var.staging_bucket_kms_key_name`, `var.delta_watcher_bucket_kms_key_name`, `var.bigquery_kms_key_name` (Stage 01) e `var.boot_disk_kms_key_self_link` (`lite-vm/variables.tf`). | Aplicar CMEK no bucket de staging, bucket do Delta Watcher, dataset BigQuery (`google_bigquery_default_service_account` com `roles/cloudkms.cryptoKeyEncrypterDecrypter`), disco da VM e Artifact Registry corporativo conforme exigência da org. |
| `constraints/gcp.restrictCmekCryptoKeyProjects` | Bloqueia chaves CMEK do dataset BigQuery hospedadas fora dos projetos Cloud KMS autorizados (`enable_bigquery_analytics = true`). | Liberar o projeto da chave KMS em `hub_project_id` ao configurar `bigquery_kms_key_name`. | Manter `enable_bigquery_analytics = false` ou criar a chave KMS dentro de um projeto permitido pela constraint. |
| `constraints/vertexai.allowedModels` | Bloqueia modelos de parceiros (Anthropic Claude) na Vertex AI (`cross-vendor`). | Liberar `publishers/anthropic/models/<modelo>` em `inference_project_id`. | Manter `diversity_profile: cross-model` usando apenas Gemini 1P na Vertex AI. |
| `constraints/vertexai.allowedPartnerModelFeatures` | Bloqueia recursos de modelos parceiros (`structured_outputs`, `web_search`) usados pelo harness Claude. | Liberar os recursos de parceiros necessários em `inference_project_id`. | Manter `diversity_profile: cross-model` usando apenas Gemini 1P na Vertex AI. |
| **VPC Service Controls (VPC-SC)** | Bloqueia egress para GitHub/PyPI ou chamadas cross-project. | Regras explícitas de ingress/egress entre Hub, Inferência e Sandbox. | Release Kit 100% offline (`--mode mirror` + binário Scion em mirror interno). |

### 6.3 Auditoria Obrigatória de Org Policies no Dia 0 (Read-Only)

```bash
# Modo recomendado (inspeciona as constraints aplicáveis ao perfil (até 14), APIs cold-start e IAM nos projetos):
fde-factory doctor --mode pre-hub \
  --hub-project "$HUB_PROJECT_ID" \
  --inference-project "$INFERENCE_PROJECT_ID" \
  --sandbox-project "$SANDBOX_PROJECT_ID" \
  --profile /tmp/factory-draft.yaml --json > /tmp/doctor-prehub.json

# Gera pedido mínimo para SecOps/Plataforma e tfvars ajustados ao probe:
fde-factory prereqs --profile /tmp/factory-draft.yaml \
  --live-probe-json /tmp/doctor-prehub.json --out-dir /tmp/prereqs

# Equivalente bruto em gcloud:
for P in "$HUB_PROJECT_ID" "$INFERENCE_PROJECT_ID" "$SANDBOX_PROJECT_ID"; do
  echo "=== Effective Org Policies: $P ==="
  gcloud org-policies list --project="$P" --show-unset=false
done
```

---

## 7. Controles de FinOps Upstream-First (`ADR-021`, `ADR-026`) e Limites Honestos

:::note
Todos os valores em USD exibidos no Blueprint Summary, comentários de PR, snapshots Kaizen e plano analítico BigQuery são **estimativas calculadas com preços públicos de lista da Vertex AI (`core-gcp-fde/data/model-pricing.yaml`)** — nunca substituem a fatura do Cloud Billing nem refletem descontos contratuais do cliente (`ADR-026`, `INV-25`).
:::

Seguindo `ADR-001`, `ADR-021` e `ADR-026`, o repositório utiliza controles **100% nativos do Scion** sem Cloud Billing Budgets artificiais nem reconciliação heurística de fatura:

1. **Camada 1 — Freio Real-Time em Tokens (Nativo no Scion Hub):**
   - **Limites por agente:** `default_max_duration=2h`, `default_max_turns=60`, `default_max_model_calls=150` (validado em `HC-04 M5.6` com `exitCode=10`) e `server.hub.auto_suspend_idle=true`.
   - **Token Budgets por projeto (`limits.token_budgets`, `ADR-026`):** o PO define no `/grill-me` (partindo de `25M/dia` e `300M/mês` no preset `lean`, `50M/dia` e `600M/mês` no `full`, ou `0` ilimitado) e o Stage 03 reconcilia `llm_tokens_per_project_day`, `llm_tokens_per_project_month` (`action`: `pause_new`, `suspend_and_pause` ou `notify_only`) e `usageUnmeasuredPolicy` diretamente no Scion Hub. As janelas reiniciam automaticamente às `00:00 UTC` (**`21:00 BRT`** do dia anterior), com suporte a `:override` administrativo de emergência.
   - **Telemetria Track 1 nativa (`tokenomics.usage_ledger`):** o Stage 03 habilita o ledger e o `kaizen_collect.py` coleta `scion usage --by agent,model --json` + tabela pública atualizada (`core-gcp-fde/data/model-pricing.yaml` com gate L0 de paridade contra `compat.yaml`).
2. **Camada 2 — Visão Histórica Estimada (BigQuery Opt-In) + Sandbox Janitor Agendado (`ADR-021`, `ADR-024`, `ADR-026`):**
   - **BigQuery Analítico (`enable_bigquery_analytics = true`, padrão `false`):** armazena histórico estimado em USD e qualidade de 12 meses (`4` tabelas particionadas + `2` views: `v_po_weekly_summary` e `v_flaky_tests_30d`), sem depender de exportação de billing ou alocação heurística em projetos compartilhados.
   - **Scheduled Out-of-Band Sandbox Janitor (`enable_scheduled_janitor = true`, padrão `false`):** provisiona um **Cloud Run v2 Job + Cloud Scheduler horário** no `sandbox_project_id` sob `sandbox_janitor` (fora do Scion Hub, `INV-04`) para limpar apps `[CI]` e serviços `factory_ci=true` órfãos.

---

## 8. Limite Honesto do Sandbox (`not-verifiable-in-sandbox`)

- **GECX (`packs/gecx`):** valida texto, callbacks offline, tool unit tests, golden/simulation evals e áudio sintético (`Sessions.async_bidi_run_session`). **Não** simula tronco SIP, SBC, AudioCodes VAIC, áudio 8 kHz de operadora, DTMF ou transferência live para CCaaS.
- **ADK (`packs/adk`):** valida `pytest`, contrato `Dockerfile` nativo `agents-cli` (`ADR-014`), bundle `ge_export.py`, `adk eval` live e registro `[CI]` no Gemini Enterprise Sandbox. Conectores corporativos privados sem mock ou integrações OAuth de produção exigem aceite humano explícito.
- **Generic (`packs/generic`):** valida `build`/`lint`/`test` determinísticos via `generic_sandbox_gate.py --base-ref` e smoke `e2e` em Cloud Run Sandbox quando `deploy_target != none`. Sistemas legados externos ou ambientes regulados fora do Sandbox são listados explicitamente em `not_verifiable_in_sandbox` durante o `/grill-me`.

---

## 9. Checklist Go / No-Go (Antes do Dia 1)

- [ ] Auditoria read-only de Organization Policies (`gcloud org-policies list`) e VPC-SC executada nos projetos alvo.
- [ ] Projetos alvo criados e vinculados ao Billing Account (3, 2, 1 projeto ou exceção `enable_sandbox_project = false` para CI-only).
- [ ] `01-landing-zone` aplicado pela Plataforma/SecOps (com `enable_gecx_sandbox_roles`, `enable_adk_sandbox_roles`, `enable_generic_sandbox_roles`, `enable_github_wif`, `enable_kaizen_gcp_obs` e `enable_bigquery_analytics` conforme o pack e Org Policies) e `landing-zone-outputs.json` exportado.
- [ ] Grupo de operadores incluído em `factory_operator_members` e principal do cliente definido como dono do `coordinator`.
- [ ] Perfil de diversidade escolhido (`cross-model` padrão 1P Gemini ou `cross-vendor` com aceite manual de Claude no Model Garden) e cotas TPM configuradas.
- [ ] Repositório GitHub com branch protection em `main`, WIF configurado (`GCP_WIF_PROVIDER`), imagem digest pinada (`<PACK>_RUNTIME_IMAGE_DIGEST`) e labels `eval-change-approved` / `no-verdict-approved` criadas.
- [ ] Modo de entrega de imagem definido (`rebuild` com imagens base Scion ou `mirror` com digests reais) e verificado.
