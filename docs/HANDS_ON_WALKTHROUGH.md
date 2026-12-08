# Guia Didático Hands-On — Fábricas Autônomas do Zero ao Teardown (`packs/gecx`, `packs/adk` e `packs/generic`)

**Versão:** `v0.10.0` (`entrecôte · Q-01–Q-07`) · **Scion Pinado:** `v0.4.0`
**Audiência:** FDEs e engenheiros Google Cloud executando o fluxo completo de `packs/gecx`, `packs/adk` ou `packs/generic` (`sw-*`) do zero até o teardown a `$0`, sem passos ocultos.

---

## 1. Visão Macro e Ordem Correta Sem Paradoxo

```mermaid
flowchart LR
    P0["Passo 0 · Pré-requisitos + E1<br/>Binários pinados + scan<br/>+ /grill-me + prereqs"] -->|"Toggles tfvars"| B["Passo 1 · Estágios 01 + 02<br/>Terraform GCP<br/>(VPC, AR, 6-12 SAs, Hub VM)"]
    B -->|"landing-zone-outputs.json<br/>+ Túnel IAP + Login"| C["Passo 2 · Imagens + E2 + Stage 03<br/>stage-release-kit -> emit (@sha256)<br/>-> bootstrap apply"]
    C -->|"Standby coordinator<br/>+ PR + Veredito"| D["Passo 3 · Ciclo PR & Teardown<br/>L1/L2 -> CI Verdict Gate<br/>-> always() Janitor -> Destroy"]
```

---

## 2. Script Interativo Local (`scripts/hands-on-walkthrough.sh`)

O script executa os passos locais de verificação e build para **qualquer um dos 3 packs** (`--pack gecx`, `--pack adk` ou `--pack generic`), pausando antes de cada etapa para explicar o porquê:

```bash
# Escolha --pack gecx, --pack adk ou --pack generic
./scripts/hands-on-walkthrough.sh --pack generic --step 1   # Static Catalog Gate (--check)
./scripts/hands-on-walkthrough.sh --pack generic --step 2   # Full Offline Unit Test Suite (--test)
./scripts/hands-on-walkthrough.sh --pack generic --step 3   # Build Offline Release Kit (--release-kit)
./scripts/hands-on-walkthrough.sh --pack generic --step 4   # Terraform Validate (01 + lite-vm)
./scripts/hands-on-walkthrough.sh --pack generic --step 5   # Contract Canaries (GECX/ADK; Scion snapshot-only)
```

Para inspecionar uma Hub VM já implantada via IAP SSH (**Step 6**):

```bash
./scripts/hands-on-walkthrough.sh \
  --step 6 \
  --gcloud-config <SEU_CONFIG_GCLOUD> \
  --hub-project <SEU_HUB_PROJECT_ID> \
  --hub-vm <SEU_HUB_VM_NAME>
```

---

## 3. Fluxo Completo de Implantação em Cliente (Do Zero ao Teardown)

### Etapa 0 — Pré-Requisitos Locais & Binário `scion` Pinado

Garanta os binários locais antes de começar: `gcloud`, `terraform` (`>= 1.6`, conforme `deploy/01-landing-zone/versions.tf`), `jq`, `uv`, `python3` com `PyYAML` instalado (usado por `parse_hub_project.py` no Stage 03), `crane` (apenas se usar `--mode mirror`) e o **CLI `scion` exato listado em `compat.yaml`** (`v0.4.0` — o `preflight` do Stage 03 aborta se a versão divergir):

```bash
# Instale o scion v0.4.0 verificando o SHA-256 exato de compat.yaml
SCION_VER="v0.4.0"
SCION_SHA="1ab0b3aa9de8d70ad3c4e145344b1b4b8f1ad41cea49e30450a7f540a3901c31"
curl -fsSLO "https://github.com/GoogleCloudPlatform/scion/releases/download/${SCION_VER}/scion-linux-amd64.tar.gz"
echo "${SCION_SHA}  scion-linux-amd64.tar.gz" | sha256sum -c -
tar -xzf scion-linux-amd64.tar.gz -C ~/.local/bin scion && rm -f scion-linux-amd64.tar.gz
scion version
```

### Etapa A — Validar o Catálogo e Gerar o Release Kit Offline

Escolha `PACK=gecx` (`16` templates, `11` skills), `PACK=adk` (`16` templates, `18` skills com `agents-cli` nativo) ou `PACK=generic` (`15` templates `sw-*`, `10` skills):

```bash
PACK=generic   # ou gecx / adk
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e ".[dev]"
./build.sh --check "packs/${PACK}"
./build.sh --test --cov
./scripts/ci-l1-smoke.sh --live-scion
./build.sh --release-kit "packs/${PACK}" --out "/tmp/${PACK}-kit"
```

### Etapa E1 (Repos Brownfield ou Greenfield — **Antes** do Stage 01) — Scan 0-Token & `/grill-me`

Para repositórios brownfield **ou greenfield** (`is_greenfield: true` gera `Greenfield Target Check` e `GAP-W0-SCAFFOLD`), rode o `scan` e conduza a entrevista `/grill-me` **antes do Stage 01**, pois as respostas do PO (`deploy_target`, `mode`, `enable_sandbox_project`, `existing_hub`) definem os toggles do Terraform:

```bash
python3 core-gcp-fde/scripts/factory_onboard.py scan \
  --repo /caminho/do/repo-cliente \
  --pack "${PACK}" \
  --roster-preset lean \
  --emit-draft /tmp/factory-draft.yaml \
  --json

# Conduza o /grill-me enxuto de 2 blocos / 8 perguntas (4 de PO + 4 de Engenharia),
# preenchendo confirmed_by, wave_1 / wave_0 e comandos em /tmp/factory-draft.yaml.
# O preset padrao e lean (5 papeis); use --roster-preset full quando precisar de todos os especialistas.

# Sondagem read-only de Org Policies e geracao do pacote de acesso + tfvars sugerido:
fde-factory doctor --mode pre-hub \
  --hub-project <HUB_PROJECT> --inference-project <INF_PROJECT> --sandbox-project <SBX_PROJECT> \
  --profile /tmp/factory-draft.yaml --json > /tmp/doctor-prehub.json
fde-factory prereqs --profile /tmp/factory-draft.yaml \
  --live-probe-json /tmp/doctor-prehub.json --out-dir /tmp/prereqs
```

### Etapa B — Aplicar Stage 01 (`deploy/01-landing-zone`)

Use `/tmp/prereqs/stage01.suggested.tfvars` (ou copie [deploy/01-landing-zone/example.tfvars](../deploy/01-landing-zone/example.tfvars) para `/tmp/stage01.tfvars`).

> [!NOTE]
> **Seleção explícita de packs (`var.packs`, `B-8`):** em `variables.tf`, `packs` **não tem valor default** — assim projetos `adk` ou `generic` nunca herdam 110 grants CES nem APIs CES/TTS por omissão.

- **`packs/gecx`:** `packs = ["gecx"]`
- **`packs/adk`:** `packs = ["adk"]` (cria também `<name_prefix>-adk-runtime@` no Sandbox — `ADR-003`)
- **`packs/generic` com Cloud Run Sandbox:** `packs = ["generic"]` (`iam_generic.tf`)
- **Exceção CI-only / `deploy_target: none` sem Sandbox:** `enable_sandbox_project = false` e `packs = []` (omite SAs de Sandbox e move o staging bucket para `hub_project_id`)
- **GitHub Actions WIF keyless:** `enable_github_wif = true` e `github_repository = "org/repo"` *(observação: no Stage 01 atual, o WIF só é provisionado quando `enable_sandbox_project = true`)*
- **Scheduled Out-of-Band Janitor (`ADR-005`):** `enable_scheduled_janitor = true` no Stage 01 e Stage 02 `lite-vm` para varredura horária automática em Cloud Run v2 Job

```bash
export GOOGLE_OAUTH_ACCESS_TOKEN="$(gcloud --configuration=<CONFIG> auth print-access-token)"
terraform -chdir=deploy/01-landing-zone init
terraform -chdir=deploy/01-landing-zone apply -var-file=/tmp/stage01.tfvars
terraform -chdir=deploy/01-landing-zone output -json > /tmp/landing-zone-outputs.json
```

### Etapa C — Aplicar Stage 02 (`deploy/02-factory-runtime/lite-vm`)

*(Nota: para HA GKE multi-réplica, implante diretamente o Helm chart / Terraform upstream do `GoogleCloudPlatform/scion` documentado em [deploy/README.md](../deploy/README.md). Um único Hub `lite-vm` suporta várias fábricas em paralelo — validado no `HC-09`.)*

```bash
jq '{
  hub_project_id: .hub_project_id.value,
  region: .region.value,
  zone: .zone.value,
  name_prefix: .name_prefix.value,
  subnet_self_link: .subnet_self_link.value,
  hub_sa_email: .hub_sa_email.value,
  artifact_registry_url: .artifact_registry_url.value
}' /tmp/landing-zone-outputs.json > /tmp/stage02.tfvars.json

terraform -chdir=deploy/02-factory-runtime/lite-vm init
terraform -chdir=deploy/02-factory-runtime/lite-vm apply -var-file=/tmp/stage02.tfvars.json
```

> [!TIP]
> **Web UI HTTPS e Stage 03 headless sem túnel SSH (`enable_iap_proxy = true`):** para acessar o Scion Web UI direto pelo navegador sob IAP (zero `allUsers`) e rodar Stage 03 / `doctor` headless sem túnel SSH nem login interativo, passe `--enable-iap-proxy` no `fde-factory prereqs` (e no `fde-factory doctor --mode post-hub`), preencha `admin_emails` / `oidc_allowed_domains`, `iap_proxy_image`, `iap_proxy_sa_email`, `hub_admin_sa_email` (outputs do Stage 01) e `iap_proxy_members` no `stage02.tfvars`. Depois rode Stage 03 (`platform-init`, `apply`) e `doctor` diretamente contra `https://<iap-proxy>.run.app` com `--auth-mode iap-sa --stage02-outputs /tmp/stage02-outputs.json` (Issue `#53`).

### Etapa D — Construir Imagens por Digest (`stage-release-kit.sh`)

Constrói **a imagem lean de CI (`<pack>-runtime`)** e **a imagem de agente Scion com `sciontool` (`<pack>-antigravity-runtime`)** dentro do `hub_project_id` do cliente e carimba os `@sha256:` reais no `manifest.json` e nos `harness-configs/*/config.yaml`:

```bash
# Use os digests @sha256 fixados em compat.yaml (o release upstream v0.4.0 GA corresponde ao commit 8333e761 no GHCR)
"/tmp/${PACK}-kit/bootstrap/stage-release-kit.sh" \
  --mode rebuild \
  --gcloud-config <CONFIG> \
  --kit "/tmp/${PACK}-kit" \
  --landing-zone /tmp/landing-zone-outputs.json \
  --antigravity-base-image ghcr.io/homebrew-scion/scion-antigravity@sha256:614d496fa9b409bbcddc4bbdefdfcc258390c416fb1af8c0adbb8814a9d5cc4f
```

*(Adicione `--claude-base-image ghcr.io/homebrew-scion/scion-claude@sha256:b4ab31da587dfde3f3f42667aaad1fdbf5b0393aba9738ba16cef191c9020555` quando `harnesses.claude_model_garden_enabled: true`.)*

### Etapa E2 — Emitir `.factory/[<prefix>/]factory.yaml` & Abrir Acesso ao Hub

Materialize o Layer 3 (`.factory/[<prefix>/]factory.yaml` + `AGENTS.md <= 6 KB`) no repositório cliente, rode o gate unificado `validate` e abra o túnel IAP + autenticação no Scion Hub. Passe `--pack-image "$PACK_IMAGE_DIGEST"` apenas quando `missing_binaries` ou `heavy_test_binaries` exigir um `Dockerfile.customer` gerado automaticamente (quando não há binários extras, o `emit` dispensa `--pack-image` e pode rodar antes mesmo do Cloud Build da Etapa D):

```bash
# 1. Visualize os diffs (--dry-run --preview), use o TUI interativo (wizard) ou emita o overlay Wave 2 (--interactive / --pr suportados) e valide
#    Se houver missing_binaries/heavy_test_binaries, adicione: --pack-image "$(jq -r ".images[\"${PACK}-antigravity-runtime\"]" "/tmp/${PACK}-kit/manifest.json")"
python3 core-gcp-fde/scripts/factory_onboard.py emit \
  --repo /caminho/do/repo-cliente \
  --profile /tmp/factory-draft.yaml \
  --dry-run --preview

python3 core-gcp-fde/scripts/factory_onboard.py emit \
  --repo /caminho/do/repo-cliente \
  --profile /tmp/factory-draft.yaml

python3 core-gcp-fde/scripts/factory_onboard.py validate \
  --repo /caminho/do/repo-cliente
  # Para monorepos com multiplas fabricas: --config .factory/<prefix>/factory.yaml

# Confira o modelo que o Coordinator vai usar para o revisor (premissa cross-model, ADR-025).
# O campo "family" do code-reviewer precisa ser diferente do developer.
python3 core-gcp-fde/scripts/factory_onboard.py routing \
  --repo /caminho/do/repo-cliente --role code-reviewer

# 2. Em um terminal separado, abra o tunel IAP SSH para a VM privada do Hub (zero IP publico)
HUB_VM="$(terraform -chdir=deploy/02-factory-runtime/lite-vm output -raw hub_vm_name)"
HUB_PROJECT="$(jq -r '.hub_project_id.value' /tmp/landing-zone-outputs.json)"
HUB_ZONE="$(jq -r '.zone.value' /tmp/landing-zone-outputs.json)"
gcloud --configuration=<CONFIG> compute ssh "$HUB_VM" \
  --project="$HUB_PROJECT" --zone="$HUB_ZONE" --tunnel-through-iap \
  -- -N -L 8080:127.0.0.1:8080

# 3. No terminal principal, conecte o CLI e autentique
scion hub add fde-hub http://127.0.0.1:8080
scion hub auth login --hub fde-hub
scion use --hub fde-hub
# Em estacoes com Docker local:
#   cd /caminho/do/repo-cliente && scion init && scion hub link
# Em estacoes sem Docker local (ex.: Cloudtop), exporte SCION_HUB_TOKEN no passo 5:
#   o proprio `bootstrap-hub-project.sh apply --repo ...` cria e vincula o projeto remoto via API!

# 4. Para repos privados no GitHub, grave GITHUB_TOKEN e GH_TOKEN via stdin (sem expor o segredo em argv) com injectionMode=always (no Scion v0.4 o default e as_needed)
#    Substitua <PROJECT_ID_OU_SLUG> pelo UUID ou slug do projeto no Hub (ou use --project sem valor quando .scion/settings.yaml estiver vinculado).
gh auth token | scion hub secret set --project="<PROJECT_ID_OU_SLUG>" GITHUB_TOKEN - --hub http://127.0.0.1:8080
scion hub secret update --project="<PROJECT_ID_OU_SLUG>" GITHUB_TOKEN --injection-mode always --hub http://127.0.0.1:8080
gh auth token | scion hub secret set --project="<PROJECT_ID_OU_SLUG>" GH_TOKEN - --hub http://127.0.0.1:8080
scion hub secret update --project="<PROJECT_ID_OU_SLUG>" GH_TOKEN --injection-mode always --hub http://127.0.0.1:8080

# 5. Exporte SCION_HUB_TOKEN sem gravar no historico do shell (use apenas sobre https:// ou tunel loopback 127.0.0.1)
#    O Stage 03 envia o bearer token via arquivo temporario 0600 (`curl -K`), nunca na linha de comando.
set +o history
export SCION_HUB_TOKEN="$(scion hub token create --name stage03-bootstrap --expires 1h --format json | jq -r '.token')"
set -o history
```

### Etapa F — Reconciliar o Scion Hub no Stage 03 (`bootstrap-hub-project.sh`)

O Stage 03 segue a separação **1 Hub → N Factories** ([PLATFORM_HUB_SETUP.md](PLATFORM_HUB_SETUP.md)): rode **`platform-init` uma única vez por Hub** (Phase A — trava governança global, `server.hub.soft_delete_retention=168h` para preservar labels de Unit Economics após `scion delete`, `web.decisions`, `hub.artifacts`, `lifecycle.never_suspend`, `tokenomics.usage_ledger` e telemetria) e depois **`apply` uma vez por fábrica** (Phase B — valida `compat.yaml`, publica skills, sincroniza harness-configs com `GOOGLE_CLOUD_QUOTA_PROJECT`, filtra templates por `roster.preset` / `roster.disabled_roles`, registra as SAs aplicáveis, agenda `daily-kaizen` às `00:00 BRT` e **inicia o `<prefix>-coordinator` em standby PO-gated**; passe `--no-start-coordinator` em CI headless):

```bash
# Se quiser fail-closed (apenas com roles/iam.denyReviewer na org), exporte tambem:
# export GCP_IAM_DENY_UNKNOWN_POLICY=fail-closed

# Phase A (1x por Hub): inicializa governanca global, Decisions/Artifacts e lifecycle
# Com enable_iap_proxy = true, troque --hub por https://<iap-proxy>.run.app e adicione --auth-mode iap-sa (zero SSH/SCION_HUB_TOKEN).
"/tmp/${PACK}-kit/bootstrap/bootstrap-hub-project.sh" platform-init \
  --kit "/tmp/${PACK}-kit" --hub http://127.0.0.1:8080 \
  --landing-zone /tmp/landing-zone-outputs.json \
  --stage02-outputs /tmp/stage02-outputs.json

# Phase B (Nx por fabrica): preflight, plan e apply do repositorio cliente
"/tmp/${PACK}-kit/bootstrap/bootstrap-hub-project.sh" preflight \
  --kit "/tmp/${PACK}-kit" --hub http://127.0.0.1:8080

"/tmp/${PACK}-kit/bootstrap/bootstrap-hub-project.sh" plan \
  --kit "/tmp/${PACK}-kit" --hub http://127.0.0.1:8080

"/tmp/${PACK}-kit/bootstrap/bootstrap-hub-project.sh" apply \
  --kit "/tmp/${PACK}-kit" --hub http://127.0.0.1:8080 \
  --landing-zone /tmp/landing-zone-outputs.json \
  --repo /caminho/do/repo-cliente
  # Opcional sob Cloud Run IAP: --hub https://<iap-proxy>.run.app --auth-mode iap-sa --stage02-outputs /tmp/stage02-outputs.json
  # Opcional em monorepos com multiplas fabricas: --config .factory/<prefix>/factory.yaml
```

> [!TIP]
> Confira o nome exato do Coordinator com `scion list` (em repos `v0.7.0+`, o nome é `<prefix>-coordinator`, ex.: `sw-coordinator`, definido em `kaizen.coordinator_agent` de `.factory/[<prefix>/]factory.yaml`). Antes do `apply`, valide Stage 01/02 com `fde-factory doctor --mode post-hub --landing-zone /tmp/landing-zone-outputs.json --repo /caminho/do/repo-cliente --hub http://127.0.0.1:8080` (ou `--hub https://<iap-proxy>.run.app --auth-mode iap-sa --stage02-outputs /tmp/stage02-outputs.json`).

### Etapa G — Ciclo Split-SA de PR e Anti-Falsificação (CI Verdict Gate)

```mermaid
sequenceDiagram
    autonumber
    participant Runner as Pack Gate Runner
    participant Dep as Deployer SA
    participant Eval as Evaluator SA
    participant GCP as Sandbox API CES Vertex ou Cloud Run
    participant CI as Verdict Gate Workflow
    participant Jan as Janitor SA

    Runner->>Runner: Level 1 offline com ambiente sem credenciais
    Runner->>Dep: Implanta recurso efemero CI PR-N-sha7
    Dep->>GCP: Push app CES ou Agent Engine ou Cloud Run
    GCP-->>Dep: Retorna resource name
    Runner->>Eval: Executa evals ou smoke E2E somente leitura
    Eval->>GCP: Roda evals e valida metricas reais
    Eval-->>Runner: Emite .factory/verdicts/pr-N.json vinculado ao commit_sha
    CI->>GCP: Readback independente dentro da imagem por digest
    GCP-->>CI: Confirma recurso CI e identidade do avaliador
    CI->>Jan: if always DELETE recurso efemero
    Jan->>GCP: Remove recurso CI
```

*(Para repositórios `packs/generic` com `deploy_target: none` e `mode: ci-only`, `generic_sandbox_gate.py --base-ref origin/main` executa o Level 1 determinístico no CI sem criar recursos no Sandbox.)*

### Etapa H — Teardown Completo Até `$0` (`INV-16`)

Ao encerrar um piloto ou laboratório efêmero, destrua sempre **de baixo para cima** para não deixar recursos órfãos:

```bash
# 1. Garanta git push das branches desejadas e remova agentes bottom-up (workers -> EM -> coordinator)
scion list
scion delete <worker-ou-coordinator> --non-interactive

# 2. (Opcional) Salve backup de estado antes de destruir a infra (use --backup-dir <dir> para caminho fixo)
"/tmp/${PACK}-kit/bootstrap/bootstrap-hub-project.sh" backup \
  --kit "/tmp/${PACK}-kit" --hub http://127.0.0.1:8080 \
  --backup-dir /tmp/hub-backup

# 3. Destrua Stage 02 primeiro, depois Stage 01
export GOOGLE_OAUTH_ACCESS_TOKEN="$(gcloud --configuration=<CONFIG> auth print-access-token)"
terraform -chdir=deploy/02-factory-runtime/lite-vm destroy -var-file=/tmp/stage02.tfvars.json
terraform -chdir=deploy/01-landing-zone destroy -var-file=/tmp/stage01.tfvars

# 4. Confira zero recursos [CI] / factory_ci=true residuais no Sandbox (se ativo)
# Ex. Cloud Run: gcloud run services list --project=<SANDBOX_PROJECT> --filter="metadata.labels.factory_ci=true"
```

Consulte [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md](CUSTOMER_LANDING_ZONE_REQUIREMENTS.md) para a matriz completa de APIs, Service Accounts e Custom Roles, [UPGRADE_AND_MAINTENANCE.md](UPGRADE_AND_MAINTENANCE.md) para atualizações de upstreams (`fde-factory bump`) e destilação de Kaizen, e [AGENT_AUTHORING_AND_OPERATIONS.md](AGENT_AUTHORING_AND_OPERATIONS.md) para o manual operacional completo do Scion.
