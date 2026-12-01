---
title: "Projeto vs. Repositório, Escopos & Compartilhamento"
description: "Projeto vs. Repo, Workspaces, setups Globais (Hub) vs. Por Projeto, precedência de env/secrets/IAM e como (e se devemos) compartilhar agentes entre projetos."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Uma das maiores fontes de confusão para quem começa no Scion é achar que **"Projeto no Scion" e "Repositório Git" são a mesma coisa**. Eles não são!

- **Repositório Git:** vive no GitHub/GitLab/Azure DevOps e guarda código-fonte e histórico de commits.
- **Projeto no Scion:** é a **unidade de isolamento dentro do Hub**. Cada projeto tem seu próprio slug (ex.: `loja-pagamentos`), seu UUID, seus segredos (`GITHUB_TOKEN`), suas Service Accounts, suas variáveis de ambiente, seus limites de custo (`default_max_*`) e sua árvore de agentes.

![Projeto no Scion vs. Repositório Git, Workspaces e Cascata de Escopos](/gcp-fde-factories/assets/03_projects_repos_and_scopes.png)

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

![Global vs. Por Projeto: O Que Compartilhar e Por Que Isolar Agentes Vivos](/gcp-fde-factories/assets/09_scopes_and_cross_project_sharing.png)

| Escopo | O Que Deve Ficar Aqui | Quem Configura / Quando | Impacto em Outros Projetos |
| :--- | :--- | :--- | :--- |
| **Global (Hub)** | Políticas de segurança (`gcp_iam_check_mode=enforce`, `default_gcp_identity_mode=block`, `default_agent_role=baseline`), experimentos (`web.decisions`, `hub.artifacts`, `lifecycle.*`, `cross_project_messaging_enabled`), `auto_suspend_idle`, telemetria default, **Catálogo Global** de Templates/Skills e Harness-Configs base do pack. | Admin do Hub (`hub-admin` / `global-catalog-author`) — aplicado **1×** em Phase A `platform-init`. | Vale para **todo o Hub**. Projetos com `existing_hub: true` **nunca** sobrescrevem globais no Stage 03 `apply`. |
| **Projeto** | **Todos os agentes vivos**, segredos (`GITHUB_TOKEN`, tokens de API), env vars Vertex AI (`GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_QUOTA_PROJECT`), Service Accounts e identidade padrão, limites (`default_max_*`), skills anexadas/`exclude_skills`, overlays, schedules, Decisions, Artifacts e `harness-config` isolado quando há `Dockerfile.customer` (Capítulo 9). | Dono do projeto — aplicado por fábrica em Phase B `apply`. | **Zero** — fronteira principal de isolamento no Scion. |
| **Usuário (`user`)** | Variáveis e segredos pessoais (herdados por agentes filhos apenas se marcados com `--allow-progeny` e autorizados em toda a cadeia) + templates/skills pessoais. | Próprio usuário. | Somente agentes cujo dono é aquele usuário. |
| **Agente (`agent`)** | Segredos exclusivos de um único agente UUID (atrás de `hub.agent_secrets`; **nunca** compartilhados com filhos — `allowProgeny` retorna `400`) e flags passadas no `scion start`. | Requisição de criação (`scion start ...`) / admin. | Apenas aquele agente específico. |

:::note
**Regras de precedência que evitam surpresas (sempre vence o mais específico):**
- **Variáveis de ambiente (`env`):** `runtime_broker < hub < project < user < create request`. Um bloco `env:` dentro de um **Template** atua **apenas como fallback** (usado só quando nenhuma outra camada definiu aquela chave).
- **Segredos (`secret`):** `runtime_broker < hub < project < user < agent`. Um segredo de escopo Hub só entra como variável de ambiente (`always` ou `as_needed`), nunca como arquivo montado.
- **Identidade GCP:** `create request > per-broker/per-profile > projeto > Hub > padrão do runtime`. Um **`Block` explícito** no projeto (ou no Hub) **trava a escada** e impede herança de defaults abaixo.
- **Escrita no catálogo global (`*_global`):** no Scion `v0.4`, publicar ou editar templates/skills globais exige permissões dedicadas (`skill.create_global`, `template.update_global`, reunidas na role `global-catalog-author`). Ser dono de um projeto **não** permite alterar o catálogo global dos vizinhos.
:::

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

:::note[Importante]
**Cross-Project é direcional:** se `@notif-coordinator` está em modo `project`, ele consegue **ler** a DM recebida de `loja-pagamentos`, mas **não** pode responder de volta para outro projeto até receber explicitamente `--message-mode hub` (e `loja-pagamentos` também aceitar inbound). Se qualquer uma das 3 travas bloquear, o Hub devolve códigos explícitos (`cross_project_disabled`, `cross_project_inbound_none`, `cross_project_origin_not_member`, `cross_project_sender_mode`).
:::

#### O que quebra se você tentar forçar 1 mesmo agente para vários projetos?
1. **Blast radius de credenciais e SAs:** um prompt injection em um PR de `loja-notificacoes` ganha acesso imediato ao `GITHUB_TOKEN`, às Service Accounts GCP e ao código de `loja-pagamentos`.
2. **Contaminação de contexto e disco:** a memória da sessão, o `/home/scion`, o `/scion-volumes/scratchpad/` e caches misturam convenções, dependências e bugs dos dois sistemas.
3. **Limites de custo e suspensões cruzadas:** `default_max_turns` e `default_max_model_calls` de uma frente drenam a cota da outra — e se o criador sair de um dos projetos (`suspension.held`), a sub-árvore trava para ambos.
4. **Perda de rastreabilidade Git e Verdict Gate:** o Scion gerencia 1 branch/clone primário por container (`scion/<agente>`); múltiplos clones manuais quebram o Durability Push e a amarração de `commit_sha` do Verdict Gate.

:::tip
**Regra de ouro de escopos no Scion:** compartilhe **moldes** (Templates, Skills e Harness-Configs base) no nível **Global**; mantenha **agentes vivos, secrets, SAs e limites** sempre isolados por **Projeto**; quando dois projetos irmãos precisarem coordenar, use **Cross-Project Messaging (`hub` + `members`)** ou **Artifacts com grant explícito** — nunca divida o mesmo container entre repositórios. *(Veja no Capítulo 10 como o modelo de 4 Eixos e Split-SA reforça essa fronteira.)*
:::
