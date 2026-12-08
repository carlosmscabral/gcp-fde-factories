<p align="center">
  <a href="https://carlosmscabral.github.io/gcp-fde-factories/"><img src="https://img.shields.io/badge/Docs_Site-Starlight_Live-1A73E8?style=for-the-badge&logo=astro&logoColor=white" alt="Docs Site" /></a>
  <a href="docs/AGENT_AUTHORING_AND_OPERATIONS.md"><img src="https://img.shields.io/badge/Guia_Didático-0_→_100_(7_Caps)-1E8E3E?style=for-the-badge&logo=bookstack&logoColor=white" alt="Guia Didático" /></a>
  <img src="https://img.shields.io/badge/Scion-v0.4.0-4285F4?style=for-the-badge&logo=googlecloud&logoColor=white" alt="Scion v0.4.0" />
  <img src="https://img.shields.io/badge/Release-v0.10.0_(entrecôte)-E37400?style=for-the-badge" alt="Release v0.10.0 (entrecôte)" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-34A853?style=for-the-badge" alt="License Apache-2.0" /></a>
</p>

<p align="center"><a href="README.md">🇧🇷 Português</a> · <strong>🇺🇸 English</strong></p>

> [!NOTE]
> **Disclaimer:** **This is not an officially supported Google product.** This project is not eligible for the [Google Open Source Software Vulnerability Rewards Program](https://bughunters.google.com/open-source-security). This repository is a community engineering reference licensed under [Apache-2.0](LICENSE) (see [NOTICE](NOTICE) and [SECURITY.md](SECURITY.md)), provided "as is", without warranty or commercial SLA.

<p align="center">
  <a href="https://carlosmscabral.github.io/gcp-fde-factories/"><strong>📖 Docs Site</strong></a> ·
  <a href="#grill-me"><strong>🚀 Start via /grill-me</strong></a> ·
  <a href="#day-2"><strong>⚙️ Day-2 Operations</strong></a> ·
  <a href="#packs"><strong>📦 Packs</strong></a> ·
  <a href="#security"><strong>🛡️ Security</strong></a> ·
  <a href="#faq"><strong>❓ FAQ</strong></a> ·
  <a href="docs/adr/README.md"><strong>📐 ADRs &amp; Invariants</strong></a>
</p>

---

## What It Is in 30 Seconds

**[Google Cloud Scion](https://github.com/GoogleCloudPlatform/scion)** provides the *remote office* where multiple AI agents work in parallel inside isolated containers with independent Git branches.

**`gcp-fde-factories`** adds a production-ready enterprise assembly line on Google Cloud on top of Scion:

- **Private GCP infrastructure:** Terraform without public IPs (IAP + Cloud NAT) under a `1 Hub → N Factories` topology.
- **Guided onboarding without hand-written YAML:** `/grill-me` interview via AI Coding Agent backed by 3 fully offline packs (`generic`, `adk`, `gecx`).
- **Zero-Key Split-SA security:** no static keys, strict separation between roles, and `DEV / HML / PRD` excluded from the Hub.
- **Quality, per-PR FinOps, and continuous improvement:** anti-forgery `Verdict Gate` in CI, zero-token per-PR cost estimation (`pr_unit_economics.py`, public Vertex AI list-price estimates only), native Scion Token Budgets (`ADR-026`), `External Delta Watcher` (`0` tokens while polling), and daily `Kaizen` enabled by default at `00:00 BRT`. *(Multi-factory BigQuery analytics remains on the deferred roadmap in [ADR-026](docs/adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md#deferred-roadmap-bigquery-analytical-plane-adr-024).)*

### Where to Start

| Role | Goal | Next Step |
| :--- | :--- | :--- |
| **Tech Lead / PO** | Onboard a repository to the factory | [`🚀 Start via /grill-me`](#grill-me) |
| **Platform / Cloud Ops** | Provision the private Hub on GCP | [`docs/PLATFORM_HUB_SETUP.md`](docs/PLATFORM_HUB_SETUP.md) and [`docs/HANDS_ON_WALKTHROUGH.md`](docs/HANDS_ON_WALKTHROUGH.md) |
| **Security / Architecture** | Audit controls and invariants | [`🛡️ Zero-Key Security`](#security), [`docs/INVARIANTS.md`](docs/INVARIANTS.md), and [`docs/adr/README.md`](docs/adr/README.md) |

> [!TIP]
> **New to Scion?** Browse the **[Interactive Docs Site](https://carlosmscabral.github.io/gcp-fde-factories/)** or the single-file guide ([docs/AGENT_AUTHORING_AND_OPERATIONS.md](docs/AGENT_AUTHORING_AND_OPERATIONS.md)) — both are currently written in PT-BR with visual diagrams, while ADRs, Invariants, `CONTRIBUTING.md`, and `SKILL.md` specs are in English.

---

<a id="grill-me"></a>

## 🚀 Start via /grill-me

You do not write YAML files by hand or memorize CLI commands to configure a factory. The main path is opening your **AI Coding Agent** (Antigravity, Gemini CLI, Claude Code, or Cursor), pointing it to [`core-gcp-fde/skills/factory-onboard/SKILL.md`](core-gcp-fde/skills/factory-onboard/SKILL.md), and completing the guided `/grill-me` interview.

<p align="center">
  <a href="docs/AGENT_AUTHORING_AND_OPERATIONS.md#capítulo-6--como-um-usuário-configura-e-opera-uma-fábrica-usando-um-ai-coding-agent">
    <img src="docs/assets/06_ai_coding_agent_onboarding_flow.png" alt="Guided Onboarding via AI Coding Agent + /grill-me" width="96%" />
  </a>
</p>

> [!IMPORTANT]
> **Try it locally before touching GCP or a Scion Hub:** you can run `/grill-me`, review the **Blueprint Summary**, and generate the onboarding PR 100% locally on your repository today. GCP provisioning (Phase A / Phase B) only starts after the PR is approved and merged.

### Trigger It in 2 Steps

1. Clone `gcp-fde-factories` alongside your target repository (e.g. `~/my-app`), or install [`core-gcp-fde/skills/factory-onboard/SKILL.md`](core-gcp-fde/skills/factory-onboard/SKILL.md) in your agent.
2. Send this starter prompt in the agent chat:

```text
Follow the skill core-gcp-fde/skills/factory-onboard/SKILL.md to configure an autonomous software factory for repository ~/my-app using /grill-me.
```

### The 5-Step Journey

1. **Automated discovery + Sanity Check (`< 2 s`, 0 tokens):** the agent scans stacks, CI workflows, present/missing binaries, and existing AI files, showing the **Brownfield Discovery Sanity Check** before asking any question.
2. **2-block `/grill-me` interview (8 questions):**
   - **Block 1 — Product Owner (4 questions):** 1-sentence mission and non-goals, pack (`generic`/`adk`/`gecx`) and scope (full repo or monorepo subdir), team preset (**`lean` with 5 roles** default vs. `full` with 15–16 roles), invariants + Wave-1 tasks, and autonomy/intake (`factory:ready`).
   - **Block 2 — Engineering (4 questions pre-filled from CI):** confirm `build`/`lint`/`test`/`e2e`, extra tools in `.factory/Dockerfile.customer`, GCP boundary + per-role model/`thinking_level` + cost limits, and active/excluded skills + workspace hazard review.
3. **HARD GATE — Blueprint Summary & free adjustment loop:** before writing a single byte to your repository, the agent stops and displays the consolidated **Blueprint Summary** (roles, models, cost limits, skills, emitted files, and Scion platform defaults). You can adjust anything before approving — the agent proceeds only after explicit human sign-off (`confirmed_by`).
4. **Validated PR (`fail-closed`) with diff preview:** emits one unified `.factory/[<prefix>/]factory.yaml`, a surgical `<= 6 KB` block in `AGENTS.md` plus an `@AGENTS.md` bridge in `CLAUDE.md`, supports rendered diff previews (`emit --dry-run --preview` or TUI `factory_onboard.py wizard`), runs unified validation, and opens the PR without overwriting legacy repository conventions.
5. **Merge → Supervised standby (`1 Hub → N Factories`):**
   - **Phase A (1× per organization or environment):** Terraform provisions the Landing Zone + private Hub (`lite-vm`, or the upstream Scion GKE stack) and locks global governance (see [docs/PLATFORM_HUB_SETUP.md](docs/PLATFORM_HUB_SETUP.md)).
   - **Phase B (N× on the same Hub):** after the PR merges, the repository reconciles onto the Hub (even from Dockerless workstations), receives per-project cost caps, and starts the Coordinator in **supervised standby** — waiting for `"Approved, start Wave-1"` or a `factory:ready` issue.

<details>
<summary><strong>See a real Blueprint Summary excerpt and chat adjustment loop</strong></summary>

Consolidated output shown at the **HARD GATE** before writing any file to `payments-service` (`preset: lean`, `max_wip: 2`):

```markdown
# Factory Blueprint Summary (`payments-service`)
- Pack: `generic@0.10.0` | Mode: `sandbox-direct` | Deploy: `cloud-run` | Autonomy: `supervised` | Diversity: `cross-vendor`
- Agent Limits: `max_duration=2h` | `max_turns=60` | `max_model_calls=150` | `auto_suspend_idle=true`
- Token Budgets (`ADR-026`): `25M/day` | `300M/month` (`action=pause_new`, resets `21:00 BRT`)
- Kaizen Schedule: `enabled=true` | `0 0 * * *` (`America/Sao_Paulo`, 00:00 BRT) -> `sw-coordinator`
```

| Role | Template | Harness | Model Tier / ID | Thinking |
| :--- | :--- | :--- | :--- | :--- |
| `coordinator` | `sw-coordinator` | `antigravity-vertex` | `extra-large` | `100` |
| `developer` | `sw-developer` | `antigravity-vertex` | `extra-large` | `100` |
| `code-reviewer` | `sw-code-reviewer` | `claude-vertex` | `large` | `75` |
| `security-auditor` | `sw-security-auditor` | `claude-vertex` | `large` | `75` |
| `test-engineer` | `sw-test-engineer` | `antigravity-vertex` | `extra-large` | `100` |

**Interactive adjustment loop in chat:**
- **You:** *"Looks good, but switch `developer` to `medium` with thinking `30`, lower `max_turns` to `25`, and exclude the `gcp-kaizen-light` skill."*
- **Agent:** updates the draft and re-renders the Blueprint Summary with your changes applied (`developer` on `medium`/`30`, `max_turns=25`, and `gcp-kaizen-light` excluded).
- **You:** *"Approved (`confirmed_by: Ana Silva`). Open the PR!"*

</details>

> [!TIP]
> **Want to walk through a complete end-to-end session?** Check the worked example on the **[Docs Site](https://carlosmscabral.github.io/gcp-fde-factories/plataforma/onboarding-ai-agent/)** or in **[Chapter 6 of the Didactic Guide](docs/AGENT_AUTHORING_AND_OPERATIONS.md#capítulo-6--como-um-usuário-configura-e-opera-uma-fábrica-usando-um-ai-coding-agent)**.

---

<a id="day-2"></a>

## ⚙️ Day-2 Operations

Once the onboarding PR lands on `main` and the Coordinator enters standby on the Hub, the team operates the factory on real demand:

- **Low-touch intake:** label an issue with `factory:ready` (the **External Delta Watcher** polls at `0` tokens and wakes the team) or message the Coordinator in the Scion Web UI.
- **Verifiable delivery:** the anti-forgery **Verdict Gate** in CI requires real Sandbox execution proof before approving a PR, while the **Janitor** cleans up temporary resources (`if: always()`).
- **Controlled continuous improvement:** daily **Kaizen** closes at `00:00 BRT` (`America/Sao_Paulo`), collects telemetry, and proposes versioned updates (skills, limits, prompts) without mutating production directly.

> [!TIP]
> **Want to explore the Day-2 flow visually?** Open the **[Interactive HTML Walkthrough (5 tabs)](https://carlosmscabral.github.io/gcp-fde-factories/interactive/gcp-factory-architectures.html)** or **[Chapter 7 on the Docs Site](https://carlosmscabral.github.io/gcp-fde-factories/plataforma/dia-2-operacoes/)**.

---

<a id="packs"></a>

## 📦 3 Ready-to-Use Packs

Pick your pack during `/grill-me`. All packs build into **100% offline Release Kits** (zero external URIs, immutable `@sha256:` digests, `<= 1,800` lines/role cap) and offer **`lean` (5-role default)** or **`full` (15–16 SEP roles)**:

| Pack | Prefix | Best For | Templates / Skills | Gate & Janitor | Guide |
| :--- | :---: | :--- | :---: | :--- | :---: |
| **`packs/generic`** | `sw-*` | Any software stack (Python, Go, TS, Java, Rust, CLI, Web, Monorepo) | **15** / **10** | `generic_sandbox_gate.py --base-ref` + Cloud Run Janitor | [README](packs/generic/README.md) |
| **`packs/adk`** | `adk-*` | **ADK 2.15** agents (`agents-cli`, Dockerfile-first) + Agent Engine & **GE App** | **16** / **18** | `adk_sandbox_gate.py` + `ge_export.py` + Janitor | [README](packs/adk/README.md) |
| **`packs/gecx`** | `gecx-*` | **CX Agent Studio (CES)** text and audio (`BidiRunSession`, `cxas-scrapi`) | **16** / **11** | `gecx-eval-runner.sh` + CES `evaluationRuns` + Janitor | [README](packs/gecx/README.md) |
| **`packs/_template-pack`** | `example-*` | Validated scaffold for creating new domain packs | **1** / **1** | Custom runner | [pack.yaml](packs/_template-pack/pack.yaml) |

---

<a id="security"></a>

## 🛡️ Zero-Key Security & Vertex AI Routing

- **Zero Static Keys:** agents authenticate to GCP through Scion Hub (`assign` + Policy Troubleshooter in `enforce` mode) with 1 h OAuth tokens; GitHub Actions uses keyless **WIF OIDC**.
- **Split-SA Isolation:** code authors (`worker` — `vertexInferencePredict` only) cannot deploy; `deployer` cannot evaluate (`evaluator`); `janitor` never enters the Hub; **`DEV / HML / PRD` never enter the Hub**.
- **Semantic Vertex AI Routing (Zero Hardcoded Model Strings):** generic tiers (`small`, `medium`, `large`, `extra-large`) + `thinking_level (0–100)` with zero hardcoded model IDs in built-in presets. Our **recommended profile is `cross-vendor`** (Gemini `extra-large` writes, Claude `large` on Vertex AI Model Garden reviews, verified at `$0` via `fde-factory doctor --mode pre-hub`). Customers restricted to 1P Gemini get a clean explicit fallback to **`cross-model`** (`extra-large` vs `medium` across distinct Gemini families, enforced fail-closed by [ADR-025](docs/adr/ADR-025-cross-model-review-premise.md)).

<details>
<summary><strong>See Split-SA Security diagram &amp; Vertex AI Model Matrix</strong></summary>

<p align="center">
  <img src="docs/assets/gcp_landing_zone_and_split_sa.png" alt="GCP Landing Zone, 4 Orthogonal Axes, and Zero-PII Split-SA Isolation" width="96%" />
</p>

| Profile (`diversity_profile`) | Default? | Builder / Architect | Reviewer / Security | GCP Prerequisite |
| :--- | :---: | :--- | :--- | :--- |
| **`cross-vendor`** | **Recommended** | `antigravity-vertex` · `extra-large` (`100`) | `claude-vertex` · `large` (`75`) | Manual Claude enablement in Vertex Model Garden + `doctor --mode pre-hub` (`fail-closed`) |
| **`cross-model`** | 1P Fallback | `antigravity-vertex` · `extra-large` (`100`) | `antigravity-vertex` · `medium` (`100`, distinct Gemini family, `INV-24` gate) | Gemini 1P only (`claude_model_garden_enabled: false`, zero hardcoded IDs) |
| **`single-family`** | Lab | `antigravity-vertex` · `extra-large` (`100`) | Same family (human warning in PR) | Gemini 1P only |

</details>

---

<a id="faq"></a>

## ❓ Frequently Asked Questions

<details>
<summary><strong>Does it work on legacy (<code>brownfield</code>) repositories without overwriting my <code>AGENTS.md</code>?</strong></summary>

Yes. The initial `< 2 s` scan (`0` tokens) inspects stacks, CI workflows, and existing AI files read-only. During `/grill-me`, legacy conventions are absorbed into `skills/<slug>-repo-conventions/SKILL.md`, your existing `AGENTS.md` only receives a surgical `<= 6 KB` block between `<!-- gcp-fde-factory:start/end -->` markers, `CLAUDE.md` gets an `@AGENTS.md` bridge, and factory configuration lives in a single `.factory/factory.yaml`.

</details>

<details>
<summary><strong>Does it support monorepos with multiple teams sharing one Hub?</strong></summary>

Yes, following the `1 Hub → N Factories` model. Each subproject or team gets its own `.factory/<prefix>/factory.yaml`, an isolated `skills/<slug>-<prefix>-repo-conventions/` skill, a dedicated `harness_config_prefix`, and independent per-project cost limits on the shared Hub.

</details>

<details>
<summary><strong>What does it cost when idle, and how do I prevent runaway token burn?</strong></summary>

Idle agents run with `auto_suspend_idle: true`, the **External Delta Watcher** polls issues and PRs at `0` tokens, and the Coordinator starts in supervised standby waiting for human sign-off. Every factory also enforces *fail-closed* per-agent limits (`max_duration=2h`, `max_turns=60`, `max_model_calls=150`) and **native Scion project-scoped Token Budgets** (`limits.token_budgets`, e.g. `25M/day` and `300M/month` on `lean`, or `0` unlimited, resetting automatically at `21:00 BRT` / `00:00 UTC`, `ADR-026`), all editable in the Blueprint Summary before PR creation. All USD figures are public Vertex AI list-price estimates only (not Cloud Billing invoices).

</details>

<details>
<summary><strong>Can I see per-PR cost estimates and track team delivery metrics?</strong></summary>

Yes. `pr_unit_economics.py` (0 LLM tokens, backed by `scripts/lib/pr_cost_estimate.py` + `model-pricing.yaml`) computes basic USD estimates (public Vertex AI list prices only, not Cloud Billing invoices) and token counts directly from `scion usage --by agent,model`, posting a concise Markdown summary on the PR or Issue. Daily `Kaizen` (`00:00 BRT`, enabled by default) persists snapshots and closed-loop verification in Git (`.factory/kaizen/`). A multi-factory BigQuery analytical warehouse remains documented on the deferred roadmap in [ADR-026 §Deferred Roadmap](docs/adr/ADR-026-native-scion-token-budgets-and-estimated-finops.md#deferred-roadmap-bigquery-analytical-plane-adr-024).

</details>

---

<a id="docs-map"></a>

## 📚 Documentation Map

### Learn & Operate
| Resource | Description |
| :--- | :--- |
| **[📖 Docs Site (Astro Starlight)](https://carlosmscabral.github.io/gcp-fde-factories/)** | Searchable documentation site (`docs-site/`) published on GitHub Pages with guides, ADRs, Invariants, Mermaid diagrams, 2 architecture diagrams, and an interactive 5-tab HTML walkthrough (PT-BR). |
| **[🎓 Full Didactic Guide (0 → 100)](docs/AGENT_AUTHORING_AND_OPERATIONS.md)** | Single-file edition (7 chapters with direct official Scion pointers): fundamentals, Scion quick-map + FDE deltas, Split-SA security, AI Coding Agent onboarding, and Day 2 (PT-BR). |
| **[🛠️ Hands-On Walkthrough (Zero → `$0` Teardown)](docs/HANDS_ON_WALKTHROUGH.md)** | Step-by-step live GCP guide for `generic`, `adk`, and `gecx`, paired with `./scripts/hands-on-walkthrough.sh`. |
| **[🏢 Platform Hub Setup (`1 Hub → N Factories`)](docs/PLATFORM_HUB_SETUP.md)** | Phase A (`platform-init`, 1×) vs. Phase B (`apply`, N×) separation, `fde-factory prereqs`/`doctor`, and multi-factory isolation on a shared Hub. |
| **[🔄 Upgrades, Upstream Bump & Distillation](docs/UPGRADE_AND_MAINTENANCE.md)** | `fde-factory bump` (single root `compat.yaml`), weekly Drift Watch (`09:00 BRT`), two-stage promotion (`L0`–`L3`), and Kaizen `[CATALOG-CANDIDATE]` distillation. |
| **[🗺️ GCP Architectures (Interactive HTML Walkthrough)](https://carlosmscabral.github.io/gcp-fde-factories/interactive/gcp-factory-architectures.html)** | Interactive 5-tab visual guide comparing Scion Core + FDE X-Ray, 2-Project No-Sandbox, 3-Project Lite VM + Sandbox, Enterprise HA GKE, and FinOps, Token Budgets & Kaizen (`ADR-007`/`ADR-026`). |

### Architecture, Governance & Live Evidence
| Resource | Description |
| :--- | :--- |
| **[🔐 Landing Zone & Org Policies](docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md)** | 3/2/1-project topologies, API matrix, 7 Custom Roles, 12 Split-SA identities, `fde-factory prereqs`, and [Enterprise Checklist](deploy/ENTERPRISE_PREREQUISITES.md). |
| **[📐 12 active Architecture Decision Records (`ADR-001`–`ADR-026`)](docs/adr/README.md)** | Consolidated architectural decisions (with full historical ID lineage) covering offline kits, 3-stage deploy, Zero-PII Split-SA + `INV-18`, Verdict Gate + Janitor, closed-loop Kaizen, clean-room, native ADK (`ADR-014`), Delta Watcher (`ADR-018`), unified `factory.yaml` onboarding (`ADR-019`), `L0`–`L3` pyramid (`ADR-022`), zero-hardcode `cross-vendor` routing (`ADR-025`), and native Scion Token Budgets + estimated FinOps (`ADR-026`). |
| **[⚖️ 12 active Architectural Invariants (`INV-01`–`INV-25`)](docs/INVARIANTS.md)** | Non-negotiable platform contracts linking active ADRs, enforcing code paths, and automated domain test suites (plus optional conventions and lineage). |
| **[🏔️ Tiered Qualification & Hillclimbing (`Q-01`–`Q-07`)](docs/HILLCLIMBING_CHARTER.md)** | `L0`–`L3` pyramid, `$0` `L1` smoke (`scripts/ci-l1-smoke.sh`), `S1`–`S6` Freshness Matrix (`6/6 FRESH` on `Scion v0.4.0` GA), Phase 2 benchmarks (`canaries/benchmarks/tasks.yaml`: `BM-ADK-01` and `BM-GENERIC-01` Pass@1 in live `cross-vendor` Gemini + Claude Opus 5.5 mode), and 7 live GCP campaigns with `$0` residual ([Qualification Status `S1`–`S6`](docs/QUALIFICATION_STATUS.md)). |
| **[🧪 Contributing & Local Validation (`CONTRIBUTING.md`)](CONTRIBUTING.md)** | Local `uv` + `build.sh` setup, offline test suite execution, offline Release Kit packaging, and local Docs Site build. |
| **Repository Layers** | [`core-gcp-fde/`](core-gcp-fde/README.md) · [`deploy/`](deploy/README.md) · [`schemas/`](schemas/README.md) · [`canaries/`](canaries/README.md) |
