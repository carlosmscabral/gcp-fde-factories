<p align="center">
  <a href="https://carlosmscabral.github.io/gcp-fde-factories/"><img src="https://img.shields.io/badge/Docs_Site-Starlight_Live-1A73E8?style=for-the-badge&logo=astro&logoColor=white" alt="Docs Site" /></a>
  <a href="docs/AGENT_AUTHORING_AND_OPERATIONS.md"><img src="https://img.shields.io/badge/Guia_Didático-0_→_100-1E8E3E?style=for-the-badge&logo=bookstack&logoColor=white" alt="Guia Didático" /></a>
  <a href="compat.yaml"><img src="https://img.shields.io/badge/Scion-v0.4.0-4285F4?style=for-the-badge&logo=googlecloud&logoColor=white" alt="Scion v0.4.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-34A853?style=for-the-badge" alt="License Apache-2.0" /></a>
</p>

<p align="center"><strong>🇧🇷 Português</strong> · <a href="README.en.md">🇺🇸 English</a></p>

> [!NOTE]
> **Aviso / Disclaimer:** **This is not an officially supported Google product.** This project is not eligible for the [Google Open Source Software Vulnerability Rewards Program](https://bughunters.google.com/open-source-security). Este repositório é uma referência comunitária de engenharia licenciada sob [Apache-2.0](LICENSE) (veja [NOTICE](NOTICE) e [SECURITY.md](SECURITY.md)), fornecida "como está" (*as is*), sem garantia ou SLA comercial.

---

## O Que É em 30 Segundos

O **[Google Cloud Scion](https://github.com/GoogleCloudPlatform/scion)** fornece o *escritório remoto* onde agentes de IA trabalham em paralelo em containers isolados com branches Git independentes.

O **`gcp-fde-factories`** adiciona a linha de montagem corporativa pronta no Google Cloud sobre o Scion:

- **Infraestrutura privada no GCP:** Terraform sem IP público (IAP + Cloud NAT) no modelo `1 Hub → N Fábricas` (`lite-vm` ou stack GKE upstream do Scion).
- **Onboarding guiado sem YAML manual:** entrevista `/grill-me` via AI Coding Agent com **HARD GATE Blueprint Summary** e 3 packs 100% offline (`generic`, `adk`, `gecx`).
- **Segurança Zero-Key Split-SA:** zero chaves estáticas, isolamento entre papéis (`worker`, `deployer`, `evaluator`, `janitor` fora do Hub) e `DEV / HML / PRD` excluídos do Hub.
- **Qualidade, FinOps por PR e melhoria contínua:** `Verdict Gate` anti-falsificação no CI, Token Budgets nativos do Scion (`ADR-026`), estimativa básica de custo por PR em preço público de lista Vertex AI (`pr_unit_economics.py`, 0 tokens), `External Delta Watcher` (`0` tokens no polling) e `Kaizen` diário habilitado por padrão às `00:00 BRT`.

---

## Por Onde Começar

| Perfil | Objetivo | Próximo Passo |
| :--- | :--- | :--- |
| **Tech Lead / PO** | Configurar uma fábrica no seu repositório via `/grill-me` | Siga [`core-gcp-fde/skills/factory-onboard/SKILL.md`](core-gcp-fde/skills/factory-onboard/SKILL.md) ou o [Guia de Onboarding no Docs Site](https://carlosmscabral.github.io/gcp-fde-factories/plataforma/onboarding-ai-agent/) |
| **Platform / Cloud Ops** | Provisionar Landing Zone, Hub privado e reconciliar o Stage 03 | Runbook único: [`docs/HANDS_ON_WALKTHROUGH.md`](docs/HANDS_ON_WALKTHROUGH.md) · Topologia `1 Hub → N`: [`docs/PLATFORM_HUB_SETUP.md`](docs/PLATFORM_HUB_SETUP.md) |
| **Segurança / Arquitetura** | Auditar IAM Split-SA, ADRs, Invariantes e provas live | [`docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md`](docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md) · [`docs/INVARIANTS.md`](docs/INVARIANTS.md) · [`docs/adr/README.md`](docs/adr/README.md) |

### Disparar o Onboarding `/grill-me` em 2 Passos (100% Local Antes do GCP)

1. Clone o `gcp-fde-factories` ao lado do repositório alvo (ex.: `~/meu-app`).
2. Abra seu AI Coding Agent (Antigravity, Gemini CLI, Claude Code ou Cursor) e envie:

```text
Siga a skill core-gcp-fde/skills/factory-onboard/SKILL.md para configurar uma fábrica autônoma no repositório ~/meu-app usando /grill-me.
```

---

## Os 3 Packs Prontos

Todos compilam em **Release Kits 100% offline** (digests `@sha256:` imutáveis, preset padrão `lean` com 5 papéis de entrega + `kaizen-analyst` diário efêmero, ou `full`):

| Pack | Prefix | Para Que Serve | Gate & Janitor | Guia |
| :--- | :---: | :--- | :--- | :---: |
| **`packs/generic`** | `sw-*` | Qualquer stack (Python, Go, TS, Java, Rust, CLI, Web, Monorepo) | `generic_sandbox_gate.py --base-ref` + Cloud Run Janitor | [README](packs/generic/README.md) |
| **`packs/adk`** | `adk-*` | Agentes **ADK** (`agents-cli`, Dockerfile-first) + Agent Engine & **GE App** | `adk_sandbox_gate.py` + `ge_export.py` + Janitor | [README](packs/adk/README.md) |
| **`packs/gecx`** | `gecx-*` | **CX Agent Studio (CES)** texto e áudio (`BidiRunSession`, `cxas-scrapi`) | `gecx-eval-runner.sh` + CES `evaluationRuns` + Janitor | [README](packs/gecx/README.md) |
| **`packs/_template-pack`** | `example-*` | Esqueleto validado para novos domínios | Custom runner | [pack.yaml](packs/_template-pack/pack.yaml) |

---

## Mapa Canônico da Documentação

- **[📖 Docs Site Interativo (Astro Starlight)](https://carlosmscabral.github.io/gcp-fde-factories/)** — guia didático navegável `0 → 100`, onboarding passo a passo, Dia 2 e busca full-text ([versão arquivo único](docs/AGENT_AUTHORING_AND_OPERATIONS.md)).
- **[🗺️ Walkthrough HTML Interativo das Arquiteturas GCP](https://carlosmscabral.github.io/gcp-fde-factories/interactive/gcp-factory-architectures.html)** — 5 abas interativas (`Scion Core + FDE X-Ray`, `2-Project`, `3-Project Lite VM`, `HA GKE`, `FinOps & Kaizen`).
- **[🛠️ Runbook Único Hands-On (Zero → Teardown `$0`)](docs/HANDS_ON_WALKTHROUGH.md)** · **[🏢 Platform Hub Setup (`1 Hub → N`)](docs/PLATFORM_HUB_SETUP.md)** · **[🔄 Upgrades & Destilação](docs/UPGRADE_AND_MAINTENANCE.md)**.
- **[🔐 Landing Zone & Org Policies](docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md)** · **[✅ Checklist Enterprise](deploy/ENTERPRISE_PREREQUISITES.md)** · **[📐 ADRs](docs/adr/README.md)** · **[⚖️ Invariantes](docs/INVARIANTS.md)**.
- **[🏔️ Status de Qualificação Live (`S1`–`S6` auto-gerado)](docs/QUALIFICATION_STATUS.md)** · **[Charter `L0`–`L3`](docs/HILLCLIMBING_CHARTER.md)** · **[🧪 Contribuição](CONTRIBUTING.md)**.
- **Camadas do Repositório:** [`core-gcp-fde/`](core-gcp-fde/README.md) · [`deploy/`](deploy/README.md) · [`schemas/`](schemas/README.md) · [`canaries/`](canaries/README.md)
