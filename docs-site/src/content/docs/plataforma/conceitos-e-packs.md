---
title: "Conceitos, 3 Packs & Fluxo SEP"
description: "Arquitetura em 4 camadas (L0-L3), comparativo generic/adk/gecx, lean vs. full, topologias GCP e fluxo SEP supervisionado."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Agora que você domina o Scion e o fluxo com AI Coding Agent, aqui está o mapa estrutural completo do que existe dentro deste repositório — começando do alto nível e descendo até a operação do Dia 2.

![Arquitetura em 4 Camadas, Packs lean vs. full e Motor Kaizen Closed-Loop](/gcp-fde-factories/assets/scion_template_anatomy.png)

### 12.1 Visão de Alto Nível: 4 Camadas, 3 Packs e Topologias GCP

**Arquitetura em 4 Camadas (sem forkar upstream):**
- **L0 — Upstream Vendored (`vendor/`):** templates SEP (`scion-frontiers/agent-team@94e41614`) e scaffold ADK (`agents-cli v1.16.0`) pinados por commit SHA.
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
**FinOps Nativo do Scion & Custo Estimado (`ADR-026`, `INV-25`):** o **freio real-time em tokens** combina os limites por agente (`default_max_turns`, `default_max_model_calls`, `default_max_duration` — encerrando com `exitCode=10`) com os **Token Budgets nativos por projeto** (`limits.token_budgets`: `llm_tokens_per_project_day` e `llm_tokens_per_project_month`, ação `pause_new` / `suspend_and_pause` / `notify_only`, reset automático às `00:00 UTC` / **`21:00 BRT`** do dia anterior e desbloqueio emergencial via `:override`). Todos os valores em USD são **estimativas por preço público de lista da Vertex AI** (`core-gcp-fde/data/model-pricing.yaml`) — nunca fatura do Cloud Billing.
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

#### Ancoragem Obrigatória de Work-Item & Etiquetagem de Workers (`ADR-023`, `INV-22`)

Para saber exatamente **quantas chamadas de modelo, quantos tokens e qual o custo estimado (por fase: build, review, rework, eval/deploy)** de cada entrega — sem gastar 1 token extra de LLM raspando transcrições — toda tarefa de código segue a âncora **`INV-22`** na `loja-pagamentos`:

| Canal de Entrada | Regra de Ancoragem (`work_item`) | Exemplo Concreto na `loja-pagamentos` |
| :--- | :--- | :--- |
| **External Delta Watcher** (`factory:ready`) | Reutiliza `issue-<N>` recebido no payload `[work_item=issue-<N>]`. | Issue `#42` ("Webhook Pix HMAC") → `work_item=issue-42`. |
| **Scion Web Chat** (com GitHub Issues ativo) | Antes de spawnar código, exige `#N` do usuário ou cria uma Issue concisa — **nunca** aplica `factory:ready` em Issues auto-criadas (evita duplo disparo no Delta Watcher). | PO pede "adicione retry no Pix" no Chat → Coordinator cria `#43` (sem `factory:ready`) → `work_item=issue-43`. |
| **Repo sem Issues / `gh issue create` negado** | Usa identificador determinístico `wave-<W>-<K>` (ou `pr-<M>` assim que o PR abre). | `work_item=wave-1-01` → PR `#17`. |
| **Q&A puro / status / leitura em 1 turno** | **Exceção explícita (zero burocracia):** respondido direto no Chat sem abrir Issue. | *"Qual o status dos PRs abertos?"* → resposta direta, sem Issue. |

Ao disparar qualquer worker não-orquestrador, o Coordinator combina **`--role baseline`** (menor privilégio — bloqueia `project:agent:create` com `HTTP 403`, mantendo leitura de uso/lista) com as labels nativas do Scion e fecha o elo no corpo do PR com `Closes #42`:

```bash
# 1. Fase de implementacao (build)
scion start i42-dev -t sw-developer --role baseline \
  --harness-config sw-antigravity-vertex --model extra-large --thinking-level 100 \
  --label work_item=issue-42 --label work_phase=build

# 2. Fase de revisao cega cross-model (ja vinculada ao PR #17 aberto com "Closes #42")
scion start i42-rev-1 -t sw-code-reviewer --role baseline \
  --harness-config sw-antigravity-vertex --model large --thinking-level 100 \
  --label work_item=issue-42 --label work_phase=review --label pr_number=17

# 3. Se houver rodada de retrabalho apos review, cria worker fresco (labels de spawn sao imutaveis!)
scion start i42-rework-1 -t sw-developer --role baseline \
  --harness-config sw-antigravity-vertex --model extra-large --thinking-level 100 \
  --label work_item=issue-42 --label work_phase=rework --label pr_number=17
```

> **Por que criar `i42-rework-1` em vez de reutilizar `i42-dev`?** Labels de agente no Scion `v0.4.0-preview.5` são fixadas no `scion start`. Criar um worker novo para a rodada de retrabalho separa com precisão cirúrgica o custo de `build` vs. `rework` (`rework_ratio` / `rework_call_ratio`). E o Stage 03 `platform-init` configura `server.hub.soft_delete_retention=168h` (7 dias) para que `scion list --deleted` preserve essas labels mesmo depois que `i42-dev` ou `i42-rev-1` forem encerrados.
