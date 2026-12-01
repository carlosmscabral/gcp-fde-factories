---
title: "O Que É o Scion & Nossa Plataforma"
description: "Entenda o Scion em 3 minutos (sem jargão) e veja como o gcp-fde-factories o transforma em uma linha de montagem corporativa no Google Cloud."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Quando você usa um agente de código no seu laptop (um chat no terminal ou IDE), você tem **um único assistente sentado na sua cadeira**: ele edita arquivos na sua pasta local, usa as **suas** credenciais pessoais e, se você pedir duas tarefas ao mesmo tempo, um agente atropela os arquivos do outro. Se você fechar o notebook, tudo para.

O **Scion** é uma plataforma open-source de orquestração que resolve exatamente isso. Em vez de 1 chat no seu laptop, pense no Scion como **um escritório remoto seguro para um time de engenheiros de IA**:

- Cada agente ganha **sua própria sala isolada** (um container Docker/Kubernetes) com **sua própria mesa de código** (um branch Git independente).
- Vários agentes trabalham **ao mesmo tempo** sem conflitar arquivos (ex.: `dev-pix` escrevendo o webhook, `rev-pix` revisando um PR e `sec-pr42` rodando auditoria de segurança).
- Cada agente recebe apenas as **credenciais mínimas** da sua função — nunca a sua credencial pessoal de administrador.
- Você acompanha, conversa, aprova decisões e revisa documentos pela **Web UI** ou pelo **CLI (`scion`)** sem precisar deixar seu laptop ligado.

![Scion e gcp-fde-factories — Visão de Alto Nível](/gcp-fde-factories/assets/01_what_is_scion_and_factories.png)

### Os 4 Conceitos Básicos do Scion (Guarde Só Estes por Enquanto)

| Conceito | Analogia do Escritório | Exemplo na `loja-pagamentos` |
| :--- | :--- | :--- |
| **Hub** | A **recepção / coordenação** central | O servidor Scion rodando em uma VM privada no GCP. Guarda projetos, skills, mensagens, agendas e permissões. |
| **Projeto** | A **sala de um time** dentro do Hub | O projeto `loja-pagamentos`, com seu próprio `GITHUB_TOKEN`, Service Accounts, limites de custo e lista de agentes. |
| **Template** | A **descrição de cargo** de um papel | `sw-developer` (escreve código e testes), `sw-code-reviewer` (revisa PRs), `sw-coordinator` (coordena o time). |
| **Agente** | Um **profissional vivo** trabalhando em uma tarefa | `dev-pix` — um container criado a partir do template `sw-developer` trabalhando no branch `feat/42-pix-webhook`. |

:::note
O Scion é **agnóstico ao modelo e ao harness**: ele sabe rodar containers com Antigravity, Claude Code, Gemini CLI, OpenCode ou Codex usando os mesmos comandos `scion`.
:::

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
