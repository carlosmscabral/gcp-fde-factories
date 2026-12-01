---
title: "Arquitetura Interna do Scion"
description: "Control Plane (Hub) vs. Execução (Runtime Broker + Containers) e o que acontece nos 10 segundos após scion start."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
A regra arquitetural mais importante do Scion é a separação total entre **quem coordena** (o Hub) e **quem executa código** (o Runtime Broker + Containers). O servidor do Hub **nunca** executa código do seu repositório.

![Arquitetura Interna do Scion v0.4 — Control Plane vs. Execução](/gcp-fde-factories/assets/scion_architecture_and_comms.png)

### As 4 Peças na Prática

1. **Clientes (`scion` CLI & Web Dashboard):** sua janela de controle. Em ambientes hospedados no GCP, você fala com o Hub via Cloud Run IAP Proxy (no browser) ou túnel IAP SSH em `127.0.0.1:8080` (no terminal).
2. **Scion Hub (Control Plane):** detém usuários, projetos, o **Skill Bank** (com verificação SHA-256), o **Message Plane** (fila de mensagens SSE), **Schedules** (`daily-kaizen`), **Native Artifacts & Decisions**, o motor de permissões (**AK1 Kernel**) e o **GCP SA Token Broker** (emite tokens curtos sem chave JSON).
3. **Runtime Broker:** conecta-se ao Hub, prepara o workspace Git (worktree ou clone), baixa skills validando hash SHA-256, injeta variáveis de ambiente e sobe o container isolado (Docker, Podman ou Kubernetes).
4. **Container do Agente (usuário non-root `scion`, `UID 1000`):** executa o *harness* LLM (`antigravity`, `claude`, `gemini`, `opencode` ou `codex`) dentro de uma sessão **`tmux`**, supervisionado pelo binário **`sciontool`** (que roda como PID 1, remapeia UID/GID e envia status/telemetria ao Hub).

### Passo a Passo: Os 10 Segundos Após `scion start dev-pix`

Quando você (ou o Coordinator) roda `scion start dev-pix -t sw-developer --project loja-pagamentos`:
1. **Autorização:** o Hub verifica seu JWT, garante que `--role` não excede seu teto e consulta o GCP Policy Troubleshooter para confirmar que o Hub pode emitir tokens da Service Account solicitada.
2. **Workspace Git:** o Runtime Broker clona o repositório `loja-pagamentos` em um branch isolado `scion/dev-pix` (ou cria um `git worktree` se for Workstation local).
3. **Montagem de Contexto:** o Broker monta o template `sw-developer`, baixa as skills anexadas validando SHA-256, grava o brief em `/home/scion/.scion/task.md` e injeta as variáveis Vertex AI (`--always`).
4. **Inicialização do Container:** o container sobe non-root (`UID 1000`), neutraliza hooks Git (`core.hooksPath=/dev/null`), inicia o `tmux` e entrega o prompt ao harness.
5. **Estado Vivo & Auto-Subscription:** o `sciontool` publica `Phase: running`, `Activity: working` no Hub e inscreve automaticamente o agente pai para ser notificado quando `dev-pix` concluir, travar ou pedir ajuda (`ask_user`).

:::note
**Agentes Containerizados vs. Managed Agents:** o Scion também oferece *Managed Agents* sem container (`--profile managed-agents`), úteis para pesquisa pura. No `gcp-fde-factories`, usamos sempre **agentes containerizados** para ter Git isolado, toolchains pinados (`pytest`, `go`, `ruff`, `adk`, `cxas`) e `suspend`/`resume`.
:::
