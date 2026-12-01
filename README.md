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

> [!NOTE]
> **Aviso / Disclaimer:** **This is not an officially supported Google product.** This project is not eligible for the [Google Open Source Software Vulnerability Rewards Program](https://bughunters.google.com/open-source-security). Este repositório é uma referência comunitária de engenharia licenciada sob [Apache-2.0](LICENSE) (veja [NOTICE](NOTICE) e [SECURITY.md](SECURITY.md)), fornecida "como está" (*as is*), sem garantia ou SLA comercial.

<p align="center">
  <a href="https://carlosmscabral.github.io/gcp-fde-factories/"><strong>📖 Docs Site (GitHub Pages)</strong></a> ·
  <a href="docs/AGENT_AUTHORING_AND_OPERATIONS.md"><strong>🎓 Guia Didático Visual</strong></a> ·
  <a href="#-como-começar-em-3-minutos"><strong>⚡ Quickstart</strong></a> ·
  <a href="#-os-3-packs-prontos"><strong>📦 Packs</strong></a> ·
  <a href="docs/HANDS_ON_WALKTHROUGH.md"><strong>🛠️ Hands-On GCP</strong></a> ·
  <a href="docs/adr/README.md"><strong>📐 ADRs &amp; Invariantes</strong></a>
</p>

---

## O Que É em 30 Segundos

O **[Google Cloud Scion](https://github.com/GoogleCloudPlatform/scion)** fornece o *escritório remoto* onde vários agentes de IA trabalham em paralelo em containers isolados com branches Git independentes.

O **`gcp-fde-factories`** entrega a **linha de montagem corporativa pronta no Google Cloud** em cima do Scion: infraestrutura privada sem IP público (Terraform + IAP), **3 packs de engenharia 100% offline** (`generic`, `adk`, `gecx`), onboarding guiado por **AI Coding Agent (`/grill-me`)**, segurança **Split-SA sem chaves estáticas**, **Verdict Gate** anti-falsificação no CI, **External Delta Watcher** (0 tokens no polling) e **Kaizen diário** fechado às `00:00 BRT`.

<p align="center">
  <a href="docs/AGENT_AUTHORING_AND_OPERATIONS.md#capítulo-1--o-que-é-o-scion-em-3-minutos-sem-jargão">
    <img src="docs/assets/01_what_is_scion_and_factories.png" alt="Scion + gcp-fde-factories — Visão de Alto Nível" width="96%" />
  </a>
</p>

> [!TIP]
> **Novo no Scion?** Leia o **[Site de Documentação Interativo](https://carlosmscabral.github.io/gcp-fde-factories/)** (ou o arquivo único [docs/AGENT_AUTHORING_AND_OPERATIONS.md](docs/AGENT_AUTHORING_AND_OPERATIONS.md)) — começa do zero com exemplos concretos, mockups de Web UI/terminal e um Raio-X completo de como um agente nasce e roda por dentro.

---

## Como Funciona na Prática (AI Coding Agent + 1 Hub → N Fábricas)

Você não escreve arquivos YAML gigantes na mão. Você aponta seu **AI Coding Agent** (Antigravity, Gemini CLI, Claude Code ou Cursor) para a skill [`core-gcp-fde/skills/factory-onboard/SKILL.md`](core-gcp-fde/skills/factory-onboard/SKILL.md), revisa o **Blueprint Summary** antes de qualquer escrita, abre o PR e reconcilia o Hub em 1 comando:

<p align="center">
  <a href="docs/AGENT_AUTHORING_AND_OPERATIONS.md#capítulo-11--como-um-usuário-configura-e-opera-uma-fábrica-usando-um-ai-coding-agent">
    <img src="docs/assets/06_ai_coding_agent_onboarding_flow.png" alt="Onboarding Guiado via AI Coding Agent + /grill-me" width="96%" />
  </a>
</p>

- **Phase A (1× por Hub):** Terraform provisiona a Landing Zone + Hub privado (`lite-vm` ou `ha-gke`) e `bootstrap-hub-project.sh platform-init` trava governança global (`enforce` IAM, `web.decisions`, `hub.artifacts`, `lifecycle.never_suspend` e telemetria).
- **Phase B (N× no mesmo Hub):** cada repositório (ou subprojeto de monorepo em `.factory/<prefix>/factory.yaml`) passa pelo `/grill-me`, aprova o Blueprint Summary, abre PR e roda `bootstrap-hub-project.sh apply` — que vincula o projeto remoto (até sem Docker local), impõe limites por projeto e sobe o Coordinator em **standby supervisionado**.

---

## 📦 Os 3 Packs Prontos

Todos os packs compilam via `./build.sh --release-kit` em **Release Kits 100% offline** (zero URIs externos, digests `@sha256:` imutáveis, teto `<= 1.800` linhas/papel) e oferecem o preset **`lean` (5 papéis padrão)** ou **`full` (15–16 papéis SEP)**:

| Pack | Prefix | Para Que Serve | Templates / Skills | Gate & Janitor | Guia |
| :--- | :---: | :--- | :---: | :--- | :---: |
| **`packs/generic`** | `sw-*` | Qualquer software (Python, Go, TS, Java, Rust, CLI, Web, Monorepo) | **15** / **10** | `generic_sandbox_gate.py --base-ref` + Cloud Run Janitor | [README](packs/generic/README.md) |
| **`packs/adk`** | `adk-*` | Agentes **ADK 2.15** (`agents-cli`, Dockerfile-first) + Agent Engine & **GE App** | **16** / **18** | `adk_sandbox_gate.py` + `ge_export.py` + Janitor | [README](packs/adk/README.md) |
| **`packs/gecx`** | `gecx-*` | **CX Agent Studio (CES)** texto e áudio (`BidiRunSession`, `cxas-scrapi`) | **16** / **11** | `gecx-eval-runner.sh` + CES `evaluationRuns` + Janitor | [README](packs/gecx/README.md) |
| **`packs/_template-pack`** | `example-*` | Esqueleto validado para criar novos domínios | **1** / **1** | Custom runner | [pack.yaml](packs/_template-pack/pack.yaml) |

---

## ⚡ Como Começar em 3 Minutos

```bash
# 1. Crie o ambiente Python 3.12 e instale as ferramentas do catálogo
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"

# 2. Valide todos os 4 packs (contratos, SHA-40 lockfile, budget de contexto e clean-room)
for p in packs/generic packs/adk packs/gecx packs/_template-pack; do ./build.sh --check "$p"; done

# 3. Execute a suíte completa de testes offline (160+ testes)
./build.sh --test

# 4. (Zero tokens, funciona em Python puro) Escaneie um repositório e gere o Sanity Check + Draft Wave 2
python3 core-gcp-fde/scripts/factory_onboard.py scan \
  --repo /caminho/do/seu-repo --pack generic --roster-preset lean --summary
```

<details>
<summary><strong>Ver também: gerar Release Kits offline e rodar o Docs Site localmente</strong></summary>

```bash
# Gerar Release Kits 100% offline
./build.sh --release-kit packs/generic --out /tmp/generic-kit
./build.sh --release-kit packs/adk     --out /tmp/adk-kit
./build.sh --release-kit packs/gecx    --out /tmp/gecx-kit

# Abrir o Docs Site (Astro Starlight) localmente em http://localhost:4321/gcp-fde-factories/
cd docs-site && npm install --no-package-lock && npm run dev
```

</details>

---

## 🛡️ Segurança Zero-Key & Roteamento Vertex AI

- **Zero Chaves Estáticas:** agentes autenticam no GCP via Scion Hub (`assign` + Policy Troubleshooter em modo `enforce`) recebendo tokens OAuth de 1 h; GitHub Actions usa **WIF OIDC** keyless.
- **Isolamento Split-SA:** quem escreve código (`worker` — só `vertexInferencePredict`) não faz deploy; quem faz deploy (`deployer`) não avalia (`evaluator`); `janitor` nunca entra no Hub; **`DEV / HML / PRD` nunca entram no Hub**.
- **Roteamento Semântico Vertex AI:** tiers genéricos (`small`, `medium`, `large`, `extra-large`) + `thinking_level (0–100)` sem hardcode de versão. Padrão Dia 1 é **`cross-model`** (100% Vertex AI Gemini 1P); **`cross-vendor`** (Gemini escreve, Claude Opus no Model Garden revisa) é opt-in *fail-closed*.

<details>
<summary><strong>Ver diagrama visual de Segurança Split-SA & Matriz de Modelos Vertex AI</strong></summary>

<p align="center">
  <img src="docs/assets/gcp_landing_zone_and_split_sa.png" alt="Landing Zone GCP, 4 Eixos Ortogonais e Isolamento Split-SA Zero-PII" width="96%" />
</p>

| Perfil (`diversity_profile`) | Padrão? | Builder / Architect | Reviewer / Security | Pré-Requisito GCP |
| :--- | :---: | :--- | :--- | :--- |
| **`cross-model`** | **Sim (Dia 1)** | `antigravity-vertex` · `extra-large` (`100`) | `antigravity-vertex` · `large` (`100`) | Apenas Gemini 1P (`claude_model_garden_enabled: false`) |
| **`cross-vendor`** | Opt-In | `antigravity-vertex` · `extra-large` (`100`) | `claude-vertex` · `large` (`75`) | Opt-in manual de Claude no Vertex Model Garden (`fail-closed`) |
| **`single-family`** | Lab | `antigravity-vertex` · `extra-large` (`100`) | Mesma família (aviso humano no PR) | Apenas Gemini 1P |

</details>

---

## 📚 Mapa da Documentação

### Aprender & Operar
| Recurso | Descrição |
| :--- | :--- |
| **[📖 Docs Site (Astro Starlight)](https://carlosmscabral.github.io/gcp-fde-factories/)** | Documentação navegável no estilo do Scion upstream (`docs-site/`) publicada via GitHub Pages com busca full-text em todos os guias, ADRs, Invariantes e 17 ilustrações/mockups. |
| **[🎓 Guia Didático Completo (0 → 100)](docs/AGENT_AUTHORING_AND_OPERATIONS.md)** | Versão em arquivo único (12 capítulos + 16 diagramas): Scion do zero, Raio-X de um agente (`dev-pix`), segurança Split-SA, jornada com AI Coding Agent e Dia 2. |
| **[🛠️ Hands-On Walkthrough (Zero → Teardown `$0`)](docs/HANDS_ON_WALKTHROUGH.md)** | Roteiro prático passo a passo para `generic`, `adk` e `gecx`, pareado com `./scripts/hands-on-walkthrough.sh`. |
| **[🏢 Platform Hub Setup (`1 Hub → N Factories`)](docs/PLATFORM_HUB_SETUP.md)** | Separação Phase A (`platform-init`, 1×) vs. Phase B (`apply`, N×) e isolamento entre múltiplas fábricas no mesmo Hub. |
| **[🗺️ Arquiteturas GCP (Walkthrough HTML Interativo)](docs/gcp-factory-architectures.html)** | Guia visual interativo passo a passo comparando 2-Project No-Sandbox, 3-Project Lite VM + Sandbox e Enterprise HA GKE. |

### Arquitetura, Governança & Provas Live
| Recurso | Descrição |
| :--- | :--- |
| **[🔐 Landing Zone & Org Policies](docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md)** | Topologias 3/2/1 projetos, matriz de APIs, Custom Roles, Split-SA e [Checklist Enterprise](deploy/ENTERPRISE_PREREQUISITES.md). |
| **[📐 21 Architecture Decision Records (`ADR-001`–`ADR-021`)](docs/adr/README.md)** | Todas as decisões rastreáveis de IAM, Vertex AI, ADK nativo, onboarding Wave 2, Delta Watcher, lockdown de containers e FinOps upstream-first. |
| **[⚖️ 21 Invariantes Arquiteturais (`INV-01`–`INV-21`)](docs/INVARIANTS.md)** | Contratos verificáveis ligando ADRs, caminhos de código e testes automatizados. |
| **[🏔️ Hillclimbing Qualification (`HC-01`–`HC-16`)](docs/HILLCLIMBING_CHARTER.md)** | 16 campanhas live em GCP com `$0` residual ([Dashboard HTML](docs/hillclimbing-dashboard.html)). |
| **Camadas do Repositório** | [`core-gcp-fde/`](core-gcp-fde/README.md) · [`deploy/`](deploy/README.md) · [`schemas/`](schemas/README.md) · [`canaries/`](canaries/README.md) · [`docs/specs/`](docs/specs/SPEC_KAIZEN_AND_BROWNFIELD_ONBOARDING.md) |
