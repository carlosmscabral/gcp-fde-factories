---
title: "Anatomia de Um Agente (Raio-X)"
description: "Raio-X de dev-pix: cadeia oficial de imagens upstream (ghcr.io/homebrew-scion), boot PID 1 com sciontool init, ordem de leitura e as 10 Platform Skills nativas."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Agora que você já viu como disparar e gerenciar um agente (`scion start dev-pix`), vamos **abrir o container `dev-pix` no meio** para responder cinco perguntas concretas: *de onde vem a imagem oficial? O que acontece no boot antes do modelo receber o primeiro token? Quais arquivos/diretórios o agente lê? Que tools e skills já vêm de fábrica dentro dele — e como chegam lá?*

![Anatomia Completa de Um Agente Scion — Imagens Upstream, Boot PID 1, Leitura e Skills Nativas](/gcp-fde-factories/assets/07_agent_anatomy_xray.png)

### 7.1 De Onde Vêm as Imagens Formais do Upstream (`GoogleCloudPlatform/scion`)

O Scion não usa uma imagem Docker monolítica misteriosa: no repositório upstream (`GoogleCloudPlatform/scion`, pastas `image-build/` e `harnesses/<nome>/`), as imagens formais são construídas em **uma cadeia de 3 camadas oficiais**, publicadas no GitHub Container Registry (`ghcr.io/homebrew-scion/`):

1. **`core-base` (`image-build/core-base/Dockerfile`):** parte de `node:24-trixie-slim` (Debian 13), instala Node, Python e Go e copia o **`git >= 2.48` vendored de `chainguard/git`** (obrigatório porque o Scion exige `git worktree add --relative-paths`). *(Para ambientes Cloud Workstations existe a fundação alternativa `thick-prep` em Ubuntu 24.04.)*
2. **`scion-base` (`image-build/scion-base/Dockerfile`):** herda `core-base` e acrescenta o binário **`/usr/local/bin/sciontool`**, o binário `scion` CLI, `tmux` e o usuário non-root **`scion` (`UID 1000`)**. Detalhe crucial: o Dockerfile termina intencionalmente em **`USER root` (`FINAL_USER=root`)** para que `sciontool init` possa inicializar rede/UID como PID 1 e então **dropar privilégios para `scion`** antes de rodar o agente!
3. **Imagens de Harness (`harnesses/<nome>/Dockerfile` → `ghcr.io/homebrew-scion/scion-<harness>:v0.4.0-preview.5`):** herdam `scion-base` e instalam o CLI de cada agente + o provisioner (`provision.py`) + o mapa de hooks (`dialect.yaml`):
   - **Default upstream:** `scion-claude` e `scion-gemini`.
   - **Bundles opt-in upstream:** `scion-antigravity`, `scion-codex`, `scion-opencode`, `scion-pi`, `scion-copilot` (além das imagens auxiliares `scion-hub` e `scion-omni`).
4. **O que o `gcp-fde-factories` acrescenta em cima:** `stage-release-kit.sh` puxa a imagem oficial (`ghcr.io/homebrew-scion/scion-antigravity:v0.4.0-preview.5` e, quando habilitado, `scion-claude`), instala `uv`, `gh`, `git-lfs`, configura `core.hooksPath=/dev/null` e `HUSKY=0`, copia `/opt/gcp-fde/` + SDK do pack, preserva `FINAL_USER=root` para `sciontool init` e salva no Artifact Registry privado do Hub pinada por `@sha256:`.

### 7.2 Como o Agente `dev-pix` É Criado e Hidratado (Do `scion start` ao Turno 1)

Criar `dev-pix` acontece em **duas fases distintas** — primeiro o Runtime Broker monta o cenário no host, depois o `sciontool init` liga o container:

**Fase A — Hidratação pelo Runtime Broker (antes do container nascer):**
1. **Workspace Git:** clona `loja-pagamentos` no branch `scion/dev-pix` (em Hub remoto) ou abre um `git worktree` (local). Monta `/workspace/.scion` em somente leitura (`:ro`) e cobre `/workspace/.scion/agents/` com um `tmpfs` vazio.
2. **Home do Agente:** prepara `/home/scion/` copiando arquivos `home/` do Harness Config (na criação ou `scion reincarnate`) + `home/` do Template (`.gitconfig`, `.tmux.conf`, `.zshrc`, `.geminiignore`).
3. **Injeção de Skills:** grava todas as **Platform Skills nativas** elegíveis + skills do **Hub Skill Bank** (verificando SHA-256) + skills do Template diretamente na pasta de skills do harness (`/home/scion/.gemini/antigravity-cli/skills/` ou `/home/scion/.claude/skills/`).
4. **Brief & Instruções:** grava o prompt ou `--task-file` em **`/home/scion/.scion/task.md`** e combina as instruções base do Scion (`sciontool status`) com o `agents.md` e `system-prompt.md` do template `sw-developer`.
5. **Identidade & Ambiente:** injeta variáveis (`SCION_AGENT_NAME=dev-pix`, `SCION_HUB_ENDPOINT`, `SCION_MAX_TURNS`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_QUOTA_PROJECT`, `AGY_ADC_AUTH`), secrets com `injectionMode=always` e o **JWT de 10 h** do agente (restrito ao `--role baseline`).

**Fase B — Boot dentro do Container (`PID 1 = sciontool init`):**
1. **Milissegundos iniciais como `root`:** `sciontool init` inicia o **metadata interceptor** (para emitir tokens curtos da Service Account `factory-worker`), remapeia `SCION_HOST_UID`/`SCION_HOST_GID` em `/workspace` e `/home/scion`, abre o **conduit** (canal seguro com o Hub para `attach`, `look`, `keys` e `expose`) e liga o watchdog de *liveness*.
2. **Queda permanente de privilégio (`USER scion`, `UID 1000`):** antes de rodar qualquer código do repositório ou do LLM, `sciontool` faz `setuid/setgid` definitivo para `scion`. O agente **nunca** executa como `root`.
3. **Provisioner `provision.py` (roda em todo `scion start`):** configura o arquivo de settings do harness (`settings.json`), registrando os **hooks nativos do `sciontool`** (via `dialect.yaml`), a autenticação `vertex-ai` (zero API key) e a telemetria OTel.
4. **Sessão `tmux` + Harness CLI:** finalmente, sobe o `tmux` com o CLI (`antigravity` / `claude` / `gemini`) apontando para `/workspace` e entrega o system prompt + `task.md`.

### 7.3 O Que `dev-pix` Lê na Partida (Ordem Real de Dados e Diretórios)

No instante em que o modelo inicia o Turno 1 para implementar o webhook Pix, ele consome **seis camadas de contexto** em ordem:

| Ordem | O Que Lê (Caminho Real no Container) | Exemplo Concreto na `loja-pagamentos` |
| :--- | :--- | :--- |
| **1** | **Protocolo base do Scion** *(injetado pelo Broker)* | Regras obrigatórias de encerramento de turno (`sciontool status blocked / idle / task_completed / ask_user`). |
| **2** | **Template `sw-developer`** (`system-prompt.md` + `agents.md`) | *"Você é um dev backend; rode `pytest`, faça durability push e não altere `evals/`."* |
| **3** | **Brief da tarefa** (`/home/scion/.scion/task.md`, até 96 KiB) | *"Implemente `POST /webhooks/pix` validando HMAC-SHA256 e janela anti-replay de 5 min (ADR-001)."* |
| **4** | **Arquivos do repositório** (`/workspace/AGENTS.md`, `CLAUDE.md`, `.factory/factory.yaml`, código) | Comandos oficiais (`ruff check .`, `pytest -q`), invariantes da fábrica e código existente em `src/pix/`. |
| **5** | **Catálogo de Skills (descoberta progressiva)** (`~/.gemini/antigravity-cli/skills/*/SKILL.md`) | Lê primeiro só nome + descrição curta de cada skill e carrega o corpo inteiro sob demanda quando precisar. |
| **6** | **Estado durável & variáveis de ambiente** (`/scion-volumes/scratchpad/`, `env`) | Anotações de turnos anteriores (se retomado de `suspend`) + `GOOGLE_CLOUD_QUOTA_PROJECT`, `SCION_MAX_TURNS`. |

### 7.4 Quais Tools, Hooks e Skills São Inseridas Nativamente pelo Scion (e Como)

Mesmo antes de você adicionar uma única skill do `gcp-fde-factories`, todo container Scion já nasce equipado com **2 binários nativos, hooks automáticos e até 10 Platform Skills embutidas**:

#### A. Tools & Hooks Nativos Dentro do Container
- **`sciontool` (`/usr/local/bin/sciontool`):** o "sistema nervoso" do agente dentro do container:
  - `sciontool status <estado> "<motivo>"` — chamado pelo LLM no fim do turno para informar `blocked`, `idle`, `task_completed` ou `ask_user`.
  - **`sciontool hook`** — chamado **automaticamente pelo próprio harness** (via hooks gravados por `provision.py` no `settings.json`, sem depender da boa vontade do LLM!). É assim que o Hub detecta em tempo real quando `dev-pix` muda de `thinking` → `executing` → `waiting_for_input`, conta turnos/chamadas e dispara `LIMITS_EXCEEDED` (`exitCode=10`) se bater o teto.
  - `sciontool credential-helper` & `sciontool gh-wrapper` — fornecem autenticação Git/`gh` de forma segura sem gravar tokens em texto claro em `.git/config`.
  - `sciontool metadata` — intercepta pedidos de credencial GCP do SDK e pede tokens curtos de 1 h ao Hub.
  - `sciontool expose` & `sciontool doctor` — expõem portas HTTP locais pelo proxy do Hub e rodam autodiagnóstico de ambiente.
- **`scion` CLI (dentro do container):** permite ao agente falar com a API do Hub usando seu próprio JWT de 10 h — sempre limitado pelo `--role`: com `baseline`, `dev-pix` consegue usar `scion message`, `scion artifact` e `scion decisions`, mas recebe `403` se tentar `scion start` (reservado a `--role full`).

#### B. As 10 Platform Skills Nativas (`resources/platform_skills/` no Upstream `v0.4.0-preview.4`)
O binário do Scion carrega essas 10 skills embutidas (`embed.FS`). Na hora de subir `dev-pix`, o Broker filtra as condicionais e copia automaticamente as pastas para o diretório de skills do harness:

| Categoria | Platform Skill Nativa | Como / Quando Entra no Container | Exemplo de Uso por `dev-pix` (ou `sw-coordinator`) |
| :--- | :--- | :--- | :--- |
| **Git & Workspace** | `git-operations` | Sempre injetada | Evita `git reset` destrutivo e erros em shallow clones/rebases. |
| **Git & Workspace** | `git-sandbox` | Condicional (`inject_when: git_workspace`) | Ensina protocolo de branch/worktree isolado sem conflito. |
| **Comunicação** | `scion-messaging` | Sempre injetada | `dev-pix` usa `scion message @sw-coordinator` para avisar que o PR #42 subiu. |
| **Comunicação** | `scion-conversation` | Sempre injetada | Recupera histórico da thread após um `scion resume`. |
| **Comunicação** | `scion-cli-operations` | Sempre injetada | Lista comandos permitidos e proibidos dentro do sandbox containerizado. |
| **Orquestração** | `scion-agent-manage` | Sempre injetada *(ações respeitam `--role`)* | `sw-coordinator` (`--role full`) usa para spawnar `dev-pix` e destravar workers. |
| **Orquestração** | `scion-scheduler` | Sempre injetada | Agendar self-callbacks ou crons (`--type message` ou `--type exec`). |
| **Orquestração** | `team-creation` | Sempre injetada | Criar ou estender templates de times multi-agente. |
| **Docs & Preview** | `scion-artifacts` | Condicional (`experiment: hub.artifacts`) | `sw-architect` publica `ADR-001` (`scion://artifact/...`) para revisão Track Changes. |
| **Docs & Preview** | `scion-web-serving` | Sempre injetada | `dev-pix` roda `scion expose 8000` para o PO testar a Swagger UI da `loja-pagamentos`. |

:::tip
**Exemplo real de um turno de `dev-pix` juntando tudo:** o Broker hidrata `dev-pix` com a imagem `generic-antigravity-runtime@sha256` + `git-sandbox` + `scion-messaging` + `gcp-fde-guardrails` + `loja-pagamentos-repo-conventions`. Durante o código, o hook `sciontool hook` reporta `executing` a cada comando `pytest` (e conta chamadas de modelo no Hub), `sciontool credential-helper` autentica o `git push origin feat/42-pix-webhook` sem vazar token em disco, e ao terminar `dev-pix` executa `sciontool status task_completed "PR #42 pronto"` — disparando a notificação automática para `@sw-coordinator` na Web UI.
:::
