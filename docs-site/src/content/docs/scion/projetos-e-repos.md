---
title: "Projeto vs. Repositório & Escopos"
description: "Entenda por que Projeto no Scion é diferente de Repositório Git, os 3 relacionamentos reais (1:1, monorepo, shared Hub), Workspaces e herança de configurações."
---
Uma das maiores fontes de confusão para quem começa no Scion é achar que **"Projeto no Scion" e "Repositório Git" são a mesma coisa**. Eles não são!

- **Repositório Git:** vive no GitHub/GitLab/Azure DevOps e guarda código-fonte e histórico de commits.
- **Projeto no Scion:** é a **unidade de isolamento dentro do Hub**. Cada projeto tem seu próprio slug (ex.: `loja-pagamentos`), seu UUID, seus segredos (`GITHUB_TOKEN`), suas Service Accounts, suas variáveis de ambiente, seus limites de custo (`default_max_*`) e sua árvore de agentes.

![Projeto no Scion vs. Repositório Git, Workspaces e Cascata de Escopos](/gcp-fde-factories/assets/03_projects_repos_and_scopes.png)

### Os 3 Relacionamentos Reais Entre Repositório, Projeto e Hub

1. **1 Repo → 1 Projeto (caso mais comum):** o repo `org/loja-pagamentos` tem `.factory/factory.yaml` na raiz e vira o projeto `loja-pagamentos` no Hub.
2. **1 Monorepo → N Projetos (múltiplas fábricas no mesmo repo):** imagine um monorepo `org/commerce-mono` com `apps/pagamentos` e `apps/checkout`. Cada subprojeto tem sua própria pasta de config (`.factory/pix/factory.yaml` e `.factory/web/factory.yaml`), seu `monorepo.agent_prefix` (`pix`, `web`), seu próprio Coordinator (`pix-coordinator`, `web-coordinator`) e seu próprio slug de projeto no Hub (`commerce-mono-pix` e `commerce-mono-web`) — mesmo compartilhando o mesmo `git remote`! Por segurança, nosso Stage 03 casa projetos no Hub **estritamente por `.slug` exato** (nunca por `gitRemote` solto), impedindo que uma fábrica sequestre o projeto da irmã.
3. **N Repos → 1 Hub Compartilhado (`existing_hub: true`):** uma única VM Hub pode rodar `loja-pagamentos` (`packs/generic`), `assistente-adk` (`packs/adk`) e `ura-gecx` (`packs/gecx`) ao mesmo tempo. Cada projeto mantém seus próprios limites de custo, segredos e templates sem interferir nos vizinhos.

### Workspaces: Como o Scion Evita Conflito de Arquivos

| Modo de Workspace | Como Funciona | Onde É Padrão | Ponto de Atenção |
| :--- | :--- | :--- | :--- |
| **`Worktree-per-agent`** | Cria um `git worktree` em `.scion/agents/<nome>/workspace` | Workstation (local) | Exige **Git >= 2.48**. Enxerga apenas commits do `HEAD` (mudanças não commitadas não entram). |
| **`Clone-per-agent`** | Faz clone HTTPS próprio no branch `scion/<nome>` | **Hub Remoto / Hosted** | Usa o GitHub App do Hub (recomendado, zero PAT) ou `GITHUB_TOKEN` com `injectionMode=always`. |
| **`Shared-plain`** / **`Empty-per-agent`** | Pasta compartilhada ou diretório vazio privado | Projetos sem Git | Bons para pastas de documentação ou pesquisa isolada. |

### Cascata de Configuração: Default (Hub) → Projeto → Agente

Entender **onde cada configuração mora** evita 90% dos sustos em Hubs compartilhados:

- **Nível 1 — Global do Hub (aplicado 1× em `platform-init`):** política de IAM (`gcp_iam_check_mode=enforce`, `default_gcp_identity_mode=block`), teto padrão `default_agent_role=baseline`, experimentos (`web.decisions`, `hub.artifacts`, `lifecycle.never_suspend`, `lifecycle.idle_suspend`), `server.hub.auto_suspend_idle`, telemetria GCP e Skill Bank `global`. Em projetos com `existing_hub: true`, **o Stage 03 nunca sobrescreve esses globais**.
- **Nível 2 — Escopo do Projeto (aplicado por fábrica no `apply`):** `default_max_duration`, `default_max_turns`, `default_max_model_calls`, env vars Vertex AI (`--always`), `GITHUB_TOKEN`, Service Accounts, templates do pack, skills anexadas e `default_harness_config` (quando a fábrica tem imagem customizada).
- **Nível 3 — Agente Individual (`scion start ...`):** qualquer flag passada explicitamente no spawn (`-t`, `--model`, `--thinking-level`, `--role`, `--service-account`, `--message-mode`, `--never-suspend`) prevalece para aquele agente.
