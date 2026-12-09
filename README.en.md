<p align="center">
  <a href="https://carlosmscabral.github.io/gcp-fde-factories/"><img src="https://img.shields.io/badge/Docs_Site-Starlight_Live-1A73E8?style=for-the-badge&logo=astro&logoColor=white" alt="Docs Site" /></a>
  <a href="docs/AGENT_AUTHORING_AND_OPERATIONS.md"><img src="https://img.shields.io/badge/Didactic_Guide-0_→_100-1E8E3E?style=for-the-badge&logo=bookstack&logoColor=white" alt="Didactic Guide" /></a>
  <a href="compat.yaml"><img src="https://img.shields.io/badge/Scion-v0.4.0-4285F4?style=for-the-badge&logo=googlecloud&logoColor=white" alt="Scion v0.4.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-34A853?style=for-the-badge" alt="License Apache-2.0" /></a>
</p>

<p align="center"><a href="README.md">🇧🇷 Português</a> · <strong>🇺🇸 English</strong></p>

> [!NOTE]
> **Disclaimer:** **This is not an officially supported Google product.** This project is not eligible for the [Google Open Source Software Vulnerability Rewards Program](https://bughunters.google.com/open-source-security). This repository is a community engineering reference licensed under [Apache-2.0](LICENSE) (see [NOTICE](NOTICE) and [SECURITY.md](SECURITY.md)), provided "as is", without warranty or commercial SLA.

---

## What It Is in 30 Seconds

**[Google Cloud Scion](https://github.com/GoogleCloudPlatform/scion)** provides the *remote office* where multiple AI agents work in parallel inside isolated containers with independent Git branches.

**`gcp-fde-factories`** adds a production-ready enterprise assembly line on Google Cloud on top of Scion:

- **Private GCP infrastructure:** Terraform without public IPs (IAP + Cloud NAT) under a `1 Hub → N Factories` topology (`lite-vm` or upstream Scion GKE stack).
- **Guided onboarding without hand-written YAML:** `/grill-me` interview via AI Coding Agent with a mandatory **Blueprint Summary HARD GATE** and 3 fully offline packs (`generic`, `adk`, `gecx`).
- **Zero-Key Split-SA security:** no static keys, strict role separation (`worker`, `deployer`, `evaluator`, and `janitor` excluded from the Hub), and `DEV / HML / PRD` excluded from the Hub.
- **Quality, per-PR FinOps, and continuous improvement:** anti-forgery `Verdict Gate` in CI, native Scion Token Budgets (`ADR-026`), zero-token per-PR public Vertex AI list-price estimates (`pr_unit_economics.py`), `External Delta Watcher` (`0` tokens while polling), and daily `Kaizen` enabled by default at `00:00 BRT`.

---

## Where to Start

| Role | Goal | Next Step |
| :--- | :--- | :--- |
| **Tech Lead / PO** | Onboard a repository via `/grill-me` | Follow [`core-gcp-fde/skills/factory-onboard/SKILL.md`](core-gcp-fde/skills/factory-onboard/SKILL.md) or the [Onboarding Guide](https://carlosmscabral.github.io/gcp-fde-factories/plataforma/onboarding-ai-agent/) |
| **Platform / Cloud Ops** | Provision Landing Zone, private Hub, and Stage 03 | Single runbook: [`docs/HANDS_ON_WALKTHROUGH.md`](docs/HANDS_ON_WALKTHROUGH.md) · `1 Hub → N`: [`docs/PLATFORM_HUB_SETUP.md`](docs/PLATFORM_HUB_SETUP.md) |
| **Security / Architecture** | Audit Split-SA IAM, ADRs, Invariants, and live proofs | [`docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md`](docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md) · [`docs/INVARIANTS.md`](docs/INVARIANTS.md) · [`docs/adr/README.md`](docs/adr/README.md) |

### Trigger `/grill-me` Onboarding in 2 Steps (100% Local Before GCP)

1. Clone `gcp-fde-factories` alongside your target repository (e.g. `~/my-app`).
2. Open your AI Coding Agent (Antigravity, Gemini CLI, Claude Code, or Cursor) and send:

```text
Follow the skill core-gcp-fde/skills/factory-onboard/SKILL.md to configure an autonomous software factory for repository ~/my-app using /grill-me.
```

---

## 3 Ready-to-Use Packs

All packs build into **100% offline Release Kits** (immutable `@sha256:` digests, default `lean` preset with 5 delivery roles + ephemeral daily `kaizen-analyst`, or `full`):

| Pack | Prefix | Best For | Gate & Janitor | Guide |
| :--- | :---: | :--- | :--- | :---: |
| **`packs/generic`** | `sw-*` | Any software stack (Python, Go, TS, Java, Rust, CLI, Web, Monorepo) | `generic_sandbox_gate.py --base-ref` + Cloud Run Janitor | [README](packs/generic/README.md) |
| **`packs/adk`** | `adk-*` | **ADK** agents (`agents-cli`, Dockerfile-first) + Agent Engine & **GE App** | `adk_sandbox_gate.py` + `ge_export.py` + Janitor | [README](packs/adk/README.md) |
| **`packs/gecx`** | `gecx-*` | **CX Agent Studio (CES)** text and audio (`BidiRunSession`, `cxas-scrapi`) | `gecx-eval-runner.sh` + CES `evaluationRuns` + Janitor | [README](packs/gecx/README.md) |
| **`packs/_template-pack`** | `example-*` | Validated scaffold for new domain packs | Custom runner | [pack.yaml](packs/_template-pack/pack.yaml) |

---

## Canonical Documentation Map

- **[📖 Interactive Docs Site (Astro Starlight)](https://carlosmscabral.github.io/gcp-fde-factories/)** — searchable `0 → 100` didactic guide, `/grill-me` walkthrough, and Day-2 handbook in PT-BR ([single-file edition](docs/AGENT_AUTHORING_AND_OPERATIONS.md)).
- **[🗺️ Interactive GCP Architecture Walkthrough (HTML)](https://carlosmscabral.github.io/gcp-fde-factories/interactive/gcp-factory-architectures.html)** — 5 interactive tabs (`Scion Core + FDE X-Ray`, `2-Project`, `3-Project Lite VM`, `HA GKE`, `FinOps & Kaizen`).
- **[🛠️ Single Hands-On Runbook (Zero → `$0` Teardown)](docs/HANDS_ON_WALKTHROUGH.md)** · **[🏢 Platform Hub Setup (`1 Hub → N`)](docs/PLATFORM_HUB_SETUP.md)** · **[🔄 Upgrades & Distillation](docs/UPGRADE_AND_MAINTENANCE.md)**.
- **[🔐 Landing Zone & Org Policies](docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md)** · **[✅ Enterprise Checklist](deploy/ENTERPRISE_PREREQUISITES.md)** · **[📐 ADRs](docs/adr/README.md)** · **[⚖️ Invariants](docs/INVARIANTS.md)**.
- **[🏔️ Live Qualification Status (`S1`–`S6` auto-generated)](docs/QUALIFICATION_STATUS.md)** · **[Charter `L0`–`L3`](docs/HILLCLIMBING_CHARTER.md)** · **[🧪 Contributing](CONTRIBUTING.md)**.
- **Repository Layers:** [`core-gcp-fde/`](core-gcp-fde/README.md) · [`deploy/`](deploy/README.md) · [`schemas/`](schemas/README.md) · [`canaries/`](canaries/README.md)
