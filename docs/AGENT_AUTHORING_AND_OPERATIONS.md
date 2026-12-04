# Guia Didático & Visual — Scion `v0.4.0-preview.5` + Plataforma `gcp-fde-factories` (`v0.8.0`)

**Para quem é este guia:** FDEs, Arquitetos Google Cloud, Tech Leads e Engenheiros — **mesmo quem nunca ouviu falar de Scion**. Você começa entendendo o conceito em 3 minutos e avança gradualmente até arquitetura interna, segurança Zero-Key no GCP, onboarding via AI Coding Agent (`/grill-me`) e operação no Dia 2.

**Fio condutor único:** ao longo de todo o guia, usamos um exemplo fictício concreto — uma API Python/FastAPI chamada **`loja-pagamentos`** (que implementa webhooks de Pix) — para ilustrar cada comando, arquivo YAML, tela e decisão arquitetural.

> [!TIP]
> **Como navegar este guia:**
> - **Nunca usou Scion?** Leia em sequência a partir do **Capítulo 1** (Bloco I leva ~10 minutos).
> - **Quer ir direto configurar uma fábrica com seu AI Coding Agent?** Pule para o **[Capítulo 11](#capítulo-11--como-um-usuário-configura-e-opera-uma-fábrica-usando-um-ai-coding-agent)**.
> - **Quer comandos de provisionamento GCP do zero ao teardown?** Veja [HANDS_ON_WALKTHROUGH.md](HANDS_ON_WALKTHROUGH.md) e [PLATFORM_HUB_SETUP.md](PLATFORM_HUB_SETUP.md).
> - **Quer contratos formais e decisões arquiteturais?** Veja [INVARIANTS.md](INVARIANTS.md) (`INV-01`–`INV-25`) e [docs/adr/](adr/README.md) (`ADR-001`–`ADR-026`).

### Mapa do Guia (Progressão 0 → 100)

- **Bloco I — Visão de Alto Nível & Linha do Tempo**
  1. [Capítulo 1 — O Que É o Scion (em 3 Minutos, Sem Jargão)](#capítulo-1--o-que-é-o-scion-em-3-minutos-sem-jargão)
  2. [Capítulo 2 — Como o `gcp-fde-factories` Complementa o Scion](#capítulo-2--como-o-gcp-fde-factories-complementa-o-scion)
  3. [Capítulo 3 — Linha do Tempo & Ciclo de Vida: Do Repositório Zero ao Primeiro PR](#capítulo-3--linha-do-tempo--ciclo-de-vida-do-repositório-zero-ao-primeiro-pr)
- **Bloco II — Dominando o Scion na Prática (Com Exemplos e Mockups)**
  4. [Capítulo 4 — Arquitetura do Scion por Dentro](#capítulo-4--arquitetura-do-scion-por-dentro)
  5. [Capítulo 5 — Projeto no Scion vs. Repositório Git, Workspaces e Escopos](#capítulo-5--projeto-no-scion-vs-repositório-git-workspaces-e-escopos)
  6. [Capítulo 6 — Definindo Agentes: Templates, Skills e Gerenciamento via CLI & `tmux`](#capítulo-6--definindo-agentes-templates-skills-e-gerenciamento-via-cli--tmux)
  7. [Capítulo 7 — Anatomia de Um Agente do Scion por Dentro (Raio-X de `dev-pix`)](#capítulo-7--anatomia-de-um-agente-do-scion-por-dentro-raio-x-de-dev-pix)
  8. [Capítulo 8 — Interfaces, Estados (`Phase × Activity`) e Primitivas Nativas](#capítulo-8--interfaces-estados-phase--activity-e-primitivas-nativas)
  9. [Capítulo 9 — Harnesses, Configuração de Harnesses, Modelos e Imagens Docker](#capítulo-9--harnesses-configuração-de-harnesses-modelos-e-imagens-docker)
- **Bloco III — Segurança, Identidade GCP e Isolamento em Profundidade**
  10. [Capítulo 10 — Modelo de Segurança: 4 Eixos Ortogonais, Zero-Key e Split-SA](#capítulo-10--modelo-de-segurança-4-eixos-ortogonais-zero-key-e-split-sa)
- **Bloco IV — Usando o `gcp-fde-factories` na Prática (Do AI Coding Agent ao Dia 2)**
  11. [Capítulo 11 — Como Um Usuário Configura e Opera Uma Fábrica Usando Um AI Coding Agent](#capítulo-11--como-um-usuário-configura-e-opera-uma-fábrica-usando-um-ai-coding-agent)
  12. [Capítulo 12 — Conceitos do `gcp-fde-factories` (Alto Nível → Detalhes & Dia 2)](#capítulo-12--conceitos-do-gcp-fde-factories-alto-nível--detalhes--dia-2)
- **Apêndice — Consulta Rápida**
  - [Apêndice A — Convenção dos 3 Prefixos, Glossário, Ledger `HC-01`–`HC-16` & `Q-01` e Referências](#apêndice-a--convenção-dos-3-prefixos-glossário-ledger-hc-01hc-16--q-01-e-referências)

---

# Bloco I — Visão de Alto Nível & Linha do Tempo

## Capítulo 1 — O Que É o Scion (em 3 Minutos, Sem Jargão)

Quando você usa um agente de código no seu laptop (um chat no terminal ou IDE), você tem **um único assistente sentado na sua cadeira**: ele edita arquivos na sua pasta local, usa as **suas** credenciais pessoais e, se você pedir duas tarefas ao mesmo tempo, um agente atropela os arquivos do outro. Se você fechar o notebook, tudo para.

O **Scion** é uma plataforma open-source de orquestração que resolve exatamente isso. Em vez de 1 chat no seu laptop, pense no Scion como **um escritório remoto seguro para um time de engenheiros de IA**:

- Cada agente ganha **sua própria sala isolada** (um container Docker/Kubernetes) com **sua própria mesa de código** (um branch Git independente).
- Vários agentes trabalham **ao mesmo tempo** sem conflitar arquivos (ex.: `dev-pix` escrevendo o webhook, `rev-pix` revisando um PR e `sec-pr42` rodando auditoria de segurança).
- Cada agente recebe apenas as **credenciais mínimas** da sua função — nunca a sua credencial pessoal de administrador.
- Você acompanha, conversa, aprova decisões e revisa documentos pela **Web UI** ou pelo **CLI (`scion`)** sem precisar deixar seu laptop ligado.

![Scion e gcp-fde-factories — Visão de Alto Nível](assets/01_what_is_scion_and_factories.png)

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
| **Infraestrutura GCP** | Você provisiona rede, VM/GKE, IAP e IAM manualmente. | **Stages 01 & 02 (Terraform):** VPC privada sem IP público, IAP, Artifact Registry, Secret Manager, Budget Alerts e Hub pronto. |
| **Time de Agentes & Prompts** | Você escreve seus templates e skills do zero. | **3 Packs prontos e offline (`generic`, `adk`, `gecx`):** times calibrados (`lean` 5 papéis ou `full` 15–16 papéis) com revisão cega e segurança. |
| **Configuração de um Repo** | Você cria configs, secrets, skills e limites na mão. | **Onboarding guiado via AI Coding Agent (`/grill-me`):** escaneia o repo em `< 2 s`, entrevista PO + Engenharia, pede sign-off no resumo e gera `.factory/factory.yaml`. |
| **Segurança na Nuvem** | Suporta anexar Service Accounts via modo `assign`. | **Isolamento Split-SA Zero-PII:** quem escreve código não faz deploy; quem faz deploy não avalia; `DEV/HML/PRD` nunca entram no Hub. |
| **Qualidade & Anti-Falsificação** | Agentes abrem PRs normalmente. | **Verdict Gate no CI (WIF keyless) + Janitor:** o CI confere o resultado real no Sandbox amarrado ao `commit_sha` e destrói recursos `[CI]` temporários. |
| **Automação Dia 2** | Agentes aguardam comando manual ou schedule simples. | **External Delta Watcher** (acorda a fábrica por label `factory:ready` com 0 tokens de polling) + **`daily-kaizen`** fechado às `00:00 BRT`. |

---

## Capítulo 3 — Linha do Tempo & Ciclo de Vida: Do Repositório Zero ao Primeiro PR

Antes de entrar nos comandos, vale visualizar **a história completa no tempo** — desde o instante em que você tem um repositório até a fábrica entregar Pull Requests com segurança.

![Linha do Tempo — Tipos de Hub e Scion Nativo vs. gcp-fde-factories](assets/02_lifecycle_timeline_native_vs_fde.png)

### Momento 0 — Ponto de Partida (Brownfield ou Greenfield)
Você tem um repositório Git no GitHub, GitLab ou Azure DevOps — pode ser um sistema existente com anos de código e regras em `AGENTS.md`/`CLAUDE.md` (*brownfield*, como nossa `loja-pagamentos`), ou um repositório novo (*greenfield*). O importante é: **a fábrica se adapta ao repositório**, sem sobrescrever arquivos legados.

### Momento 1 — Provisionar o Hub (Os 3 Cenários de Hub em Alto Nível)
No Scion `v0.4`, **todo comando passa por um Hub**. Você escolhe 1 entre 3 modos conforme a maturidade do projeto — e os mesmos comandos e templates funcionam nos três:

1. **Workstation (Local — 1 pessoa):** você roda `scion server start` no seu laptop (Docker/OrbStack + SQLite local). Ótimo para estudar o Scion ou testar um template em 5 minutos sem nuvem.
2. **Single-node Hosted (`lite-vm` — nosso padrão ágil):** 1 Shielded VM privada no GCP (sem IP público, acesso via IAP) + SQLite em disco. Apesar de simples e barata, **uma única VM hospeda várias fábricas ao mesmo tempo** (validada com 5 repositórios simultâneos em `HC-09`).
3. **HA Hosted (`ha-gke` — escala corporativa):** múltiplas réplicas no GKE atrás de Load Balancer + Cloud SQL Postgres + Filestore NFS. Indicado quando dezenas de times compartilham a mesma plataforma com exigência de alta disponibilidade.

### Momento 2 — Criar Projetos e Fábricas: Scion Nativo vs. Nosso Setup

É aqui que a separação **1 Hub → N Fábricas** brilha:

- **No Scion Nativo (manual):** para cada novo repositório, você entra na pasta, roda `scion init`, `scion hub link`, sobe manualmente templates (`scion templates sync`), publica skills (`scion skills publish`), cadastra segredos (`scion hub secret set`), registra Service Accounts (`scion service-accounts add`), monta `harness-config` e dispara agentes com `scion start`.
- **No `gcp-fde-factories` (automatizado em 2 fases):**
  - **Phase A — Plataforma (roda 1× por Hub):** o time de plataforma provisiona Stages 01 & 02 via Terraform e roda `bootstrap-hub-project.sh platform-init` uma única vez para travar governança global (`enforce` de IAM, `web.decisions`, `hub.artifacts`, `lifecycle.never_suspend` e telemetria GCP).
  - **Phase B — Fábrica (roda N×, uma vez por repositório):** você abre seu AI Coding Agent com `/grill-me`, aprova o **Blueprint Summary**, faz merge do PR com `.factory/factory.yaml` e roda `bootstrap-hub-project.sh apply`. Em 1 comando, o script cria/vincula o projeto no Hub (mesmo sem Docker local), trava limites por projeto, sincroniza skills/templates/SAs e sobe o agente líder (`@sw-coordinator`) em **standby** aguardando aprovação do PO.

### Momento 3 — Dia a Dia Operacional (Ciclo de Entrega & Kaizen)
1. **Gatilho:** o PO aprova a tarefa no Web Chat (ou aplica a label `factory:ready` em uma issue do GitHub para o Delta Watcher acordar a fábrica).
2. **Execução supervisionada:** o Coordinator delega implementação (`dev-pix`), revisão cega em modelo diferente (`rev-pix`), auditoria de segurança (`sec-pr42`) e validação no Sandbox.
3. **Fronteira humana:** o time **nunca faz auto-merge**. Ele para em um Pull Request com testes, evidência de verificação (*Verdict*) e aprovação humana obrigatória.
4. **Evolução contínua:** todo dia às `00:00 BRT`, o `daily-kaizen` coleta métricas com **0 tokens** e propõe melhorias cirúrgicas via PR.

---

# Bloco II — Dominando o Scion na Prática

Agora que o mapa geral está claro, vamos abrir o capô do **Scion `v0.4.0-preview.5`** peça por peça, sempre com exemplos da nossa API fictícia **`loja-pagamentos`**.

## Capítulo 4 — Arquitetura do Scion por Dentro

A regra arquitetural mais importante do Scion é a separação total entre **quem coordena** (o Hub) e **quem executa código** (o Runtime Broker + Containers). O servidor do Hub **nunca** executa código do seu repositório.

![Arquitetura Interna do Scion v0.4 — Control Plane vs. Execução](assets/scion_architecture_and_comms.png)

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

> [!NOTE]
> **Agentes Containerizados vs. Managed Agents:** o Scion também oferece *Managed Agents* sem container (`--profile managed-agents`), úteis para pesquisa pura. No `gcp-fde-factories`, usamos sempre **agentes containerizados** para ter Git isolado, toolchains pinados (`pytest`, `go`, `ruff`, `adk`, `cxas`) e `suspend`/`resume`.

---

## Capítulo 5 — Projeto no Scion vs. Repositório Git, Workspaces e Escopos

Uma das maiores fontes de confusão para quem começa no Scion é achar que **"Projeto no Scion" e "Repositório Git" são a mesma coisa**. Eles não são!

- **Repositório Git:** vive no GitHub/GitLab/Azure DevOps e guarda código-fonte e histórico de commits.
- **Projeto no Scion:** é a **unidade de isolamento dentro do Hub**. Cada projeto tem seu próprio slug (ex.: `loja-pagamentos`), seu UUID, seus segredos (`GITHUB_TOKEN`), suas Service Accounts, suas variáveis de ambiente, seus limites de custo (`default_max_*`) e sua árvore de agentes.

![Projeto no Scion vs. Repositório Git, Workspaces e Cascata de Escopos](assets/03_projects_repos_and_scopes.png)

### 5.1 Os 3 Relacionamentos Reais Entre Repositório, Projeto e Hub

1. **1 Repo → 1 Projeto (caso mais comum):** o repo `org/loja-pagamentos` tem `.factory/factory.yaml` na raiz e vira o projeto `loja-pagamentos` no Hub.
2. **1 Monorepo → N Projetos (múltiplas fábricas no mesmo repo):** imagine um monorepo `org/commerce-mono` com `apps/pagamentos` e `apps/checkout`. Cada subprojeto tem sua própria pasta de config (`.factory/pix/factory.yaml` e `.factory/web/factory.yaml`), seu `monorepo.agent_prefix` (`pix`, `web`), seu próprio Coordinator (`pix-coordinator`, `web-coordinator`) e seu próprio slug de projeto no Hub (`commerce-mono-pix` e `commerce-mono-web`) — mesmo compartilhando o mesmo `git remote`! Por segurança, nosso Stage 03 casa projetos no Hub **estritamente por `.slug` exato** (nunca por `gitRemote` solto), impedindo que uma fábrica sequestre o projeto da irmã.
3. **N Repos → 1 Hub Compartilhado (`existing_hub: true`):** uma única VM Hub pode rodar `loja-pagamentos` (`packs/generic`), `assistente-adk` (`packs/adk`) e `ura-gecx` (`packs/gecx`) ao mesmo tempo. Cada projeto mantém seus próprios limites de custo, segredos e templates sem interferir nos vizinhos.

### 5.2 Workspaces: Como o Scion Evita Conflito de Arquivos

| Modo de Workspace | Como Funciona | Onde É Padrão | Ponto de Atenção |
| :--- | :--- | :--- | :--- |
| **`Worktree-per-agent`** | Cria um `git worktree` em `.scion/agents/<nome>/workspace` | Workstation (local) | Exige **Git >= 2.48**. Enxerga apenas commits do `HEAD` (mudanças não commitadas não entram). |
| **`Clone-per-agent`** | Faz clone HTTPS próprio no branch `scion/<nome>` | **Hub Remoto / Hosted** | Usa o GitHub App do Hub (recomendado, zero PAT) ou `GITHUB_TOKEN` com `injectionMode=always`. |
| **`Shared-plain`** / **`Empty-per-agent`** | Pasta compartilhada ou diretório vazio privado | Projetos sem Git | Bons para pastas de documentação, pesquisa isolada ou agentes especialistas sem código. |

### 5.3 Setups Globais (Hub) vs. Por Projeto (e Escopos de Usuário/Agente)

Entender **onde cada configuração mora** evita 90% dos sustos em Hubs compartilhados — principalmente a diferença entre o que vale para o **Hub inteiro** e o que é isolado **por Projeto**.

![Global vs. Por Projeto: O Que Compartilhar e Por Que Isolar Agentes Vivos](assets/09_scopes_and_cross_project_sharing.png)

| Escopo | O Que Deve Ficar Aqui | Quem Configura / Quando | Impacto em Outros Projetos |
| :--- | :--- | :--- | :--- |
| **Global (Hub)** | Políticas de segurança (`gcp_iam_check_mode=enforce`, `default_gcp_identity_mode=block`, `default_agent_role=baseline`), experimentos (`web.decisions`, `hub.artifacts`, `lifecycle.*`, `cross_project_messaging_enabled`), `auto_suspend_idle`, telemetria default, **Catálogo Global** de Templates/Skills e Harness-Configs base do pack. | Admin do Hub (`hub-admin` / `global-catalog-author`) — aplicado **1×** em Phase A `platform-init`. | Vale para **todo o Hub**. Projetos com `existing_hub: true` **nunca** sobrescrevem globais no Stage 03 `apply`. |
| **Projeto** | **Todos os agentes vivos**, segredos (`GITHUB_TOKEN`, tokens de API), env vars Vertex AI (`GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_QUOTA_PROJECT`), Service Accounts e identidade padrão, limites (`default_max_*`), skills anexadas/`exclude_skills`, overlays, schedules, Decisions, Artifacts e `harness-config` isolado quando há `Dockerfile.customer` (Capítulo 9). | Dono do projeto — aplicado por fábrica em Phase B `apply`. | **Zero** — fronteira principal de isolamento no Scion. |
| **Usuário (`user`)** | Variáveis e segredos pessoais (herdados por agentes filhos apenas se marcados com `--allow-progeny` e autorizados em toda a cadeia) + templates/skills pessoais. | Próprio usuário. | Somente agentes cujo dono é aquele usuário. |
| **Agente (`agent`)** | Segredos exclusivos de um único agente UUID (atrás de `hub.agent_secrets`; **nunca** compartilhados com filhos — `allowProgeny` retorna `400`) e flags passadas no `scion start`. | Requisição de criação (`scion start ...`) / admin. | Apenas aquele agente específico. |

> [!NOTE]
> **Regras de precedência que evitam surpresas (sempre vence o mais específico):**
> - **Variáveis de ambiente (`env`):** `runtime_broker < hub < project < user < create request`. Um bloco `env:` dentro de um **Template** atua **apenas como fallback** (usado só quando nenhuma outra camada definiu aquela chave).
> - **Segredos (`secret`):** `runtime_broker < hub < project < user < agent`. Um segredo de escopo Hub só entra como variável de ambiente (`always` ou `as_needed`), nunca como arquivo montado.
> - **Identidade GCP:** `create request > per-broker/per-profile > projeto > Hub > padrão do runtime`. Um **`Block` explícito** no projeto (ou no Hub) **trava a escada** e impede herança de defaults abaixo.
> - **Escrita no catálogo global (`*_global`):** no Scion `v0.4`, publicar ou editar templates/skills globais exige permissões dedicadas (`skill.create_global`, `template.update_global`, reunidas na role `global-catalog-author`). Ser dono de um projeto **não** permite alterar o catálogo global dos vizinhos.

#### Não confunda: Escopo Global do Hub vs. Projeto de Sistema `"Global"` (`slug: global`)

Ao abrir a Web UI de um Hub recém-criado, você verá um projeto chamado **`Global`** já existente na lista. Ele **não** é a mesma coisa que o *escopo global do Hub*:

- **Escopo Global do Hub (`--scope global`):** são as políticas, experimentos e o catálogo compartilhado (templates/skills/harness-configs) que valem para o Hub inteiro.
- **Projeto `"Global"` (`slug: global`, reservado):** é uma **instância de projeto de sistema sem repositório Git** (`labels: scion.io/system=true, scion.io/global=true`), criada automaticamente quando o Hub sobe com o Runtime Broker co-locado (vinculada a `~/.scion`). Ele serve como espaço "neutro" para agentes avulsos fora de qualquer repo e como alvo padrão da flag `--global` no CLI.

**Exemplo prático de quando usar (e quando NÃO usar):**
- **Bom uso — pesquisa ou tarefa avulsa sem repositório Git:** você quer um agente rápido para comparar bibliotecas de assinatura HMAC ou rascunhar uma RFC antes mesmo de criar um repositório, sem tocar nos segredos ou limites da `loja-pagamentos`:
  ```bash
  # Fora de qualquer repositorio Git, dispara um agente temporario no projeto "Global":
  scion --global start pesquisa-pix \
    "Compare bibliotecas Python de validacao HMAC-SHA256 e publique um resumo."

  # Listar ou acompanhar agentes desse projeto (equivalente a --global):
  scion --project global list
  ```
- **Mau uso — nunca rode fábricas de código dentro de `"Global"`:** repositórios de produto devem sempre ter seu **próprio projeto isolado por `.slug`** (como `loja-pagamentos`), garantindo `GITHUB_TOKEN`, Service Accounts, limites `default_max_*` e workspaces independentes. No `gcp-fde-factories`, o Stage 03 sempre cria projetos dedicados e nunca usa `global`.

### 5.4 Podemos Compartilhar Agentes Entre Projetos? Devemos? O Que Acontece?

Imagine que a sua empresa subiu dois projetos no mesmo Hub: **`loja-pagamentos`** (API de Pix) e **`loja-notificacoes`** (serviço de webhooks/e-mails). Rapidamente surge a pergunta: *"posso ter um único agente rodando para os dois projetos?"*

**Resposta curta:** no modelo de dados do Scion, **um agente vivo (container) pertence sempre a exatamente 1 Projeto** (1 UUID de projeto, 1 `/workspace`, 1 conjunto de secrets/SAs e 1 histórico de sessão). Ele **não** pode estar montado em dois projetos ao mesmo tempo.

Na prática, o que os times querem fazer quando falam em "compartilhar agentes" se divide em **4 abordagens** — com resultados bem diferentes:

| Abordagem | Recomendada? | Exemplo Real (`loja-pagamentos` + `loja-notificacoes`) | O Que Acontece na Prática |
| :--- | :--- | :--- | :--- |
| **1. Compartilhar o *molde* (Templates, Skills e Harness-Configs globais)** | **Sim (padrão ideal)** | Publicar `sw-security-auditor` e a skill `padrao-apis-empresa` no catálogo **global**. | Cada projeto instancia **seus próprios containers isolados** a partir do mesmo molde. Você mantém 1 fonte de regras sem misturar código, secrets ou contexto. |
| **2. Comunicação entre projetos via *Cross-Project Messaging* (`--message-mode hub`)** | **Sim, com critério (opt-in)** | `@sw-coordinator` em `loja-pagamentos` avisa `@notif-coordinator` em `loja-notificacoes` que o payload do evento `pix.confirmed` mudou (ou compartilha um ADR via Artifact grant). | Trocam **apenas DMs diretas** (e Artifacts com grant explícito). **Zero** acesso aos arquivos, secrets, SAs, salas de grupo ou broadcasts do projeto vizinho. |
| **3. Agente especialista em projeto dedicado sem Git (`Empty-per-agent`) ou via A2A Bridge** | **Sim, para papéis *staff* / plataforma** | Um projeto `arquitetura-plataforma` (sem repo de código) rodando `@arquiteto-corp` atendendo DMs cross-project — ou expondo agentes entre **Hubs diferentes** via `scion-a2a-bridge` (JSON-RPC A2A). | Concentra conhecimento transversal (normas, segurança, arquitetura) sem dar permissão de escrita ou segredos de nenhum repositório de produto. |
| **4. Gambiarra de 1 único container clonando/editando múltiplos repos** | **Não faça** | Colocar 1 agente no projeto `loja-pagamentos` fazendo `git clone` manual de `loja-notificacoes` com um PAT amplo. | **Quebra o modelo de isolamento** (detalhes abaixo). |

#### Como funciona o *Cross-Project Messaging* (as 3 travas independentes)
Por segurança, mensagens entre projetos vêm **desligadas por padrão**. Para `@sw-coordinator` (`loja-pagamentos`) enviar uma DM para `@notif-coordinator` (`loja-notificacoes`), **todas as 3 travas** precisam estar abertas ao mesmo tempo:

```bash
# Trava 1 — Admin do Hub habilita cross-project globalmente (também libera grants de Artifacts entre projetos):
scion hub messaging set --cross-project-enabled=true --revision <N>

# Trava 2 — Dono do projeto DESTINO define política de entrada (prefira 'members' a 'any'):
#   none    = bloqueia tudo (padrão)
#   members = só aceita agentes cujo humano de origem seja membro ativo (> viewer) no projeto destino
#   any     = aceita qualquer agente elegível do Hub (evite em Hubs multi-equipe)
scion project messaging set --project loja-notificacoes --policy members --revision <N>

# Trava 3 — Remetente recebe modo 'hub' (o destino precisa estar em 'project' ou 'hub'):
scion set-message-mode sw-coordinator hub

# Envio da DM direcional:
scion message --project loja-notificacoes @notif-coordinator \
  "Contrato pix.confirmed v2 aprovado no PR #42; ver Artifact scion://artifact/..."
```

> [!IMPORTANT]
> **Cross-Project é direcional:** se `@notif-coordinator` está em modo `project`, ele consegue **ler** a DM recebida de `loja-pagamentos`, mas **não** pode responder de volta para outro projeto até receber explicitamente `--message-mode hub` (e `loja-pagamentos` também aceitar inbound). Se qualquer uma das 3 travas bloquear, o Hub devolve códigos explícitos (`cross_project_disabled`, `cross_project_inbound_none`, `cross_project_origin_not_member`, `cross_project_sender_mode`).

#### O que quebra se você tentar forçar 1 mesmo agente para vários projetos?
1. **Blast radius de credenciais e SAs:** um prompt injection em um PR de `loja-notificacoes` ganha acesso imediato ao `GITHUB_TOKEN`, às Service Accounts GCP e ao código de `loja-pagamentos`.
2. **Contaminação de contexto e disco:** a memória da sessão, o `/home/scion`, o `/scion-volumes/scratchpad/` e caches misturam convenções, dependências e bugs dos dois sistemas.
3. **Limites de custo e suspensões cruzadas:** `default_max_turns` e `default_max_model_calls` de uma frente drenam a cota da outra — e se o criador sair de um dos projetos (`suspension.held`), a sub-árvore trava para ambos.
4. **Perda de rastreabilidade Git e Verdict Gate:** o Scion gerencia 1 branch/clone primário por container (`scion/<agente>`); múltiplos clones manuais quebram o Durability Push e a amarração de `commit_sha` do Verdict Gate.

> [!TIP]
> **Regra de ouro de escopos no Scion:** compartilhe **moldes** (Templates, Skills e Harness-Configs base) no nível **Global**; mantenha **agentes vivos, secrets, SAs e limites** sempre isolados por **Projeto**; quando dois projetos irmãos precisarem coordenar, use **Cross-Project Messaging (`hub` + `members`)** ou **Artifacts com grant explícito** — nunca divida o mesmo container entre repositórios. *(Veja no Capítulo 10 como o modelo de 4 Eixos e Split-SA reforça essa fronteira.)*

---

## Capítulo 6 — Definindo Agentes: Templates, Skills e Gerenciamento via CLI & `tmux`

Como você ensina um agente a trabalhar do jeito do seu time? No Scion, isso nasce da combinação de **Template** (o cargo) + **Skills** (procedimentos reutilizáveis) + **Task/Brief** (a missão específica).

![Templates, Skills das 4 Origens e Controle via CLI & tmux](assets/04_agents_templates_skills_cli.png)

### 6.1 Anatomia de Um Template (Exemplo Real Simplificado)

Um template é apenas uma pasta com 3 arquivos. Veja como seria um template `sw-developer` simplificado para a `loja-pagamentos`:

```text
templates/sw-developer/
├── system-prompt.md   # Identidade curta: "Você é um desenvolvedor backend Python..."
├── agents.md          # Checklist operacional: rodar pytest, fazer git push contínuo, encerrar via sciontool status
└── scion-agent.yaml   # Quais role_skills montar e limites do papel (SCION_MAX_TURNS, etc.)
```

Exemplo enxuto de `scion-agent.yaml`:

```yaml
name: sw-developer
description: "Implementa slices verticais com testes Prove-It e durability push."
skills:
  - skill://scion/global/software-engineering-process@1.0.0
  - skill://scion/global/agent-state-continuity@1.0.0
env:
  SCION_MAX_DURATION: "2h"
  SCION_MAX_TURNS: "60"
```

> [!WARNING]
> **Pegadinha clássica do Scion:** nunca coloque `image:` esperando trocar o container dentro de um Template — o Scion **ignora `image:` no template**. A imagem Docker sempre mora no **Harness Config** (veja o Capítulo 9).

### 6.2 Skills: As 4 Origens e Onde Elas Pousam no Container

Uma **Skill** segue o padrão aberto [Agent Skills](https://agentskills.io/home): uma pasta `kebab-case` com `SKILL.md` + `references/` e `scripts/` opcionais. No Scion, skills vêm de 4 origens:

1. **Platform Skills:** já vêm embutidas no binário `scion` (ex.: `git-sandbox`, `scion-messaging`).
2. **Hub Skill Bank (padrão offline da nossa plataforma):** skills versionadas publicadas no Hub com validação SHA-256 (`scion skills publish <pasta> --scope global --version 1.0.0`). Podemos anexar uma skill ao **projeto inteiro** (`scion project skills add`) ou carregá-la só em **papéis específicos** (para manter o contexto enxuto abaixo de 1.800 linhas por agente).
3. **Template-mounted (`skills/` dentro do template):** viaja acoplada àquela pasta de template.
4. **Federadas (`gh://...`, `gcp-skill://...`):** puxadas da internet em tempo de execução — **bloqueadas** nos nossos Release Kits offline (`INV-01`, `INV-05`) para evitar risco de supply chain.

Quando o Runtime Broker sobe o container, ele grava as skills fisicamente em:
- **Antigravity:** `/home/scion/.gemini/antigravity-cli/skills/<nome>/SKILL.md`
- **Claude Code:** `/home/scion/.claude/skills/<nome>/SKILL.md`
- **Gemini CLI:** `/home/scion/.gemini/skills/<nome>/SKILL.md`

### 6.3 O Que Existe no Disco Dentro do Container (Anatomia do Filesystem)

![Anatomia do Filesystem no Scion — Isolamento por Container](assets/scion_filesystem_anatomy.png)

Quatro regras práticas do filesystem para nunca perder trabalho:
1. **`.scion/` é somente leitura (`RO`)** dentro do container, e `.scion/agents/` é mascarado com `tmpfs` vazio — um agente **nunca** enxerga arquivos de outro agente. Por isso nossos arquivos editáveis ficam em `.factory/`.
2. **Commit + `git push` contínuo (*Durability Push*):** se um container for deletado, código que ficou só no disco local some. Sempre empurre para o branch remoto.
3. **Estado temporário entre turnos:** filas, caches e anotações de progresso vivem em `/scion-volumes/scratchpad/` (sobrevive a `suspend`/`resume`).
4. **Limpeza Git segura:** use `git clean -fd` (nunca `git clean -fdx`, para não destruir arquivos ignorados úteis de ambiente).

### 6.4 Como Gerenciar Agentes na Prática (Mini-Tutorial CLI + `tmux`)

Abaixo está o kit de sobrevivência completo do CLI `scion` no dia a dia (usando a nossa `loja-pagamentos`):

```bash
# 1. Conectar o CLI ao Hub (apos abrir o tunel IAP para 127.0.0.1:8080)
scion hub add fde-hub http://127.0.0.1:8080
scion hub auth login --hub fde-hub
scion use --hub fde-hub
scion use loja-pagamentos

# 2. Disparar um agente descartavel para testar um endpoint sem bloquear o terminal
scion start dev-pix \
  -t sw-developer \
  --model medium --thinking-level 30 \
  "Crie o endpoint POST /webhooks/pix com validacao HMAC e testes pytest."

# 3. Ver a arvore de agentes vivos e o estado (Phase x Activity)
scion list

# 4. Espiar a tela do agente SEM interromper o trabalho dele
scion look dev-pix -n 40 --plain
scion logs dev-pix

# 5. Mandar uma mensagem assincrona (para textos > 5 KB, use --body-file)
scion message dev-pix "Inclua um teste para chave Pix malformada retornando HTTP 422."

# 6. Entrar no terminal ao vivo do agente (sessao tmux)
scion attach dev-pix
# ATENCAO DENTRO DO TMUX:
#   Ctrl-b d   -> desconecta MANTENDO o agente rodando (NUNCA aperte Ctrl-c para sair!)
#   Ctrl-b [   -> entra em modo scroll com as setas (aperte 'q' para voltar)

# 7. Pausar mantendo contexto vs. parar limpando sessao vs. remover mantendo o branch Git
scion suspend dev-pix                 # pausa preservando conversa (retoma com 'scion resume dev-pix')
scion stop dev-pix                    # encerra sessao (proximo start comeca conversa limpa)
scion delete dev-pix --preserve-branch # sem --preserve-branch, o branch local e apagado!
```

> [!TIP]
> **Rodando `scion attach` dentro do Cloud Shell ou de outro `tmux`?** O `Ctrl-b` pode ser capturado pelo `tmux` externo. Você pode trocar o prefixo no `.tmux.conf` do template para `Ctrl-a`, ou simplesmente usar a aba **Terminals (`Ctrl+3`)** direto na Web UI!

---

## Capítulo 7 — Anatomia de Um Agente do Scion por Dentro (Raio-X de `dev-pix`)

Agora que você já viu como disparar e gerenciar um agente (`scion start dev-pix`), vamos **abrir o container `dev-pix` no meio** para responder cinco perguntas concretas: *de onde vem a imagem oficial? O que acontece no boot antes do modelo receber o primeiro token? Quais arquivos/diretórios o agente lê? Que tools e skills já vêm de fábrica dentro dele — e como chegam lá?*

![Anatomia Completa de Um Agente Scion — Imagens Upstream, Boot PID 1, Leitura e Skills Nativas](assets/07_agent_anatomy_xray.png)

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

#### B. As 10 Platform Skills Nativas (`resources/platform_skills/` no Upstream `v0.4.0-preview.5`)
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

> [!TIP]
> **Exemplo real de um turno de `dev-pix` juntando tudo:** o Broker hidrata `dev-pix` com a imagem `generic-antigravity-runtime@sha256` + `git-sandbox` + `scion-messaging` + `gcp-fde-guardrails` + `loja-pagamentos-repo-conventions`. Durante o código, o hook `sciontool hook` reporta `executing` a cada comando `pytest` (e conta chamadas de modelo no Hub), `sciontool credential-helper` autentica o `git push origin feat/42-pix-webhook` sem vazar token em disco, e ao terminar `dev-pix` executa `sciontool status task_completed "PR #42 pronto"` — disparando a notificação automática para `@sw-coordinator` na Web UI.

---

## Capítulo 8 — Interfaces, Estados (`Phase × Activity`) e Primitivas Nativas

Você não precisa viver no terminal para acompanhar sua fábrica. O Scion `v0.4` traz uma **Web UI completa** com atualização em tempo real (SSE) e primitivas feitas sob medida para trabalho assíncrono humano + agentes.

![Mockup do Scion Web Dashboard, Estados Phase × Activity e Acesso IAP](assets/scion_web_dashboard_map.png)

### 8.1 As 3 Visões da Web UI (e Como Acessar Sem IP Público)

Dentro da Web UI do projeto `loja-pagamentos`, três atalhos cobrem toda a operação:
- **`Ctrl+1` Console (Agents Graph):** árvore viva mostrando quem criou quem (`sw-coordinator` → `dev-pix`, `rev-pix`, `sec-pr42`), o status em tempo real de cada um, Skill Bank, Schedules e fila de Decisions.
- **`Ctrl+2` Native Web Chat:** chat direto com `@sw-coordinator` (ou qualquer agente), chips clicáveis de Artifacts e alternância entre visão **Chat** e **Execution Log**.
- **`Ctrl+3` Terminals:** abre a sessão `tmux` ao vivo no próprio navegador, com links clicáveis para arquivos `/workspace/...`, issues `owner/repo#42` e caminhos `gs://...`.

**Como chegar à Web UI em rede privada GCP (zero IP público):**
- **Via Browser:** deploy do proxy upstream `extras/cloudrun-iap-proxy` no Cloud Run com `--iap` + Direct VPC Egress apontando para a VM privada (`server.auth.mode: proxy`, `provider: iap`).
- **Via CLI:** túnel SSH via IAP (`gcloud compute ssh <HUB_VM> --tunnel-through-iap -- -N -L 8080:127.0.0.1:8080`).

> [!CAUTION]
> **Nunca suba um Hub de produção com `--dev-auth`:** essa flag força bind em `127.0.0.1` e quebra a rede bridge Docker necessária para os containers pegarem tokens GCP de Service Accounts em modo `assign` (lição empírica de `HC-01` e `HC-07`). Nosso Stage 02 usa sempre `--hosted --host 0.0.0.0` + `container_hub_endpoint: "http://scion-hub.internal:8080"`.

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

> [!TIP]
> **Por que o Coordinator usa `--never-suspend`?** Se você rodar `scion suspend --all` para pausar todos os workers no fim do dia, o Coordinator raiz com `--never-suspend` permanece acordado e responsivo no Chat e para o Delta Watcher.

### 8.3 Primitivas Nativas: Decisions, Artifacts, Schedules & Delta Watcher

Em vez de misturar aprovações importantes no meio de centenas de linhas de chat, o Scion oferece primitivas estruturadas:

![Primitivas Nativas do Hub — Decisions, Artifacts e Gatilhos 0-Token](assets/scion_artifacts_and_decisions.png)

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

---

## Capítulo 9 — Harnesses, Configuração de Harnesses, Modelos e Imagens Docker

No Scion, **Template** diz *o que o agente deve fazer*, enquanto **Harness Config** diz *qual motor de IA, qual imagem Docker e quais credenciais Vertex AI ele vai usar*.

![Harness Configs, Roteamento de Modelos Vertex AI e Pilha Docker em 3 Camadas](assets/05_harnesses_models_and_images.png)

### 9.1 Harness vs. Harness Config (`config.yaml` Anotado)

Um **Harness** é o runtime do agente dentro do container (`antigravity`, `claude`, `gemini`, `opencode`, `codex`). Um **Harness Config** é a receita nomeada salva no Hub que une esse harness a uma imagem Docker `@sha256:` imutável e às variáveis Vertex AI:

```yaml
# Exemplo: sw-antigravity-vertex/config.yaml (gerado automaticamente pelo Stage 03)
harness: antigravity
image: us-central1-docker.pkg.dev/meu-hub/factory-images/generic-antigravity-runtime@sha256:9f3a...
auth_selected_type: vertex-ai       # Zero API key estatica! Usa ADC via Service Account.
env:
  GOOGLE_CLOUD_PROJECT: meu-proj-inferencia
  GOOGLE_CLOUD_QUOTA_PROJECT: meu-proj-inferencia   # Critico em topologias de 3 projetos (ADR-013)
  GOOGLE_CLOUD_LOCATION: global
  GOOGLE_GENAI_USE_VERTEXAI: "true"
  AGY_ADC_AUTH: "true"
```

> [!IMPORTANT]
> **Isolamento em Hubs Compartilhados:** se a `loja-pagamentos` declarar um `Dockerfile.customer` próprio, o Stage 03 cria um harness-config com prefixo exclusivo da fábrica (ex.: `sw-loja-pagamentos-a1b2c3-antigravity-vertex`) para nunca sobrescrever a imagem de outras fábricas no mesmo Hub.

### 9.2 Roteamento de Modelos Vertex AI (`small`..`extra-large` + `thinking_level`)

Em vez de fixar versões de modelo no YAML que envelhecem rápido, usamos **tiers semânticos** (`small`, `medium`, `large`, `extra-large`) + `thinking_level` (`0–100`) e **perfis de diversidade**:

| `diversity_profile` | Padrão? | Quem Codifica (`developer`) | Quem Revisa (`code-reviewer` / `security-auditor`) | Pré-Requisito GCP |
| :--- | :--- | :--- | :--- | :--- |
| **`cross-vendor`** | **Recomendado** | `antigravity-vertex` · `extra-large` (`100`) | `claude-vertex` · `large` (`75`) | Aceite manual de Claude no Vertex Model Garden + `claude_model_garden_enabled: true` (checado a `$0` pelo `doctor --mode pre-hub`) |
| **`cross-model`** | Alternativa 1P | `antigravity-vertex` · `extra-large` (`100`) | `antigravity-vertex` · `medium` (`100`, outra família Gemini, zero hardcode) | Apenas Vertex AI Gemini 1P (`claude_model_garden_enabled: false`) |
| **`single-family`** | Lab | `antigravity-vertex` · `extra-large` (`100`) | Mesma família (exige aviso explícito no PR) | Apenas Vertex AI Gemini 1P |

> [!IMPORTANT]
> **Premissa cross-vendor / cross-model sem hardcode de modelos (`ADR-025`, `INV-24`):** nenhum preset chumba versão de modelo. Recomendamos **`cross-vendor`** (Gemini `extra-large` escreve, Claude `large` no Vertex Model Garden revisa). O `/grill-me`, o `wizard` e o `fde-factory doctor --mode pre-hub` checam Org Policies e disponibilidade de Claude a custo `$0` (0 tokens) e, se o cliente ainda não habilitou Claude, pausam com o checklist exato para habilitar antes de seguir — ou permitem trocar explicitamente para **`cross-model`** (1P Gemini `extra-large` vs `medium`). Variantes de esforço (`-high`, `-medium`) contam como a mesma família, por isso o antigo preset `large` agora falha fechado no `emit`, no `validate`, no Stage 03 e no resolvedor `python3 /opt/gcp-fde/factory_onboard.py routing --repo . --role <papel>`, que o Coordinator chama antes de cada `scion start`.

Você pode ajustar **qualquer papel** livremente em `.factory/factory.yaml` (ou durante o `/grill-me`, como colocar `developer` em `medium` com `thinking_level: 30` para reduzir custo/latência). Por segurança (*fail-closed*, `INV-10`), tentar usar `cross-vendor` ou `claude-vertex` com `claude_model_garden_enabled: false` falha antes mesmo de tocar o Hub.

### 9.3 Operação "Normal" do Scion Nativo vs. Customização de Harnesses

Antes de ver como nossa plataforma adiciona ferramentas específicas de um repositório, vale separar claramente **o que o Scion faz "normalmente"**, **o que ele já oferece nativamente para customização manual** e **o que o `gcp-fde-factories` automatiza em cima disso**.

![Como Customizamos Harnesses: Scion Nativo vs. Pipeline gcp-fde-factories](assets/08_custom_harness_pipeline.png)

#### A. Como é a operação "normal" do Scion (zero build)
No uso padrão do Scion open-source, você **não compila nenhuma imagem Docker**:
1. Você instala o binário `scion` (ou sobe o Hub) e o Scion aponta para o registry oficial `ghcr.io/homebrew-scion/`.
2. Ao rodar `scion start`, o Runtime Broker puxa a imagem pronta `scion-<harness>:<versão>` (ex.: `scion-claude:v0.4.0-preview.5`, `scion-gemini-cli:v0.4.0-preview.5`, `scion-opencode:...`).
3. Essa imagem oficial já herda `core-base` (`node:24-trixie-slim`), que traz de fábrica Python, Node, Go, `git >= 2.48`, `gh`, `gcloud`, `gcsfuse`, `kubectl`, `golangci-lint`, `helm` (v3.17.3), Chromium, `ffmpeg`, `chrome-devtools-mcp` e `@playwright/cli`, mais `scion-base` (`sciontool`, `scion`, `tmux`, `USER scion`).
4. Para muitos projetos simples, essa imagem padrão já basta — mas ela é **genérica**: não tem versões pinadas do seu linter (`ruff`, `mypy`, `eslint`), gerenciadores específicos (`poetry`, `pnpm`, `mvn`/`jdk`), ferramentas de domínio (`protoc`, `terraform`, SDKs internos) nem o hardening corporativo da sua organização.

#### B. O que o Scion Nativo já tem para customizar (manualmente)
O Scion **não** prende você ao registry oficial. Ele já oferece **3 mecanismos nativos de customização**:

1. **Reconstruir e hospedar suas próprias imagens (`image-build/` + `image_registry`):**
   - O repositório upstream inclui o orquestrador `image-build/scripts/build-images.sh` (com suporte a Docker local, Podman, GitHub Actions e Google Cloud Build) e aceita variáveis de proxy corporativo (`NPM_REGISTRY` / `NPM_CONFIG_FILE` e `PIP_INDEX_URL` / `PIP_CONFIG_FILE`, injetados como secrets BuildKit sem vazar credenciais na imagem).
   - Depois de publicar as imagens no seu Artifact Registry ou GHCR, você aponta o Scion para lá globalmente ou por profile:
     ```bash
     scion config set image_registry us-central1-docker.pkg.dev/meu-projeto/scion
     ```
2. **Criar, instalar ou editar `harness-config` próprios (`scion harness-config` / alias `hc`):**
   - Um `harness-config` é um pacote versionado contendo `config.yaml` (tipo de harness, `image:`, `auth_selected_type`, `env`, mapeamento MCP), pasta `home/` (dotfiles como `.claude/settings.json` ou `.gemini/settings.json`), `provision.py` e `dialect.yaml`.
   - Você pode instalar de um repo Git/caminho local (`scion harness-config install github.com/minha-org/scion-harnesses/...`), puxar um padrão (`scion harness-config pull ...`), editar e sincronizar no Hub (`scion harness-config sync <nome> --scope global`).
3. **Override direto da imagem (cadeia oficial de precedência — 5 níveis):**
   1. Flag CLI **`--image`** no `scion start` *(maior prioridade)*
   2. Campo `image` em **`profiles.<nome>.harness_overrides`** no `settings.yaml`
   3. Campo `image` no **`--config`** inline do agente
   4. `harness_configs.<nome>.image` no `settings.yaml` ou o campo `image:` no **`config.yaml`** do `harness-config`
   5. Reescrita de prefixo por **`image_registry`** *(menor prioridade)*

> [!WARNING]
> **2 pegadinhas reais do Scion nativo ao customizar harnesses (`v0.4.0-preview.5`):**
> 1. **Template não escolhe imagem:** se você escrever `image:` dentro de um `scion-agent.yaml` de Template, o Scion **ignora com warning**. A regra de arquitetura do Scion é estrita: *Template define o cargo/prompt; Harness Config e Settings definem a imagem*.
> 2. **Quando uma mudança no `harness-config` chega a um agente já vivo:** o bundle de provisionamento (`config.yaml` e `provision.py`) é re-hidratado a cada `scion start`, mas arquivos dentro de `home/` (ex.: `.claude/settings.json`) só são copiados na **criação** ou ao **reencarnar** o agente (`reincarnate`).

#### C. O que muda do Scion Nativo para o `gcp-fde-factories`

| Dimensão | Scion Nativo (Normal ou Custom Manual) | Plataforma `gcp-fde-factories` |
| :--- | :--- | :--- |
| **Descoberta do que falta no repo** | Manual: você percebe quando o agente falha com `command not found`. | **Automática (`< 2 s`, 0 tokens):** `factory_onboard.py scan` cruza manifests/CI do repo contra `packs/<pack>/toolchain-manifest.json`. |
| **Quando gerar imagem extra** | Decisão manual por tentativa e erro. | **Árvore determinística:** `0` faltantes → zero Dockerfile extra; faltantes leves → `Dockerfile.customer`; faltantes pesados de QA → `Dockerfile.customer-tester` separado. |
| **Camada intermediária do pack** | Só `core-base` → `scion-base` → `scion-<harness>`. | Acrescenta **Camada 2** (`core-gcp-fde/images/base.Dockerfile` + pack): `gh`/`git-lfs` pinados, `core.hooksPath=/dev/null`, `HUSKY=0`, `PATH` fixo em bash/zsh e ferramentas do pack. |
| **Segurança do Dockerfile custom** | Responsabilidade 100% do autor. | **Linter estrito de 4 regras** (`ADR-020`, fail-closed) + build isolado em Sandbox (`sandbox_builder`) + teste `--network=none` como `USER scion` + wrapper PID 1 (`HC15-F2`). |
| **Multi-fábrica (1 Hub → N repos)** | Risco de sobrescrever `harness-config` global se não nomear manualmente. | **Namespace automático por fábrica:** `<pack>-<slug>-<hash6>-antigravity-vertex` (e `-tester-`) + digest `@sha256:` imutável. |
| **Evolução no Dia 2** | Você precisa lembrar de atualizar imagens quando o time adota nova lib/CLI. | **`factory_onboard.py drift`** compara o repo atual contra `.factory/factory.yaml` e aponta novos binários adicionados. |

---

### 9.4 Como o `gcp-fde-factories` Identifica, Decide e Inclui Coisas Customizadas

Nossa pilha de containers usa **3 camadas imutáveis (`@sha256:`)**:
1. **Camada 1 — Imagem Lean de CI (`<pack>-runtime@sha256`):** baseada em `python:3.12-slim-bookworm`, usada só pelos Verdict Gates e Janitors no GitHub Actions.
2. **Camada 2 — Imagem de Harness do Pack (`<pack>-antigravity-runtime@sha256`):** construída por `stage-release-kit.sh` sobre a imagem oficial do Scion + `core-gcp-fde/images/base.Dockerfile` (`gh`, `git-lfs`, bloqueio de git hooks maliciosos `core.hooksPath=/dev/null` e `HUSKY=0`, persistência de `/opt/gcp-fde/.venv/bin` em bash e zsh) + dependências do pack declaradas em `packs/<pack>/toolchain-manifest.json`.
3. **Camada 3 — `.factory/Dockerfile.customer` (e opcional `.factory/Dockerfile.customer-tester`):** camada **condicional e exclusiva daquele repositório**, criada somente quando o repositório precisa de algo que não existe na Camada 2.

#### Passo 1 — Como identificamos o que falta (Dia 0 com `scan` e Dia 2 com `drift`)
Quando o seu AI Coding Agent roda `factory_onboard.py scan --repo ~/loja-pagamentos`, o scanner (`scripts/lib/onboard_scanner.py`) lê manifests (`pyproject.toml`, `package.json`, `go.mod`, `pom.xml`, `.python-version`, `.nvmrc`), workflows de CI e Makefiles em `< 2 s` (0 tokens LLM) e compara o conjunto de binários detectados com `baked_binaries` de `packs/<pack>/toolchain-manifest.json`, separando tudo em **4 baldes determinísticos**:

| Balde do Scanner | Critério | O Que Acontece no `emit` |
| :--- | :--- | :--- |
| **`baked_binaries`** | Já está pré-instalado na Camada 2 do pack (ex.: `python`, `uv`, `pytest`, `git`, `jq`, `curl`, `bash`; no `adk` também `adk`, `agents-cli`, `a2a-sdk`). | **Nada a fazer.** Nenhum Dockerfile extra é gerado. |
| **`missing_binaries`** | Falta na Camada 2 e está na **allowlist de 12 receitas pinadas** (`scripts/lib/dockerfile_recipes.py`). | Gera `.factory/Dockerfile.customer` automaticamente, resolvendo pré-requisitos em ordem topológica (ex.: pedir `pnpm` instala `node` antes; pedir `mvn` instala `jdk` antes). |
| **`heavy_test_binaries`** | Ferramentas pesadas de QA/E2E (`playwright`, `playwright-node`, e no pack `adk` também `jdk`/`mvn` quando usados em testes). | **Isola em `.factory/Dockerfile.customer-tester`** (herdando da imagem core), atribuída **apenas aos papéis `qa-tester` e `test-engineer`** — mantendo devs, revisores e coordenador leves e rápidos. |
| **`unsupported_binaries`** | Binário detectado que **não** está nas 12 receitas automáticas (ex.: `protoc`, `cargo`, `terraform`, CLI corporativo interno). | Registra um item **`GAP-TOOLCHAIN-<BIN>`** no backlog e alerta o usuário na entrevista `/grill-me` (Pergunta 6) para adicionar a receita manual em `.factory/Dockerfile.customer` + `toolchain.verify_binaries`. |

> [!TIP]
> **Allowlist das 12 receitas automáticas pinadas (`INSTALL_RECIPES`):** `poetry`, `ruff`, `mypy`, `node`, `npm`, `pnpm`, `eslint`, `playwright`, `playwright-node`, `go`, `jdk` e `mvn`. Todas já embutem versões fixas, permissões corretas para `USER scion` (como `PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers` com `chmod -R a+rX`) e comandos de smoke-check.

#### Passo 2 — Exemplos concretos de decisão na `loja-pagamentos`
- **Cenário A — API Python simples só com `pytest`:** `missing_binaries: []` e `heavy_test_binaries: []`. **Nenhuma Camada 3 é criada** (o `emit` nem exige `--pack-image`) e todos os agentes usam direto `generic-antigravity-runtime@sha256` da Camada 2.
- **Cenário B — `loja-pagamentos` usa `ruff`, `mypy` e testes E2E com `playwright`:** `scan` classifica `missing_binaries: [mypy, ruff]` e `heavy_test_binaries: [playwright]`. O `emit` gera **dois arquivos**:
  - `.factory/Dockerfile.customer` (instala `mypy` + `ruff`, vira o harness padrão dos devs/revisores).
  - `.factory/Dockerfile.customer-tester` (herda o anterior e instala `playwright` + Chromium em `/opt/playwright-browsers`, usado exclusivamente pelo harness `-tester-` de `qa-tester` / `test-engineer`).
- **Cenário C — `loja-pagamentos` precisa de algo específico fora das 12 receitas (ex.: `protoc` ou CLI interno):** você (ou seu AI Coding Agent) escreve/edita `.factory/Dockerfile.customer` manualmente, declara o comando em `toolchain.verify_binaries` no `.factory/factory.yaml` e valida antes do commit com:
  ```bash
  python3 core-gcp-fde/scripts/factory_onboard.py validate-dockerfile \
    --dockerfile ~/loja-pagamentos/.factory/Dockerfile.customer \
    --verify-binaries "ruff --version,protoc --version" --strict
  ```
- **Cenário D — Dia 2 (o time adiciona uma nova ferramenta meses depois):** rode `factory_onboard.py drift --repo ~/loja-pagamentos`. O detector (`detect_repo_drift()`) compara o scan atual com `.factory/factory.yaml`, acusa `New repository binaries detected since onboarding`, você atualiza `.factory/Dockerfile.customer` num PR e roda Stage 03 `apply` para rebuildar e re-pinar o `@sha256:`.

---

### 9.5 Pipeline Seguro de Build & Pin no Stage 03 (`ADR-020` & `HC15-F2`)

Exemplo real de `.factory/Dockerfile.customer` aprovado pelas **4 regras fail-closed** do linter (`scripts/lib/dockerfile_linter.py`):

```dockerfile
# Regra 1: base herdada por digest @sha256 (ou ARG BASE_IMAGE injetado pelo Stage 03)
ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# Regra 2: zero curl|sh (inclusive em heredocs), zero secrets em ENV/ARG e zero COPY .env
USER root
RUN pip install --no-cache-dir ruff==0.9.9 mypy==1.15.0

# Regra 3: retornar obrigatoriamente para USER literal nao-root (scion)
USER scion
# Regra 4: smoke-check apos USER scion executando cada comando de toolchain.verify_binaries
RUN ruff --version && mypy --version && sciontool --version
```

Quando você executa `deploy/03-hub-bootstrap/bootstrap-hub-project.sh apply`, o pipeline protege o Hub em **6 etapas automáticas**:
1. **Contexto limpo do Git:** faz `git archive origin/<base_branch>` — arquivos locais não commitados no laptop nunca entram no build.
2. **Linter estrito por padrão (`strict_dockerfile=True`):** qualquer violação das 4 regras bloqueia o `apply` antes de chamar o Cloud Build.
3. **Build isolado no projeto Sandbox (`sandbox_builder` SA):** a imagem do cliente é compilada e armazenada no Artifact Registry do **Sandbox** (nunca com a SA do Hub). Em topologias de 2 projetos sem Sandbox, o script falha fechado até você confirmar explicitamente com `--allow-hub-customer-image-build`.
4. **Verificação offline (`docker build --network=none`):** gera `.scion-verify.Dockerfile` rodando cada comando de `toolchain.verify_binaries` como `USER scion` sem acesso à rede — provando que tudo roda sem root e sem baixar nada em runtime.
5. **Wrapper PID 1 *metadata-only* (`HC15-F2`):** após a verificação offline passar, o Stage 03 empilha `.scion-runtime.Dockerfile` contendo apenas `FROM <imagem-verificada>` + `USER root` (**zero `RUN`**). Por quê? Porque o entrypoint PID 1 do Scion (`sciontool init`, Capítulo 7) precisa iniciar como root por milissegundos para remapear `SCION_HOST_UID/GID` em `/workspace` e `/home/scion`, e imediatamente dropar privilégios para `USER scion` antes de lançar o harness!
6. **Pin `@sha256:` com namespace exclusivo no Hub:** resolve o digest imutável da imagem compilada e sincroniza harness-configs exclusivos daquela fábrica (`sw-loja-pagamentos-<hash6>-antigravity-vertex` e, se houver `tester_dockerfile`, `sw-loja-pagamentos-<hash6>-tester-antigravity-vertex`), garantindo isolamento total entre múltiplas fábricas no mesmo Hub.

---

# Bloco III — Segurança, Identidade GCP e Isolamento em Profundidade

## Capítulo 10 — Modelo de Segurança: 4 Eixos Ortogonais, Zero-Key e Split-SA

Dar permissão de administrador a um agente de IA é um risco clássico: se uma issue maliciosa ou um arquivo do repositório injetar instruções (*prompt injection*), o agente poderia criar recursos caros, exfiltrar segredos ou mexer em produção.

O Scion + `gcp-fde-factories` neutralizam esse risco combinando **quatro fronteiras independentes** — chamadas de **Os 4 Eixos Ortogonais** — mais a segregação de Service Accounts no GCP (**Split-SA**).

![Landing Zone GCP, 4 Eixos Ortogonais e Isolamento Split-SA Zero-PII](assets/gcp_landing_zone_and_split_sa.png)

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

---

# Bloco IV — Usando o `gcp-fde-factories` na Prática

## Capítulo 11 — Como Um Usuário Configura e Opera Uma Fábrica Usando Um AI Coding Agent

Você **não** precisa decorar o schema de `.factory/factory.yaml` nem montar arquivos de onboarding na mão. O fluxo oficial da plataforma foi desenhado para você operar **junto com o seu AI Coding Agent favorito** (Antigravity, Gemini CLI, Claude Code ou Cursor) usando a skill [core-gcp-fde/skills/factory-onboard/SKILL.md](../core-gcp-fde/skills/factory-onboard/SKILL.md).

![Jornada Completa com AI Coding Agent + /grill-me + Blueprint Summary](assets/06_ai_coding_agent_onboarding_flow.png)

### 11.1 Pré-Requisitos em 30 Segundos
1. Clone `gcp-fde-factories` e o repositório do cliente (ex.: `~/loja-pagamentos`) na sua máquina.
2. Abra seu **AI Coding Agent** com acesso a ambos os diretórios (ou instale a skill `core-gcp-fde/skills/factory-onboard/SKILL.md` no agente).
3. Envie um prompt direto como:
   > *"Siga a skill `core-gcp-fde/skills/factory-onboard/SKILL.md` deste repositório para configurar uma fábrica autônoma para o repositório `~/loja-pagamentos`."*

### 11.2 Passo a Passo de Uma Sessão Real (Exemplo `loja-pagamentos`)

#### Passo 1 — Scan `< 2 s` & Brownfield Sanity Check (0 Tokens, Sem `jsonschema`)
O agente cria um diretório temporário privado (`mktemp -d`) e roda o scanner determinístico:

```bash
DRAFT_DIR="$(mktemp -d)" && DRAFT="${DRAFT_DIR}/factory-draft.yaml"
python3 core-gcp-fde/scripts/factory_onboard.py scan \
  --repo ~/loja-pagamentos --pack generic --roster-preset lean --emit-draft "$DRAFT"
python3 core-gcp-fde/scripts/factory_onboard.py scan \
  --repo ~/loja-pagamentos --pack generic --summary
```

Antes de fazer qualquer pergunta, o agente lê os workflows de CI detectados e te mostra a tabela **Brownfield Discovery Sanity Check** (stacks, pins de versão, comandos `lint`/`test`, binários faltantes, `AGENTS.md` existente e eventuais hazards). Se alguma inferência estiver errada, você corrige ali mesmo.

#### Passo 2 — Entrevista `/grill-me` Enxuta (2 Blocos · 8 Perguntas)
O agente nunca re-pergunta o que já descobriu no CI. Ele conduz 2 blocos curtos:
- **Bloco 1 (Product Owner — 4 perguntas):**
  1. Missão em 1 frase + pelo menos 1 não-objetivo explícito + escopo (repo inteiro ou subpasta de monorepo).
  2. Tamanho do time: **`lean` (5 papéis — padrão, mais rápido e barato)** ou `full` (15–16 papéis, mais completo e mais caro).
  3. Invariantes que nenhum PR pode quebrar + 1–3 tarefas iniciais da Wave-1.
  4. Autonomia (`supervised` ou `standard`), `max_wip` e se quer ligar o External Delta Watcher (`factory:ready`).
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

# 3. Validar tudo fail-closed (schema, confirmed_by, AGENTS.md <= 6 KB, links, colisoes, Dockerfile):
python3 core-gcp-fde/scripts/factory_onboard.py validate --repo ~/loja-pagamentos
```

Nenhum arquivo legado da `loja-pagamentos` é destruído: o `AGENTS.md` existente recebe apenas um bloco cirúrgico (`<= 6 KB`) entre marcadores `<!-- gcp-fde-factory:start/end -->`, o `CLAUDE.md` ganha bridge `@AGENTS.md`, e todas as configurações da fábrica vivem consolidadas em **um único `.factory/factory.yaml`**.

#### Passo 5 — Merge do PR → Stage 03 `apply` → Operar a Fábrica
Depois que o PR de onboarding é mergeado em `origin/main`:

```bash
# Phase A (1x por Hub — pule se o Hub ja foi inicializado para outra fabrica):
/tmp/generic-kit/bootstrap/bootstrap-hub-project.sh platform-init \
  --kit /tmp/generic-kit --hub http://127.0.0.1:8080 --landing-zone /tmp/landing-zone-outputs.json

# Phase B (1x por fabrica — funciona ate em estacoes SEM Docker local se SCION_HUB_TOKEN estiver exportado!):
/tmp/generic-kit/bootstrap/bootstrap-hub-project.sh apply \
  --kit /tmp/generic-kit --hub http://127.0.0.1:8080 \
  --landing-zone /tmp/landing-zone-outputs.json \
  --repo ~/loja-pagamentos
```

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

## Capítulo 12 — Conceitos do `gcp-fde-factories` (Alto Nível → Detalhes & Dia 2)

Agora que você domina o Scion e o fluxo com AI Coding Agent, aqui está o mapa estrutural completo do que existe dentro deste repositório — começando do alto nível e descendo até a operação do Dia 2.

![Arquitetura em 4 Camadas, Packs lean vs. full e Motor Kaizen Closed-Loop](assets/scion_template_anatomy.png)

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

> [!NOTE]
> **FinOps Nativo do Scion & Custo Estimado (`ADR-026`, `INV-25`):** o **freio real-time em tokens** combina os limites por agente (`default_max_turns`, `default_max_model_calls`, `default_max_duration` — encerrando com `exitCode=10`) com os **Token Budgets nativos por projeto** (`limits.token_budgets`: `llm_tokens_per_project_day` e `llm_tokens_per_project_month`, ação `pause_new` / `suspend_and_pause` / `notify_only`, reset automático às `00:00 UTC` / **`21:00 BRT`** do dia anterior e desbloqueio emergencial via `:override`). Todos os valores em USD são **estimativas por preço público de lista da Vertex AI** (`core-gcp-fde/data/model-pricing.yaml`) — nunca fatura do Cloud Billing.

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

### 12.3 Motor Kaizen Closed-Loop na Prática (Exemplo Completo na `loja-pagamentos`)

Fábricas de software degradam se falhas repetidas de CI, retrabalho de revisão e erros de ferramenta não forem eliminados na raiz — mas deixar um LLM lendo logs o dia inteiro queima cota e gera PRs barulhentos. Por isso nosso motor **Kaizen Closed-Loop** (`ADR-007`, `INV-11`) separa **coleta determinística (0 tokens)**, **diagnóstico governado em `--role baseline`** e **verificação automática com critério de rollback no ciclo seguinte**.

![Uma Noite do Kaizen Analyst na loja-pagamentos — Loop Fechado 00:00 BRT](assets/10_kaizen_closed_loop_walkthrough.png)

Abaixo está uma **noite completa de operação real** do `kaizen-analyst` no nosso exemplo fictício **`loja-pagamentos`**, cobrindo praticamente todos os mecanismos da engine:

#### Passo 1 — `00:00 BRT`: Disparo, Escopo de Permissões e Coleta 0-Token (`kaizen_collect.py`)
1. O schedule **`daily-kaizen`** (`0 0 * * * America/Sao_Paulo`, desabilitável via `kaizen.enabled: false`) acorda `@sw-coordinator` (`--wake`).
2. `@sw-coordinator` cria o agente efêmero `kaizen-2026-12-01` com **`-t sw-kaizen-analyst --role baseline`** (usando SA `factory-worker` ou, se `kaizen.enable_gcp_obs: true`, a SA read-only `kaizen-viewer`).
3. Em **`--role baseline`**, o analista **não tem permissão para criar agentes, alterar templates/skills no Hub nem fazer merge** — qualquer tentativa retorna `HTTP 403`.
4. Antes de gastar qualquer raciocínio de LLM, ele roda o coletor determinístico (0 tokens):
   ```bash
   python3 /opt/gcp-fde/kaizen_collect.py \
     --repo . \
     --toolchain-manifest /opt/gcp-fde/generic-toolchain-manifest.json \
     --history-dir .factory/kaizen/snapshots \
     --out /scion-volumes/scratchpad/kaizen-snapshot.json
   ```
5. O script produz um snapshot compacto validado por `schemas/kaizen-snapshot.schema.json`, degradando graciosamente se alguma fonte opcional estiver desligada (`skipped` nunca bloqueia a coleta):

```json
{
  "sources_status": {
    "hub_metrics": "ok", "scion_control_plane": "ok", "github_ci": "ok",
    "scratchpad": "ok", "repo_drift": "ok", "gcp_observability": "skipped"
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
# Gera resumo por PR em Markdown (<!-- scion-factory -->), payload opcional do Verdict e quality_metrics:
python3 /opt/gcp-fde/pr_unit_economics.py \
  --repo . --since auto --pr-number 17 \
  --out-md /tmp/pr-17-economics.md \
  --out-verdict-summary /tmp/pr-17-verdict-summary.json \
  --out-quality-metrics /tmp/pr-17-quality.json --task-id BM-GENERIC-01 --pass-at-1
```

- **Honestidade de Medição (`null` preservado):** se o harness operar em modo `calls_only` (como observado ao vivo em `agy 1.5.20` no `Q-02`, quando o tailer SQLite detecta drift de schema) ou usar um modelo fora da tabela pública GA (`core-gcp-fde/data/model-pricing.yaml`), o coletor **nunca inventa `0` tokens nem `$0.00`** — preserva `null` em tokens/USD enquanto continua reportando `model_calls`, `phase_calls` e `rework_call_ratio`.
- **Aviso Obrigatório de Preço:** todo valor em USD calculado por `core-gcp-fde/data/model-pricing.yaml` carrega `pricing_basis: "public_list_estimate_not_invoice"` — trata-se exclusivamente de estimativa baseada em **preço público de lista do Vertex AI**, nunca da fatura real ou de acordos comerciais do cliente no Cloud Billing.
- **Não-Bloqueante no Verdict Gate (`INV-22`) & Zero Loop de Eco (`INV-19`):** `issue_number` e `tokenomics_summary` em `schemas/verdict.schema.json` são opcionais e informativos (telemetria malformada emite aviso e é descartada sem jamais quebrar a verificação de integridade do PR), e o comentário Markdown sempre abre com `<!-- scion-factory -->` para que o Delta Watcher ignore o próprio comentário.
- **Visão longitudinal opcional:** esses números ficam no Git (comentário do PR, `.factory/verdicts/` e `.factory/kaizen/snapshots/`). Para comparar 12 meses entre vários repositórios do mesmo Hub, o operador liga o Plano Analítico BigQuery opt-in (veja a seção **12.5**). O `kaizen-analyst` continua 100% local: ele nunca exporta para o BigQuery, porque a SA dele não tem escrita.

#### Passo 2 — Checagem Closed-Loop Primeiro (`kaizen_verifier.py` + Anti-Reward-Hacking)
A **primeira obrigação** do `kaizen-analyst` é ler `proposal_verifications` antes de propor qualquer novidade:
- **`KZ-2026-11-24-01` → `verified_pass`:** o PR #38 (marcado com `Kaizen-Ref: KZ-2026-11-24-01`) atingiu a janela de 5 PRs reduzindo rodadas de revisão de `3.4 → 1.6`. Melhoria confirmada!
- **`KZ-2026-11-27-02` → `invalidated_regression`:** o PR #41 encurtou instruções para acelerar o `avg_lead_time_hours`, mas derrubou `live-gcp-verified` em `-12%` (acima da tolerância de `5%`). O guardião **anti-reward-hacking** invalida a melhoria e força o analista a colocar o `git revert 8c41e9a2...` **no topo do relatório** — nunca aceitamos "ganhar velocidade" enfraquecendo `code-reviewer`, reduzindo `evals/` ou relaxando IAM/Sandbox.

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
- **Permissões × Governança GitOps:** embora no Scion `v0.4` o Coordinator (`--role full`) possua tecnicamente `project:template:write` e `project:skill:write` no escopo do projeto (nunca no catálogo global e sem `delete`), na nossa plataforma **toda mudança permanente nasce via no máximo 1 PR focado** com o trailer **`Kaizen-Ref: KZ-2026-12-01-01`** aguardando **aprovação/merge humano**. Assim preservamos o Git como fonte única da verdade (zero drift) e permitimos que o `kaizen_verifier.py` detecte o merge e meça o impacto real automaticamente na noite seguinte.
- **Regras exclusivas do time sem forkar o pack (`overlay_skills`):** quando o time aprova uma skill específica (ex.: `skills/pix-bacen-rules/SKILL.md`), basta declará-la em `overlay_skills` no `.factory/factory.yaml` e rodar `bootstrap-hub-project.sh overlay-sync` para publicá-la no Hub sem tocar nos packs L1/L2.
- **E sugerir novos agentes / papéis?** O Kaizen já sugere ativar papéis existentes do pack (`roster.enabled_roles`) ou escalar `reviewer_replicas` (Degrau 2); propor a criação de um **template inédito do zero** fica hoje como recomendação textual no relatório/Artifact para decisão e autoria humana.

### 12.4 Painel de Bolso & Triage Rápido do Dia 2

> [!IMPORTANT]
> **Regra #1 de Triage:** nunca delete e recrie um agente travado como primeira reação (você pode perder alterações não enviadas). Inspecione sempre com `scion look <agente>` e `scion logs <agente>` primeiro.

| Sintoma | Causa Mais Provável | Ação Correta |
| :--- | :--- | :--- |
| **`403 Permission denied` no Vertex AI (3 projetos)** | Faltou `GOOGLE_CLOUD_QUOTA_PROJECT=<inf_proj>` (`ADR-013`) ou cota/role `vertexInferencePredict`. | Exporte `SCION_HUB_TOKEN`, rode `bootstrap-hub-project.sh apply --landing-zone ...` e confirme `SET PROJECT ENV:`. |
| **`403` no Cloud Run / Agent Engine ao anexar SA** | Org policy `disableCrossProjectServiceAccountUsage` bloqueou SA de outro projeto. | Use `<name_prefix>-adk-runtime@<sbx>` (`ADR-013`) ou topologia de 1 projeto. |
| **`PREFLIGHT FAILED: lifecycle.never_suspend`** | Experimento desligado em Hub compartilhado (`existing_hub: true`). | Rode Phase A `platform-init` (ou passe `--allow-hub-experiment-enable` como admin do Hub). |
| **`APPLY FAILED: Hub project slug already exists`** | Proteção contra vínculo silencioso em Hub compartilhado (`H2`). | Confirme explicitamente passando `--project <slug>` (e `--broker <id>` se houver múltiplos brokers). |
| **`LIMITS_EXCEEDED`** | Agente bateu `default_max_turns`, `default_max_model_calls` ou `default_max_duration`. | Revise progresso com `scion look`, ajuste o teto se fizer sentido e envie `scion message <agente> "continue"`. |
| **Prompt `y/n` travado no TTY** | Ferramenta interativa aguardando confirmação. | Envie `scion keys <agente> "Enter"` (uma tecla por chamada; nunca `--raw`). |
| **`error (crashed)` / exit `137`** | OOM ou falha de processo pesado. | Tente `scion resume --force <agente>` ou isole builds pesados em `Dockerfile.customer-tester`. |
| **`no_runtime_broker` (422)** | Reconexão temporária após restart da VM. | Aguarde 30–60 s e confira `scion runtime-broker status`. |
| **`skill_resolution_failed`** | Skill ausente no Skill Bank ou symlink proibido. | Confira `scion skills list` e re-execute `bootstrap-hub-project.sh apply`. |
| **Workers deletados caem em `unattributed_overhead`** | `server.hub.soft_delete_retention` não configurado no Hub (`Q02-F2`). | Rode `scion hub settings set server.hub.soft_delete_retention 168h` (ou Phase A `platform-init`). |
| **`unit_economics` exibe `calls_only` e tokens `null`** | Harness degradou para contagem de chamadas (ex.: `agy 1.5.20`) ou modelo sem preço público GA. | Comportamento esperado e honesto (`INV-22`): use `model_calls` / `phase_calls` e nunca trate `null` como `0`. |
| **`::warning title=BigQuery export::` no Verdict Gate** | Imagem runtime antiga sem `/opt/gcp-fde/bq_export.py`, falha de WIF em `FACTORY_BQ_WRITER_SA_EMAIL` (inclusive `bigquery_wif_workflow_refs` fixado só no branch padrão) ou dataset ausente. | Não bloqueia o PR (`INV-18`) e o Git JSON segue como fonte de verdade. Atualize o digest da imagem runtime, rode `fde-factory doctor --mode post-hub` e reexporte com `bq_export.py` (o `MERGE` é idempotente). |
| **`terraform apply` falha ao criar o dataset BigQuery com CMEK** | A permissão da chave KMS para o agente de serviço do BigQuery ainda não propagou (cerca de 60 s) ou a chave está em outra localização. | Rode `terraform apply` mais uma vez. Se persistir, use uma chave na mesma localização de `bigquery_location`. |

**Teardown *bottom-up* (até `$0`, `INV-16`):** confirme `git push` de todas as branches → encerre workers → `eng-manager` → `<prefix>-coordinator` → faça backup opcional (`bootstrap-hub-project.sh backup`) → destrua Stage 02 primeiro, depois Stage 01. Com `enable_bigquery_analytics = true`, aplique antes `bigquery_force_destroy = true` no Stage 01, porque as tabelas core têm `deletion_protection`.

### 12.5 Plano Analítico BigQuery Opcional e Playbooks do PO (`ADR-024`)

O Git guarda o Veredito, o snapshot do Kaizen e o comentário de Unit Economics de cada PR. Isso basta para revisar **um** PR. Mas a PO da `loja-pagamentos`, que divide o Hub com outras 4 fábricas, quer respostas de 12 meses: *"o custo por PR verificado caiu depois do `KZ-2026-11-24-01`?"* ou *"quais testes oscilam no mesmo commit?"*. Para isso existe o **Plano Analítico BigQuery opt-in** (`ADR-024`, `INV-23`), desligado por padrão (`enable_bigquery_analytics = false`).

#### O que o Stage 01 cria (só com `enable_bigquery_analytics = true`)

| Recurso no `hub_project_id` | Detalhe |
| :--- | :--- |
| **Dataset core `factory_analytics`** (`bigquery_dataset_id`) | Localização padrão igual a `region`, time travel de 7 dias, expiração de partição padrão de 365 dias e CMEK opcional (`bigquery_kms_key_name`). |
| **Dataset `factory_analytics_staging`** | Tabelas efêmeras de carga com TTL de 1 h. |
| **4 tabelas particionadas** | `unit_economics_work_items` (`snapshot_date`), `pr_verdicts` (`created_at_utc`), `eval_and_test_cases` (`executed_at_utc`) e `kaizen_proposals_lifecycle` (`proposed_at_utc`). |
| **2 views** | `v_po_weekly_summary` e `v_flaky_tests_30d` (todos os valores em USD são estimativas por preço público de lista, `ADR-026`). |
| **SA `<prefix>-bq-writer@` + Custom Role `factoryAnalyticsWriter`** | Única escritora, com 3 permissões sem delete (`bigquery.tables.get`, `tables.getData`, `tables.updateData`). Matriz completa de quem lê e quem escreve na seção 10.3. |

#### Como os dados chegam (sem nunca quebrar o PR)

1. **Verdict Gate (CI):** depois do `VERDICT PASS`, o job impersona `<prefix>-bq-writer@` via WIF e roda `/opt/gcp-fde/bq_export.py --verdict ... --strict-bq` na imagem runtime por digest. O step usa `timeout-minutes: 5` e `continue-on-error: true`. Em qualquer falha, ele mostra `::warning title=BigQuery export::` e uma linha no `$GITHUB_STEP_SUMMARY`, sem bloquear o PR. Além do `GCP_WIF_PROVIDER` que o gate já usa, basta configurar as variáveis de repositório `FACTORY_BQ_PROJECT`, `FACTORY_BQ_DATASET` e `FACTORY_BQ_WRITER_SA_EMAIL`.
2. **Operador (estação de trabalho):** exporta snapshots do Kaizen, propostas, JUnit e relatórios de eval com `kaizen_collect.py --export-bq` ou `bq_export.py`, impersonando a SA como membro de `analytics_writer_operator_members`. Nunca dentro dos containers dos agentes.
3. **Ingestão Zero-PII:** allowlist por coluna, enums, hash do trecho parametrizado do nome do caso e detecção de CPF/CNPJ/telefone e segredos. Sem `--strict-bq`, uma linha suspeita vai para quarentena (`rows_rejected`) e a exportação segue. Depois vêm a carga em lote gratuita no `_staging`, o `MERGE` idempotente limitado por partição e por `maximumBytesBilled` e a limpeza do staging. Streaming insert nunca é usado, e reexportar o mesmo artefato não duplica linhas.

```bash
# Operador: pre-visualiza as linhas sanitizadas e o MERGE sem rede (remova --dry-run para gravar)
python3 /opt/gcp-fde/bq_export.py \
  --bq-project <HUB_PROJECT_ID> --bq-dataset factory_analytics \
  --repo-slug owner/loja-pagamentos --pack generic \
  --snapshot .factory/kaizen/snapshots/2026-12-01.json \
  --verdict .factory/verdicts/pr-17.json \
  --junit-xml reports/junit.xml --eval-report reports/golden-eval.json \
  --run-attempt 1 \
  --impersonate-sa <prefix>-bq-writer@<HUB_PROJECT_ID>.iam.gserviceaccount.com \
  --dry-run
```

#### Playbooks do PO (zero frontend para manter)

Pré-requisito: a PO está em `analytics_viewer_members`, que recebe `roles/bigquery.jobUser` no Hub e `roles/bigquery.dataViewer` no dataset.

1. **Looker Studio:** Criar → Fonte de dados → conector **BigQuery** → projeto `<HUB_PROJECT_ID>` → dataset `factory_analytics` → view `v_po_weekly_summary`. Use as credenciais do leitor (*Viewer's credentials*) para cada PO consultar com o próprio IAM. Gráfico sugerido: série temporal de `verified_prs` e `estimated_cost_usd` por `week_start`, com filtro por `repo_slug`.
2. **Connected Sheets:** no Google Sheets, Dados → Conectores de dados → Conectar ao BigQuery → `factory_analytics.v_flaky_tests_30d`. Monte uma tabela dinâmica por `suite_name` com `same_commit_flips` e agende a atualização semanal.
3. **Conversational Analytics do BigQuery:** crie um *data agent* que enxerga **só as 2 views** (nunca as tabelas brutas). Dê instruções como *"`estimated_cost_usd` é estimativa de preço público de lista, não fatura"* e *"nunca some `unit_economics_work_items` entre snapshots"*. Pergunta de exemplo: *"Quais 5 testes da loja-pagamentos mais oscilaram no mesmo commit nos últimos 30 dias?"*

> [!WARNING]
> **Nunca some `unit_economics_work_items` entre snapshots.** Cada linha cobre uma janela móvel (`window_label`, ex.: `7d`). Somar snapshots diários conta o mesmo token várias vezes. Use `v_po_weekly_summary`, que já guarda só o snapshot mais recente de cada semana.

#### Consultas SQL Prontas (Sobre as 2 Views)

```sql
-- 1. Custo estimado por PR verificado nas ultimas 12 semanas (preco publico de lista, nao fatura)
SELECT week_start, repo_slug, verified_prs, estimated_cost_usd,
  SAFE_DIVIDE(estimated_cost_usd, verified_prs) AS est_cost_usd_per_verified_pr,
  pricing_basis
FROM `<HUB_PROJECT_ID>.factory_analytics.v_po_weekly_summary`
WHERE week_start >= DATE_SUB(CURRENT_DATE('America/Sao_Paulo'), INTERVAL 12 WEEK)
ORDER BY week_start DESC, repo_slug;

-- 2. Tendencia de first-pass, rodadas de revisao, retrabalho e overhead nao atribuido
SELECT week_start, pack,
  ROUND(100 * first_pass_rate, 1) AS first_pass_pct,
  median_review_rounds, p90_review_rounds,
  ROUND(avg_rework_ratio, 3) AS avg_rework_ratio,
  ROUND(unattributed_overhead_share, 3) AS overhead_share
FROM `<HUB_PROJECT_ID>.factory_analytics.v_po_weekly_summary`
WHERE repo_slug = 'owner/loja-pagamentos'
ORDER BY week_start;

-- 3. Top 20 testes flaky de verdade (oscilam no mesmo commit em reruns de CI)
SELECT repo_slug, suite_name, case_id, run_count,
  ROUND(pass_rate, 3) AS pass_rate, same_commit_flips, flip_count, p95_duration_ms
FROM `<HUB_PROJECT_ID>.factory_analytics.v_flaky_tests_30d`
WHERE is_flaky
ORDER BY same_commit_flips DESC, flip_count DESC
LIMIT 20;

-- 4. Queda da nota do juiz em evals GOLDEN contra os 30 dias anteriores
SELECT repo_slug, suite_name, case_id,
  ROUND(avg_judge_score, 3) AS avg_judge_score,
  ROUND(prev_30d_avg_judge_score, 3) AS prev_30d_avg_judge_score,
  ROUND(judge_score_delta, 3) AS judge_score_delta
FROM `<HUB_PROJECT_ID>.factory_analytics.v_flaky_tests_30d`
WHERE judge_score_delta < -0.05
ORDER BY judge_score_delta;
```

#### Custo Estimado Somente & Operação Dia 2 dos Token Budgets Nativos (`ADR-026`)

- **Por que USD estimado somente (`INV-25`):** toda métrica financeira no BigQuery, Kaizen e PR usa a tabela pública atualizada (`core-gcp-fde/data/model-pricing.yaml`, com gate L0 de paridade contra `compat.yaml`). A plataforma evita alocação heurística de faturas de projetos de inferência compartilhados com cargas fora do Scion; reconciliação com USD faturado voltará quando a Vertex AI / Gemini Agent Platform oferecer atribuição nativa por principal.
- **Corte e retorno automático de acesso:** ao declarar `limits.token_budgets` em `.factory/factory.yaml`, o Stage 03 reconcilia `llm_tokens_per_project_day` e `llm_tokens_per_project_month` no Scion Hub. Ao atingir o teto, o Scion bloqueia novos spawns (`pause_new`) ou suspende agentes ativos (`suspend_and_pause`). O acesso retorna automaticamente na virada da janela UTC (**`21:00 BRT`** do dia anterior para o teto diário; **`21:00 BRT`** do último dia do mês anterior para o mensal).
- **Break-glass (desbloqueio imediato pelo admin):** sem esperar a virada da janela, um admin do Hub pode conceder extensão temporária via `POST /api/v1/projects/<PROJECT_UUID>/usage/budgets/<BUDGET_ID>:override` (informando `override_until`, `state_version`, `If-Match` e `reason`) ou elevar o teto no `factory.yaml` e reexecutar o Stage 03 `apply`.

#### Guardrails de Custo

- **Por job:** cada `MERGE` do exportador roda com `maximumBytesBilled` explícito.
- **Por servidor (opcional):** `bigquery_query_quota_mib_per_user_per_day` e `bigquery_query_quota_mib_per_project_per_day` criam limites diários de MiB consultados no `hub_project_id` para todo detentor de `jobUser` (SA escritora, `kaizen-viewer` e POs). O limite por projeto vale para toda carga que divide o Hub, então dimensione com folga. O principal do Terraform passa a precisar de `serviceusage.quotas.update`.

---

# Apêndice A — Convenção dos 3 Prefixos, Glossário, Ledger `HC-01`–`HC-16` & `Q-01`–`Q-04` e Referências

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

### A.3 Ledger de Qualificação Live no GCP (`HC-01`–`HC-16` & `Q-01`–`Q-06`)

Todas as decisões deste guia foram validadas em **22 campanhas reais** (**6/6 suítes `S1`–`S6` `FRESH`** em `scion v0.4.0-preview.5`) sobre projetos GCP efêmeros com teardown verificado a `$0` ([HILLCLIMBING_CHARTER.md](HILLCLIMBING_CHARTER.md), [hillclimbing-dashboard.html](hillclimbing-dashboard.html)):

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
| **`Q-2026-12-04-06`** | **`cupim v0.8.0+q06` (ADR-026 Live)** | Qualificação `L2` de Token Budgets nativos do Scion e FinOps estimado (`S1` + `S6`, `6/6` `FRESH`): Stage 01 sem Billing Budget (`90` recursos, `0` diff, view aposentada HTTP `404`), auto-seeding do Hub (`5 -> 13`), ciclo completo Stage 03 (`H1` fail-closed + `--allow-missing-project-limits`, `If-Match` update, limpeza declarativa `M1` para `0`, isolamento de projeto irmão `consumed=0`), prova empírica de contabilização (`consumed=43564 == summable_tokens` com cache), BigQuery `MERGE` 2× idempotente (`0` duplicatas, `v_po_weekly_summary` HTTP `200`), `doctor --mode post-hub`, `INV-18` `0` negações e escape `Q06-F1` (`claude-haiku-4-5` auxiliar) corrigido. |

A partir do **`ADR-022`**, o ledger evoluiu para o modelo **Schema v2** com pirâmide em 4 camadas (`L0` testes de domínio + cobertura, `L1` `scripts/ci-l1-smoke.sh` para containers e `scion` CLI a `$0`, `L2` smoke GCP direcionado, `L3` matriz completa + benchmarks Phase 2 em `canaries/benchmarks/tasks.yaml`) e matriz de frescor sobre as 6 suítes permanentes **`S1`–`S6`** com estado explícito `NOT_RUN`.

### A.4 Referências Oficiais & Roadmap

- **Scion `v0.4.0-preview.5` (Upstream):** [Overview](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/overview.md), [Choosing a Mode](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/choosing-a-mode.md), [Core Concepts](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/concepts.md), [Workspaces](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/local/workspace.md), [Artifacts](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/hosted/user/artifacts.md), [Messaging & Decisions](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/hosted/user/messaging.md), [Permissions & Roles](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/hosted/ha/permissions.md), [Custom Images](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/local/custom-images.md), [Lifecycle & Triage](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/local/agent-lifecycle.md) e [Coding Agent CLI](https://github.com/GoogleCloudPlatform/scion/blob/v0.4.0-preview.5/docs-site/src/content/docs/hosted/user/coding-agent-cli.md).
- **SEP (`scion-frontiers/agent-team`):** [Repositório @ `94e4161`](https://github.com/scion-frontiers/agent-team/tree/94e41614c8a679b4e59b1967f7a5c53229506556) e [SEP `SKILL.md`](https://github.com/scion-frontiers/agent-team/blob/94e41614c8a679b4e59b1967f7a5c53229506556/skills/software-engineering-process/SKILL.md).
- **ADK & `google/agents-cli`:** [google/agents-cli](https://github.com/google/agents-cli) e [ADK Docs](https://google.github.io/adk-docs/).
- **Guias Irmãos deste Repositório:** [HANDS_ON_WALKTHROUGH.md](HANDS_ON_WALKTHROUGH.md), [PLATFORM_HUB_SETUP.md](PLATFORM_HUB_SETUP.md), [UPGRADE_AND_MAINTENANCE.md](UPGRADE_AND_MAINTENANCE.md), [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md](CUSTOMER_LANDING_ZONE_REQUIREMENTS.md), [INVARIANTS.md](INVARIANTS.md), [docs/adr/README.md](adr/README.md), [deploy/ENTERPRISE_PREREQUISITES.md](../deploy/ENTERPRISE_PREREQUISITES.md) e [gcp-factory-architectures.html](gcp-factory-architectures.html).
- **Roadmap Público (Issues Abertas):** Issue `#3` (integração opt-in do CodeMender na camada de segurança) e Issue `#5` (harnesses plugáveis OpenCode/Grok). *(Issues `#1` sync automatizado de upstreams + Drift Watch, `#6` `fde-factory prereqs`/`doctor` multi-modo, `#19` `factory_onboard.py wizard` + diff preview e `#22` ancoragem em work-item + Tokenomics por PR já entregues e validados.)*
