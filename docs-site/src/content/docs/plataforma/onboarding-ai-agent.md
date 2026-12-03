---
title: "Setup via AI Coding Agent (/grill-me)"
description: "Jornada completa passo a passo usando um AI Coding Agent + skill factory-onboard: scan <2s, /grill-me em 2 blocos, HARD GATE Blueprint Summary, emit e Stage 03 apply."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Você **não** precisa decorar o schema de `.factory/factory.yaml` nem montar arquivos de onboarding na mão. O fluxo oficial da plataforma foi desenhado para você operar **junto com o seu AI Coding Agent favorito** (Antigravity, Gemini CLI, Claude Code ou Cursor) usando a skill [core-gcp-fde/skills/factory-onboard/SKILL.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/core-gcp-fde/skills/factory-onboard/SKILL.md).

![Jornada Completa com AI Coding Agent + /grill-me + Blueprint Summary](/gcp-fde-factories/assets/06_ai_coding_agent_onboarding_flow.png)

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
