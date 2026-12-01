---
title: "Linha do Tempo & Tipos de Hub"
description: "Do repositório zero ao primeiro PR supervisionado: os 3 cenários de Hub e o comparativo entre Scion nativo e Phase A / Phase B."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Antes de entrar nos comandos, vale visualizar **a história completa no tempo** — desde o instante em que você tem um repositório até a fábrica entregar Pull Requests com segurança.

![Linha do Tempo — Tipos de Hub e Scion Nativo vs. gcp-fde-factories](/gcp-fde-factories/assets/02_lifecycle_timeline_native_vs_fde.png)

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
