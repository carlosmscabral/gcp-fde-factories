---
title: "Hands-On Walkthrough (Zero → Teardown $0)"
description: "Roteiro prático fim a fim para packs generic, adk e gecx pareado com scripts/hands-on-walkthrough.sh."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/HANDS_ON_WALKTHROUGH.md"
---
**Versão:** `v0.8.0+q04` (`cupim · HC-16 & Q-01–Q-04 · 6/6 FRESH`) · **Scion Pinado:** `v0.4.0-preview.5`
**Audiência:** FDEs e engenheiros Google Cloud executando o fluxo completo de `packs/gecx`, `packs/adk` ou `packs/generic` (`sw-*`) do zero até o teardown a `$0`, sem passos ocultos.

---

## 1. Visão Macro e Ordem Correta Sem Paradoxo

```mermaid
flowchart LR
    P0["0. Pré-requisitos + E1<br/>Binários pinados + scan<br/>+ /grill-me + prereqs"] -->|"Toggles tfvars"| B["1. Estágios 01 + 02<br/>Terraform GCP<br/>(VPC, AR, 5-16 SAs, Hub VM)"]
    B -->|"landing-zone-outputs.json<br/>+ Túnel IAP + Login"| C["2. Imagens + E2 + Stage 03<br/>stage-release-kit -> emit (@sha256)<br/>-> bootstrap apply"]
    C -->|"Standby <pfx>-coordinator<br/>+ PR + Veredito"| D["3. Ciclo PR & Teardown<br/>L1/L2 -> CI Verdict Gate<br/>-> always() Janitor -> Destroy"]
```

---

## 2. Script Interativo Local (`scripts/hands-on-walkthrough.sh`)

O script executa os passos locais de verificação e build para **qualquer um dos 3 packs** (`--pack gecx`, `--pack adk` ou `--pack generic`), pausando antes de cada etapa para explicar o porquê:

```bash
# Escolha --pack gecx, --pack adk ou --pack generic
./scripts/hands-on-walkthrough.sh --pack generic --step 1   # Static Catalog Gate (--check)
./scripts/hands-on-walkthrough.sh --pack generic --step 2   # Full Offline Unit Test Suite (--test)
./scripts/hands-on-walkthrough.sh --pack generic --step 3   # Build Offline Release Kit (--release-kit)
./scripts/hands-on-walkthrough.sh --pack generic --step 4   # Terraform Validate (01 + lite-vm + ha-gke)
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

Garanta os binários locais antes de começar: `gcloud`, `terraform` (`>= 1.6`, conforme `deploy/01-landing-zone/versions.tf`), `jq`, `uv`, `python3` com `PyYAML` instalado (usado por `parse_hub_project.py` no Stage 03), `crane` (apenas se usar `--mode mirror`) e o **CLI `scion` exato listado em `compat.yaml`** (`v0.4.0-preview.5` — o `preflight` do Stage 03 aborta se a versão divergir):

```bash
# Instale o scion v0.4.0-preview.5 verificando o SHA-256 exato de compat.yaml
SCION_VER="v0.4.0-preview.5"
SCION_SHA="156b3fe2c4c60f7d8d9e0489c80e6ada441029d31e6566157611f7c04e0984a6"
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

### Etapa E1 (Para Repos Brownfield — **Antes** do Stage 01) — Scan 0-Token & `/grill-me`

Para repositórios já existentes, rode o `scan` e conduza a entrevista `/grill-me` **antes do Stage 01**, pois as respostas do PO (`deploy_target`, `mode`, `enable_sandbox_project`, `existing_hub`) definem os toggles do Terraform:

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

*(Plano Analítico BigQuery opt-in, `ADR-024`: acrescente `--enable-bigquery-analytics` ao `fde-factory prereqs` ou declare `analytics.enabled: true` no `factory.yaml`. O pacote passa a incluir a API `bigquery`, a SA `<prefix>-bq-writer@`, a Custom Role `factoryAnalyticsWriter`, Org Policies de CMEK quando aplicáveis, orientação de VPC-SC e as variáveis opcionais `FACTORY_BQ_PROJECT`, `FACTORY_BQ_DATASET` e `FACTORY_BQ_WRITER_SA_EMAIL`.)*

### Etapa B — Aplicar Stage 01 (`deploy/01-landing-zone`)

Use `/tmp/prereqs/stage01.suggested.tfvars` (ou copie [deploy/01-landing-zone/example.tfvars](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/deploy/01-landing-zone/example.tfvars) para `/tmp/stage01.tfvars`).

:::caution
**Pegadinha importante de IAM (`variables.tf`):** `enable_gecx_sandbox_roles` vem **`true` por padrão** para compatibilidade retroativa. Ao implantar `packs/adk` ou `packs/generic`, defina explicitamente **`enable_gecx_sandbox_roles = false`** (o comando `fde-factory prereqs` já gera isso automaticamente) para evitar criar 65 permissões CES e habilitar `ces.googleapis.com` sem necessidade.
:::

- **`packs/gecx`:** `enable_gecx_sandbox_roles = true`
- **`packs/adk`:** `enable_gecx_sandbox_roles = false` e `enable_adk_sandbox_roles = true` (cria também `<name_prefix>-adk-runtime@` no Sandbox — `ADR-013`)
- **`packs/generic` com Cloud Run Sandbox:** `enable_gecx_sandbox_roles = false` e `enable_generic_sandbox_roles = true` (`iam_generic.tf`)
- **Exceção CI-only / `deploy_target: none` sem Sandbox:** `enable_sandbox_project = false` e `enable_gecx_sandbox_roles = false` (omite SAs de Sandbox e move o staging bucket para `hub_project_id`)
- **GitHub Actions WIF keyless:** `enable_github_wif = true` e `github_repository = "org/repo"` *(observação: no Stage 01 atual, o WIF só é provisionado quando `enable_sandbox_project = true`)*
- **Scheduled Out-of-Band Janitor (`ADR-021`):** `enable_scheduled_janitor = true` no Stage 01 e Stage 02 `lite-vm` para varredura horária automática em Cloud Run v2 Job
- **Org Policy Domain Restricted Sharing (DRS):** se `billing-budget-alert@system.gserviceaccount.com` for bloqueada, defina `enable_budget_pubsub_topic = false` (`HC-04 F2`)
- **Plano Analítico BigQuery opt-in (`ADR-024`, `INV-23`):** `enable_bigquery_analytics = true` (padrão `false`) cria no `hub_project_id` o dataset `factory_analytics` (time travel de 7 dias), o dataset `factory_analytics_staging` (TTL de 1 h), 4 tabelas particionadas, 3 views e a SA escritora `<name_prefix>-bq-writer@`. Liste os POs em `analytics_viewer_members`. Em laboratório efêmero, defina também **`bigquery_force_destroy = true`** para o teardown a `$0` não travar em `deletion_protection`.

```bash
export GOOGLE_OAUTH_ACCESS_TOKEN="$(gcloud --configuration=<CONFIG> auth print-access-token)"
terraform -chdir=deploy/01-landing-zone init
terraform -chdir=deploy/01-landing-zone apply -var-file=/tmp/stage01.tfvars
terraform -chdir=deploy/01-landing-zone output -json > /tmp/landing-zone-outputs.json
```

### Etapa C — Aplicar Stage 02 (`deploy/02-factory-runtime/lite-vm`)

*(Nota: `deploy/02-factory-runtime/ha-gke` é uma ponte de contrato sem blocos `resource` — ela valida outputs do Stage 01 e emite parâmetros para o módulo Terraform/Helm upstream do Scion. Um único Hub `lite-vm` suporta várias fábricas em paralelo — validado no `HC-09`.)*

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

### Etapa D — Construir Imagens por Digest (`stage-release-kit.sh`)

Constrói **a imagem lean de CI (`<pack>-runtime`)** e **a imagem de agente Scion com `sciontool` (`<pack>-antigravity-runtime`)** dentro do `hub_project_id` do cliente e carimba os `@sha256:` reais no `manifest.json` e nos `harness-configs/*/config.yaml`:

```bash
"/tmp/${PACK}-kit/bootstrap/stage-release-kit.sh" \
  --mode rebuild \
  --gcloud-config <CONFIG> \
  --kit "/tmp/${PACK}-kit" \
  --landing-zone /tmp/landing-zone-outputs.json \
  --antigravity-base-image ghcr.io/homebrew-scion/scion-antigravity:v0.4.0-preview.5
```

*(Adicione `--claude-base-image ghcr.io/homebrew-scion/scion-claude:v0.4.0-preview.5` quando `harnesses.claude_model_garden_enabled: true`.)*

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

# 4. Para repos privados no GitHub, grave GITHUB_TOKEN e GH_TOKEN com injectionMode=always (no Scion v0.4 o default e as_needed)
scion hub secret set --project GITHUB_TOKEN "$(gh auth token)" --hub http://127.0.0.1:8080
scion hub secret update --project GITHUB_TOKEN --injection-mode always --hub http://127.0.0.1:8080
scion hub secret set --project GH_TOKEN "$(gh auth token)" --hub http://127.0.0.1:8080
scion hub secret update --project GH_TOKEN --injection-mode always --hub http://127.0.0.1:8080

# 5. Exporte SCION_HUB_TOKEN sem gravar no historico do shell (use apenas sobre https:// ou tunel loopback 127.0.0.1)
#    O Stage 03 envia o bearer token via arquivo temporario 0600 (`curl -K`), nunca na linha de comando.
set +o history
export SCION_HUB_TOKEN="$(scion hub token create --name stage03-bootstrap --expires 1h --format json | jq -r '.token')"
set -o history
```

### Etapa F — Reconciliar o Scion Hub no Stage 03 (`bootstrap-hub-project.sh`)

O Stage 03 segue a separação **1 Hub → N Factories** ([PLATFORM_HUB_SETUP.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/PLATFORM_HUB_SETUP.md)): rode **`platform-init` uma única vez por Hub** (Phase A — trava governança global, `server.hub.soft_delete_retention=168h` para preservar labels de Unit Economics após `scion delete`, `web.decisions`, `hub.artifacts`, `lifecycle.never_suspend`, `tokenomics.usage_ledger` e telemetria) e depois **`apply` uma vez por fábrica** (Phase B — valida `compat.yaml`, publica skills, sincroniza harness-configs com `GOOGLE_CLOUD_QUOTA_PROJECT`, filtra templates por `roster.preset` / `roster.disabled_roles`, registra as SAs aplicáveis, agenda `daily-kaizen` às `00:00 BRT` e **inicia o `<prefix>-coordinator` em standby PO-gated**; passe `--no-start-coordinator` em CI headless):

```bash
# Se quiser fail-closed (apenas com roles/iam.denyReviewer na org), exporte tambem:
# export GCP_IAM_DENY_UNKNOWN_POLICY=fail-closed

# Phase A (1x por Hub): inicializa governanca global, Decisions/Artifacts e lifecycle
"/tmp/${PACK}-kit/bootstrap/bootstrap-hub-project.sh" platform-init \
  --kit "/tmp/${PACK}-kit" --hub http://127.0.0.1:8080 \
  --landing-zone /tmp/landing-zone-outputs.json

# Phase B (Nx por fabrica): preflight, plan e apply do repositorio cliente
"/tmp/${PACK}-kit/bootstrap/bootstrap-hub-project.sh" preflight \
  --kit "/tmp/${PACK}-kit" --hub http://127.0.0.1:8080

"/tmp/${PACK}-kit/bootstrap/bootstrap-hub-project.sh" plan \
  --kit "/tmp/${PACK}-kit" --hub http://127.0.0.1:8080

"/tmp/${PACK}-kit/bootstrap/bootstrap-hub-project.sh" apply \
  --kit "/tmp/${PACK}-kit" --hub http://127.0.0.1:8080 \
  --landing-zone /tmp/landing-zone-outputs.json \
  --repo /caminho/do/repo-cliente
  # Opcional em monorepos com multiplas fabricas: --config .factory/<prefix>/factory.yaml
```

:::tip
Confira o nome exato do Coordinator com `scion list` (em repos `v0.7.0+` / `v0.8.0`, o nome é `<prefix>-coordinator`, ex.: `sw-coordinator`, definido em `kaizen.coordinator_agent` de `.factory/[<prefix>/]factory.yaml` ou legado `.factory/hub-project.yaml`). Antes do `apply`, valide Stage 01/02 com `fde-factory doctor --mode post-hub --landing-zone /tmp/landing-zone-outputs.json --repo /caminho/do/repo-cliente --hub http://127.0.0.1:8080`.
:::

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

### Etapa G2 — (Opcional) Exportação Analítica para BigQuery (`ADR-024`, `INV-23`)

Com `enable_bigquery_analytics = true` no Stage 01, conecte o repositório ao Plano Analítico. Só a SA dedicada `<prefix>-bq-writer@` escreve. O Verdict Gate a impersona via WIF e exporta cada Veredito verificado sem bloquear o PR (`timeout-minutes: 5`, `continue-on-error: true`). Em falha, o job mostra `::warning title=BigQuery export::` e uma linha no `$GITHUB_STEP_SUMMARY`. O Git JSON continua como fonte de verdade.

```bash
# 1. Leia as coordenadas do Stage 01 e grave as 3 variaveis de repositorio lidas pelo Verdict Gate
jq '.bigquery_analytics.value' /tmp/landing-zone-outputs.json
gh variable set FACTORY_BQ_PROJECT --repo owner/repo --body "<HUB_PROJECT_ID>"
gh variable set FACTORY_BQ_DATASET --repo owner/repo --body "factory_analytics"
gh variable set FACTORY_BQ_WRITER_SA_EMAIL --repo owner/repo --body "<prefix>-bq-writer@<HUB_PROJECT_ID>.iam.gserviceaccount.com"

# 2. Confira dataset, TTL do staging, CMEK, Split-SA (dataset + IAM do projeto) e a view de billing (read-only)
fde-factory doctor --mode post-hub --landing-zone /tmp/landing-zone-outputs.json --repo /caminho/do/repo-cliente

# 3. (Operador) Pre-visualize linhas sanitizadas e o MERGE sem rede, dentro da imagem runtime por digest
RUNTIME_IMAGE="$(jq -r ".images[\"${PACK}-runtime\"]" "/tmp/${PACK}-kit/manifest.json")"
docker run --rm --entrypoint "" --user "$(id -u):$(id -g)" \
  -v "/caminho/do/repo-cliente:/work:ro" -w /work "$RUNTIME_IMAGE" \
  python3 /opt/gcp-fde/bq_export.py \
    --bq-project "<HUB_PROJECT_ID>" --bq-dataset factory_analytics \
    --repo-slug owner/repo --pack "${PACK}" \
    --snapshot .factory/kaizen/snapshots/2026-12-01.json \
    --verdict .factory/verdicts/pr-17.json \
    --junit-xml reports/junit.xml --eval-report reports/adk-eval.json \
    --run-attempt 1 \
    --impersonate-sa "<prefix>-bq-writer@<HUB_PROJECT_ID>.iam.gserviceaccount.com" \
    --dry-run
# Para gravar de verdade: exporte GCP_ACCESS_TOKEN com a sua identidade humana
# (membro de analytics_writer_operator_members), passe -e GCP_ACCESS_TOKEN ao docker run e remova --dry-run.
# O MERGE e idempotente: reexportar o mesmo artefato com o mesmo --run-attempt nao duplica linhas.

# 4. (Operador) Exportacao do snapshot Kaizen pela estacao do operador, nunca dentro dos containers de agentes
python3 core-gcp-fde/scripts/kaizen_collect.py \
  --repo /caminho/do/repo-cliente --out /tmp/kaizen-snapshot.json \
  --export-bq --stage01-outputs /tmp/landing-zone-outputs.json \
  --impersonate-sa "<prefix>-bq-writer@<HUB_PROJECT_ID>.iam.gserviceaccount.com"
```

*(Sem `--strict-bq`, linhas inválidas vão para quarentena (`rows_rejected`) e a exportação segue com código `0`. Com `--strict-bq`, a primeira linha inválida ou falha do BigQuery retorna código diferente de `0`. As SAs autônomas dos agentes não têm permissão de escrita no BigQuery nem de impersonar a SA escritora.)*

### Etapa H — Teardown Completo Até `$0` (`INV-16`)

Ao encerrar um piloto ou laboratório efêmero, destrua sempre **de baixo para cima** para não deixar recursos órfãos:

```bash
# 1. Garanta git push das branches desejadas e remova agentes bottom-up (workers -> EM -> coordinator)
scion list
scion delete <worker-ou-coordinator> --non-interactive

# 2. (Opcional) Salve backup de estado antes de destruir a infra
"/tmp/${PACK}-kit/bootstrap/bootstrap-hub-project.sh" backup \
  --kit "/tmp/${PACK}-kit" --hub http://127.0.0.1:8080

# 3. Destrua Stage 02 primeiro, depois Stage 01
export GOOGLE_OAUTH_ACCESS_TOKEN="$(gcloud --configuration=<CONFIG> auth print-access-token)"
terraform -chdir=deploy/02-factory-runtime/lite-vm destroy -var-file=/tmp/stage02.tfvars.json
# Se enable_bigquery_analytics = true e bigquery_force_destroy = false, aplique antes o passo 1 do opt-out
# (as 4 tabelas core tem deletion_protection e o dataset nao apaga conteudo sem force_destroy):
#   terraform -chdir=deploy/01-landing-zone apply -var-file=/tmp/stage01.tfvars -var bigquery_force_destroy=true
#   e repita -var bigquery_force_destroy=true no destroy abaixo.
terraform -chdir=deploy/01-landing-zone destroy -var-file=/tmp/stage01.tfvars

# 4. Confira zero recursos [CI] / factory_ci=true residuais no Sandbox (se ativo)
# Ex. Cloud Run: gcloud run services list --project=<SANDBOX_PROJECT> --filter="metadata.labels.factory_ci=true"
```

Consulte [CUSTOMER_LANDING_ZONE_REQUIREMENTS.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md) para a matriz completa de APIs, Service Accounts e Custom Roles, [UPGRADE_AND_MAINTENANCE.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/UPGRADE_AND_MAINTENANCE.md) para atualizações de upstreams (`fde-factory sync-upstreams`) e destilação de Kaizen, e [AGENT_AUTHORING_AND_OPERATIONS.md](https://github.com/carlosmscabral/gcp-fde-factories/blob/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md) para o manual operacional completo do Scion.
