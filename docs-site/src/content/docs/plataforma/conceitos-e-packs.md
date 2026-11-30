---
title: "Conceitos, 3 Packs & Motor Kaizen"
description: "Arquitetura em 4 camadas (L0-L3), comparativo generic/adk/gecx, lean vs. full, topologias GCP, fluxo SEP supervisionado e Motor Kaizen Closed-Loop."
---
Agora que você domina o Scion e o fluxo com AI Coding Agent, aqui está o mapa estrutural completo do que existe dentro deste repositório — começando do alto nível e descendo até a operação do Dia 2.

![Arquitetura em 4 Camadas, Packs lean vs. full e Motor Kaizen Closed-Loop](/gcp-fde-factories/assets/scion_template_anatomy.png)

### 12.1 Visão de Alto Nível: 4 Camadas, 3 Packs e Topologias GCP

**Arquitetura em 4 Camadas (sem forkar upstream):**
- **L0 — Upstream Vendored (`vendor/`):** templates SEP (`scion-frontiers/agent-team@08faf48`) e scaffold ADK (`agents-cli v1.15.0`) pinados por commit SHA.
- **L1 — Core Compartilhado (`core-gcp-fde/`):** skills de governança (`gcp-fde-guardrails`, `gcp-sandbox-contract`, `factory-onboard`), CLI `factory_onboard.py` e motor Kaizen.
- **L2 — Packs de Domínio (`packs/*`):** 3 packs prontos que compilam via `./build.sh --release-kit` em **Release Kits 100% offline** (zero download em tempo de execução no cliente):

| Dimensão | `packs/generic` (`sw-*`) | `packs/adk` (`adk-*`) | `packs/gecx` (`gecx-*`) |
| :--- | :--- | :--- | :--- |
| **Alvo Principal** | Qualquer software (Python, Go, TS, Java, Rust, monorepo) | Agentes ADK `2.15` (`agents-cli` `app/`) + Agent Engine / Cloud Run / GE App | CX Agent Studio (CES texto + áudio `BidiRunSession`) |
| **Templates (`lean` / `full`)** | 5 (`lean`) até **15** (`sw-*`) | 5 (`lean`) até **16** (`adk-*`) | 5 (`lean`) até **16** (`gecx-*`) |
| **Hub Skill Bank** | **10** skills (4 projeto + 6 por papel) | **18** skills (5 projeto + 13 por papel) | **11** skills (5 projeto + 6 por papel) |
| **Verdict Gate & Janitor** | `generic_sandbox_gate.py --base-ref` + Cloud Run Janitor | `adk_sandbox_gate.py` + `ge_export.py` + Janitor | `gecx-eval-runner.sh` + CES `evaluationRuns` + Janitor |

- **L3 — Overlay do Repo Cliente (`.factory/`):** tudo que é específico do repositório (`factory.yaml`, `AGENTS.md`, `skills/<slug>-repo-conventions/`, e `Dockerfile.customer` se necessário).

**Topologias GCP (mesmo Terraform Stage 01 — escolha conforme o contexto):**

| Topologia | Configuração Terraform | Quando Escolher |
| :--- | :--- | :--- |
| **3 Projetos** *(Produção)* | `hub != inf != sbx` (`enable_sandbox_project = true`) | Isolamento máximo de Control Plane, cotas/budget Vertex AI e Sandbox descartável. |
| **2 Projetos** *(Piloto Ágil)* | `hub == inf` + `sbx` separado | Menos projetos mantendo o Sandbox isolado. |
| **2 ou 1 Projeto Sem Sandbox** | `enable_sandbox_project = false` | Bibliotecas/CLIs (`mode: ci-only`, `deploy_target: none`) — provisiona só 4 SAs. *(Nota: GitHub WIF no Stage 01 exige `enable_sandbox_project = true`.)* |
| **1 Projeto Com Sandbox** | `hub == inf == sbx` | Laboratório rápido ou orgs sob `disableCrossProjectServiceAccountUsage`. |

:::note
**FinOps Honesto (`finops.tf`):** o Stage 01 cria Budget Alerts (70% / 90%) em Pub/Sub (para notificação/alerta — sob DRS use `enable_budget_pubsub_topic = false`). O **freio rígido em tempo real** vem dos limites por projeto (`default_max_turns`, `default_max_model_calls`, `default_max_duration` — encerrando com `exitCode=10` quando atingidos) somados às cotas TPM do `inference_project_id`.
:::

### 12.2 Como o Time Trabalha em Uma Entrega (Exemplo de Fluxo SEP Supervisionado)

No preset **`lean` (5 papéis)**, o `coordinator` coordena diretamente `developer`, `code-reviewer`, `security-auditor` e `test-engineer` (mais `deployer`/`eval-tester` se houver Sandbox). No preset **`full` (15–16 papéis)**, entram também `investigator`, `architect` e `eng-manager` para demandas grandes (*Depth-3*):

```mermaid
sequenceDiagram
    autonumber
    actor PO as PO ou Tech Lead
    participant Coord as sw-coordinator full
    participant Arch as sw-architect
    participant Dev as sw-developer
    participant Rev as sw-code-reviewer
    participant Sec as sw-security-auditor
    participant Gate as Sandbox e CI Gate

    PO->>Coord: Aprova REQ-01 Webhook Pix no Chat ou label factory:ready
    Coord->>Arch: Solicita ADR enxuto quando ha decisao arquitetural
    Arch-->>PO: Publica ADR via Hub Artifact e Decision para aprovacao humana
    PO-->>Coord: Confirma design via Decision
    Coord->>Dev: Delega implementacao em branch isolado com testes Prove-It
    Dev-->>Coord: Durability push com Level 1 offline verde
    Coord->>Rev: Passada de revisao cega em modelo distinto
    Rev-->>Coord: Veredito APPROVE sem achados bloqueantes
    Coord->>Sec: Passada unica pre-PR de seguranca e Dockerfile strict
    Sec-->>Coord: Zero achados Critical ou High
    Coord->>Gate: Deploy efemero CI e emissao de Verdict vinculado ao commit
    Gate-->>PO: PR pronto com Verdict Gate verde aguardando merge humano
```

**Destaques específicos de cada pack (detalhes práticos):**
- **`packs/generic`:** `generic_sandbox_gate.py --base-ref origin/main` lê os comandos de teste do commit base (impedindo que um PR apague seus próprios testes) e roda Level 1 sem credenciais GCP.
- **`packs/adk` (`ADR-014`):** `adk_sandbox_gate.py --mode level1-only` valida `pytest`, `Dockerfile` (`USER appuser`, `uvicorn app.fast_api_app:app`, zero `cloudpickle`) e `ge_export.py`; em `--mode sandbox-live`, usa a SA same-project `<name_prefix>-adk-runtime@<sbx>` (compatível com orgs que proíbem SAs cross-project) e `adk-verdict-gate.yml` valida o readback por `SANDBOX_PROJECT_NUMBER` + limpa ReasoningEngines/Cloud Run `factory_ci=true` no `always()`.
- **`packs/gecx`:** suporta CX Agent Studio (texto e áudio `BidiRunSession`), separa `gecx-deployer` (push `[CI]`) de `gecx-eval-tester` (execução de `evaluationRuns`) e sinaliza dependências externas (ex.: CCaaS) como `not-verifiable-in-sandbox`.

### 12.3 Motor Kaizen Closed-Loop e Overlay de Skills Sem Forkar o Pack

- **Agenda padrão (`daily-kaizen`, `00:00 BRT`):** acorda `<prefix>-coordinator` (`--wake`) uma vez por dia (desabilitável via `kaizen.enabled: false`).
- **Coleta 0-Token (`kaizen_collect.py`):** **Tier A** (sempre ativo) lê Hub API, Git, `.factory/verdicts/`, `WORKAROUNDS.yaml` e scratchpad; **Tier B** (opt-in com `enable_kaizen_gcp_obs = true` no Stage 01 + `kaizen.enable_gcp_obs: true` no `factory.yaml`) consulta Cloud Monitoring/Logging read-only via SA `kaizen-viewer`.
- **Verificação Closed-Loop (`kaizen_verifier.py`):** PRs de melhoria carregam `Kaizen-Ref: <id>` no commit; no ciclo seguinte o verificador mede o impacto real e marca `verified_pass` ou `rollback_triggered`.
- **Escada de 4 Degraus:** (1) 1ª ocorrência → corrige no PR; (2) 2ª ocorrência → **teste ou linter determinístico** (nunca empilhe texto infinito no prompt!); (3) recorrência estrutural → ajuste cirúrgico em skill (teto 1.800 linhas); (4) aprendizado universal → destila no catálogo L1/L2.
- **Overlay sem fork:** quer adicionar uma regra exclusiva do seu time (ex.: normas internas de Pix)? Declare em `overlay_skills` no `.factory/factory.yaml` e rode `bootstrap-hub-project.sh overlay-sync`.
