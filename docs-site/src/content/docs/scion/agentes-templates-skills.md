---
title: "Agentes, Templates, Skills & CLI"
description: "Anatomia de templates, as 4 origens de skills, isolamento de filesystem e mini-tutorial prático de CLI + tmux."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Como você ensina um agente a trabalhar do jeito do seu time? No Scion, isso nasce da combinação de **Template** (o cargo) + **Skills** (procedimentos reutilizáveis) + **Task/Brief** (a missão específica).

![Templates, Skills das 4 Origens e Controle via CLI & tmux](/gcp-fde-factories/assets/04_agents_templates_skills_cli.png)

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

:::caution
**Pegadinha clássica do Scion:** nunca coloque `image:` esperando trocar o container dentro de um Template — o Scion **ignora `image:` no template**. A imagem Docker sempre mora no **Harness Config** ([veja Harnesses & Docker](/gcp-fde-factories/scion/harnesses-modelos-docker/)).
:::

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

![Anatomia do Filesystem no Scion — Isolamento por Container](/gcp-fde-factories/assets/scion_filesystem_anatomy.png)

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

:::tip
**Rodando `scion attach` dentro do Cloud Shell ou de outro `tmux`?** O `Ctrl-b` pode ser capturado pelo `tmux` externo. Você pode trocar o prefixo no `.tmux.conf` do template para `Ctrl-a`, ou simplesmente usar a aba **Terminals (`Ctrl+3`)** direto na Web UI!
:::
