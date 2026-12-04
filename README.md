<p align="center">
  <img src="docs/assets/hero_banner.png" alt="gcp-fde-factories — Reusable Autonomous Software Factories on Google Cloud Scion" width="100%" />
</p>

<p align="center">
  <a href="https://carlosmscabral.github.io/gcp-fde-factories/"><img src="https://img.shields.io/badge/Docs_Site-Starlight_Live-1A73E8?style=for-the-badge&logo=astro&logoColor=white" alt="Docs Site" /></a>
  <a href="docs/AGENT_AUTHORING_AND_OPERATIONS.md"><img src="https://img.shields.io/badge/Guia_Didático-0_→_100_(12_Caps)-1E8E3E?style=for-the-badge&logo=bookstack&logoColor=white" alt="Guia Didático" /></a>
  <img src="https://img.shields.io/badge/Scion-v0.4.0--preview.5-4285F4?style=for-the-badge&logo=googlecloud&logoColor=white" alt="Scion v0.4.0-preview.5" />
  <img src="https://img.shields.io/badge/Release-v0.8.0-E37400?style=for-the-badge" alt="Release v0.8.0" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-34A853?style=for-the-badge" alt="License Apache-2.0" /></a>
</p>

<p align="center"><strong>🇧🇷 Português</strong> · <a href="README.en.md">🇺🇸 English</a></p>

> [!NOTE]
> **Aviso / Disclaimer:** **This is not an officially supported Google product.** This project is not eligible for the [Google Open Source Software Vulnerability Rewards Program](https://bughunters.google.com/open-source-security). Este repositório é uma referência comunitária de engenharia licenciada sob [Apache-2.0](LICENSE) (veja [NOTICE](NOTICE) e [SECURITY.md](SECURITY.md)), fornecida "como está" (*as is*), sem garantia ou SLA comercial.

<p align="center">
  <a href="https://carlosmscabral.github.io/gcp-fde-factories/"><strong>📖 Docs Site</strong></a> ·
  <a href="#grill-me"><strong>🚀 Começar via /grill-me</strong></a> ·
  <a href="#dia-2"><strong>⚙️ Operação Dia 2</strong></a> ·
  <a href="#packs"><strong>📦 Packs</strong></a> ·
  <a href="#seguranca"><strong>🛡️ Segurança</strong></a> ·
  <a href="#faq"><strong>❓ FAQ</strong></a> ·
  <a href="docs/adr/README.md"><strong>📐 ADRs &amp; Invariantes</strong></a>
</p>

---

## O Que É em 30 Segundos

O **[Google Cloud Scion](https://github.com/GoogleCloudPlatform/scion)** fornece o *escritório remoto* onde vários agentes de IA trabalham em paralelo em containers isolados com branches Git independentes.

O **`gcp-fde-factories`** adiciona a linha de montagem corporativa pronta no Google Cloud em cima do Scion:

- **Infraestrutura privada no GCP:** Terraform sem IP público (IAP + Cloud NAT) no modelo `1 Hub → N Fábricas`.
- **Onboarding guiado sem YAML manual:** entrevista `/grill-me` via AI Coding Agent com 3 packs 100% offline (`generic`, `adk`, `gecx`).
- **Segurança Zero-Key Split-SA:** sem chaves estáticas, separação estrita entre papéis e `DEV / HML / PRD` fora do Hub.
- **Qualidade, FinOps por PR e melhoria contínua:** `Verdict Gate` anti-falsificação no CI, ancoragem obrigatória de work-item (`INV-22`) com atribuição upstream-first de Tokenomics por PR (`pr_unit_economics.py`, 0 tokens), `External Delta Watcher` (`0` tokens no polling) e `Kaizen` diário às `00:00 BRT`.
- **Visão longitudinal multi-fábrica (opt-in):** Plano Analítico BigQuery desligado por padrão (`enable_bigquery_analytics = false`) com 12 meses de custo por PR verificado, first-pass, testes flaky e ciclo de vida do Kaizen, escrito só por uma SA dedicada sem permissão de delete (`ADR-024`, `INV-23`).

<p align="center">
  <a href="docs/AGENT_AUTHORING_AND_OPERATIONS.md#capítulo-1--o-que-é-o-scion-em-3-minutos-sem-jargão">
    <img src="docs/assets/01_what_is_scion_and_factories.png" alt="Scion + gcp-fde-factories — Visão de Alto Nível" width="96%" />
  </a>
</p>

### Por onde começar?

| Perfil | Objetivo | Próximo Passo |
| :--- | :--- | :--- |
| **Tech Lead / PO** | Plugar um repositório na fábrica | [`🚀 Começar via /grill-me`](#grill-me) |
| **Platform / Cloud Ops** | Subir o Hub privado no GCP | [`docs/PLATFORM_HUB_SETUP.md`](docs/PLATFORM_HUB_SETUP.md) e [`docs/HANDS_ON_WALKTHROUGH.md`](docs/HANDS_ON_WALKTHROUGH.md) |
| **Segurança / Arquitetura** | Auditar controles e invariantes | [`🛡️ Segurança Zero-Key`](#seguranca), [`docs/INVARIANTS.md`](docs/INVARIANTS.md) e [`docs/adr/README.md`](docs/adr/README.md) |

> [!TIP]
> **Novo no Scion?** Comece pelo **[Docs Site Interativo](https://carlosmscabral.github.io/gcp-fde-factories/)** (ou baixe a versão em arquivo único [docs/AGENT_AUTHORING_AND_OPERATIONS.md](docs/AGENT_AUTHORING_AND_OPERATIONS.md)) para ver exemplos concretos, mockups de Web UI e o Raio-X de um agente por dentro.

---

<a id="grill-me"></a>

## 🚀 Como Começar via /grill-me

Você não escreve arquivos YAML na mão nem precisa decorar comandos de CLI para configurar uma fábrica. O caminho principal é abrir seu **AI Coding Agent** (Antigravity, Gemini CLI, Claude Code ou Cursor), apontar para a skill [`core-gcp-fde/skills/factory-onboard/SKILL.md`](core-gcp-fde/skills/factory-onboard/SKILL.md) e responder ao `/grill-me` guiado.

<p align="center">
  <a href="docs/AGENT_AUTHORING_AND_OPERATIONS.md#capítulo-11--como-um-usuário-configura-e-opera-uma-fábrica-usando-um-ai-coding-agent">
    <img src="docs/assets/06_ai_coding_agent_onboarding_flow.png" alt="Onboarding Guiado via AI Coding Agent + /grill-me" width="96%" />
  </a>
</p>

> [!IMPORTANT]
> **Teste local sem precisar de GCP ou Scion Hub ainda:** você pode rodar o `/grill-me`, revisar o **Blueprint Summary** e gerar o PR de onboarding 100% local no seu repositório hoje mesmo. A infraestrutura no GCP (Phase A / Phase B) só entra depois que o PR for aprovado e mergeado.

### Como Disparar em 2 Passos

1. Clone o `gcp-fde-factories` ao lado do repositório alvo (ex.: `~/meu-app`) ou instale a skill [`core-gcp-fde/skills/factory-onboard/SKILL.md`](core-gcp-fde/skills/factory-onboard/SKILL.md) no seu agente.
2. Envie este prompt inicial no chat do agente:

```text
Siga a skill core-gcp-fde/skills/factory-onboard/SKILL.md para configurar uma fábrica autônoma no repositório ~/meu-app usando /grill-me.
```

### A Jornada em 5 Etapas

1. **Descoberta automática + Sanity Check (`< 2 s`, 0 tokens):** o agente escaneia stacks, workflows de CI, binários presentes/ausentes e arquivos de IA já existentes, exibindo o **Brownfield Discovery Sanity Check** antes de fazer qualquer pergunta.
2. **Entrevista `/grill-me` em 2 blocos (8 perguntas):**
   - **Bloco 1 — Product Owner (4 perguntas):** missão em 1 frase e não-objetivos, pack (`generic`/`adk`/`gecx`) e escopo (repo inteiro ou subpasta de monorepo), tamanho do time (**`lean` com 5 papéis** como padrão vs. `full` com 15–16 papéis), invariantes + tarefas Wave-1 e autonomia/intake (`factory:ready`).
   - **Bloco 2 — Engenharia (4 perguntas já pré-preenchidas pelo CI):** confirmação de `build`/`lint`/`test`/`e2e`, ferramentas extras em `.factory/Dockerfile.customer`, fronteira no GCP + modelo/`thinking_level` por papel + limites de custo, e skills ativas/excluídas + revisão de hazards.
3. **HARD GATE — Blueprint Summary & loop de ajuste livre:** antes de escrever um único byte no repositório, o agente para e mostra o **Blueprint Summary** consolidado (papéis, modelos, travas de custo, skills, arquivos a gerar e defaults da plataforma Scion). Você pode ajustar qualquer item antes de aprovar — o agente só segue após sua aprovação explícita (`confirmed_by`).
4. **PR validado (`fail-closed`) com preview de diff:** emite um único `.factory/[<prefix>/]factory.yaml`, um bloco cirúrgico (`<= 6 KB`) em `AGENTS.md` com bridge `@AGENTS.md` em `CLAUDE.md`, exibe preview de diffs (`emit --dry-run --preview` ou TUI `factory_onboard.py wizard`), roda a validação unificada e abre o PR sem sobrescrever convenções legadas do repositório.
5. **Merge → Fábrica em standby supervisionado (`1 Hub → N Fábricas`):**
   - **Phase A (1× por organização ou ambiente):** Terraform provisiona a Landing Zone + Hub privado (`lite-vm` ou `ha-gke`) e trava a governança global (detalhes em [docs/PLATFORM_HUB_SETUP.md](docs/PLATFORM_HUB_SETUP.md)).
   - **Phase B (N× no mesmo Hub):** após o merge do PR, o repositório é reconciliado no Hub (mesmo em estações sem Docker local), recebe limites de custo por projeto e sobe o Coordinator em **standby supervisionado** — aguardando `"Aprovado, pode iniciar a Wave-1"` ou uma issue com `factory:ready`.

<details>
<summary><strong>Ver exemplo real de um Blueprint Summary e loop de ajuste no chat</strong></summary>

Trecho consolidado que o agente apresenta no **HARD GATE** antes de criar qualquer arquivo em `loja-pagamentos` (`preset: lean`, `max_wip: 2`):

```markdown
# Factory Blueprint Summary (`loja-pagamentos`)
- Pack: `generic@0.8.0` | Mode: `sandbox-direct` | Deploy: `cloud-run` | Autonomy: `supervised`
- Agent Limits: `max_duration=2h` | `max_turns=60` | `max_model_calls=150` | `auto_suspend_idle=true`
- Kaizen Schedule: `enabled=true` | `0 0 * * *` (`America/Sao_Paulo`, 00:00 BRT) -> `sw-coordinator`
```

| Role | Template | Harness | Model Tier / ID | Thinking |
| :--- | :--- | :--- | :--- | :--- |
| `coordinator` | `sw-coordinator` | `antigravity-vertex` | `extra-large` | `100` |
| `developer` | `sw-developer` | `antigravity-vertex` | `extra-large` | `100` |
| `code-reviewer` | `sw-code-reviewer` | `antigravity-vertex` | `large` | `100` |
| `security-auditor` | `sw-security-auditor` | `antigravity-vertex` | `large` | `100` |
| `test-engineer` | `sw-test-engineer` | `antigravity-vertex` | `extra-large` | `100` |

**Loop de ajuste livre no chat:**
- **Você:** *"Gostei, mas muda o `developer` para modelo `medium` com thinking `30`, baixa `max_turns` para `25` e exclui a skill `gcp-kaizen-light`."*
- **Agente:** atualiza o rascunho e reexibe o Blueprint Summary com as alterações aplicadas (`developer` em `medium`/`30`, `max_turns=25` e `gcp-kaizen-light` removida).
- **Você:** *"Aprovado (`confirmed_by: Ana Silva`). Pode abrir o PR!"*

</details>

> [!TIP]
> **Quer ver a sessão inteira passo a passo?** Leia o walkthrough completo (`loja-pagamentos`) no **[Docs Site](https://carlosmscabral.github.io/gcp-fde-factories/plataforma/onboarding-ai-agent/)** ou no **[Capítulo 11 do Guia Didático](docs/AGENT_AUTHORING_AND_OPERATIONS.md#capítulo-11--como-um-usuário-configura-e-opera-uma-fábrica-usando-um-ai-coding-agent)**.

---

<a id="dia-2"></a>

## ⚙️ Como É Operar no Dia 2

Depois que o PR de onboarding entra na `main` e o Coordinator sobe em standby no Hub, o time opera a fábrica por demanda real:

- **Demanda sem microgerenciar:** etiquete uma issue com `factory:ready` (o **External Delta Watcher** faz polling a `0` tokens e acorda o time) ou converse com o Coordinator no Web UI do Scion.
- **Entrega com prova verificável:** o **Verdict Gate** anti-falsificação no CI valida execução real em Sandbox antes de aprovar o PR, e o **Janitor** remove recursos temporários automaticamente (`if: always()`).
- **Melhoria contínua controlada:** o **Kaizen diário** fecha às `00:00 BRT`, coleta telemetria e abre propostas versionadas de melhoria (skills, limites, prompts) sem alterar produção por conta própria.

<details>
<summary><strong>Ver telas do Dia 2: Web UI do Scion &amp; Ciclo Fechado de Kaizen</strong></summary>

<p align="center">
  <img src="docs/assets/scion_web_dashboard_map.png" alt="Mapa da Web UI do Scion — Projetos, Agentes, Decisões e Artefatos" width="96%" />
</p>

<p align="center">
  <img src="docs/assets/10_kaizen_closed_loop_walkthrough.png" alt="Ciclo Fechado de Kaizen Diário às 00:00 BRT" width="96%" />
</p>

</details>

---

<a id="packs"></a>

## 📦 Os 3 Packs Prontos

Escolha o pack durante o `/grill-me`. Todos são empacotados em **Release Kits 100% offline** (zero URIs externos, digests `@sha256:` imutáveis, teto `<= 1.800` linhas/papel) e oferecem o preset **`lean` (5 papéis padrão)** ou **`full` (15–16 papéis SEP)**:

| Pack | Prefix | Para Que Serve | Templates / Skills | Gate & Janitor | Guia |
| :--- | :---: | :--- | :---: | :--- | :---: |
| **`packs/generic`** | `sw-*` | Qualquer software (Python, Go, TS, Java, Rust, CLI, Web, Monorepo) | **15** / **10** | `generic_sandbox_gate.py --base-ref` + Cloud Run Janitor | [README](packs/generic/README.md) |
| **`packs/adk`** | `adk-*` | Agentes **ADK 2.15** (`agents-cli`, Dockerfile-first) + Agent Engine & **GE App** | **16** / **18** | `adk_sandbox_gate.py` + `ge_export.py` + Janitor | [README](packs/adk/README.md) |
| **`packs/gecx`** | `gecx-*` | **CX Agent Studio (CES)** texto e áudio (`BidiRunSession`, `cxas-scrapi`) | **16** / **11** | `gecx-eval-runner.sh` + CES `evaluationRuns` + Janitor | [README](packs/gecx/README.md) |
| **`packs/_template-pack`** | `example-*` | Esqueleto validado para criar novos domínios | **1** / **1** | Custom runner | [pack.yaml](packs/_template-pack/pack.yaml) |

---

<a id="seguranca"></a>

## 🛡️ Segurança Zero-Key & Roteamento Vertex AI

- **Zero Chaves Estáticas:** agentes autenticam no GCP via Scion Hub (`assign` + Policy Troubleshooter em modo `enforce`) recebendo tokens OAuth de 1 h; GitHub Actions usa **WIF OIDC** keyless.
- **Isolamento Split-SA:** quem escreve código (`worker` — só `vertexInferencePredict`) não faz deploy; quem faz deploy (`deployer`) não avalia (`evaluator`); `janitor` nunca entra no Hub; **`DEV / HML / PRD` nunca entram no Hub**.
- **Roteamento Semântico Vertex AI (Zero Hardcode de Modelos):** tiers genéricos (`small`, `medium`, `large`, `extra-large`) + `thinking_level (0–100)` sem nenhuma string de modelo chumbada nos presets. Nosso **padrão recomendado é `cross-vendor`** (Gemini `extra-large` escreve, Claude `large` no Vertex Model Garden revisa, validado a custo `$0` via `fde-factory doctor --mode pre-hub`). Se o cliente tiver bloqueio de Org Policy ou preferir 100% 1P Gemini, o onboarding oferece saída limpa para **`cross-model`** (`extra-large` vs `medium`, com gate *fail-closed* de família de modelo — [ADR-025](docs/adr/ADR-025-cross-model-review-premise.md)).

<details>
<summary><strong>Ver diagrama visual de Segurança Split-SA &amp; Matriz de Modelos Vertex AI</strong></summary>

<p align="center">
  <img src="docs/assets/gcp_landing_zone_and_split_sa.png" alt="Landing Zone GCP, 4 Eixos Ortogonais e Isolamento Split-SA Zero-PII" width="96%" />
</p>

| Perfil (`diversity_profile`) | Padrão? | Builder / Architect | Reviewer / Security | Pré-Requisito GCP |
| :--- | :---: | :--- | :--- | :--- |
| **`cross-vendor`** | **Recomendado** | `antigravity-vertex` · `extra-large` (`100`) | `claude-vertex` · `large` (`75`) | Aceite manual de Claude no Vertex Model Garden + `doctor --mode pre-hub` (`fail-closed`) |
| **`cross-model`** | Alternativa 1P | `antigravity-vertex` · `extra-large` (`100`) | `antigravity-vertex` · `medium` (`100`, outra família Gemini, gate `INV-24`) | Apenas Gemini 1P (`claude_model_garden_enabled: false`, zero hardcode) |
| **`single-family`** | Lab | `antigravity-vertex` · `extra-large` (`100`) | Mesma família (aviso humano no PR) | Apenas Gemini 1P |

</details>

---

<a id="faq"></a>

## ❓ Perguntas Frequentes

<details>
<summary><strong>Funciona em repositório legado (<code>brownfield</code>) sem destruir meu <code>AGENTS.md</code>?</strong></summary>

Sim. O scan inicial (`< 2 s`, `0` tokens) detecta stacks, workflows de CI e arquivos de IA pré-existentes sem alterar nada. Durante o `/grill-me`, suas convenções legadas são absorvidas para `skills/<slug>-repo-conventions/SKILL.md`, o `AGENTS.md` existente recebe apenas um bloco cirúrgico (`<= 6 KB`) entre marcadores `<!-- gcp-fde-factory:start/end -->`, o `CLAUDE.md` ganha uma ponte `@AGENTS.md` e toda a configuração da fábrica fica em um único `.factory/factory.yaml`.

</details>

<details>
<summary><strong>Funciona em monorepo com vários times no mesmo Hub?</strong></summary>

Sim, seguindo o modelo `1 Hub → N Fábricas`. Cada subprojeto ou time recebe seu próprio `.factory/<prefix>/factory.yaml`, uma skill isolada `skills/<slug>-<prefix>-repo-conventions/`, um `harness_config_prefix` dedicado e limites de custo independentes aplicados por projeto no Hub compartilhado.

</details>

<details>
<summary><strong>Quanto custa manter ocioso e como evito estouro de tokens?</strong></summary>

Em repouso, agentes operam com `auto_suspend_idle: true`, o **External Delta Watcher** faz polling de issues/PRs a `0` tokens e o Coordinator sobe em standby aguardando aprovação humana. Além disso, cada fábrica nasce com travas *fail-closed* por agente (`max_duration=2h`, `max_turns=60`, `max_model_calls=150`) e **Token Budgets nativos do Scion por projeto** (`limits.token_budgets`, ex.: `25M/dia` e `300M/mês` no preset `lean`, ou `0` ilimitado, com reset automático às `21:00 BRT`, `ADR-026`) que você ajusta livremente no Blueprint Summary antes de aprovar o PR. Todos os valores em USD são estimativas por preço público de lista da Vertex AI (não fatura do Cloud Billing).

</details>

<details>
<summary><strong>Consigo comparar custo por PR, first-pass e testes flaky entre vários repositórios?</strong></summary>

Sim, com o **Plano Analítico BigQuery opt-in** (`ADR-024`, `ADR-026`, `INV-23`). Ele fica desligado por padrão. Com `enable_bigquery_analytics = true`, o Stage 01 cria no `hub_project_id` o dataset `factory_analytics` (4 tabelas particionadas e 2 views com custo USD estimado por preço público de lista), um dataset `factory_analytics_staging` com TTL de 1 h e a SA escritora dedicada `<prefix>-bq-writer@`. Só essa SA escreve, via WIF do Verdict Gate ou operador humano. Agentes autônomos nunca escrevem. O Git JSON continua como fonte de verdade, e a exportação nunca bloqueia o PR. POs consultam as views no Looker Studio, no Connected Sheets ou no Conversational Analytics do BigQuery. Veja os playbooks na [seção 12.5 do Guia Didático](docs/AGENT_AUTHORING_AND_OPERATIONS.md#125-plano-analítico-bigquery-opcional-e-playbooks-do-po-adr-024) e os [ADR-024](docs/adr/ADR-024-bigquery-analytical-plane.md) e [ADR-026](docs/adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md).

</details>

---

<a id="mapa"></a>

## 📚 Mapa da Documentação

### Aprender & Operar
| Recurso | Descrição |
| :--- | :--- |
| **[📖 Docs Site (Astro Starlight)](https://carlosmscabral.github.io/gcp-fde-factories/)** | Documentação navegável no estilo do Scion upstream (`docs-site/`) publicada via GitHub Pages com busca full-text em todos os guias, ADRs, Invariantes e 17 ilustrações/mockups. |
| **[🎓 Guia Didático Completo (0 → 100)](docs/AGENT_AUTHORING_AND_OPERATIONS.md)** | Versão em arquivo único (12 capítulos + 16 diagramas): Scion do zero, Raio-X de um agente (`dev-pix`), segurança Split-SA, jornada com AI Coding Agent e Dia 2. |
| **[🛠️ Hands-On Walkthrough (Zero → Teardown `$0`)](docs/HANDS_ON_WALKTHROUGH.md)** | Roteiro prático passo a passo para `generic`, `adk` e `gecx`, pareado com `./scripts/hands-on-walkthrough.sh`. |
| **[🏢 Platform Hub Setup (`1 Hub → N Factories`)](docs/PLATFORM_HUB_SETUP.md)** | Separação Phase A (`platform-init`, 1×) vs. Phase B (`apply`, N×), `fde-factory prereqs`/`doctor` e isolamento entre múltiplas fábricas no mesmo Hub. |
| **[🔄 Upgrades, Upstream Sync & Destilação](docs/UPGRADE_AND_MAINTENANCE.md)** | Automação `fde-factory sync-upstreams`, Drift Watch semanal, promoção em dois estágios (`L0`–`L3`) e destilação `[CATALOG-CANDIDATE]` do Kaizen. |
| **[🗺️ Arquiteturas GCP (Walkthrough HTML Interativo)](https://carlosmscabral.github.io/gcp-fde-factories/interactive/gcp-factory-architectures.html)** | Guia visual interativo em 5 abas: Scion Core + FDE X-Ray, 2-Project No-Sandbox, 3-Project Lite VM + Sandbox, Enterprise HA GKE e FinOps/Tokenomics + Plano Analítico BigQuery (`ADR-023`/`ADR-024`/`ADR-026`). |

### Arquitetura, Governança & Provas Live
| Recurso | Descrição |
| :--- | :--- |
| **[🔐 Landing Zone & Org Policies](docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md)** | Topologias 3/2/1 projetos, matriz de APIs, Custom Roles, Split-SA, `fde-factory prereqs` e [Checklist Enterprise](deploy/ENTERPRISE_PREREQUISITES.md). |
| **[📐 26 Architecture Decision Records (`ADR-001`–`ADR-026`)](docs/adr/README.md)** | Todas as decisões rastreáveis de IAM, Vertex AI, ADK nativo, onboarding Wave 2, Delta Watcher, lockdown de containers, FinOps upstream-first, pirâmide `L0`–`L3` (`ADR-022`), ancoragem/Tokenomics por PR (`ADR-023`), Plano Analítico BigQuery opt-in (`ADR-024`), premissa cross-vendor/cross-model zero-hardcode (`ADR-025`) e Token Budgets nativos do Scion + FinOps estimado (`ADR-026`). |
| **[⚖️ 25 Invariantes Arquiteturais (`INV-01`–`INV-25`)](docs/INVARIANTS.md)** | Contratos verificáveis ligando ADRs, caminhos de código e pacotes de teste por domínio. |
| **[🏔️ Tiered Qualification & Hillclimbing (`HC-01`–`HC-16` & `Q-01`–`Q-05`)](docs/HILLCLIMBING_CHARTER.md)** | Pirâmide `L0`–`L3`, smoke `L1` `$0` (`scripts/ci-l1-smoke.sh`), matriz de frescor `S1`–`S6` (`6/6 FRESH`), benchmarks Fase 2 (`canaries/benchmarks/tasks.yaml`: `BM-ADK-01` e `BM-GENERIC-01` Pass@1 em modo `cross-vendor` Gemini + Claude Opus 5.5) e 21 campanhas live em GCP com `$0` residual ([Dashboard HTML Interativo](https://carlosmscabral.github.io/gcp-fde-factories/interactive/hillclimbing-dashboard.html)). |
| **[🧪 Contribuição & Validação Local (`CONTRIBUTING.md`)](CONTRIBUTING.md)** | Setup local (`uv` + `build.sh`), execução da suíte de testes offline, empacotamento de Release Kits e build local do Docs Site. |
| **Camadas do Repositório** | [`core-gcp-fde/`](core-gcp-fde/README.md) · [`deploy/`](deploy/README.md) · [`schemas/`](schemas/README.md) · [`canaries/`](canaries/README.md) · [`docs/specs/`](docs/specs/SPEC_KAIZEN_AND_BROWNFIELD_ONBOARDING.md) |
