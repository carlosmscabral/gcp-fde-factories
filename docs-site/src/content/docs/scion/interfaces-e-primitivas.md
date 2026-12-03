---
title: "Interfaces, Estados & Primitivas"
description: "Web Dashboard via IAP (Console, Chat, Terminals), máquina de estados Phase x Activity, Decisions, Artifacts (Track Changes), Schedules e Delta Watcher."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Você não precisa viver no terminal para acompanhar sua fábrica. O Scion `v0.4` traz uma **Web UI completa** com atualização em tempo real (SSE) e primitivas feitas sob medida para trabalho assíncrono humano + agentes.

![Mockup do Scion Web Dashboard, Estados Phase × Activity e Acesso IAP](/gcp-fde-factories/assets/scion_web_dashboard_map.png)

### 8.1 As 3 Visões da Web UI (e Como Acessar Sem IP Público)

Dentro da Web UI do projeto `loja-pagamentos`, três atalhos cobrem toda a operação:
- **`Ctrl+1` Console (Agents Graph):** árvore viva mostrando quem criou quem (`sw-coordinator` → `dev-pix`, `rev-pix`, `sec-pr42`), o status em tempo real de cada um, Skill Bank, Schedules e fila de Decisions.
- **`Ctrl+2` Native Web Chat:** chat direto com `@sw-coordinator` (ou qualquer agente), chips clicáveis de Artifacts e alternância entre visão **Chat** e **Execution Log**.
- **`Ctrl+3` Terminals:** abre a sessão `tmux` ao vivo no próprio navegador, com links clicáveis para arquivos `/workspace/...`, issues `owner/repo#42` e caminhos `gs://...`.

**Como chegar à Web UI em rede privada GCP (zero IP público):**
- **Via Browser:** deploy do proxy upstream `extras/cloudrun-iap-proxy` no Cloud Run com `--iap` + Direct VPC Egress apontando para a VM privada (`server.auth.mode: proxy`, `provider: iap`).
- **Via CLI:** túnel SSH via IAP (`gcloud compute ssh <HUB_VM> --tunnel-through-iap -- -N -L 8080:127.0.0.1:8080`).

:::danger
**Nunca suba um Hub de produção com `--dev-auth`:** essa flag força bind em `127.0.0.1` e quebra a rede bridge Docker necessária para os containers pegarem tokens GCP de Service Accounts em modo `assign` (lição empírica de `HC-01` e `HC-07`). Nosso Stage 02 usa sempre `--hosted --host 0.0.0.0` + `container_hub_endpoint: "http://scion-hub.internal:8080"`.
:::

### 8.2 Máquina de Estados: `Phase` (Infra) × `Activity` (Cabeça do Agente)

O Scion separa claramente **saúde do container** (`Phase`) de **o que o modelo está fazendo agora** (`Activity`):

```mermaid
stateDiagram-v2
    direction LR
    [*] --> created: create
    created --> running: start
    running --> suspended: suspend / idle
    suspended --> running: resume / wake
    running --> stopped: stop / limit
    stopped --> running: start
    running --> error: crash / OOM
    error --> running: resume --force
    stopped --> [*]: delete
```

Quando `Phase = running`, o `Activity` mostra o estado cognitivo exato:
- `working` / `thinking` / `executing` — agente ativo produzindo trabalho.
- `blocked` — aguardando um agente filho, uma revisão ou um build em background (**não** entra em auto-suspend!).
- `idle` — sem pendências (elegível ao `auto_suspend_idle` quando `lifecycle.idle_suspend` está ativo).
- `waiting_for_input` — agente pediu ajuda humana (`sciontool status ask_user "..."`), disparando alerta no Dashboard.
- `completed` / `limits_exceeded` / `stalled` / `harness_error` — encerrou tarefa, bateu teto de turnos/chamadas, travou ou recebeu erro da API LLM.

**Por que `sciontool status` importa tanto:** ao encerrar cada turno, o agente sinaliza explicitamente seu estado:
- `sciontool status blocked "Aguardando dev-pix finalizar PR #42"` → mantém o container acordado (ou protegido de auto-suspend durante jobs background).
- `sciontool status idle` → libera o container para hibernar e economizar recursos.
- `sciontool status ask_user "Confirmar janela anti-replay de 5 min?"` → aparece em `scion list --activity waiting_for_input`.
- `sciontool status task_completed "Webhook Pix implementado com 8 testes"` → acorda o agente pai via *Auto-Subscription*.

| Ação | Fase Resultante | Próximo `start`/`resume` | Acorda Sozinho com Mensagem? |
| :--- | :--- | :--- | :--- |
| **`scion suspend`** | `suspended` (`user`, `idle` ou `stalled`) | **Continua** a mesma conversa (`--resume`) | Sim se suspenso por `idle`/`stalled` (com `lifecycle.idle_suspend`); **não** se pausado manualmente por `user`. |
| **`scion stop`** | `stopped` | Abre conversa **nova e limpa** | Nunca. |

:::tip
**Por que o Coordinator usa `--never-suspend`?** Se você rodar `scion suspend --all` para pausar todos os workers no fim do dia, o Coordinator raiz com `--never-suspend` permanece acordado e responsivo no Chat e para o Delta Watcher.
:::

### 8.3 Primitivas Nativas: Decisions, Artifacts, Schedules & Delta Watcher

Em vez de misturar aprovações importantes no meio de centenas de linhas de chat, o Scion oferece primitivas estruturadas:

![Primitivas Nativas do Hub — Decisions, Artifacts e Gatilhos 0-Token](/gcp-fde-factories/assets/scion_artifacts_and_decisions.png)

**1. Native Decisions (decisões clicáveis e auditáveis):**
```bash
# Agente envia uma decisao estruturada ao Tech Lead no Web Chat:
scion message @tech-lead "Preciso validar a camada do HMAC:" --decisions '[
  {"id":"D1","question":"Onde impor validacao HMAC do Pix?","default":"middleware","choices":[
    {"id":"middleware","label":"Middleware FastAPI","description":"Deterministico, 0 tokens"},
    {"id":"service","label":"Dentro do service","description":"Risco de esquecer em rotas novas"}
  ]}
]'
# Depois voce consulta todo o historico de decisoes da fabrica:
scion decisions list --all-projects
scion decisions list --made -q "HMAC"
```

**2. Native Artifacts (revisão de specs/ADRs com Track Changes / CriticMarkup):**
```bash
# Agente publica v1 do ADR e envia o link clicavel no chat:
scion artifact publish .design/adr-001.md --title "ADR-001: Webhook Pix" --key adr-001
scion message @tech-lead "ADR-001 pronto para revisao." --artifact scion://artifact/5f1c2d3e-...
# Humano revisa no editor grafico da Web UI (Track Changes); agente baixa e publica v2:
scion artifact comments scion://artifact/5f1c2d3e-...
scion artifact get scion://artifact/5f1c2d3e-... --accept > .design/adr-001.md
scion artifact publish .design/adr-001.md --version-of scion://artifact/5f1c2d3e-... --note "Janela ajustada para 5m"
```

**3. Schedules & External Delta Watcher (acordar a fábrica sem gastar tokens):**
- **Schedules no Hub:** o Stage 03 agenda `daily-kaizen` (`0 0 * * * America/Sao_Paulo`, `00:00 BRT`, com `--wake`) para acordar o Coordinator uma vez por dia.
- **External Delta Watcher (opt-in):** um serviço Cloud Run privado + Cloud Scheduler consulta issues do GitHub marcadas com `factory:ready` (pulando issues com `factory:hold` ou comentários do próprio bot contendo `<!-- scion-factory -->`, garantindo `INV-19` sem loop de eco) e acorda o Coordinator via OIDC apenas quando há trabalho real (**0 tokens** enquanto a fila está vazia), já anexando o identificador canônico **`[work_item=issue-<N>]`** (`INV-22`) na linha de disparo.
