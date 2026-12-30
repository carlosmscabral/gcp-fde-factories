# Requisitos de Landing Zone para Clientes — Fábricas GCP FDE (`packs/gecx`, `packs/adk` e `packs/generic`)

**Versão:** `v0.13.0` (Release `hanger` — 30/12/2026 BRT)
**Audiência:** Times de Plataforma GCP, SecOps, IAM, FinOps e Engenharia de IA do Cliente
**Escopo:** Piloto e operação controlada de fábricas autônomas **GECX (`packs/gecx`)**, **ADK + Gemini Enterprise (`packs/adk`)** e **Software Genérico (`packs/generic`, `sw-*`)** dentro do Google Cloud do cliente

> [!TIP]
> **Separação de Documentos e Ferramentas:** Este guia é a **especificação canônica** de APIs, Service Accounts, Custom Roles, Org Policies e FinOps. Para o catálogo empírico de sintomas e troubleshooting (`HC-01` a `HC-16`), consulte [deploy/ENTERPRISE_PREREQUISITES.md](../deploy/ENTERPRISE_PREREQUISITES.md). Para gerar um pedido de acesso mínimo sob medida e `stage01.suggested.tfvars` a partir do seu perfil `/grill-me`, execute `fde-factory prereqs --profile <draft.yaml> --out-dir ./prereqs` e audite os projetos com `fde-factory doctor`.
>
> **Walkthrough Interativo de Arquitetura GCP:** Abra [gcp-factory-architectures.html](gcp-factory-architectures.html) no navegador para inspecionar passo a passo **onde roda o Scion Hub, o Runtime Broker e os containers/pods de harness**, filtrar **Scion Core vs. Inovações FDE vs. GCP** e comparar as 5 visões (**0 · Scion Core + FDE X-Ray**, **1 · 2-Project Lite VM (CI-Only)**, **2 · 3-Project Lite VM + Sandbox**, **3 · 3-Project Enterprise HA GKE** e **4 · FinOps, Token Budgets & Kaizen (ADR-007/026)**).

---

## 1. Visão Geral e Separação de Responsabilidades

A fábrica roda integralmente dentro da organização Google Cloud do cliente. Nenhum código de produção, conversa real ou dado pessoal (PII) sai do perímetro do cliente.

```mermaid
flowchart LR
    P1["Estágio 01: Landing Zone<br/>(Plataforma / SecOps)<br/>VPC, AR, 6-12 SAs, 8 Custom Roles, WIF"] -->|"landing-zone-outputs.json"| P2["Estágio 02: Factory Runtime<br/>(lite-vm Shielded ou Scion GKE upstream)"]
    P2 -->|"Hub saudável via IAP"| P3["Estágio 03: Hub Bootstrap<br/>(Principal do Cliente + FDE)<br/>stage-release-kit -> apply"]
    P3 -->|"PR + Veredito verificado"| CI["GitHub Actions do Cliente<br/>(WIF -> Verdict Gate -> DEV/HML/PRD)"]
```

| Estágio | Executor Recomendado | O que Provisiona | Privilégio Necessário |
| :--- | :--- | :--- | :--- |
| **01 — `01-landing-zone`** | Plataforma / SecOps do Cliente | Rede (VPC nova opcional ou reutilização de subnet/Shared VPC existente via `create_custom_vpc = false`), Artifact Registry, **6 a 12 SAs** (6 base sem Sandbox, 9 base com Sandbox, até 12 com `adk-runtime`, `sbx-builder` e `delta-watcher`), **8 Custom Roles explícitas sem curingas** (mais papéis pré-definidos verificados nos Sandboxes sem PII), opcional GitHub WIF (requer Sandbox ativo) e bucket efêmero. | `Owner` temporário nos projetos alvo (ou `Project IAM Admin` + `Service Account Admin` + `Role Administrator` + `Service Usage Admin` + `Artifact Registry Admin` + `Storage Admin`, adicionando `Compute Network Admin` + `Compute Security Admin` apenas quando `create_custom_vpc = true`, `Secret Manager Admin` no Hub quando `enable_delta_watcher = true`, e `Workload Identity Pool Admin` no Sandbox quando `enable_github_wif = true`; `Role Administrator` na Inferência é dispensado quando `existing_inference_predict_role_id` é informado) |
| **02 — `02-factory-runtime`** | Plataforma ou FDE | Perfil **`lite-vm`** (Shielded VM sem IP público, SHA-256 pinado do binário Scion). Para GKE HA corporativo, use diretamente o stack Helm/Terraform upstream do Scion (referências em `deploy/README.md`). | Compute Admin (sem IAM Admin) |
| **03 — `03-hub-bootstrap`** | **Principal do Cliente** (+ FDE) | Rebuild/espelhamento de imagens por `@sha256:`, Phase A `platform-init` (1× por Hub: governança global, `web.decisions`, `lifecycle.never_suspend`) + Phase B `apply` (N× por fábrica: registro de SAs, skills, harness-configs Vertex AI globais, templates filtrados por `roster`, agenda `daily-kaizen` às `00:00 BRT` e start do `<prefix>-coordinator` sob posse do cliente). | Hub Admin + `roles/iam.serviceAccountUser` nas SAs atribuíveis + `cloudbuild.builds.editor` (modo `rebuild`) |

> [!IMPORTANT]
> **Posse obrigatória no Dia 1:** Um **principal do cliente** (nunca um FDE temporário) deve iniciar o agente raiz (`<prefix>-coordinator`). Quando o criador perde acesso ao projeto, o Scion restringe os agentes dele na varredura de standing.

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
    end

    subgraph SBX["Disposable Sandbox Project (sandbox_project_id)"]
        DEP["Deployer SA (prefix-deployer)<br/>gecxSandboxDeployer / adkSandboxDeployer + roles/run.developer"]
        EVL["Evaluator SA (prefix-eval)<br/>gecxSandboxEvaluator / predefined viewers<br/>+ sandboxEvaluatorPredict"]
        JAN["Janitor SA (prefix-janitor)<br/>NUNCA no Hub (CI / Cloud Scheduler)"]
    end

    VM -->|"Impersonação curta (0 JSON keys)"| VTX
    VM -->|"Impersonação (modo sandbox-direct)"| DEP
    VM -->|"Impersonação (modo sandbox-direct)"| EVL
    CB -->|"Push @sha256"| AR
    EVL -.->|"Pull imagem CI (WIF)"| AR
```

O módulo [deploy/01-landing-zone](../deploy/01-landing-zone) aceita `hub_project_id`, `inference_project_id`, `sandbox_project_id` e `enable_sandbox_project` (padrão `true`), suportando quatro topologias sem alteração de código:

![Landing Zone GCP, Topologias Flexíveis & Isolamento Split-SA Zero-PII](assets/gcp_landing_zone_and_split_sa.png)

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
| **Hub (`hub_project_id`)** | `compute`, `oslogin`, `run`, `iap`, `artifactregistry`, `secretmanager`, `cloudbuild`, `storage`, `iam`, `policytroubleshooter`, `cloudresourcemanager`, `iamcredentials`, `logging`, `monitoring`, `cloudtrace`, `telemetry`, `apphub` *(+ `cloudscheduler` se `enable_delta_watcher=true`)* — fonte única: `deploy/01-landing-zone/apis.tf` | VM, IAP SSH (`oslogin` é obrigatório com `enable-oslogin=TRUE`), `policytroubleshooter` (obrigatório em `gcp_iam_check_mode=enforce`), Artifact Registry, Cloud Build + staging bucket fallback, telemetria nativa GCP e App Hub. |
| **Inferência (`inference_project_id`)** | `aiplatform`, `serviceusage`, `logging`, `monitoring` | Chamadas Vertex AI (Gemini 1P e Claude opt-in no Model Garden) e observabilidade de inferência. |
| **Sandbox (`sandbox_project_id`, se `enable_sandbox_project=true`)** | **Base:** `aiplatform`, `storage`, `serviceusage`, `iamcredentials`, `logging`, `apphub`, `agentregistry` • **Se `"gecx"` em `var.packs`:** `ces`, `texttospeech` • **Se `"adk"` em `var.packs`:** `discoveryengine`, `run`, `cloudbuild`, `artifactregistry`, `telemetry`, `cloudtrace`, `monitoring` • **Se `"generic"` em `var.packs`:** `run`, `cloudbuild`, `artifactregistry` • **Se `enable_scheduled_janitor=true`:** `run`, `cloudscheduler` | Apps efêmeros CES (`[CI]`), áudio sintético (`BidiRunSession`), Vertex AI Agent Engine (`reasoningEngines`), registro Gemini Enterprise (`discoveryengine`), Agent Registry / App Hub, serviços e builds efêmeros (`[CI]`), telemetria OTLP e Janitor agendado. |

---

## 4. Identidade, IAM e Isolamento Zero-PII (Zero Chaves JSON)

A arquitetura proíbe chaves estáticas JSON de Service Account. O Scion Hub emite tokens curtos via impersonação (`roles/iam.serviceAccountTokenCreator`) com `gcp_iam_check_mode: enforce`, `default_gcp_identity_mode: block`, `default_agent_role: baseline` (em `settings.yaml`) e `gcp_iam_deny_unknown_policy: fail-open` para Hub SAs com escopo de projeto (ou `fail-closed` quando a organização concede `roles/iam.denyReviewer` — passe `--stage02-outputs` no `platform-init` do Stage 03 para herdar a postura do Stage 02 sem risco de downgrade silencioso, `B-1` / `INV-01`).

### 4.1 Custom Roles Explícitas Sem Curingas (Inferência e Sandbox)

1. **Por que os 11 papéis pré-definidos `roles/ces.*` são proibidos:** todos herdam **79 permissões de `contactcenterinsights.*` e `ces.conversations.*`** (violando zero-PII), enquanto `roles/ces.appEditor` omite `ces.agents.*`, `ces.tools.*`, `ces.toolsets.*` e `ces.guardrails.*`.
2. **Por que `roles/aiplatform.user` é proibido em `worker` e `evaluator` (`INV-03`):** ele permite criar/mutar `reasoningEngines`. Substituímos pelas Custom Roles explícitas **`vertexInferencePredict`** (no `inference_project_id`) e **`sandboxEvaluatorPredict`** (no `sandbox_project_id`), contendo exclusivamente `aiplatform.endpoints.predict`.
3. **Seleção explícita por `var.packs` (`B-8`):** em `variables.tf`, `packs` (`list(string)`) **não tem default** — declare explicitamente `packs = ["gecx"]`, `packs = ["adk"]`, `packs = ["generic"]` ou `packs = []` (CI-only sem Sandbox) para garantir menor privilégio estrito desde o Dia 1.

| Custom Role | Projeto & Gatilho | Permissões Explícitas | Finalidade |
| :--- | :--- | :--- | :--- |
| **`hubAdminJwtSigner`** | `hub_project_id` (`iam_hub.tf`) | `iam.serviceAccounts.signJwt` (**1** perm) | Permite que `factory_operator_members` assinem JWTs curtos na SA `hub_admin` para o Cloud Run IAP Proxy sem conceder `getAccessToken` ou `signBlob`. |
| **`vertexInferencePredict`** | `inference_project_id` (`iam_inference.tf`) | `aiplatform.endpoints.predict` (**1** perm) | Permite inferência Vertex AI para `coordinator`, `worker`, `deployer`, `eval` e `adk-runtime` sem poder criar `reasoningEngines` (`INV-03`). |
| **`sandboxEvaluatorPredict`** | `sandbox_project_id` (`enable_sandbox_project=true`, `iam_inference.tf`) | `aiplatform.endpoints.predict` (**1** perm) | Permite predição de modelos na avaliação no Sandbox sem poder criar ou alterar `reasoningEngines`. |
| **`gecxSandboxDeployer`** | Sandbox (`"gecx"` em `var.packs`, `iam_gecx.tf`) | **65** perms explícitas de metadados + escrita CES | Cria, importa, atualiza e remove apps `[CI]` no Sandbox (zero conversas/Insights). |
| **`gecxSandboxEvaluator`** | Sandbox (`"gecx"` em `var.packs`, `iam_gecx.tf`) | **38** perms explícitas de leitura + `runEvaluation` + `bidiRunSession` | Roda avaliações e áudio sintético; retorna HTTP 403 em escrita de app e `ces.conversations.list`. |
| **`gecxSandboxJanitor`** | Sandbox (`"gecx"` em `var.packs`, `iam_gecx.tf`) | **7** perms explícitas (`apps.list/get/delete`, `locations`, `operations`) | Limpa apps `[CI]` expirados (`> 4h`). |
| **`adkSandboxDeployer`** | Sandbox (`"adk"` em `var.packs`, `iam_adk_roles.tf`) | **8** perms explícitas Discovery Engine (`discoveryengine.agents.*`, `licenseConfigs.list`, `userStores.get`) | Registra, inspeciona e remove agentes `[CI]` no Gemini Enterprise Sandbox sem expor `userStores.listUserLicenses` (PII) nem `conversations.*` (combinada com papéis pré-definidos `roles/aiplatform.user` + `roles/run.developer` apenas no `deployer` do Sandbox descartável). |
| **`sandboxJanitor`** | Sandbox (`"adk"` ou `"generic"` em `var.packs`, `iam_adk_roles.tf`) | **9** perms explícitas delete/get/list (`reasoningEngines`, `discoveryengine.agents`, `run.services`) | Limpa recursos efêmeros `[CI]` de ADK e Generic sem `create`, `update`, `manage`, `predict` ou `customJobs` (`INV-04`, `ADV-M3`, `Q08-D3`). |

> [!NOTE]
> **Simplificação IAM (`#41`, `ADV-M3`):** Os Sandboxes não-PII (`packs/generic` e runtimes ADK/Cloud Run) usam papéis pré-definidos verificados da Google Cloud (`roles/run.developer` apenas no `deployer`, `roles/run.invoker`, `roles/run.viewer`, `roles/aiplatform.user` apenas no `deployer` do Sandbox, `roles/aiplatform.viewer`, `roles/discoveryengine.viewer`, `roles/aiplatform.sessionUser` e `roles/aiplatform.memoryUser`), mantendo as **8 Custom Roles** acima exclusivamente onde papéis pré-definidos carregam risco comprovado de PII, escalada (`getAccessToken`) ou privilégio excessivo no Janitor (`INV-03`, `INV-04`).

### 4.2 Matriz Completa de Service Accounts (6 a 12 SAs conforme Toggles)

| Service Account | Projeto | Registrada no Hub? | Permissões Mínimas |
| :--- | :--- | :--- | :--- |
| `<prefix>-hub@` | Hub (`iam.tf`) | Runtime do Hub | `roles/iam.securityReviewer` nos projetos alvo + `roles/iam.serviceAccountTokenCreator` apenas nas SAs atribuíveis (`coordinator`, `worker`, e se ativos: `deployer`, `eval`) + `artifactregistry.reader` + `logging.logWriter` + `monitoring.viewer`/`metricWriter` + `cloudtrace.agent`. |
| `<prefix>-iap@` | Hub (`iam.tf`) | Não (Proxy IAP) | Zero roles de projeto (invocação interna do backend apenas). |
| `<prefix>-hub-admin@` | Hub (`iam.tf`, `iam_hub.tf`) | Não agente (Admin IAP opcional) | Zero roles de projeto GCP e zero self-signing (`factory_operator_members` recebem a Custom Role `hubAdminJwtSigner` — estritamente `iam.serviceAccounts.signJwt`, sem `getAccessToken` — exclusivamente nela para assinar JWTs curtos contra o Cloud Run IAP Proxy via `--auth-mode iap-sa`, com `roles/iap.httpsResourceAccessor` estrito no proxy quando `enable_iap_proxy=true` e `roles/iam.serviceAccountUser` escopado estritamente nas SAs atribuíveis em `assignable_sa_map` — nunca em `janitor`, `hub` ou `builder`). |
| `<prefix>-builder@` | Hub (`iam.tf`) | Não (Cloud Build) | `artifactregistry.writer`, `logging.logWriter`, `storage.objectViewer` (usada no `--mode rebuild`). |
| `<prefix>-coordinator@` | Inferência (`iam.tf`, `iam_inference.tf`) | **Sim (Label: `factory-coordinator`)** | `vertexInferencePredict`, `serviceusage.serviceUsageConsumer`, `logging.logWriter`, `monitoring.metricWriter` + `roles/iam.serviceAccountUser` (`actAs` apenas, nunca `TokenCreator`) em `worker`, `deployer` e `eval` (`ADR-003`). |
| `<prefix>-worker@` | Inferência (`iam.tf`, `iam_inference.tf`) | **Sim (Label: `factory-worker`)** | **`vertexInferencePredict`** (nunca `roles/aiplatform.user`, zero `actAs`), `serviceusage.serviceUsageConsumer`, `logging.logWriter`, `monitoring.metricWriter`. |
| `<prefix>-delta-watcher@` *(se `enable_delta_watcher=true`)* | Hub (`delta_watcher.tf`) | Usuário RBAC 2 perms | `roles/storage.objectUser` restrita ao bucket/prefixo `delta-watcher/`, `logging.logWriter`, `secretmanager.secretAccessor` no secret do token + `roles/run.invoker` estrita no próprio Cloud Run v2 Job (invocado pelo Cloud Scheduler via `serviceAccountTokenCreator`) + role `delta-watcher-messenger` no Hub (`agent.message`, `agent.read`). |
| `<prefix>-deployer@` *(se Sandbox ativo)* | Sandbox (`iam.tf`) | **Sim** (`sandbox-direct`) | Papéis Deployer do pack (`gecxSandboxDeployer`, `adkSandboxDeployer` + `roles/aiplatform.user` + `roles/run.developer`, ou `roles/run.developer` em Generic) + `vertexInferencePredict` na Inferência + `serviceusage.serviceUsageConsumer` + `storage.objectAdmin` / `storage.bucketViewer` no bucket de staging + `artifactregistry.reader` no Hub; em ADK/Generic também recebe `cloudbuild.builds.editor` no Sandbox, `roles/logging.viewer` e `iam.serviceAccountUser` em `sbx-builder`, `adk-runtime` e `worker` (em ADK). |
| `<prefix>-eval@` *(se Sandbox ativo)* | Sandbox (`iam.tf`) | **Sim** (`sandbox-direct`) | Papéis Evaluator do pack (`gecxSandboxEvaluator`, ou pré-definidos `roles/aiplatform.viewer` + `roles/discoveryengine.viewer` + `roles/run.invoker` + `roles/run.viewer`) + **`sandboxEvaluatorPredict`** + `vertexInferencePredict` na Inferência + `serviceusage.serviceUsageConsumer` + `storage.objectViewer` + **`artifactregistry.reader` no Hub** (zero escrita). |
| `<prefix>-janitor@` *(se Sandbox ativo)* | Sandbox (`iam.tf`) | **NUNCA** (`INV-04`) | Papéis delete-only do pack (`gecxSandboxJanitor`, ou `sandboxJanitor` com 9 perms estritas de list/get/delete em ADK/Generic — zero `create`/`update`/`manage`/`predict`) + `serviceusage.serviceUsageConsumer` + `roles/run.invoker` estrita no Job do Scheduled Janitor quando ativo (usada apenas via WIF no CI `if: always()` e pelo Cloud Scheduler do Sandbox). |
| `<prefix>-sbx-builder@` *(se `"adk"` ou `"generic"` em `var.packs`)* | Sandbox (`iam_hub.tf`) | Não (Cloud Build PR) | `artifactregistry.writer` no repositório `sandbox_images`, `artifactregistry.reader` no Hub, `logging.logWriter`, `serviceUsageConsumer` (`ADR-003`). |
| `<prefix>-adk-runtime@` *(se `"adk"` em `var.packs`)* | Sandbox (`iam_adk_bindings.tf`) | Não (Runtime ADK) | Same-project SA (`ADR-003`): pré-definidos `roles/aiplatform.sessionUser` + `roles/aiplatform.memoryUser` + `vertexInferencePredict` + `sandboxEvaluatorPredict` + `serviceUsageConsumer` + observabilidade (`cloudtrace.agent`, `logging.logWriter`, `monitoring.metricWriter`, `browser`) + `artifactregistry.reader`; **zero escrita** de `reasoningEngines` ou IAM. |

- **Service Agent gerenciado pelo Google (GECX):** quando `"gecx"` está em `var.packs`, o Stage 01 materializa `service-<SBX_NUM>@gcp-sa-ces...` e concede `roles/storage.objectUser` apenas no bucket efêmero de staging (evita falha no `cxas push`).
- **Operadores Humanos (`var.factory_operator_members`):** recebem `roles/iam.serviceAccountUser` nas SAs atribuíveis e na `<prefix>-builder@`, além de `roles/cloudbuild.builds.editor` no Hub para rodar `stage-release-kit.sh --mode rebuild` sem precisar de Editor/Owner.
- **GitHub Actions WIF (`var.enable_github_wif = true` + `var.github_repository` / `var.github_repositories`):** provisiona pool + provider OIDC restrito por `assertion.repository.lowerAscii()` (`iam_kaizen_wif.tf`) com `roles/iam.workloadIdentityUser` em `<prefix>-eval@` e `<prefix>-janitor@` (e em `<prefix>-deployer@` exclusivamente quando `"gecx"` está em `var.packs` para execução de CES L2 direto no CI, `ADR-005`). **Requer `enable_sandbox_project = true`** (`iam_kaizen_wif.tf` omite o pool quando o Sandbox está desligado).
- **Jobs agendados fora do Hub:** o Scheduled Out-of-Band Sandbox Janitor (`enable_scheduled_janitor = true` por padrão com Sandbox ativo, opt-out via `false`, detalhado na Seção 7 e `ADR-005`) provisiona Cloud Run v2 Job + Cloud Scheduler horário rodando `sandbox_janitor.py` sob `<prefix>-janitor@` (além da limpeza no CI via `if: always()`). O External Delta Watcher (`scripts/delta-watcher/`) é implantado opcionalmente via `enable_delta_watcher = true` como Cloud Run v2 Job portável (`deploy/modules/delta-watcher/`, Lite VM + HA GKE, zero porta HTTP) + Cloud Scheduler + Direct VPC Egress (`ADR-018`).

---

## 5. Rede, Acesso, Entrega de Imagens, GitHub e Modelos Vertex AI

1. **Rede sem VPC `default` (Criar VPC Nova é Opcional — Lite VM e HA GKE):** o repositório **não obriga** criar uma nova VPC ou subnet. O cliente escolhe entre (a) provisionar VPC + subnet + Cloud NAT dedicados pelo Stage 01 (`create_custom_vpc = true`, padrão) ou (b) **fornecer uma subnet não-default já existente** no próprio projeto do Hub ou em uma **Shared VPC** corporativa (`create_custom_vpc = false` + `existing_subnet_self_link`, ou `fde-factory prereqs --existing-subnet` / `--runtime ha-gke`, eliminando a necessidade de `Compute Network Admin` e `Compute Security Admin` no Stage 01). Em migrações Dia 2 (`true -> false`), migre ou destrua o Stage 02 antes de alterar a flag. Em todos os modos, o runtime do Hub roda com **zero IP público**.

   | Perfil do Hub | Modo Nova VPC (Stage 01 / Upstream) | Requisitos se o Cliente Fornecer Subnet / Shared VPC Existente (`create_custom_vpc = false`) |
   | :--- | :--- | :--- |
   | **`lite-vm` (Piloto / VM Shielded)** | Stage 01 cria VPC customizada, subnet `/20`, Private Google Access, Cloud Router + Cloud NAT e 2 regras de firewall (`:22` IAP e `:8080` interno). | **1) Egress:** Private Google Access + Cloud NAT (ou proxy corporativo) na subnet.<br/>**2) Firewall (tag `<prefix>-hub`, no Host Project em Shared VPC):** ingress TCP `22` de `35.235.240.0/20` (IAP SSH) e TCP `8080` do CIDR da subnet (quando `enable_iap_proxy = true` ou `enable_delta_watcher = true`).<br/>**3) Shared VPC Service Project & IAM (Host Project):** associe o projeto Hub como Service Project (`gcloud compute shared-vpc associated-projects add`) e conceda `roles/compute.networkUser` na subnet ao **executor Terraform do Stage 02**, aos Service Agents de Compute/Google APIs do projeto Hub e ao Service Agent + deployer de Cloud Run (quando IAP Proxy ou Delta Watcher estiverem ativos). |
   | **`ha-gke` (HA / Upstream Scion Helm ou Terraform `hub-gke`)** | Stage 01 cria apenas a VPC/subnet base `/20` (sem ranges secundários GKE nem PSA). Para HA GKE em VPC nova ou existente, habilite `container`, `file` (e opcionalmente `sqladmin` + `servicenetworking`) no projeto Hub e provisione os ranges GKE/PSA junto ao stack upstream `hub-gke`. | **1) Subnet VPC-native:** 1 subnet com **dois ranges secundários** (Pods + Services), Private Google Access e Cloud NAT/proxy para nodes privados sem IP público.<br/>**2) Control Plane & TLS:** `--enable-dns-access` ou Master Authorized Networks + HTTPS/TLS in-cluster (`hub_transport_policy` recusa `http://`).<br/>**3) Filestore RWX & Cloud SQL:** `StorageClass` Filestore CSI (`k8s-app=gcp-filestore-csi-driver`) com `parameters.network` apontando para a VPC não-default (`<vpc_name>` ou `projects/<host-project>/global/networks/<vpc>` em Shared VPC, pois `vpc_name` sai `null` com `create_custom_vpc = false`) + peering Private Services Access (`servicenetworking`) se usar Cloud SQL Private IP ou Filestore Enterprise.<br/>**4) Delta Watcher (opcional):** Internal Load Balancer HTTPS (`:443`) + proxy-only subnet regional na mesma VPC para Direct VPC Egress.<br/>**5) Shared VPC Service Project & IAM (Host Project):** associe o projeto Hub como Service Project, crie os firewalls no Host Project e conceda `roles/compute.networkUser` (subnet + ranges secundários) ao **executor do Stage 02** e ao GKE Service Agent do projeto Hub + `roles/container.hostServiceAgentUser` no Host Project (mais `roles/compute.networkUser` para Cloud Run Service Agent + deployer se `enable_delta_watcher = true`). |

   - **Notas verificadas do stack upstream `Scion v0.5.0` em `ha-gke`:** o RBAC flat-broker opt-in concede apenas `get` em `namespaces/kube-system`, `create` em `serviceaccounts` e `secretproviderclasses` (`secrets-store.csi.x-k8s.io`, cujo CRD é instalado nativamente pelo GKE com `--enable-secret-manager`). No módulo upstream `hub-identity`, a condição CEL de Secret Manager restringe segredos de escopo hub, usuário e projeto ao prefixo `projects/<project_number>/secrets/scion-<sha256(hub_name)[:12]>-` (derivado de `hub_name`). Quando `conduit.internalTls` está ativo, a `NetworkPolicy` restringe a porta TCP `9443` (padrão) aos pods do Hub e do Relay, com modo opcional `conduit_relay_mode = "external"` (`relay-gke`) para HA multi-réplica.
2. **Acesso de Controle (IAP):** acesso administrativo via IAP TCP forwarding (`35.235.240.0/20`, porta 22) no perfil `lite-vm`, ou proxy HTTPS Cloud Run v2 nativo com IAP (`deploy/02-factory-runtime/lite-vm/iap_proxy.tf`, `enable_iap_proxy = true`, `iap_enabled = true`, zero `allUsers`) restrito aos principais explícitos em `iap_proxy_members` e à `<prefix>-hub-admin@` para automação headless de Stage 03 e `fde-factory doctor` via `--auth-mode iap-sa` (`signJwt` + `Proxy-Authorization`, zero túnel SSH e zero login interativo no navegador).
3. **Entrega Híbrida do Release Kit (`stage-release-kit.sh`):**
   - **Modo `rebuild` (padrão — SecOps / Binary Authorization):** reconstrói a imagem lean de CI (`<pack>-runtime`) e resolve automaticamente `scion.harness_base_images.antigravity` de `compat.yaml` (e `claude` com `--with-claude`, aceitando override explícito via `--antigravity-base-image` / `--claude-base-image`) para reconstruir as imagens completas de agente Scion com `sciontool` e carimbar os `@sha256:` reais no `manifest.json` e nos `harness-configs/*/config.yaml`.
   - **Modo `mirror`:** espelha imagens já construídas por `@sha256:` via `crane`/`gcrane` (recusa placeholders `REPLACE_` ou digests zerados).
4. **GitHub (Pré-Requisito da v1):** proteção de branch (GitHub Ruleset SHA-bound em `main` com `dismiss_stale_reviews_on_push`, `require_last_push_approval` e `require_code_owner_review` protegendo `.github/**`, `.github/CODEOWNERS`, `.factory/**` e `evals/**`, zero auto-merge). Por padrão (`ci_gate: auto`), todos os três packs (`generic`, `adk` e `gecx`) usam workflows leves `l1-only` (zero WIF, zero trava de eval em spikes iniciais). Quando o time optar por `ci_gate: verdict-gate`, o CI executa L1 (`l1-ci`, zero WIF) e L2 diretamente (`l2-adk-eval` em ADK, `l2-ces-eval` em GECX e `verify-verdict` E2E em Generic) sempre que houver evals ou `commands.e2e` configurados, pulando L2 com `::notice::` em spikes sem evals e eliminando labels manuais ou commits de `.factory/verdicts/pr-N.json` (`ADR-005`). Configure as variáveis de repositório (`GCP_WIF_PROVIDER`, `<PACK>_RUNTIME_IMAGE_DIGEST`, `<PACK>_SANDBOX_PROJECT_ID`, `<PACK>_EVALUATOR_SA_EMAIL`, `<PACK>_JANITOR_SA_EMAIL` e `GECX_DEPLOYER_SA_EMAIL` em GECX) apenas quando ativar `ci_gate: verdict-gate`. Prefira autenticar o Scion Hub via **GitHub App sem permissão `workflows: write`** (auditado por `fde-factory doctor` via App JWT) para manter identidade independente entre autor do PR (`[bot]`) e mantenedor humano. Em repositórios solo com PAT pessoal, `VERDICT_ALLOW_SELF_LABEL=true` libera apenas `eval-change-approved` por `admin`/`maintain` (nunca break-glass).
5. **Modelos Ativos na Vertex AI (Padrão Vertex-First + Tiers Genéricos + Opt-In Manual de Claude):**
   - **Padrão recomendado (`cross-vendor`, zero strings de modelo chumbadas):** Gemini (`antigravity-vertex · extra-large`) escreve e Anthropic Claude (`claude-vertex · large`, `CLOUD_ML_REGION=global`) revisa no **Vertex AI Model Garden** em `inference_project_id`. O cliente aceita os termos do Claude uma única vez no Model Garden, libera `constraints/vertexai.allowedModels` (`publishers/anthropic/models/*`) + `allowedPartnerModelFeatures` se houver restrição na org, valida a custo `$0` com `fde-factory doctor --mode pre-hub --inference-project <INF>` e ativa `harnesses.claude_model_garden_enabled: true`. O bootstrap e o onboarding falham fechado (`INV-24`) com checklist explícito caso `cross-vendor` seja solicitado sem esse aceite.
   - **Alternativa 100% 1P Gemini (`cross-model`, zero hardcode):** caso a organização restrinja modelos de parceiros ou prefira ficar só em Gemini 1P, `cross-model` usa `antigravity-vertex · extra-large` para autores e `medium` (`thinking_level: 100`) para revisores (famílias distintas, com gate *fail-closed* `ADR-025` / `INV-24` e suporte a override explícito em `model_routing`). Os scaffolds offline do repositório iniciam em `cross-model` para validar sem Model Garden.
   - **Projeto de Inferência Compartilhado/Persistente:** se várias fábricas compartilharem um mesmo `inference_project_id` corporativo (com Claude já habilitado uma única vez), crie a Custom Role `vertexInferencePredict` (`aiplatform.endpoints.predict`) uma vez nesse projeto e passe `existing_inference_predict_role_id = "vertexInferencePredict"` no Stage 01 para evitar colisões `409` ou janela de soft-delete de 7 dias.

---

## 6. Organization Policies (`constraints/*`) e Controles de Perímetro (VPC-SC)

> [!NOTE]
> Esta matriz cobre os principais bloqueios Enterprise observados em Landing Zones Google Cloud, mas não é exaustiva. Execute o comando read-only da Seção 6.3 no Dia 0 antes de rodar o Terraform.

### 6.1 Org Policies Já Compatíveis por Design (Zero Exceção Necessária)

| Constraint | Status na Fábrica | Como a Arquitetura Atende |
| :--- | :--- | :--- |
| `constraints/iam.disableServiceAccountKeyCreation` / `disableServiceAccountKeyUpload` | **100% Compatível** | Zero chaves JSON estáticas (apenas tokens curtos via impersonação e WIF). |
| `constraints/iam.managed.allowedPolicyMembers` | **100% Compatível** | Managed DRS v2: nenhum vínculo `allUsers`/`allAuthenticatedUsers` em Stage 01/02 (apenas IAP privado, OIDC e Split-SA dentro da organização). |
| `constraints/compute.vmExternalIpAccess` | **100% Compatível** | VM `lite-vm` sem IP externo (`access_config` omitido); egress via Cloud NAT. |
| `constraints/compute.requireShieldedVm` | **100% Compatível** | Secure Boot, vTPM e Integrity Monitoring ativos na `lite-vm`. |
| `constraints/compute.requireOsLogin` | **100% Compatível** | `enable-oslogin=TRUE` e `oslogin.googleapis.com` habilitada no Stage 01. |
| `constraints/compute.skipDefaultNetworkCreation` | **100% Compatível** | Stage 01 nunca usa VPC `default` (VPC customizada ou Shared VPC). |
| `constraints/storage.uniformBucketLevelAccess` e `publicAccessPrevention` | **100% Compatível** | Bucket efêmero do Sandbox usa Uniform Bucket-Level Access e acesso privado. |
| `constraints/cloudbuild.disableCreateDefaultServiceAccount` e `useComputeServiceAccount` | **100% Compatível** | Stage 01 provisiona `<prefix>-builder@` dedicada. |
| `constraints/run.managed.requireInvokerIam` e `allowedIngress` | **100% Compatível** | Proxy IAP exige autenticação IAM e ingress restrito; Delta Watcher roda como Cloud Run v2 Job sem porta HTTP de entrada. |

### 6.2 Org Policies que Podem Exigir Allowlist ou Adaptação no Projeto/Folder

| Constraint / Controle | O que Quebra se Estiver Travada | Exceção Mínima Segura (Folder/Projeto) | Alternativa sem Relaxar a Policy |
| :--- | :--- | :--- | :--- |
| `constraints/gcp.restrictServiceUsage` | Bloqueia APIs da Seção 3 (`ces`, `discoveryengine`, `aiplatform`, `texttospeech`, `oslogin`, `iap`, `iamcredentials`). | Liberar apenas as APIs da Seção 3 nos projetos da fábrica. | Não aplicável (APIs obrigatórias). |
| `constraints/gcp.resourceLocations` | Bloqueia CES multi-region `us`, bucket `US` ou endpoints Vertex AI `global`. | Permitir `in:us-locations` e `global` nos projetos de Inferência e Sandbox. | Ajustar `harnesses.vertex_gemini_location` / `vertex_claude_region` para região aprovada (`us`/`eu`/`us-east5`). |
| `constraints/iam.disableCrossProjectServiceAccountUsage` | Bloqueia acoplar SA de outro projeto em Cloud Run ou Vertex AI Agent Engine. | Isentar apenas o Folder da fábrica para vínculos customizados entre projetos. | Compatível desde a `ADR-003` no ADK (`adk-runtime@` no Sandbox). Manter **topologia de 3 projetos** ou usar **1 projeto** se necessário. |
| `constraints/iam.allowedPolicyMemberDomains` | Bloqueia contas externas ao domínio do cliente no IAM/Hub. | **Compatível por design (`ADR-026`).** Conceda identidades do domínio do cliente aos FDEs em `factory_operator_members` (o Stage 01 não cria vínculos de Billing Budget Pub/Sub). | Operação 100% por principal do domínio do cliente + token budgets nativos do Scion. |
| `constraints/iam.workloadIdentityPoolProviders` | Bloqueia provedor OIDC `https://token.actions.githubusercontent.com`. | Liberar o issuer GitHub do cliente no Sandbox com `attribute_condition` travada em `owner/repo`. | Runner CI self-hosted dentro do GCP do cliente. |
| `constraints/compute.trustedImageProjects` | Bloqueia `ubuntu-os-cloud/ubuntu-2204-lts` na `lite-vm`. | Liberar `projects/ubuntu-os-cloud` no projeto do Hub. | Passar a Golden Image corporativa em `var.boot_image`. |
| `constraints/cloudbuild.allowedWorkerPools` | Bloqueia `gcloud builds submit` no pool padrão. | Autorizar pool privado corporativo no Hub. | Usar `--mode mirror` ou definir `options.pool.name`. |
| `constraints/gcp.restrictNonCmekServices` | Bloqueia disco/storage sem Cloud KMS. | Configurar `var.staging_bucket_kms_key_name`, `var.delta_watcher_bucket_kms_key_name` (Stage 01) e `var.boot_disk_kms_key_self_link` (`lite-vm/variables.tf`). | Aplicar CMEK no bucket de staging, bucket do Delta Watcher, disco da VM e Artifact Registry corporativo conforme exigência da org. |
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

## 7. Controles de FinOps Upstream-First (`ADR-005`, `ADR-026`) e Limites Honestos

> [!NOTE]
> Todos os valores em USD exibidos no Blueprint Summary, comentários de PR e snapshots Kaizen são **estimativas calculadas com preços públicos de lista da Vertex AI (`core-gcp-fde/data/model-pricing.yaml`)** — nunca substituem a fatura do Cloud Billing nem refletem descontos contratuais do cliente (`ADR-026`, `INV-25`).

Seguindo `ADR-001`, `ADR-005` e `ADR-026`, o repositório utiliza controles **100% nativos do Scion** sem Cloud Billing Budgets artificiais nem reconciliação heurística de fatura:

1. **Camada 1 — Freio Real-Time em Tokens (Nativo no Scion Hub):**
   - **Limites por agente:** `default_max_duration=2h`, `default_max_turns=60`, `default_max_model_calls=150` (validado em `HC-04 M5.6` com `exitCode=10`) e `server.hub.auto_suspend_idle=true`.
   - **Token Budgets por projeto (`limits.token_budgets`, `ADR-026`):** o PO define no `/grill-me` (partindo de `25M/dia` e `300M/mês` no preset `lean`, `50M/dia` e `600M/mês` no `full`, ou `0` ilimitado) e o Stage 03 reconcilia `llm_tokens_per_project_day`, `llm_tokens_per_project_month` (`action`: `pause_new`, `suspend_and_pause` ou `notify_only`) e `usageUnmeasuredPolicy` diretamente no Scion Hub. As janelas reiniciam automaticamente às `00:00 UTC` (**`21:00 BRT`** do dia anterior), com suporte a `:override` administrativo de emergência.
   - **Telemetria Track 1 nativa (`tokenomics.usage_ledger`):** o Stage 03 habilita o ledger e o `pr_unit_economics.py` / `kaizen_collect.py` coleta `scion usage --by agent,model --json` + tabela pública atualizada (`core-gcp-fde/data/model-pricing.yaml` com gate L0 de paridade contra `compat.yaml`).
2. **Camada 2 — Estimativa por PR em Git + Sandbox Janitor Agendado (`ADR-005`, `ADR-026`):**
   - **Custo estimado por PR (`scripts/lib/pr_cost_estimate.py`):** gera comentário Markdown conciso no PR/Issue com tokens e USD estimado a preço público de lista, mantendo o Git como System of Record (agregação longitudinal multi-fábrica em BigQuery permanece no roadmap futuro em [ADR-026 §Roadmap BigQuery](adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md#deferred-roadmap-bigquery-analytical-plane-adr-024)). No `Scion v0.5.0`, tanto o Antigravity (via OTLP nativo, aposentando o antigo `WK-008` em `v0.13.0`) quanto os modelos Claude reportam tokens somáveis completos. Caso um Hub legado (`< v0.5.0`) ou um harness sem telemetria reporte `calls_only`, as linhas preservam `null` honestamente.
   - **Scheduled Out-of-Band Sandbox Janitor (`enable_scheduled_janitor = true` por padrão com Sandbox ativo, opt-out via `false`):** provisiona um **Cloud Run v2 Job + Cloud Scheduler horário** no `sandbox_project_id` sob `sandbox_janitor` (fora do Scion Hub, `INV-04`) para limpar apps `[CI]` e serviços `factory_ci=true` órfãos.

---

## 8. Limite Honesto do Sandbox (`not-verifiable-in-sandbox`)

- **GECX (`packs/gecx`):** valida texto, callbacks offline, tool unit tests, golden/simulation evals e áudio sintético (`Sessions.async_bidi_run_session`). **Não** simula tronco SIP, SBC, AudioCodes VAIC, áudio 8 kHz de operadora, DTMF ou transferência live para CCaaS.
- **ADK (`packs/adk`):** valida `pytest`, contrato `Dockerfile` nativo `agents-cli` (`ADR-014`) e `agents-cli eval run` live diretamente no CI (com fallback Day-2 para `adk eval` legado). Tanto Vertex AI Agent Engine (`ReasoningEngine`) quanto Gemini Enterprise (`ge_manifest.json` / `ge_export.py`) são 100% opcionais. Conectores corporativos privados sem mock ou integrações OAuth de produção exigem aceite humano explícito.
- **Generic (`packs/generic`):** valida `build`/`lint`/`test` determinísticos via `generic_sandbox_gate.py --base-ref` e smoke `e2e` em Cloud Run Sandbox quando `deploy_target != none`. Sistemas legados externos ou ambientes regulados fora do Sandbox são listados explicitamente em `not_verifiable_in_sandbox` durante o `/grill-me`.

---

## 9. Checklist Go / No-Go (Antes do Dia 1)

- [ ] Auditoria read-only de Organization Policies (`gcloud org-policies list`) e VPC-SC executada nos projetos alvo.
- [ ] Projetos alvo criados e vinculados ao Billing Account (3, 2, 1 projeto ou exceção `enable_sandbox_project = false` para CI-only).
- [ ] `01-landing-zone` aplicado pela Plataforma/SecOps (com `packs = ["gecx" | "adk" | "generic"]` ou `[]` quando `enable_sandbox_project = false`, além de `enable_github_wif`, `enable_delta_watcher` e `enable_scheduled_janitor` conforme o pack e Org Policies) e `landing-zone-outputs.json` exportado.
- [ ] Grupo de operadores incluído em `factory_operator_members` e principal do cliente definido como dono do `coordinator`.
- [ ] Perfil de diversidade escolhido (`cross-vendor` padrão recomendado com aceite manual de Claude no Model Garden, ou `cross-model` como alternativa 1P Gemini) e cotas TPM configuradas.
- [ ] Repositório GitHub com Ruleset SHA-bound em `main` (`dismiss_stale_reviews_on_push`, `require_last_push_approval`, `require_code_owner_review`), `.github/CODEOWNERS` com mantenedores reais e, nos packs com WIF (`adk`/`gecx` ou `generic` opt-in), variáveis de repositório (`GCP_WIF_PROVIDER`, `<PACK>_RUNTIME_IMAGE_DIGEST`) configuradas.
- [ ] Modo de entrega de imagem definido (`rebuild` com imagens base Scion ou `mirror` com digests reais) e verificado.
