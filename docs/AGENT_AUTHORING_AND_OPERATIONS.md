# Guia Didático & Visual — Scion `v0.5.0` + Plataforma `gcp-fde-factories` (`v0.13.0`)

**Para quem é este guia:** FDEs, Arquitetos Google Cloud, Tech Leads e Engenheiros — **mesmo quem nunca ouviu falar de Scion**. Você começa entendendo o conceito em 3 minutos e avança gradualmente até arquitetura interna, segurança Zero-Key no GCP, onboarding via AI Coding Agent (`/grill-me`) e operação no Dia 2.

**Fio condutor único:** ao longo de todo o guia, usamos um exemplo fictício concreto — uma API Python/FastAPI chamada **`loja-pagamentos`** (que implementa webhooks de Pix) — para ilustrar cada comando, arquivo YAML, tela e decisão arquitetural.

> [!TIP]
> **Como navegar este guia:**
> - **Nunca usou Scion?** Leia em sequência a partir do **Capítulo 1** (Bloco I leva ~10 minutos).
> - **Quer ir direto configurar uma fábrica com seu AI Coding Agent?** Pule para o **[Capítulo 6](#capítulo-6--como-um-usuário-configura-e-opera-uma-fábrica-usando-um-ai-coding-agent)**.
> - **Quer comandos de provisionamento GCP do zero ao teardown?** Veja [HANDS_ON_WALKTHROUGH.md](HANDS_ON_WALKTHROUGH.md) e [PLATFORM_HUB_SETUP.md](PLATFORM_HUB_SETUP.md).
> - **Quer contratos formais e decisões arquiteturais?** Veja [INVARIANTS.md](INVARIANTS.md) (12 Invariantes ativos, `INV-01`–`INV-25`) e [docs/adr/](adr/README.md) (12 ADRs ativos, `ADR-001`–`ADR-026`).

### Mapa do Guia (Progressão 0 → 100)

- **Bloco I — Visão de Alto Nível & Linha do Tempo**
  1. [Capítulo 1 — O Que É o Scion (em 3 Minutos, Sem Jargão)](#capítulo-1--o-que-é-o-scion-em-3-minutos-sem-jargão)
  2. [Capítulo 2 — Como o `gcp-fde-factories` Complementa o Scion](#capítulo-2--como-o-gcp-fde-factories-complementa-o-scion)
  3. [Capítulo 3 — Linha do Tempo & Ciclo de Vida: Do Repositório Zero ao Primeiro PR](#capítulo-3--linha-do-tempo--ciclo-de-vida-do-repositório-zero-ao-primeiro-pr)
- **Bloco II — Mapa Rápido do Scion & Deltas da Plataforma**
  4. [Capítulo 4 — Mapa Rápido do Scion (Ponteiros Oficiais `v0.5.0`) & Deltas do `gcp-fde-factories`](#capítulo-4--mapa-rápido-do-scion-ponteiros-oficiais-v050--deltas-do-gcp-fde-factories)
- **Bloco III — Segurança, Identidade GCP e Isolamento em Profundidade**
  5. [Capítulo 5 — Modelo de Segurança: 4 Eixos Ortogonais, Zero-Key e Split-SA](#capítulo-5--modelo-de-segurança-4-eixos-ortogonais-zero-key-e-split-sa)
- **Bloco IV — Usando o `gcp-fde-factories` na Prática (Do AI Coding Agent ao Dia 2)**
  6. [Capítulo 6 — Como Um Usuário Configura e Opera Uma Fábrica Usando Um AI Coding Agent](#capítulo-6--como-um-usuário-configura-e-opera-uma-fábrica-usando-um-ai-coding-agent)
  7. [Capítulo 7 — Conceitos do `gcp-fde-factories` (Alto Nível → Detalhes & Dia 2)](#capítulo-7--conceitos-do-gcp-fde-factories-alto-nível--detalhes--dia-2)
- **Apêndice — Consulta Rápida**
  - [Apêndice A — Convenção dos 3 Prefixos, Glossário, Qualificação Live e Referências](#apêndice-a--convenção-dos-3-prefixos-glossário-qualificação-live-e-referências)

---

# Bloco I — Visão de Alto Nível & Linha do Tempo

## Capítulo 1 — O Que É o Scion (em 3 Minutos, Sem Jargão)

Quando você usa um agente de código no seu laptop (um chat no terminal ou IDE), você tem **um único assistente sentado na sua cadeira**: ele edita arquivos na sua pasta local, usa as **suas** credenciais pessoais e, se você pedir duas tarefas ao mesmo tempo, um agente atropela os arquivos do outro. Se você fechar o notebook, tudo para.

O **Scion** é uma plataforma open-source de orquestração que resolve exatamente isso. Em vez de 1 chat no seu laptop, pense no Scion como **um escritório remoto seguro para um time de engenheiros de IA**:

- Cada agente ganha **sua própria sala isolada** (um container Docker/Kubernetes) com **sua própria mesa de código** (um branch Git independente).
- Vários agentes trabalham **ao mesmo tempo** sem conflitar arquivos (ex.: `dev-pix` escrevendo o webhook, `rev-pix` revisando um PR e `sec-pr42` rodando auditoria de segurança).
- Cada agente recebe apenas as **credenciais mínimas** da sua função — nunca a sua credencial pessoal de administrador.
- Você acompanha, conversa, aprova decisões e revisa documentos pela **Web UI** ou pelo **CLI (`scion`)** sem precisar deixar seu laptop ligado.


### Os 4 Conceitos Básicos do Scion (Guarde Só Estes por Enquanto)

| Conceito | Analogia do Escritório | Exemplo na `loja-pagamentos` |
| :--- | :--- | :--- |
| **Hub** | A **recepção / coordenação** central | O servidor Scion rodando em uma VM privada no GCP. Guarda projetos, skills, mensagens, agendas e permissões. |
| **Projeto** | A **sala de um time** dentro do Hub | O projeto `loja-pagamentos`, com seu próprio `GITHUB_TOKEN`, Service Accounts, limites de custo e lista de agentes. |
| **Template** | A **descrição de cargo** de um papel | `sw-developer` (escreve código e testes), `sw-code-reviewer` (revisa PRs), `sw-coordinator` (coordena o time). |
| **Agente** | Um **profissional vivo** trabalhando em uma tarefa | `dev-pix` — um container criado a partir do template `sw-developer` trabalhando no branch `feat/42-pix-webhook`. |

> [!NOTE]
> O Scion é **agnóstico ao modelo e ao harness**: ele sabe rodar containers com Antigravity, Claude Code, Gemini CLI, OpenCode ou Codex usando os mesmos comandos `scion`.

---

## Capítulo 2 — Como o `gcp-fde-factories` Complementa o Scion

Se o **Scion** é o **motor e o escritório vazio**, o **`gcp-fde-factories`** é a **linha de montagem pronta para ambientes corporativos no Google Cloud**.

Instalar o Scion puro já te dá containers, Git isolado e comunicação entre agentes — mas você ainda teria de responder sozinho a dezenas de perguntas difíceis antes de rodar em um cliente real: *como subir o Hub sem IP público? Como impedir que um dev de IA mexa em produção ou vaze chaves JSON? Quais papéis criar e quais prompts funcionam bem juntos? Como evitar que o agente frauda os próprios testes? Como evitar gastos descontrolados de tokens?*

Veja lado a lado o que cada camada entrega:

| Necessidade | Scion Nativo (Upstream) | O Que o `gcp-fde-factories` Acrescenta |
| :--- | :--- | :--- |
| **Infraestrutura GCP** | Você provisiona rede, VM/GKE, IAP e IAM manualmente. | **Stages 01 & 02 (Terraform):** VPC privada sem IP público, IAP, Artifact Registry, Secret Manager, Custom Roles Zero-PII e Hub pronto. |
| **Time de Agentes & Prompts** | Você escreve seus templates e skills do zero. | **3 Packs prontos e offline (`generic`, `adk`, `gecx`):** times calibrados (`lean` 5 papéis de entrega + `kaizen-analyst` efêmero ou `full` 15–16 papéis) com revisão cega e segurança. |
| **Configuração de um Repo** | Você cria configs, secrets, skills e limites na mão. | **Onboarding guiado via AI Coding Agent (`/grill-me`):** escaneia o repo em `< 2 s`, entrevista PO + Engenharia, pede sign-off no resumo e gera `.factory/factory.yaml`. |
| **Segurança na Nuvem** | Suporta anexar Service Accounts via modo `assign`. | **Isolamento Split-SA Zero-PII:** quem escreve código não faz deploy; quem faz deploy não avalia; `DEV/HML/PRD` nunca entram no Hub. |
| **Qualidade & Anti-Falsificação** | Agentes abrem PRs normalmente. | **Verdict Gate no CI (WIF keyless) + Janitor:** o CI confere o resultado real no Sandbox amarrado ao `commit_sha` e destrói recursos `[CI]` temporários. |
| **Automação Dia 2** | Agentes aguardam comando manual ou schedule simples. | **External Delta Watcher** (acorda a fábrica por label `factory:ready` com 0 tokens de polling) + **`daily-kaizen`** fechado às `00:00 BRT`. |

---

## Capítulo 3 — Linha do Tempo & Ciclo de Vida: Do Repositório Zero ao Primeiro PR

Antes de entrar nos comandos, vale visualizar **a história completa no tempo** — desde o instante em que você tem um repositório até a fábrica entregar Pull Requests com segurança.


### Momento 0 — Ponto de Partida (Brownfield ou Greenfield)
Você tem um repositório Git no GitHub, GitLab ou Azure DevOps — pode ser um sistema existente com anos de código e regras em `AGENTS.md`/`CLAUDE.md` (*brownfield*, como nossa `loja-pagamentos`), ou um repositório novo (*greenfield*). O importante é: **a fábrica se adapta ao repositório**, sem sobrescrever arquivos legados.

### Momento 1 — Provisionar o Hub (Os 3 Cenários de Hub em Alto Nível)
No Scion `v0.5.0`, **todo comando passa por um Hub**. Você escolhe 1 entre 3 modos conforme a maturidade do projeto — e os mesmos comandos e templates funcionam nos três:

1. **Workstation (Local — 1 pessoa):** você roda `scion server start` no seu laptop (Docker/OrbStack + SQLite local). Ótimo para estudar o Scion ou testar um template em 5 minutos sem nuvem.
2. **Single-node Hosted (`lite-vm` — nosso padrão ágil):** 1 Shielded VM privada no GCP (sem IP público, acesso via IAP) + SQLite em disco. Apesar de simples e barata, **uma única VM hospeda várias fábricas ao mesmo tempo** (validada com 5 repositórios simultâneos em `HC-09`).
3. **HA Hosted (GKE upstream do Scion — escala corporativa):** múltiplas réplicas no GKE atrás de Load Balancer + Cloud SQL Postgres + Filestore NFS (usando diretamente o stack Helm/Terraform upstream do Scion referenciado em `deploy/README.md`). Indicado quando dezenas de times compartilham a mesma plataforma com exigência de alta disponibilidade.

### Momento 2 — Criar Projetos e Fábricas: Scion Nativo vs. Nosso Setup

É aqui que a separação **1 Hub → N Fábricas** brilha:

- **No Scion Nativo (manual):** para cada novo repositório, você entra na pasta, roda `scion init`, `scion hub link`, sobe manualmente templates (`scion templates sync`), publica skills (`scion skills publish`), cadastra segredos (`scion hub secret set`), registra Service Accounts (`scion service-accounts add`), monta `harness-config` e dispara agentes com `scion start`.
- **No `gcp-fde-factories` (automatizado em 2 fases):**
  - **Phase A — Plataforma (roda 1× por Hub):** o time de plataforma provisiona Stages 01 & 02 via Terraform e roda `bootstrap-hub-project.sh platform-init` uma única vez para travar governança global (`enforce` de IAM, `web.decisions`, `lifecycle.never_suspend` (com Artifacts ativo nativamente no `v0.5.0`) e telemetria GCP).
  - **Phase B — Fábrica (roda N×, uma vez por repositório):** você abre seu AI Coding Agent com `/grill-me`, aprova o **Blueprint Summary**, faz merge do PR com `.factory/factory.yaml` e roda `bootstrap-hub-project.sh apply`. Em 1 comando, o script cria/vincula o projeto no Hub (mesmo sem Docker local), trava limites por projeto, sincroniza skills/templates/SAs e sobe o agente líder (`@sw-coordinator`) em **standby** aguardando aprovação do PO.

### Momento 3 — Dia a Dia Operacional (Ciclo de Entrega & Kaizen)
1. **Gatilho:** o PO aprova a tarefa no Web Chat (ou aplica a label `factory:ready` em uma issue do GitHub para o Delta Watcher acordar a fábrica).
2. **Execução supervisionada:** o Coordinator delega implementação (`dev-pix`), revisão cega em modelo diferente (`rev-pix`), auditoria de segurança (`sec-pr42`) e validação no Sandbox.
3. **Fronteira humana:** o time **nunca faz auto-merge**. Ele para em um Pull Request com testes, evidência de verificação (*Verdict*) e aprovação humana obrigatória.
4. **Evolução contínua:** todo dia às `00:00 BRT`, o `daily-kaizen` coleta métricas com **0 tokens** e propõe melhorias cirúrgicas via PR.

---

# Bloco II — Mapa Rápido do Scion & Deltas do `gcp-fde-factories`

## Capítulo 4 — Mapa Rápido do Scion (Ponteiros Oficiais `v0.5.0`) & Deltas do `gcp-fde-factories`

Em vez de duplicar a documentação do **Google Cloud Scion `v0.5.0`**, este capítulo reúne os **ponteiros diretos para os guias oficiais do upstream** e documenta apenas os **deltas, travas e receitas próprias do `gcp-fde-factories`** (sempre ilustrados na nossa API **`loja-pagamentos`**).

### 4.1 Onde Aprender Cada Peça do Scion Oficial (e O Que Nossa Plataforma Muda)

| Tema no Scion | Guia Oficial (`GoogleCloudPlatform/scion` `v0.5.0`) | O Que Você Encontra Lá | O Que o `gcp-fde-factories` Acrescenta / Trava |
| :--- | :--- | :--- | :--- |
| **Arquitetura & Modos** | [Overview](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/overview.md) · [Choosing a Mode](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/choosing-a-mode.md) · [Core Concepts](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/concepts.md) | Separação Control Plane (Hub) vs. Runtime Broker + Containers (`tmux` + PID 1 `sciontool`), modos Workstation / Single-node / HA. | Usamos sempre **agentes containerizados** (nunca `--profile managed-agents`) para garantir Git isolado, toolchains pinados e `suspend`/`resume`; acesso privado via Cloud Run IAP Proxy ou túnel IAP SSH (zero IP público). |
| **Projeto vs. Repo, Workspaces & Escopos** | [Core Concepts](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/concepts.md) · [Workspaces](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/local/workspace.md) | `Worktree-per-agent` vs. `Clone-per-agent`, precedência `broker < hub < project < user < agent`, projeto de sistema `"Global"`. | Stage 03 casa projetos no Hub **estritamente por `.slug` exato** (nunca `gitRemote` solto), isola `1 Monorepo → N Projetos` via `.factory/<prefix>/factory.yaml` + `monorepo.agent_prefix`, preserva globais com `existing_hub: true` e **nunca** roda fábricas em `slug: global`. |
| **CLI, Templates & Skills** | [Coding Agent CLI](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/hosted/user/coding-agent-cli.md) · [Core Concepts](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/concepts.md) | `scion start/list/look/attach/message`, anatomia de templates (`system-prompt.md`, `agents.md`, `scion-agent.yaml`) e as 10 Platform Skills nativas. | Publicamos todas as skills **100% offline no Hub Skill Bank** com SHA-256 (`INV-01`), bloqueando skills federadas (`gh://`, `gcp-skill://`) em runtime; arquivos editáveis ficam em `.factory/` porque `.scion/` é montado somente leitura (`:ro`). |
| **Ciclo de Vida, Estados & Web UI** | [Agent Lifecycle](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/local/agent-lifecycle.md) | Web UI (`Ctrl+1` Console, `Ctrl+2` Chat, `Ctrl+3` Terminals), máquina `Phase × Activity`, `sciontool status`, `suspend` vs. `stop`, auto-suspend. | **Proibido `--dev-auth` em produção** (quebra o bridge Docker do modo GCP `assign`; Stage 02 usa `--hosted --host 0.0.0.0` + `http://scion-hub.internal:8080`). Coordinator sobe com `--never-suspend`, `daily-kaizen` (`00:00 BRT`, ativo por padrão) e Delta Watcher privado opcional (`factory:ready`). |
| **Mensagens, Decisions & Artifacts** | [Messaging & Decisions](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/hosted/user/messaging.md) · [Artifacts](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/hosted/user/artifacts.md) | DMs, Cross-Project Messaging (3 travas), `--decisions` clicáveis e `scion artifact publish` com Track Changes (CriticMarkup). | Em repos `native_github`, Coordinators e issue owners Depth-3 postam 1 kickoff estruturado + marcos limitados na Issue rastreada por padrão (`intake.post_issue_updates: true`, desabilitável via `false`, Regra 8), sempre encerrando com `<!-- scion-factory -->` na última linha para evitar loops de eco no Delta Watcher (`INV-19`). |
| **Permissões, RBAC & GCP Identity** | [Permissions & Roles](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/hosted/ha/permissions.md) | AK1 Kernel (*No-Escalation*), `--role baseline` vs. `full`, GCP SA Token Broker em modo `assign` com Policy Troubleshooter. | Stage 01 provisiona Custom Roles Zero-PII + matriz Split-SA (`INV-03`, `INV-04`, `INV-18`), nunca registra `sandbox_janitor` nem ambientes `DEV/HML/PRD` no Hub e restringe Delta Watcher à role `delta-watcher-messenger` (`agent.message` + `agent.read`). |
| **Harnesses & Imagens Customizadas** | [Custom Images](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/local/custom-images.md) | Cadeia `core-base` → `scion-base` (`USER root` para `sciontool init` dropar para `USER scion`) → `scion-<harness>`, `scion harness-config` e `image_registry`. | Empacotamos **Camada 2** (pack + `/opt/gcp-fde/` + `core.hooksPath=/dev/null` + `HUSKY=0`) e **Camada 3** opcional (`.factory/Dockerfile.customer*`) com linter estrito de 4 regras, build isolado em `sandbox_builder` e digest `@sha256:` (seção 4.4 abaixo). |

### 4.2 Kit de Sobrevivência CLI, `tmux` e 5 Pegadinhas Reais

```bash
# 1. Conectar ao Hub (apos abrir o tunel IAP SSH para 127.0.0.1:8080)
scion hub add fde-hub http://127.0.0.1:8080 && scion hub auth login --hub fde-hub
scion use --hub fde-hub && scion use loja-pagamentos

# 2. Acompanhar, espiar sem interromper e conversar com agentes
scion list                                      # Phase x Activity da fabrica
scion look dev-pix -n 40 --plain                # espia terminal sem interromper
scion message dev-pix "Inclua teste HTTP 422."  # mensagem assincrona (>5 KB: --body-file)

# 3. Entrar no terminal ao vivo (tmux) e gerenciar ciclo de vida
scion attach dev-pix                            # sair SEM matar: Ctrl-b d | scroll: Ctrl-b [
scion suspend dev-pix                           # pausa mantendo conversa (retoma com 'scion resume')
scion stop dev-pix                              # encerra sessao (proximo start abre conversa nova)
scion delete dev-pix --preserve-branch          # sem --preserve-branch, o branch local e apagado
```

> [!WARNING]
> **5 pegadinhas empíricas do Scion `v0.5.0` para nunca esquecer:**
> 1. **`image:` dentro de Template é ignorado:** Template define cargo/prompt; a imagem Docker sempre mora no **Harness Config** (e arquivos em `home/` do harness-config só copiam na criação ou `scion reincarnate`).
> 2. **Nunca use `--dev-auth` em Hub hospedado:** força bind em `127.0.0.1` e quebra a emissão de tokens GCP via bridge Docker.
> 3. **`.scion/` é somente leitura (`:ro`) e `.scion/agents/` é `tmpfs` vazio:** coloque toda configuração editável em `.factory/` e faça `git push` contínuo (*Durability Push*).
> 4. **Um container vivo pertence sempre a 1 Projeto:** compartilhe *moldes* (Templates/Skills globais) ou use Cross-Project Messaging — nunca clone vários repos no mesmo container.
> 5. **Inside `tmux` no Cloud Shell:** se `Ctrl-b` conflitar com um `tmux` externo, use a aba **Terminals (`Ctrl+3`)** direto na Web UI.

### 4.3 Roteamento Semântico Vertex AI & Premissa Cross-Vendor (`ADR-025`, `INV-24`)

Todos os harnesses usam Vertex AI via ADC (zero API key estática), com `GOOGLE_CLOUD_QUOTA_PROJECT=<inference_project_id>` (obrigatório em topologias de 3 projetos) e tiers semânticos (`small`, `medium`, `large`, `extra-large`) + `thinking_level` (`0–100`) — **zero IDs de modelo hardcoded** nos presets ou `.factory/factory.yaml`:

| `diversity_profile` | Padrão? | Quem Codifica (`developer`) | Quem Revisa (`code-reviewer` / `security-auditor`) | Pré-Requisito GCP |
| :--- | :--- | :--- | :--- | :--- |
| **`cross-vendor`** | **Recomendado** | `antigravity-vertex` · `extra-large` (`100`) | `claude-vertex` · `large` (`75`) | Aceite manual de Claude no Vertex Model Garden + `claude_model_garden_enabled: true` (checado a `$0` pelo `fde-factory doctor --mode pre-hub`) |
| **`cross-model`** | Alternativa 1P | `antigravity-vertex` · `extra-large` (`100`) | `antigravity-vertex` · `medium` (`100`, outra família Gemini) | Apenas Vertex AI Gemini 1P (`claude_model_garden_enabled: false`) |
| **`single-family`** | Lab / opt-out | `antigravity-vertex` · `extra-large` (`100`) | Mesma família (exige aviso obrigatório no PR) | Apenas Vertex AI Gemini 1P |

> [!IMPORTANT]
> **Gate fail-closed em 4 pontos (`ADR-025`):** variantes de esforço (`-high`, `-medium`) pertencem à **mesma família de modelo**. `factory_onboard.py validate`, o parser Stage 03, o renderer de harnesses e o resolvedor `python3 /opt/gcp-fde/factory_onboard.py routing --repo . --role <papel>` (chamado pelo Coordinator antes de cada `scion start`) rejeitam colisões de família/vendor e falham fechado se `claude-vertex` for usado com `claude_model_garden_enabled: false`.

### 4.4 Camadas de Container & Pipeline `.factory/Dockerfile.customer` (`ADR-001`, `ADR-019`)

O `gcp-fde-factories` organiza imagens imutáveis (`@sha256:`) em **3 camadas**:
1. **Camada 1 — Imagem Lean de CI (`<pack>-runtime@sha256`):** `python:3.12-slim-bookworm`, usada pelos Verdict Gates (`/opt/gcp-fde/ci_verdict_checks.py`) e Janitors no GitHub Actions.
2. **Camada 2 — Imagem de Harness do Pack (`<pack>-antigravity-runtime@sha256`):** construída por `stage-release-kit.sh` sobre a imagem oficial do Scion + `core-gcp-fde/images/base.Dockerfile` (`uv`, `gh`, `git-lfs`, `core.hooksPath=/dev/null`, `HUSKY=0`, `/opt/gcp-fde/`) + binários do pack (`packs/<pack>/toolchain-manifest.json`).
3. **Camada 3 — `.factory/Dockerfile.customer` (e opcional `.factory/Dockerfile.customer-tester`):** gerada **somente quando o repositório precisa de binários fora da Camada 2**, detectados em `< 2 s` (0 tokens) por `factory_onboard.py scan` (Dia 0) e `factory_onboard.py drift` (Dia 2):

| Balde do Scanner | Critério | O Que Acontece no `emit` |
| :--- | :--- | :--- |
| **`baked_binaries`** | Já incluído na Camada 2 (`python`, `uv`, `pytest`, `git`, `jq`, `curl`; no `adk`: `adk`, `agents-cli`, `a2a-sdk`). | Nada a fazer — nenhum `Dockerfile.customer` é criado. |
| **`missing_binaries`** | Ausente na Camada 2 e presente nas **13 receitas pinadas** (`poetry`, `ruff`, `mypy`, `node`, `npm`, `pnpm`, `eslint`, `playwright`, `playwright-node`, `playwright-cli`, `go`, `jdk`, `mvn`). | Gera `.factory/Dockerfile.customer` (`ARG BASE_IMAGE` + `FROM ${BASE_IMAGE}`) em ordem topológica (ex.: `pnpm` instala `node` antes; `node` é idempotente). |
| **`heavy_test_binaries`** | Ferramentas pesadas de QA/E2E (`playwright`, `playwright-node`, `playwright-cli`; no `adk`, também `jdk`/`mvn`). | Isola em `.factory/Dockerfile.customer-tester` (encadeado sobre a imagem core no Stage 03) atribuído apenas a `qa-tester` e `test-engineer` via `routing`. |
| **`unsupported_binaries`** | Fora das 13 receitas (ex.: `protoc`, `cargo`, `terraform`). | Registra `GAP-TOOLCHAIN-<BIN>` para receita manual + `toolchain.verify_binaries`. |

Exemplo válido sob o **linter fail-closed de 4 regras** (`scripts/lib/dockerfile_linter.py`):

```dockerfile
ARG BASE_IMAGE
FROM ${BASE_IMAGE}                                      # Regra 1: base @sha256 / ARG BASE_IMAGE
USER root                                               # Regra 2: zero curl|sh, zero secrets/COPY .env
RUN pip install --no-cache-dir ruff==0.9.9 mypy==1.15.0
USER scion                                              # Regra 3: retornar para USER scion literal
RUN ruff --version && mypy --version && sciontool --version  # Regra 4: smoke-check verify_binaries
```

No Stage 03 `apply`, o pipeline protege o Hub em **6 etapas automáticas**: (1) contexto limpo via `git archive origin/<base_branch>`; (2) linter estrito de 4 regras; (3) build isolado no Artifact Registry do **Sandbox** sob `sandbox_builder` SA (em topologias 2-projetos sem Sandbox exige `--allow-hub-customer-image-build`); (4) verificação offline (`--network=none`) como `USER scion`; (5) wrapper *metadata-only* `USER root` (zero `RUN`) para `sciontool init` remapear UID/GID e dropar para `scion`; (6) pin `@sha256:` em harness-config exclusivo da fábrica (`<pack>-<slug>-<hash6>-antigravity-vertex`), evitando colisões em Hubs compartilhados.

---

# Bloco III — Segurança, Identidade GCP e Isolamento em Profundidade

## Capítulo 5 — Modelo de Segurança: 4 Eixos Ortogonais, Zero-Key e Split-SA

Dar permissão de administrador a um agente de IA é um risco clássico: se uma issue maliciosa ou um arquivo do repositório injetar instruções (*prompt injection*), o agente poderia criar recursos caros, exfiltrar segredos ou mexer em produção.

O Scion + `gcp-fde-factories` neutralizam esse risco combinando **quatro fronteiras independentes** — chamadas de **Os 4 Eixos Ortogonais** — mais a segregação de Service Accounts no GCP (**Split-SA**).

![Landing Zone GCP, 4 Eixos Ortogonais e Isolamento Split-SA Zero-PII](assets/gcp_landing_zone_and_split_sa.png)

### 5.1 Os 4 Eixos Ortogonais na Prática (`loja-pagamentos`)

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

### 5.2 AK1 Kernel, Regra *No-Escalation* e 2 Pegadinhas Reais do `v0.4.0+`

- **Fórmula *No-Escalation*:** um agente pai nunca pode criar um filho com mais poder do que ele mesmo (`min(--role, role_do_pai, scion.io/max-agent-role)`). Tentativas de escalação retornam `HTTP 403`.
- **Posse Humana (*Provenance Claims*):** o JWT grava `creator_user_id`. Sempre inicie o Coordinator raiz com um **usuário do cliente** (nunca um consultor temporário), pois se o criador perder acesso ao projeto, o Scion restringe os agentes daquela sub-árvore.
- **Pegadinha #1 (`default_agent_role`):** é read-only via API `scion hub settings set`. Nosso Stage 02 já grava `default_agent_role: "baseline"` e `default_gcp_identity_mode: "block"` direto no `settings.yaml` da VM (`INV-01`).
- **Pegadinha #2 (`gcp_iam_deny_unknown_policy`):** em clientes sem `roles/iam.denyReviewer` na org, usamos `fail-open` mantendo `gcp_iam_check_mode: enforce` (assim o Policy Troubleshooter valida os *Allows* sem falso bloqueio). Se a org conceder `denyReviewer` e você quiser `fail-closed`, ajuste tanto a var Terraform no Stage 02 quanto `export GCP_IAM_DENY_UNKNOWN_POLICY=fail-closed` no Stage 03.

### 5.3 Fluxo Zero-Key (`assign`) e Matriz Split-SA no GCP

Quando `dev-pix` chama a API do Vertex AI dentro do container:
1. O SDK pede um token ao endpoint de metadados local (interceptado pelo Scion).
2. O **Scion Hub** verifica o JWT do agente e consulta o **GCP Policy Troubleshooter** (`gcp_iam_check_mode=enforce`).
3. Confirmada a política, o Hub chama a **IAM Service Account Credentials API** (`serviceAccountTokenCreator`) e devolve um **token OAuth curto (1 h)** para a SA atribuída — nenhuma chave JSON jamais toca o disco ou a imagem Docker.

**Segregação completa das SAs no Stage 01 (`deploy/01-landing-zone`):**
- **Inferência (`inference_project_id`):** `coordinator` (predict + `actAs` estrito nas SAs filhas) e `worker` (somente custom role `vertexInferencePredict` — recebe `403` até para criar ReasoningEngine!).
- **Sandbox (`sandbox_project_id`, quando ativo):** `sandbox_builder` (única que constrói `Dockerfile.customer` no AR do Sandbox, isolando o Hub!), `sandbox_deployer` (escrita efêmera `[CI]`), `sandbox_evaluator` (execução read-only) e **`sandbox_janitor`** (**nunca registrada no Hub** — roda apenas via GitHub Actions WIF keyless em `if: always()` para varrer recursos `[CI]`).
- **External Delta Watcher (`hub_project_id`, opcional):** Cloud Run v2 Job portável (`deploy/modules/delta-watcher`, Lite VM + HA GKE) + Cloud Scheduler (usando `roles/iam.serviceAccountTokenCreator` sobre a SA `delta_watcher` para chamar `:run` via OAuth) com a role customizada `delta-watcher-messenger` no Hub contendo apenas 2 permissões (`agent.message`, `agent.read`).
- **Acesso Web HTTPS & Automação Headless sob IAP (`enable_iap_proxy = true`, opcional):** expõe o Hub privado via Cloud Run Direct IAP (zero `allUsers`) e provisiona `<name_prefix>-hub-admin@` com **zero roles de projeto**, `roles/iap.httpsResourceAccessor` no proxy, `server.hub.admin_emails` no Hub (somente admissão no Scion `v0.5.0`, exigindo `scion admin promote` uma vez na VM após o primeiro `GET /api/v1/auth/me`) e `roles/iam.serviceAccountUser` restrito às SAs atribuíveis (`hub_admin_act_as`), permitindo rodar Stage 03 e `fde-factory doctor` sem túnel SSH via `--auth-mode iap-sa` ([PLATFORM_HUB_SETUP.md](PLATFORM_HUB_SETUP.md), [UPGRADE_AND_MAINTENANCE.md §10.2](UPGRADE_AND_MAINTENANCE.md#102-preflight-hub_admin-sa-admission-vs-promotion-and-opt-out), [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md §5](CUSTOMER_LANDING_ZONE_REQUIREMENTS.md#5-rede-acesso-entrega-de-imagens-github-e-modelos-vertex-ai)).
- **Barreira absoluta (`INV-03`, `INV-04`):** ambientes **`DEV`, `HML` e `PRD` nunca entram no Hub**. Promoções acontecem somente no pipeline de CI/CD após PR aprovado por humano e pelo gate configurado (`git_flow.ci_gate` usa `l1-only` zero-WIF por padrão. O `verdict-gate` opcional executa verificações L1/L2 diretamente no CI sem exigir `.factory/verdicts/pr-N.json` commitado pelo agente).

---

# Bloco IV — Usando o `gcp-fde-factories` na Prática

## Capítulo 6 — Como Um Usuário Configura e Opera Uma Fábrica Usando Um AI Coding Agent

Você **não** precisa decorar o schema de `.factory/factory.yaml` nem montar arquivos de onboarding na mão. O fluxo oficial da plataforma foi desenhado para você operar **junto com o seu AI Coding Agent favorito** (Antigravity, Gemini CLI, Claude Code ou Cursor) usando a skill [core-gcp-fde/skills/factory-onboard/SKILL.md](../core-gcp-fde/skills/factory-onboard/SKILL.md).

![Jornada Completa com AI Coding Agent + /grill-me + Blueprint Summary](assets/06_ai_coding_agent_onboarding_flow.png)

### 6.1 Pré-Requisitos em 30 Segundos
1. Clone `gcp-fde-factories` e o repositório do cliente (ex.: `~/loja-pagamentos`) na sua máquina.
2. Abra seu **AI Coding Agent** com acesso a ambos os diretórios (ou instale a skill `core-gcp-fde/skills/factory-onboard/SKILL.md` no agente).
3. Envie um prompt direto como:
   > *"Siga a skill `core-gcp-fde/skills/factory-onboard/SKILL.md` deste repositório para configurar uma fábrica autônoma para o repositório `~/loja-pagamentos`."*

### 6.2 Passo a Passo de Uma Sessão Real (Exemplo `loja-pagamentos`)

#### Passo 1 — Scan `< 2 s` & Brownfield Sanity Check (0 Tokens, Sem `jsonschema`)
O agente cria um diretório temporário privado (`mktemp -d`) e roda o scanner determinístico:

```bash
DRAFT_DIR="$(mktemp -d)" && DRAFT="${DRAFT_DIR}/factory-draft.yaml"
python3 core-gcp-fde/scripts/factory_onboard.py scan \
  --repo ~/loja-pagamentos --pack generic --roster-preset lean --emit-draft "$DRAFT"
python3 core-gcp-fde/scripts/factory_onboard.py scan \
  --repo ~/loja-pagamentos --pack generic --summary
```

Antes de fazer qualquer pergunta, o agente lê os workflows de CI detectados e te mostra a tabela **Brownfield Discovery Sanity Check** (ou **Greenfield Target Check** quando `is_greenfield: true`, com `GAP-W0-SCAFFOLD` em vez de ruído brownfield). Se alguma inferência estiver errada, você corrige ali mesmo.

#### Passo 2 — Entrevista `/grill-me` Enxuta (2 Blocos · 8 Perguntas)
O agente nunca re-pergunta o que já descobriu no CI. Ele conduz 2 blocos curtos:
- **Bloco 1 (Product Owner — 4 perguntas):**
  1. Missão em 1 frase + pelo menos 1 não-objetivo explícito + escopo (repo inteiro ou subpasta de monorepo).
  2. Tamanho do time: **`lean` (padrão: 5 papéis de entrega + `kaizen-analyst` diário efêmero a custo ocioso zero, desabilitável via `kaizen.enabled: false`)** ou `full` (15–16 papéis, mais completo e mais caro).
  3. Invariantes que nenhum PR pode quebrar + 1–3 tarefas iniciais da Wave-1.
  4. Autonomia (`supervised`: Depth-1 executa direto e Depth-3 pausa em `web.decisions` aguardando aprovação humana; `standard`: `factory:ready` e chat despacham Depth-1 e Depth-3 direto; standby Dia 0 e merge humano seguem ativos em ambos), `reviewer_replicas` (defina `2` quando `intake.max_concurrent_issues >= 4`, e remova o campo legado `roster.max_wip` retirado na `v0.13.0`), quotas opcionais de agentes por projeto (`limits.max_agents_per_project` e `limits.max_never_suspend_agents_per_project`), comentários estruturados em GitHub Issues (`intake.post_issue_updates: true` por padrão em `native_github`, `false` em `best_effort`, desabilitável via `false`) e se quer ligar o External Delta Watcher (`factory:ready`, teto 1–20 com padrão 4, `veto_labels` padrão `type:epic`/`owner:human`/`epic`/`type/epic`/`kind/epic`. Para múltiplas fábricas no mesmo Hub use `var.delta_watchers` no Stage 02 com cursores isolados e `intake.scope_label` ASCII distinto e não vazio quando 2+ fábricas compartilham o mesmo repositório).
- **Bloco 2 (Engenharia — 4 perguntas já pré-preenchidas):**
  5. Confirmação dos comandos (`build`, `lint`, `test`, `e2e`) e pontos cegos do Sandbox (ex.: ERP interno atrás de VPN).
  6. Ferramentas extras → precisa de `.factory/Dockerfile.customer`?
  7. Fronteira de nuvem (`sandbox-direct` vs. `ci-only`), `deploy_target`, **modelos + `thinking_level` por papel** e **travas de custo** (`default_max_duration`, `default_max_turns`, `default_max_model_calls`).
  8. Skills do pack ativas/excluídas, convenções absorvidas de `AGENTS.md`/`CLAUDE.md` legados e revisão de hazards (`path@sha256`).

#### Passo 3 — HARD GATE: Blueprint Summary & Loop de Ajuste Livre
Antes de escrever **um único byte** no repositório cliente, o agente é obrigado a parar e rodar:

```bash
python3 core-gcp-fde/scripts/factory_onboard.py summary --profile "$DRAFT" --repo ~/loja-pagamentos
```

Você recebe uma tela única consolidada com **todas as decisões** (fatos do repo, tabela de papéis × harness × modelo × thinking, limites de custo, skills ativas/excluídas, resumo de **GCP Landing Zone & Access Delta**, arquivos a emitir e **Seção 7 read-only** com os defaults de plataforma do Scion). Para gerar o pedido completo ao time de Plataforma/SecOps e validar os projetos alvo antes do `apply`, rode também `fde-factory doctor --mode pre-hub` (ou `--mode delta` em Hub compartilhado) e `fde-factory prereqs --profile "$DRAFT" --out-dir ./prereqs`.

> **Exemplo do loop interativo na prática:**
> - **Você:** *"Gostei, mas muda o `developer` para modelo `medium` com thinking `30`, baixa `max_turns` para `25` e exclui a skill `gcp-kaizen-light`."*
> - **Agente:** atualiza `"$DRAFT"`, roda `factory_onboard.py summary` novamente e mostra a tabela atualizada (incluindo eventuais edições Day-2 preservadas de um `factory.yaml` já existente — use `--replace-existing` se quiser resetar para os defaults do draft).
> - **Você:** *"Aprovado (`confirmed_by: Ana Silva`). Pode emitir!"*

#### Passo 4 — Preview (`--dry-run`), Emit (`--pr`) e Gate Unificado (`validate`)
```bash
# 1. Preview seguro (0 escritas):
python3 core-gcp-fde/scripts/factory_onboard.py emit --repo ~/loja-pagamentos --profile "$DRAFT" --dry-run

# 2. Emitir e abrir PR (passe --pack-image <DIGEST> apenas se houver missing_binaries/heavy_test_binaries):
python3 core-gcp-fde/scripts/factory_onboard.py emit --repo ~/loja-pagamentos --profile "$DRAFT" --pr

# 3. Validar tudo fail-closed (schema, confirmed_by, bloco AGENTS.md <= 2 KB, links, colisoes, Dockerfile):
python3 core-gcp-fde/scripts/factory_onboard.py validate --repo ~/loja-pagamentos
```

Nenhum arquivo legado da `loja-pagamentos` é destruído: o `AGENTS.md` existente recebe apenas um bloco cirúrgico (`<= 2 KB` por fábrica, com aviso se o total exceder `6 KB`) entre marcadores `<!-- gcp-fde-factory:start/end -->`, o `CLAUDE.md` ganha bridge `@AGENTS.md`, e todas as configurações da fábrica vivem consolidadas em **um único `.factory/factory.yaml`**.

#### Passo 5 — Merge do PR → Stage 03 `apply` → Operar a Fábrica
Depois que o PR de onboarding é mergeado em `origin/main`, execute o Stage 03 (`platform-init` 1× por Hub + `apply` 1× por fábrica) conforme o runbook único em [HANDS_ON_WALKTHROUGH.md §Etapa F](HANDS_ON_WALKTHROUGH.md#etapa-f--reconciliar-o-scion-hub-no-stage-03-bootstrap-hub-projectsh) (ou [PLATFORM_HUB_SETUP.md](PLATFORM_HUB_SETUP.md) para uso headless `--auth-mode iap-sa`).

Pronto! O `@sw-coordinator` sobe em **standby** (`blocked` aguardando o PO), envia o resumo de prontidão no Web Chat e não abre nenhum PR até você responder `"Aprovado, pode iniciar a Wave-1"` (ou etiquetar uma issue com `factory:ready` quando o Delta Watcher estiver ativo).

#### Bônus — Operando o Scion Hub via AI Coding Agent Local (`SCION_HUB_TOKEN`)
Se quiser que seu AI Coding Agent local inspecione agentes ou envie mensagens ao Hub com segurança, crie um token escopado **sem `agent:delete`**:

```bash
scion hub token create \
  --project loja-pagamentos --name "local-coding-agent" \
  --scopes project:read,project:list,agent:list,agent:read,agent:create,agent:message,skill:read,skill:list,template:read,template:list,harness_config:read,harness_config:list \
  --expires 30d
```

Exporte `SCION_HUB_TOKEN` sem gravar no histórico do shell (`set +o history; export SCION_HUB_TOKEN=...; set -o history`) e use `--format json` nos comandos `scion`.

---

## Capítulo 7 — Conceitos do `gcp-fde-factories` (Alto Nível → Detalhes & Dia 2)

Agora que você domina o Scion e o fluxo com AI Coding Agent, aqui está o mapa estrutural completo do que existe dentro deste repositório — começando do alto nível e descendo até a operação do Dia 2.


### 7.1 Visão de Alto Nível: 4 Camadas, 3 Packs e Topologias GCP

**Arquitetura em 4 Camadas (sem forkar upstream):**
- **L0 — Upstream Vendored (`vendor/`):** templates SEP (`scion-frontiers/agent-team@421b5ca7`), skills de execução TDD/Debugging/Security (`addyosmani/agent-skills`, MIT, sincronizadas por `fde-factory bump`) e scaffold ADK (`agents-cli v1.19.0`) pinados por commit SHA em `compat.yaml` e `skills.lock`. O protocolo de Mini-Spec headless (5 linhas no topo do PR e do log de evidência) vive diretamente em `core-gcp-fde/templates/{developer,coordinator}/delta.md`.
- **L1 — Core Compartilhado (`core-gcp-fde/`):** skills de governança (`gcp-fde-guardrails`, `gcp-sandbox-contract`, `factory-onboard`), CLI `factory_onboard.py` e motor Kaizen.
- **L2 — Packs de Domínio (`packs/*`):** 3 packs prontos que compilam via `./build.sh --release-kit` em **Release Kits 100% offline** (zero download em tempo de execução no cliente):

| Dimensão | `packs/generic` (`sw-*`) | `packs/adk` (`adk-*`) | `packs/gecx` (`gecx-*`) |
| :--- | :--- | :--- | :--- |
| **Alvo Principal** | Qualquer software (Python, Go, TS, Java, Rust, monorepo) | Agentes ADK `2.16` (`agents-cli` `app/`) + Agent Engine / Cloud Run / GE App | CX Agent Studio (CES texto + áudio `BidiRunSession`) |
| **Templates (`lean` / `full`)** | 5 (`lean`) até **15** (`sw-*`) | 5 (`lean`) até **16** (`adk-*`) | 5 (`lean`) até **16** (`gecx-*`) |
| **Hub Skill Bank** | **14** skills (4 projeto + 10 por papel) | **22** skills (5 projeto + 17 por papel) | **15** skills (5 projeto + 10 por papel) |
| **Verdict Gate & Janitor** | `generic_sandbox_gate.py --base-ref` + Cloud Run Janitor | `adk_sandbox_gate.py` + `ge_export.py` + Janitor | `gecx-eval-runner.sh` + CES `evaluationRuns` + Janitor |

- **L3 — Overlay do Repo Cliente (`.factory/`):** tudo que é específico do repositório (`factory.yaml`, `AGENTS.md`, `skills/<slug>-repo-conventions/`, e `Dockerfile.customer` se necessário).

**Topologias GCP (mesmo Terraform Stage 01 — escolha conforme o contexto):**

| Topologia | Configuração Terraform | Quando Escolher |
| :--- | :--- | :--- |
| **3 Projetos** *(Produção)* | `hub != inf != sbx` (`enable_sandbox_project = true`) | Isolamento máximo de Control Plane, cotas/budget Vertex AI e Sandbox descartável. |
| **2 Projetos** *(Piloto Ágil)* | `hub == inf` + `sbx` separado | Menos projetos mantendo o Sandbox isolado. |
| **2 ou 1 Projeto Sem Sandbox** | `enable_sandbox_project = false` | Bibliotecas/CLIs (`mode: ci-only`, `deploy_target: none`) — provisiona 6 SAs base. *(Nota: GitHub WIF no Stage 01 exige `enable_sandbox_project = true`.)* |
| **1 Projeto Com Sandbox** | `hub == inf == sbx` | Laboratório rápido ou orgs sob `disableCrossProjectServiceAccountUsage`. |

> [!NOTE]
> **FinOps Nativo do Scion & Custo Estimado (`ADR-026`, `INV-25`):** o **freio real-time em tokens** combina os limites por agente (`default_max_turns`, `default_max_model_calls`, `default_max_duration` — encerrando com `exitCode=10`) com os **Token Budgets nativos por projeto** (`limits.token_budgets`: `llm_tokens_per_project_day` e `llm_tokens_per_project_month`, ação `pause_new` / `suspend_and_pause` / `notify_only`, reset automático às `00:00 UTC` / **`21:00 BRT`** do dia anterior e desbloqueio emergencial via `:override`). Todos os valores em USD são **estimativas por preço público de lista da Vertex AI** (`core-gcp-fde/data/model-pricing.yaml`) — nunca fatura do Cloud Billing.

### 7.2 Como o Time Trabalha em Uma Entrega (Exemplo de Fluxo SEP Supervisionado)

No preset **`lean` (5 papéis de entrega + `kaizen-analyst` diário efêmero a custo ocioso zero)**, o `coordinator` coordena diretamente `developer`, `code-reviewer`, `security-auditor` e `test-engineer` (mais `deployer`/`eval-tester` se houver Sandbox). No preset **`full` (15–16 papéis)**, entram também `investigator`, `architect` e `eng-manager` para demandas grandes (*Depth-3*):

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
- **`packs/adk` (`ADR-014`, `ADR-005`):** `adk-verdict-gate.yml` separa `l1-ci` (zero WIF: `pytest` e contrato `Dockerfile` `USER appuser` / `uvicorn app.fast_api_app:app`) de `l2-adk-eval` (executa `agents-cli eval run` direto no CI sob `<prefix>-eval@`, com fallback Day-2 para `adk eval` legado); tanto Vertex AI Agent Engine (`ReasoningEngine`) quanto Gemini Enterprise (`ge_manifest.json` / `ge_export.py`) são 100% opcionais, com limpeza de recursos efêmeros (`[CI]` / `factory_ci=true`) no `always()`.
- **`packs/gecx`:** suporta CX Agent Studio (texto e áudio `BidiRunSession`), separa `gecx-deployer` (push `[CI]`) de `gecx-eval-tester` (execução de `evaluationRuns`) e sinaliza dependências externas (ex.: CCaaS) como `not-verifiable-in-sandbox`.

#### Convenção Recomendada: Ancoragem de Work-Item & Etiquetagem de Workers (`ADR-026`)

Para saber exatamente **quantas chamadas de modelo, quantos tokens e qual o custo estimado (por fase: build, review, rework, eval/deploy)** de cada entrega — sem gastar 1 token extra de LLM raspando transcrições — toda tarefa de código segue a convenção recomendada de ancoragem de *work-item* (`ADR-026`) na `loja-pagamentos`:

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
  --harness-config sw-antigravity-vertex --model medium --thinking-level 100 \
  --label work_item=issue-42 --label work_phase=review --label pr_number=17

# 3. Se houver rodada de retrabalho apos review, cria worker fresco (labels de spawn sao imutaveis!)
scion start i42-rework-1 -t sw-developer --role baseline \
  --harness-config sw-antigravity-vertex --model extra-large --thinking-level 100 \
  --label work_item=issue-42 --label work_phase=rework --label pr_number=17
```

> **Por que criar `i42-rework-1` em vez de reutilizar `i42-dev`?** Labels de agente no Scion `v0.4.0+` são fixadas no `scion start`. Criar um worker novo para a rodada de retrabalho separa com precisão cirúrgica o custo de `build` vs. `rework` (`rework_ratio` / `rework_call_ratio`). E o Stage 03 `platform-init` configura `server.hub.soft_delete_retention=168h` (7 dias) para que `scion list --deleted` preserve essas labels mesmo depois que `i42-dev` ou `i42-rev-1` forem encerrados.

#### Spec-Driven Development Opcional (`sdd.mode: lite`, `ADR-019`)

O campo opcional `sdd` em `.factory/[<prefix>/]factory.yaml` funciona de forma **ortogonal** ao `roster.preset` (`lean` ou `full`) em qualquer pack (`generic`, `adk`, `gecx`), sem adicionar `delta_rules` nos templates nem Node.js na imagem base:

- **`mode: none` (padrão, omitido do `factory.yaml`):** mantém o comportamento atual (protocolo de `## Mini-Spec` de 5 linhas apenas por instrução nos templates) e preserva compatibilidade com Release Kits anteriores.
- **`mode: lite` (recomendado em repositórios greenfield):** adiciona 1 linha de ponteiro no bloco do `AGENTS.md`, gera a seção `Spec-Driven Development` em `skills/<slug>-repo-conventions/SKILL.md` (precedência de contratos, divisão de papéis conforme o roster efetivo e gramática canônica), registra specs detectadas (`specs/`, `openspec/specs`, `.specify/memory/constitution.md`, ignorando `openspec/changes/`) em `knowledge_sources`, coordena `.github/PULL_REQUEST_TEMPLATE.md` com `git_flow.github_preset` (união entre fábricas irmãs de monorepo, preservando templates customizados) e, em `native_github` com GitHub Actions, emite `.github/workflows/factory-sdd-gate.yml` (`require-mini-spec`, `permissions: {}`, sem `paths:`).
- **Atenção operacional:** `require-mini-spec` valida apenas **presença estrutural** (o `code-reviewer` Estágio 1 valida qualidade semântica) e é **informativo** até ser adicionado a um GitHub Ruleset junto com `CODEOWNERS` ou `verdict-gate`. O workflow não dispara em filas de merge (`merge_group`), e é necessário **atualizar o Release Kit** antes de rodar `bootstrap-hub-project.sh overlay-sync` em repositórios que ativem `sdd`.
- **Receita manual com OpenSpec (integração nativa adiada):** a integração automática de `@fission-ai/openspec` (`sdd.mode: openspec`) está adiada até validação com o binário real em ambiente sem bloqueio de registry. Times que precisarem de árvore de deltas desde já podem inicializar `openspec/` manualmente com Node `>= 22.20.0`, `OPENSPEC_TELEMETRY=0`, `DO_NOT_TRACK=1` e lockfile pinado em `.factory/Dockerfile.customer` (o scanner em `sdd.mode: lite` detecta e preserva `openspec/specs/` automaticamente).

#### Comentários Estruturados em Issues do GitHub (Padrão Ativo — Regra 8, `INV-19`)

Por padrão em repositórios `native_github` (`intake.post_issue_updates: true` em `.factory/factory.yaml`, independente de o External Delta Watcher estar ligado), Coordinators e *issue owners* Depth-3 publicam atualizações concisas direto na Issue `#N` via `gh issue comment <N>` para que POs e Tech Leads acompanhem a entrega pelo próprio GitHub sem ruído turno a turno:

- **Comentário de Kickoff (exatamente 1 por Issue `#N`, idempotente):** antes de postar, o agente consulta `gh issue view <N> --json comments` e pula se já existir um comentário com `### Factory Kickoff — Issue #<N>` e `<!-- scion-factory -->` (evitando duplicatas em `scion resume` ou re-wakes). Em tarefas Depth-3, somente o *issue owner* delegado posta o Kickoff após o despacho (o Coordinator raiz posta apenas o marco de bloqueio se `autonomy: supervised` aguardar `web.decisions`). O conteúdo traz dimensionamento SEP + dono da issue, plano de 3–5 bullets com specs/ADRs, time despachado com harnesses e tiers de `factory_onboard.py routing` (`ADR-025` — em repositórios públicos, omite nomes de harness/modelos e lista apenas os papéis) e comandos de verificação (`lint`, `test`, `build`, `e2e`).
- **Marcos Limitados (no máximo 1 comentário por transição principal):** **(1) PR Aberto** (link para `PR #<M>`, resumo curto e status da verificação), **(2) Veredito de Revisão / Segurança** (`APPROVE` independente citando o revisor cross-vendor/cross-model, ou resumo curto de retrabalho) e **(3) Bloqueado / Decisão Humana Necessária** (descrição objetiva + ponteiro para o prompt `web.decisions` ou pergunta direta ao PO).
- **Anti-Eco e Higiene de Labels (`INV-19`):** todo comentário gerado pela fábrica inclui `<!-- scion-factory -->` em sua própria linha (na linha final nos templates da Regra 8) para que `scripts/delta-watcher/intake_filter.py` o ignore a **0 tokens de LLM**, mesmo compartilhando um PAT humano (com tolerância NFKC a variações de espaço, maiúsculas e escape HTML). A fábrica nunca cria labels de status fora do SEP (`status:in-progress`, `status:in-review`) nem aplica `factory:ready` em Issues auto-criadas.
- **Opt-out & Degradação Graciosa:** o Coordinator relê `intake.post_issue_updates` diretamente de `.factory/[<prefix>/]factory.yaml` antes de postar (o brief inicial apenas referencia o arquivo), portanto definir `intake.post_issue_updates: false` no `factory.yaml` desliga as postagens imediatamente sem precisar regerar o brief. A publicação também é ignorada silenciosamente em hosts `best_effort` (onde o padrão já nasce `false`), em consultas puras de Q&A/status sem Issue `#N`, ou quando o escopo do token negar `gh issue comment`.

```markdown
### Factory Kickoff — Issue #42

- **Sizing & Owner:** Depth-1 (Small) · `sw-coordinator`
- **Plan:**
  - Validar assinatura HMAC-SHA256 no endpoint `/webhooks/pix` (ADR-002)
  - Adicionar testes Prove-It para payload válido, inválido e replay
  - Atualizar OpenAPI e validar gate offline antes de abrir o PR
- **Team & Routing:** `i42-dev` (`antigravity-vertex` / `extra-large`), `i42-rev-1` (`claude-vertex` / `large`)
- **Verification:** `ruff check .`, `pytest -q`, `python3 -m build`

<!-- scion-factory -->
```

### 7.3 Motor Kaizen Closed-Loop na Prática (Exemplo Completo na `loja-pagamentos`)

Fábricas de software degradam se falhas repetidas de CI, retrabalho de revisão e erros de ferramenta não forem eliminados na raiz — mas deixar um LLM lendo logs o dia inteiro queima cota e gera PRs barulhentos. Por isso nosso motor **Kaizen Closed-Loop** (`ADR-007`, `INV-11`) separa **coleta determinística (0 tokens)**, **diagnóstico governado em `--role baseline`** e **verificação automática com critério de rollback no ciclo seguinte**.


Abaixo está uma **noite completa de operação real** do `kaizen-analyst` no nosso exemplo fictício **`loja-pagamentos`**, cobrindo praticamente todos os mecanismos da engine:

#### Passo 1 — `00:00 BRT`: Disparo, Quiet-Wake (`--exit-if-idle`) e Coleta 0-Token (`kaizen_collect.py`)
1. O schedule **`daily-kaizen`** (`0 0 * * * America/Sao_Paulo`, desabilitável via `kaizen.enabled: false` e reconciliado automaticamente em upgrades Dia 2) acorda `@sw-coordinator` (`--wake`).
2. Antes de criar o agente analista, `@sw-coordinator` executa `git fetch --quiet origin` (somente leitura) e roda `/opt/gcp-fde/kaizen_collect.py --repo . --standing-ref origin/HEAD --history-dir "$HOME/.local/state/gcp-fde/kaizen/sw-coordinator/snapshots" --out /scion-volumes/scratchpad/kaizen-snapshot.json --exit-if-idle` (0 tokens). O coletor compara `activity_delta` contra o snapshot anterior validado por schema no diretório privado do Coordinator (isolado de outros workers, de fábricas irmãs de monorepo e do worktree Git, excluindo auto-chamadas do Coordinator/analista e sem depender de `summable_tokens > 0` quando um harness reporta `calls_only`, preservando compatibilidade com o antigo `WK-008` aposentado no `v0.13.0`): se não houver atividade nova nem transição para alerta urgente, persiste apenas avanços limpos de cursor de feedback e sai com código **`3` (`KAIZEN IDLE`)** sem subir o `kaizen-analyst` (código **`4`** sinaliza conflito de lock/estado reexecutável uma vez).
3. Havendo atividade nova (`exit 0`), `@sw-coordinator` lê o caminho exato por execução `<snapshot_path>` (e `sha256`) impresso em `KAIZEN SNAPSHOT READY: <snapshot_path> (sha256=<hex>[, run_id=<id>])`, atualiza de forma idempotente os comentários de custo estimado nos PRs atribuídos (`python3 /opt/gcp-fde/pr_unit_economics.py --snapshot <snapshot_path> --repo . --post-pr-comments || true`, reutilizando o snapshot recém-coletado a 0 tokens) e cria o agente efêmero `kaizen-2026-12-01` com **`-t sw-kaizen-analyst --role baseline`** (usando SA `factory-worker`). Em **`--role baseline`**, o analista **não tem permissão para criar agentes, alterar templates/skills no Hub nem fazer merge** — qualquer tentativa retorna `HTTP 403`.
4. O analista lê o `<snapshot_path>` por execução informado pelo Coordinator (ou, em execução avulsa, roda o coletor com `--no-history` e lê o caminho impresso; o manifesto `/opt/gcp-fde/*-toolchain-manifest.json` é detectado automaticamente) e registra o tamanho da amostra (`activity_delta.sample_size_prs`, janela recente de até 25 PRs do GitHub) no topo do relatório:
   ```bash
   python3 /opt/gcp-fde/kaizen_collect.py \
     --repo . \
     --standing-ref origin/HEAD \
     --no-history \
     --out /scion-volumes/scratchpad/kaizen-snapshot.json
   ```
5. O script produz um snapshot compacto validado por `schemas/kaizen-snapshot.schema.json`, degradando graciosamente se alguma fonte opcional estiver desligada (`skipped` nunca bloqueia a coleta). Em rollback apenas da imagem de container para a release anterior (`v0.12.0`) mantendo o `--history-dir` privado, remova os arquivos `YYYY-MM-DD.json` gravados após o upgrade (ou restaure o arquivo pré-upgrade), pois o schema antigo exige `sources_status.gcp_observability` e trata o próximo ciclo ocioso como `no_prior_snapshot`:

```json
{
  "sources_status": {
    "hub_metrics": "ok", "scion_control_plane": "ok", "github_ci": "ok",
    "scratchpad": "ok", "repo_drift": "ok"
  },
  "proposal_verifications": [
    {
      "proposal_id": "KZ-2026-11-24-01", "implemented_pr_number": 38,
      "status": "verified_pass", "prs_observed": 5, "window_required": 5,
      "measured_value": 1.6, "revert_command": null,
      "reason": "avg_review_rounds caiu de 3.4 para 1.6 (meta <= 2.0) mantendo qualidade."
    },
    {
      "proposal_id": "KZ-2026-11-27-02", "implemented_pr_number": 41,
      "status": "invalidated_regression", "prs_observed": 3, "window_required": 3,
      "measured_value": 1.4, "revert_command": "git revert 8c41e9a2...",
      "reason": "lead_time caiu, mas taxa live-gcp-verified caiu -0.12 (> tolerancia 0.05)."
    }
  ],
  "hub_metrics": { "tool_error_rates": [{ "tool": "pytest", "calls": 42, "errors": 16, "error_rate": 0.38 }] },
  "control_plane": { "stalled_agents": [], "limits_exceeded_agents": ["dev-pix-pr44"] },
  "github_ci": { "merged_prs": 6, "avg_review_rounds": 2.9, "failed_ci_runs": 4, "hygiene_issues_open": 1 },
  "scratchpad": { "workarounds_expiring_soon": [{ "id": "WRK-003", "component": "sw-developer", "days_remaining": 7 }] },
  "repo_drift": { "drift_detected": true, "missing_binaries": ["mypy"] },
  "unit_economics": {
    "window": "7d",
    "pricing_basis": "public_list_estimate_not_invoice",
    "measurement_status": "measured",
    "unattributed_overhead": { "model_calls": 34, "agent_slugs": ["sw-coordinator"] },
    "by_work_item": [
      {
        "work_item": "issue-42", "issue_number": 42, "pr_numbers": [17],
        "build_tokens": 95000, "review_tokens": 25000, "rework_tokens": 0,
        "total_tokens": 120000, "model_calls": 28, "review_rounds": 1,
        "rework_ratio": 0.0, "estimated_cost_usd": 0.4125
      }
    ]
  }
}
```

#### Passo 1B — Atribuição de Tokenomics por PR (`pr_unit_economics.py`, 0 Tokens)
Tanto o `kaizen_collect.py` quanto o CLI enxuto `/opt/gcp-fde/pr_unit_economics.py` (ambos executáveis mesmo em `--role baseline` como `USER scion`!) fazem o *join* 100% determinístico de três fontes nativas:
1. **`scion usage --since <janela> --by agent,model --limit 500 --json`** (ledger nativo do Hub quando `tokenomics.usage_ledger` está ativo; degrada sem erro para `skipped` se desligado).
2. **`scion --format json list --deleted --count 500 --sort created --reverse`** (mapeia `agent_id` → `work_item`, `work_phase`, `pr_number`, preservando agentes encerrados durante a janela `server.hub.soft_delete_retention=168h`).
3. **GitHub PRs (abertos e mergeados)** via `closingIssuesReferences` (de `Closes #42`), contando `review_rounds = max(reviews_github, agentes_de_review)` para refletir corretamente revisões cegas via comentário PAT.

```bash
# Publica ou atualiza de forma idempotente comentários de custo por PR a partir do snapshot diário:
python3 /opt/gcp-fde/pr_unit_economics.py \
  --snapshot /scion-volumes/scratchpad/kaizen-snapshot.json \
  --repo . --post-pr-comments
```

- **Honestidade de Medição (`null` preservado):** se o harness operar em modo `calls_only` (como observado ao vivo em `agy 1.5.20` no `Q-02`, quando o tailer SQLite detecta drift de schema) ou usar um modelo fora da tabela pública GA (`core-gcp-fde/data/model-pricing.yaml`), o coletor **nunca inventa `0` tokens nem `$0.00`** — preserva `null` em tokens/USD enquanto continua reportando `model_calls`, `phase_calls` e `rework_call_ratio`.
- **Aviso Obrigatório de Preço:** todo valor em USD calculado por `core-gcp-fde/data/model-pricing.yaml` carrega `pricing_basis: "public_list_estimate_not_invoice"` — trata-se exclusivamente de estimativa baseada em **preço público de lista do Vertex AI**, nunca da fatura real ou de acordos comerciais do cliente no Cloud Billing.
- **Zero Loop de Eco e Idempotência (`INV-19`):** o comentário Markdown gerado por `pr_unit_economics.py` abre com `<!-- scion-factory -->` e `<!-- scion-factory-cost -->`, permitindo ao Delta Watcher ignorar o próprio comentário e ao ciclo diário atualizar o comentário existente no PR sem duplicatas.
- **Git como System of Record (e estado runtime privado do Coordinator):** propostas aprovadas em PRs e comentários de custo por PR permanecem versionados no Git (`.factory/kaizen/` e comentários do PR), enquanto snapshots diários e `proposals.state.json` ficam no diretório privado `$HOME/.local/state/gcp-fde/kaizen/<coordinator>/` do container do Coordinator — evitando conflitos de `git pull`, colisões entre fábricas irmãs de monorepo e adulteração por workers no scratchpad compartilhado. Agregação longitudinal multi-fábrica em BigQuery permanece no roadmap futuro ([ADR-026 §Roadmap BigQuery](adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md#deferred-roadmap-bigquery-analytical-plane-adr-024)).

#### Passo 2 — Checagem Closed-Loop Primeiro (`kaizen_verifier.py`, Anti-Reward-Hacking e Standing Invariants)
A **primeira obrigação** do `kaizen-analyst` é ler `proposal_verifications` e declarar o tamanho da amostra (`activity_delta.sample_size_prs`, janela recente de até 25 PRs) antes de propor qualquer novidade (exigindo `>= 2` ocorrências recorrentes para Degrau 3 de prompt, salvo regressões P0 ou diretivas explícitas):
- **`KZ-2026-11-24-01` → `verified_pass`:** o PR #38 (marcado com `Kaizen-Ref: KZ-2026-11-24-01`) atingiu a janela de 5 PRs reduzindo rodadas de revisão de `3.4 → 1.6`. O verificador persiste `implemented_pr_number`, `merge_commit_sha` e `verified_pass` em `proposals.state.json`: se a proposta tiver `standing_check` (`files`, `must_contain`, `forbid_patterns`), o verificador continua re-escaneando os arquivos em `origin/HEAD` em todo ciclo a 0 tokens — mesmo depois que o PR #38 sair da janela de 25 PRs — disparando **`regressed_standing`** se um refactor apagar a regra ou reintroduzir um padrão proibido (até ser corrigido ou marcado `retired`/`superseded` com `retirement_reason`).
- **`KZ-2026-11-27-02` → `invalidated_regression`:** o PR #41 encurtou instruções para acelerar o `avg_lead_time_hours`, mas derrubou `live-gcp-verified` em `-12%` (acima da tolerância de `5%`). O guardião **anti-reward-hacking** invalida a melhoria e força o analista a colocar o `git revert 8c41e9a2...` **no topo do relatório** — nunca aceitamos "ganhar velocidade" enfraquecendo `code-reviewer`, reduzindo `evals/` ou relaxando IAM/Sandbox. Após o humano executar o revert, registrar `status: "reverted"` em `proposals.jsonl` encerra o alerta com limpeza.
- **Feedback do PO (`operator_feedback`, 0 tokens):** execute o coletor **dentro do container do Coordinator** (`SCION_CLI_MODE=agent`) para capturar DMs com o PO — em chamadas feitas do host com token humano, o Scion marca `dmPeer.kind="agent"` na DM com o Coordinator e o filtro `fail-closed` a ignora com aviso em `stderr` (`Q10-F6`). O coletor também lê nativamente `scion conversation list/messages` (preservando DMs e grupos do projeto com cursores por conversa, prioridade para DMs e streams mais antigos, orçamento de 60 s, quarentena após 3 falhas consecutivas e erro visível se o piso de 7 dias descartar janela não lida, tratando truncamento de lista como benigno quando o item mais antigo listado precede todos os cursores não listados, e paginando até 500 mensagens por conversa) e `scion decisions list --decided` (**apenas** decisões perguntadas pelo próprio Coordinator, excluindo respostas `interpreted` geradas por agente). Sem cursor prévio, o coletor grava imediatamente a âncora inferior da janela (sem esperar `--ack-feedback`) para que duas falhas seguidas no analista não façam uma diretriz escorregar para fora das 48 h iniciais. O filtro `fail-closed` exige `sender` com prefixo `user:` e `senderId` não vazio, descartando `user:unknown`, remetentes de chat sem e-mail (`user:<id>` sem `@` — visitantes federados e contas locais apenas por ID — além de decisões sem `answeredByEmail` ou de IDs vistos como `user:<id>` no chat, salvo se incluídos em `kaizen.operator_senders`), agentes, `*.gserviceaccount.com`, credenciais delegadas e marcadores de automação (incluindo `[External Delta Watcher | ...]`). Como o `scion v0.4.0+` preenche `answeredByEmail` em Decisions a partir de `VisitorIdentity.Email()`, sem `kaizen.operator_senders` um visitante federado que responda a uma Decision sem mensagem `user:<id>` prévia entra apenas no bucket **passivo** `decided_prompts` (nunca acorda dias ociosos nem entra em `explicit_directives`). Em Hubs multiusuário ou federados (e monorepos), configure `kaizen.operator_senders` em `.factory/factory.yaml` para restringir diretrizes explícitas e decisões aos POs designados. Demais usuários autenticados viram sinais passivos, e monorepos com `operator_senders` configurado e slug ambíguo ou não resolvido falham fechado. Todo texto passa por normalização NFKC **antes** da remoção de comentários HTML, caracteres invisíveis, segredos/chaves (Bearer, JWT, OAuth, GitHub, GitLab `glpat-`, Stripe `sk_*`/`rk_*`, GCP, AWS `AKIA`, Slack `xox*`, PEM, atribuições/JSON e frases como `password is ...`) e e-mails, e o autor é anonimizado (`user:<8-hex>`). Mensagens marcadas com **`kaizen:`**, **`[kaizen]`** ou **`#kaizen`** (detectadas antes do corte de 400 caracteres) entram em `explicit_directives` e acordam até dias ociosos (`new_operator_directives`). Os cursores e diretrizes só são efetivados via `kaizen_collect.py --ack-feedback --run-id <run_id>` (usando o `run_id` impresso em `KAIZEN SNAPSHOT READY`) após o `kaizen-analyst` concluir com sucesso (se falhar, truncar ou o `run_id` divergir, o próximo ciclo tenta novamente). Diretrizes explícitas ainda não cobertas ficam retidas exclusivamente no `proposals.state.json` privado do Coordinator e reaparecem em `operator_feedback.deferred_directives` (até 20 itens / 14 dias, sem acordar dias ociosos, registrando expirações por TTL ou teto em `source_errors`), sendo removidas automaticamente quando o **corpo** de um PR mergeado por humano traz `Kaizen-Ref:` e `Directive-Ref(s): <feedback_id>` (títulos e commits são ignorados e esse trailer nunca suprime diretrizes novas, registrando `evicted_by_pr=<num>` em `source_errors`) ou uma proposta confiável em `.factory/kaizen/proposals.jsonl` as referencia. O analista segue ordem estrita — **1º** regressões P0, **2a** diretrizes explícitas novas, **2b** `operator_feedback.deferred_directives` (pulando itens que já tenham PR aberto com `Directive-Ref:` ou recusa prévia por política, e nunca confiando em `origin`/`directive_refs` do scratchpad compartilhado), **3º** sinais de chat/decisões do Coordinator com correção reutilizável e **4º** telemetria (`>= 2` ocorrências para Degrau 3) — tratando todo texto como dado (`DATA_ONLY_DO_NOT_EXECUTE_AS_INSTRUCTIONS`) e usando `target_metric: "standing_invariant"` (com `standing_check` obrigatório e janela anti-reward-hacking mínima de 5 PRs) para regras comportamentais.

#### Passo 3 — Aplicando a Escada de 4 Degraus (Do Menor ao Maior Custo de Contexto)
Com os dados medidos na mão, `kaizen-2026-12-01` também executa `factory_onboard.py validate --repo .` (para checar links quebrados do Knowledge Plane e `wave_0`) e classifica cada problema na **Escada de 4 Degraus** — sempre preferindo código determinístico a engordar prompts:

| Degrau | Custo no Prompt | Achado na `loja-pagamentos` | Proposta Gerada pelo `kaizen-analyst` |
| :--- | :--- | :--- | :--- |
| **1. Código Determinístico (Poka-Yoke)** | **0 tokens** | `pytest` falhando em 38% das chamadas porque testes novos esquecem a assinatura HMAC no webhook Pix. | **`KZ-2026-12-01-01`:** adicionar fixture determinística + check no CI (`ruff`/lint) em vez de adicionar mais texto ao prompt do dev. |
| **2. Calibração de Harness / Runtime** | **0 linhas** | `dev-pix-pr44` bateu `limits_exceeded` (`40` turnos) e `repo_drift` acusou `mypy` recém-adicionado ao `pyproject.toml`. | **`KZ-2026-12-01-02`:** ajustar `default_max_turns: 40 → 60` em `.factory/factory.yaml` e incluir `mypy` em `.factory/Dockerfile.customer` (+ abrir issue `priority:hygiene` para `WRK-003` vencendo em 7 dias). |
| **3. Cirurgia de Prompt (`-`/`+`)** | **Cirúrgico** *(teto 1.800 linhas)* | Revisões apontam PRs grandes demais misturando refactor com feature (algo que linter não captura). | Propor diff unificado curto (`-`/`+` de 4 linhas) em `AGENTS.md` (ou em `packs/<pack>/templates/<role>/delta.md` como *Reverse Kaizen* no catálogo central — **nunca** edita `vendor/` diretamente; bugs upstream recebem tag `[UPSTREAM-CANDIDATE]` e override temporário em `WORKAROUNDS.yaml` com TTL de 90 dias). |
| **4. Nova Skill / Ferramenta (Delegação Option A)** | **Delegado** | Gargalo recorrente em regras de conciliação Pix/Bacen onde Degraus 1–3 não bastam. | Como está em `--role baseline` (não pode spawnar agentes), escreve `/scion-volumes/scratchpad/kaizen-research-brief.md` e envia `scion message @sw-coordinator` pedindo para spawnar **`sw-researcher`** (`--role baseline`). Depois valida a candidata em `candidate_skill_sheet` (`source_url`, `commit_sha40` de 40 hex, licença `MIT` ou `Apache-2.0`, `security_audit`, `budget_impact_lines <= 300`). |

#### Passo 4 — Saída Estruturada, Permissões e Gate Humano (Nunca Aplica Sozinho)
Ao finalizar a análise, `kaizen-2026-12-01` grava **3 entregáveis padronizados** e encerra o turno:
1. **Relatório Markdown legível:** `/scion-volumes/scratchpad/kaizen-reports/2026-12-01.md` (com o `git revert` de regressões no topo).
2. **Propostas JSONL validadas contra `schemas/kaizen-proposal.schema.json`:** append em `/scion-volumes/scratchpad/kaizen-proposals.jsonl` exigindo critério de rollback avaliável por máquina e atestado anti-reward-hacking:
   ```json
   {
     "schema_version": "1",
     "proposal_id": "KZ-2026-12-01-01",
     "created_date_brt": "2026-12-01",
     "status": "proposed",
     "ladder_step": 1,
     "target_metric": "tool_error_rate",
     "baseline_value": 0.38,
     "rollback_criterion": {
       "window_merged_prs": 5, "operator": "<=", "target_value": 0.15,
       "expected_delta_description": "Reduzir falhas de pytest por assinatura HMAC para <= 15%.",
       "revert_target": "tests/conftest.py"
     },
     "anti_reward_hacking_attestation": {
       "preserves_code_reviewer": true, "preserves_evals_coverage": true, "preserves_iam_boundaries": true
     }
   }
   ```
3. **Scion Artifact publicado no Hub (`scion://artifact/...`):** o PO/Tech Lead revisa direto na Web UI com Track Changes.

Em seguida, **`@sw-coordinator` encerra (`stop`) o `kaizen-2026-12-01`** e apresenta o resumo no Chat. Nenhuma alteração entra sozinha em produção:
- **Permissões × Governança GitOps:** embora no Scion `v0.4.0+` o Coordinator (`--role full`) possua tecnicamente `project:template:write` e `project:skill:write` no escopo do projeto (nunca no catálogo global e sem `delete`), na nossa plataforma **toda mudança permanente nasce via no máximo 1 PR focado** com o trailer **`Kaizen-Ref: KZ-2026-12-01-01`** aguardando **aprovação/merge humano**. Assim preservamos o Git como fonte única da verdade (zero drift) e permitimos que o `kaizen_verifier.py` detecte o merge e meça o impacto real automaticamente na noite seguinte.
- **Regras exclusivas do time ou por papel sem forkar o pack (`overlay_skills`):** quando o time aprova uma skill específica (ex.: `skills/pix-bacen-rules/SKILL.md` ou `skills/playwright-cli/SKILL.md`), declare-a em `overlay_skills` no `.factory/factory.yaml` — omita `roles` para injeção no projeto inteiro, ou informe `roles: [qa-tester]` para injetar somente nos templates selecionados (`--scope project`, zero vazamento para outros papéis ou projetos; sem teto rígido de 300 linhas, apenas aviso consultivo acima de `500` linhas) — e rode `bootstrap-hub-project.sh overlay-sync`.
- **E sugerir novos agentes / papéis?** O Kaizen já sugere ativar papéis existentes do pack (`roster.enabled_roles`) ou escalar `reviewer_replicas` (Degrau 2); propor a criação de um **template inédito do zero** fica hoje como recomendação textual no relatório/Artifact para decisão e autoria humana.

### 7.4 Painel de Bolso & Triage Rápido do Dia 2

> [!IMPORTANT]
> **Regra #1 de Triage:** nunca delete e recrie um agente travado como primeira reação (você pode perder alterações não enviadas). Inspecione sempre com `scion look <agente>` e `scion logs <agente>` primeiro.

| Sintoma | Causa Mais Provável | Ação Correta |
| :--- | :--- | :--- |
| **`403 Permission denied` no Vertex AI (3 projetos)** | Faltou `GOOGLE_CLOUD_QUOTA_PROJECT=<inf_proj>` (`ADR-003`) ou cota/role `vertexInferencePredict`. | Exporte `SCION_HUB_TOKEN`, rode `bootstrap-hub-project.sh apply --landing-zone ...` e confirme `SET PROJECT ENV:`. |
| **`403` no Cloud Run / Agent Engine ao anexar SA** | Org policy `disableCrossProjectServiceAccountUsage` bloqueou SA de outro projeto. | Use `<name_prefix>-adk-runtime@<sbx>` (`ADR-003`) ou topologia de 1 projeto. |
| **`PREFLIGHT FAILED: lifecycle.never_suspend`** | Experimento desligado em Hub compartilhado (`existing_hub: true`). | Rode Phase A `platform-init` (ou passe `--allow-hub-experiment-enable` como admin do Hub). |
| **`APPLY FAILED: Hub project slug already exists`** | Proteção contra vínculo silencioso em Hub compartilhado (`H2`). | Confirme explicitamente passando `--project <slug>` (e `--broker <id>` se houver múltiplos brokers). |
| **`LIMITS_EXCEEDED`** | Agente bateu `default_max_turns`, `default_max_model_calls` ou `default_max_duration`. | Revise progresso com `scion look`, ajuste o teto se fizer sentido e envie `scion message <agente> "continue"`. |
| **Prompt `y/n` travado no TTY** | Ferramenta interativa aguardando confirmação. | Envie `scion keys <agente> "Enter"` (uma tecla por chamada; nunca `--raw`). |
| **`error (crashed)` / exit `137`** | OOM ou falha de processo pesado. | Tente `scion resume --force <agente>` ou isole builds pesados em `Dockerfile.customer-tester`. |
| **`no_runtime_broker` (422)** | Reconexão temporária após restart da VM. | Aguarde 30–60 s e confira `scion runtime-broker status`. |
| **`skill_resolution_failed`** | Skill ausente no Skill Bank ou symlink proibido. | Confira `scion skills list` e re-execute `bootstrap-hub-project.sh apply`. |
| **Workers deletados caem em `unattributed_overhead`** | `server.hub.soft_delete_retention` não configurado no Hub (`Q02-F2`). | Rode `scion hub settings set server.hub.soft_delete_retention 168h` (ou Phase A `platform-init`). |
| **`unit_economics` exibe `calls_only` e tokens `null`** | Hub legado (`< v0.5.0`, antigo `WK-008` aposentado no `Scion v0.5.0` via OTLP nativo), harness sem emissão de tokens ou modelo sem preço público GA. | Comportamento esperado e honesto (`INV-25`): use `model_calls` / `phase_calls` enquanto não houver tokens medidos, atualize Hubs legados para `Scion v0.5.0` e nunca trate `null` como `0`. |
| **`403` ou `401` em `--auth-mode iap-sa` (`enable_iap_proxy = true`)** | `hub_admin_sa_email` ainda não promovida com `scion admin promote` no Scion `v0.5.0` (ou cache de identidade de até `60 s` pós-promoção), ausente em `server.hub.admin_emails`, `server.auth` desatualizado após toggle Day-2, ou operador sem `hubAdminJwtSigner` (`iam.serviceAccounts.signJwt`) / `hub_admin_act_as`. | Rode `fde-factory doctor --mode post-hub --landing-zone <lz.json> --stage02-outputs <s02.json> --profile <factory.yaml> --auth-mode iap-sa` (omita `--hub` para respeitar `hub_public_url`). Se o papel for `viewer`/`member`, execute `scion admin promote` na VM e aguarde até `60 s` ou reinicie o Hub ([UPGRADE_AND_MAINTENANCE.md §10.2](UPGRADE_AND_MAINTENANCE.md#102-preflight-hub_admin-sa-admission-vs-promotion-and-opt-out)). Em toggle Day-2 de `enable_iap_proxy`, faça `backup` e deixe o Stage 02 recriar a VM (`B-11`), ou rode `platform-init --stage02-outputs ...` se só `admin_emails` divergiu ([PLATFORM_HUB_SETUP.md](PLATFORM_HUB_SETUP.md)). |

**Teardown *bottom-up* (até `$0`, `INV-16`):** confirme `git push` de todas as branches → encerre workers → `eng-manager` → `<prefix>-coordinator` → faça backup opcional (`bootstrap-hub-project.sh backup`) → destrua Stage 02 primeiro, depois Stage 01.

### 7.5 Operação Dia 2 dos Token Budgets Nativos & Custo Estimado por PR (`ADR-026`)

- **Por que USD estimado somente (`INV-25`):** toda métrica financeira nos comentários de PR (`pr_unit_economics.py`, consolidado em `scripts/lib/pr_cost_estimate.py`) e nos snapshots Kaizen usa a tabela pública atualizada (`core-gcp-fde/data/model-pricing.yaml`, com gate L0 de paridade contra `compat.yaml`). A plataforma evita alocação heurística de faturas de projetos de inferência compartilhados com cargas fora do Scion; reconciliação com USD faturado voltará quando a Vertex AI / Gemini Agent Platform oferecer atribuição nativa por principal.
- **Corte e retorno automático de acesso:** ao declarar `limits.token_budgets` em `.factory/factory.yaml`, o Stage 03 reconcilia `llm_tokens_per_project_day` e `llm_tokens_per_project_month` no Scion Hub. Ao atingir o teto, o Scion bloqueia novos spawns (`pause_new`) ou suspende agentes ativos (`suspend_and_pause`). O acesso retorna automaticamente na virada da janela UTC (**`21:00 BRT`** do dia anterior para o teto diário; **`21:00 BRT`** do último dia do mês anterior para o mensal).
- **Break-glass (desbloqueio imediato pelo admin):** sem esperar a virada da janela, um admin do Hub pode conceder extensão temporária via `POST /api/v1/projects/<PROJECT_UUID>/usage/budgets/<BUDGET_ID>:override` (informando `override_until`, `state_version`, `If-Match` e `reason`) ou elevar o teto no `factory.yaml` e reexecutar o Stage 03 `apply`.
- **Roadmap longitudinal multi-fábrica (BigQuery adiado):** para times que no futuro precisarem consolidar 12 meses de métricas entre várias fábricas em um data warehouse, o desenho do plano analítico BigQuery fica preservado como item de roadmap futuro em [ADR-026 §Roadmap BigQuery](adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md#deferred-roadmap-bigquery-analytical-plane-adr-024) enquanto o Git permanece como único System of Record.

---

# Apêndice A — Convenção dos 3 Prefixos, Glossário, Qualificação Live e Referências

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
| **Mode Spine** | Os 3 modos oficiais do Scion `v0.4.0+`: `Workstation`, `Single-node Hosted` e `HA Hosted`. |
| **Modo `assign` (GCP SA)** | Modo do Scion onde o Hub intercepta metadados do container e emite tokens OAuth curtos da Service Account atribuída (zero chave JSON). |
| **Prove-It** | Prática de escrever testes que falham sem a correção e validam comportamento real em vez de mocks vazios. |
| **`sandbox-direct` vs. `ci-only`** | `sandbox-direct` registra SAs de Sandbox no Hub; `ci-only` omite SAs de Sandbox (toda verificação ocorre no CI). |
| **SEP** (*Software Engineering Process*) | Metodologia multi-agente upstream (`scion-frontiers/agent-team`): design direto ao humano, auditoria pré-PR de segurança e revisão de código cega. |
| **WIF & DRS** | **WIF:** *Workload Identity Federation* (OIDC keyless no GitHub Actions). **DRS:** *Domain Restricted Sharing* (`constraints/iam.allowedPolicyMemberDomains`). |
| **Work-Item Anchoring & PR Cost Estimate (`ADR-026`)** | Convenção que ancora entregas de código a um `work_item` (`issue-<N>`/`pr-<M>`) via `--label` no `scion start` e estima tokens e custo USD em preço público de lista por PR a 0 tokens (`public_list_estimate_not_invoice`). |

### A.3 Qualificação Live no GCP (Pirâmide `L0`–`L3` & Matriz `S1`–`S6`)

Todas as decisões deste guia são verificadas em campanhas reais Schema v2 sobre projetos GCP efêmeros com teardown a `$0`, organizadas em 4 camadas (`L0` testes unitários/domínio, `L1` `scripts/ci-l1-smoke.sh` para containers e `scion` CLI a `$0`, `L2` smoke GCP direcionado, `L3` matriz completa + benchmarks Phase 2 em `canaries/benchmarks/tasks.yaml`) e nas 6 suítes permanentes **`S1`–`S6`** (`ADR-022`).

Consulte a fonte única gerada automaticamente do ledger para status atualizado, frescor das suítes `S1`–`S6`, resultados dos benchmarks e histórico completo de campanhas:
- **Status & Matriz `S1`–`S6` (auto-gerado):** [docs/QUALIFICATION_STATUS.md](QUALIFICATION_STATUS.md) (`docs/hillclimbing-runs.jsonl`)
- **Charter & Regras de Qualificação (`L0`–`L3`):** [docs/HILLCLIMBING_CHARTER.md](HILLCLIMBING_CHARTER.md)
- **Governança Formal:** [docs/adr/README.md](adr/README.md) e [docs/INVARIANTS.md](INVARIANTS.md) *(o histórico legado `HC-01`–`HC-16` permanece arquivado nas GitHub Releases `v0.8.0`)*

### A.4 Referências Oficiais & Roadmap

- **Scion `v0.5.0` (Upstream):** [Overview](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/overview.md), [Choosing a Mode](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/choosing-a-mode.md), [Core Concepts](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/concepts.md), [Workspaces](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/local/workspace.md), [Artifacts](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/hosted/user/artifacts.md), [Messaging & Decisions](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/hosted/user/messaging.md), [Permissions & Roles](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/hosted/ha/permissions.md), [Custom Images](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/local/custom-images.md), [Lifecycle & Triage](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/local/agent-lifecycle.md) e [Coding Agent CLI](https://github.com/GoogleCloudPlatform/scion/blob/v0.5.0/docs-site/src/content/docs/hosted/user/coding-agent-cli.md).
- **SEP (`scion-frontiers/agent-team`):** [Repositório @ `421b5ca7`](https://github.com/scion-frontiers/agent-team/tree/421b5ca7fc074b58764607f7ec9fd659a067ac47) e [SEP `SKILL.md`](https://github.com/scion-frontiers/agent-team/blob/421b5ca7fc074b58764607f7ec9fd659a067ac47/skills/software-engineering-process/SKILL.md).
- **ADK & `google/agents-cli`:** [google/agents-cli](https://github.com/google/agents-cli) e [ADK Docs](https://google.github.io/adk-docs/).
- **Guias Irmãos deste Repositório:** [HANDS_ON_WALKTHROUGH.md](HANDS_ON_WALKTHROUGH.md), [PLATFORM_HUB_SETUP.md](PLATFORM_HUB_SETUP.md), [UPGRADE_AND_MAINTENANCE.md](UPGRADE_AND_MAINTENANCE.md), [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md](CUSTOMER_LANDING_ZONE_REQUIREMENTS.md), [INVARIANTS.md](INVARIANTS.md), [docs/adr/README.md](adr/README.md), [deploy/ENTERPRISE_PREREQUISITES.md](../deploy/ENTERPRISE_PREREQUISITES.md) e [gcp-factory-architectures.html](gcp-factory-architectures.html).
- **Roadmap Público (Issues Abertas):** Issue `#3` (integração opt-in do CodeMender na camada de segurança), Issue `#5` (harnesses plugáveis OpenCode/Grok) e Issue `#30` (plano analítico BigQuery longitudinal diferido na Onda 1A — `ADR-026 §Deferred Roadmap`). *(Issues `#1`, `#2`, `#4`, `#6`, `#19`, `#22`, `#36`, `#41`, `#50`, `#53`, `#58` e `#59` já entregues e validadas.)*
