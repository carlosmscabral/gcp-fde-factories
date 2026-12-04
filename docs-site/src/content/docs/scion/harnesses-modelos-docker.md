---
title: "Harnesses, Modelos & Imagens Customizadas"
description: "Harness vs. Harness Config, roteamento Vertex AI, operação normal vs. customização nativa do Scion e pipeline de detecção/build Camada 3 (Dockerfile.customer e -tester)."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
No Scion, **Template** diz *o que o agente deve fazer*, enquanto **Harness Config** diz *qual motor de IA, qual imagem Docker e quais credenciais Vertex AI ele vai usar*.

![Harness Configs, Roteamento de Modelos Vertex AI e Pilha Docker em 3 Camadas](/gcp-fde-factories/assets/05_harnesses_models_and_images.png)

### 9.1 Harness vs. Harness Config (`config.yaml` Anotado)

Um **Harness** é o runtime do agente dentro do container (`antigravity`, `claude`, `gemini`, `opencode`, `codex`). Um **Harness Config** é a receita nomeada salva no Hub que une esse harness a uma imagem Docker `@sha256:` imutável e às variáveis Vertex AI:

```yaml
# Exemplo: sw-antigravity-vertex/config.yaml (gerado automaticamente pelo Stage 03)
harness: antigravity
image: us-central1-docker.pkg.dev/meu-hub/factory-images/generic-antigravity-runtime@sha256:9f3a...
auth_selected_type: vertex-ai       # Zero API key estatica! Usa ADC via Service Account.
env:
  GOOGLE_CLOUD_PROJECT: meu-proj-inferencia
  GOOGLE_CLOUD_QUOTA_PROJECT: meu-proj-inferencia   # Critico em topologias de 3 projetos (ADR-013)
  GOOGLE_CLOUD_LOCATION: global
  GOOGLE_GENAI_USE_VERTEXAI: "true"
  AGY_ADC_AUTH: "true"
```

:::note[Importante]
**Isolamento em Hubs Compartilhados:** se a `loja-pagamentos` declarar um `Dockerfile.customer` próprio, o Stage 03 cria um harness-config com prefixo exclusivo da fábrica (ex.: `sw-loja-pagamentos-a1b2c3-antigravity-vertex`) para nunca sobrescrever a imagem de outras fábricas no mesmo Hub.
:::

### 9.2 Roteamento de Modelos Vertex AI (`small`..`extra-large` + `thinking_level`)

Em vez de fixar versões de modelo no YAML que envelhecem rápido, usamos **tiers semânticos** (`small`, `medium`, `large`, `extra-large`) + `thinking_level` (`0–100`) e **perfis de diversidade**:

| `diversity_profile` | Padrão? | Quem Codifica (`developer`) | Quem Revisa (`code-reviewer` / `security-auditor`) | Pré-Requisito GCP |
| :--- | :--- | :--- | :--- | :--- |
| **`cross-vendor`** | **Recomendado** | `antigravity-vertex` · `extra-large` (`100`) | `claude-vertex` · `large` (`75`) | Aceite manual de Claude no Vertex Model Garden + `claude_model_garden_enabled: true` (checado a `$0` pelo `doctor --mode pre-hub`) |
| **`cross-model`** | Alternativa 1P | `antigravity-vertex` · `extra-large` (`100`) | `antigravity-vertex` · `medium` (`100`, outra família Gemini, zero hardcode) | Apenas Vertex AI Gemini 1P (`claude_model_garden_enabled: false`) |
| **`single-family`** | Lab | `antigravity-vertex` · `extra-large` (`100`) | Mesma família (exige aviso explícito no PR) | Apenas Vertex AI Gemini 1P |

:::note[Importante]
**Premissa cross-vendor / cross-model sem hardcode de modelos (`ADR-025`, `INV-24`):** nenhum preset chumba versão de modelo. Recomendamos **`cross-vendor`** (Gemini `extra-large` escreve, Claude `large` no Vertex Model Garden revisa). O `/grill-me`, o `wizard` e o `fde-factory doctor --mode pre-hub` checam Org Policies e disponibilidade de Claude a custo `$0` (0 tokens) e, se o cliente ainda não habilitou Claude, pausam com o checklist exato para habilitar antes de seguir — ou permitem trocar explicitamente para **`cross-model`** (1P Gemini `extra-large` vs `medium`). Variantes de esforço (`-high`, `-medium`) contam como a mesma família, por isso o antigo preset `large` agora falha fechado no `emit`, no `validate`, no Stage 03 e no resolvedor `python3 /opt/gcp-fde/factory_onboard.py routing --repo . --role <papel>`, que o Coordinator chama antes de cada `scion start`.
:::

Você pode ajustar **qualquer papel** livremente em `.factory/factory.yaml` (ou durante o `/grill-me`, como colocar `developer` em `medium` com `thinking_level: 30` para reduzir custo/latência). Por segurança (*fail-closed*, `INV-10`), tentar usar `cross-vendor` ou `claude-vertex` com `claude_model_garden_enabled: false` falha antes mesmo de tocar o Hub.

### 9.3 Operação "Normal" do Scion Nativo vs. Customização de Harnesses

Antes de ver como nossa plataforma adiciona ferramentas específicas de um repositório, vale separar claramente **o que o Scion faz "normalmente"**, **o que ele já oferece nativamente para customização manual** e **o que o `gcp-fde-factories` automatiza em cima disso**.

![Como Customizamos Harnesses: Scion Nativo vs. Pipeline gcp-fde-factories](/gcp-fde-factories/assets/08_custom_harness_pipeline.png)

#### A. Como é a operação "normal" do Scion (zero build)
No uso padrão do Scion open-source, você **não compila nenhuma imagem Docker**:
1. Você instala o binário `scion` (ou sobe o Hub) e o Scion aponta para o registry oficial `ghcr.io/homebrew-scion/`.
2. Ao rodar `scion start`, o Runtime Broker puxa a imagem pronta `scion-<harness>:<versão>` (ex.: `scion-claude:v0.4.0-preview.5`, `scion-gemini-cli:v0.4.0-preview.5`, `scion-opencode:...`).
3. Essa imagem oficial já herda `core-base` (`node:24-trixie-slim`), que traz de fábrica Python, Node, Go, `git >= 2.48`, `gh`, `gcloud`, `gcsfuse`, `kubectl`, `golangci-lint`, `helm` (v3.17.3), Chromium, `ffmpeg`, `chrome-devtools-mcp` e `@playwright/cli`, mais `scion-base` (`sciontool`, `scion`, `tmux`, `USER scion`).
4. Para muitos projetos simples, essa imagem padrão já basta — mas ela é **genérica**: não tem versões pinadas do seu linter (`ruff`, `mypy`, `eslint`), gerenciadores específicos (`poetry`, `pnpm`, `mvn`/`jdk`), ferramentas de domínio (`protoc`, `terraform`, SDKs internos) nem o hardening corporativo da sua organização.

#### B. O que o Scion Nativo já tem para customizar (manualmente)
O Scion **não** prende você ao registry oficial. Ele já oferece **3 mecanismos nativos de customização**:

1. **Reconstruir e hospedar suas próprias imagens (`image-build/` + `image_registry`):**
   - O repositório upstream inclui o orquestrador `image-build/scripts/build-images.sh` (com suporte a Docker local, Podman, GitHub Actions e Google Cloud Build) e aceita variáveis de proxy corporativo (`NPM_REGISTRY` / `NPM_CONFIG_FILE` e `PIP_INDEX_URL` / `PIP_CONFIG_FILE`, injetados como secrets BuildKit sem vazar credenciais na imagem).
   - Depois de publicar as imagens no seu Artifact Registry ou GHCR, você aponta o Scion para lá globalmente ou por profile:
     ```bash
     scion config set image_registry us-central1-docker.pkg.dev/meu-projeto/scion
     ```
2. **Criar, instalar ou editar `harness-config` próprios (`scion harness-config` / alias `hc`):**
   - Um `harness-config` é um pacote versionado contendo `config.yaml` (tipo de harness, `image:`, `auth_selected_type`, `env`, mapeamento MCP), pasta `home/` (dotfiles como `.claude/settings.json` ou `.gemini/settings.json`), `provision.py` e `dialect.yaml`.
   - Você pode instalar de um repo Git/caminho local (`scion harness-config install github.com/minha-org/scion-harnesses/...`), puxar um padrão (`scion harness-config pull ...`), editar e sincronizar no Hub (`scion harness-config sync <nome> --scope global`).
3. **Override direto da imagem (cadeia oficial de precedência — 5 níveis):**
   1. Flag CLI **`--image`** no `scion start` *(maior prioridade)*
   2. Campo `image` em **`profiles.<nome>.harness_overrides`** no `settings.yaml`
   3. Campo `image` no **`--config`** inline do agente
   4. `harness_configs.<nome>.image` no `settings.yaml` ou o campo `image:` no **`config.yaml`** do `harness-config`
   5. Reescrita de prefixo por **`image_registry`** *(menor prioridade)*

:::caution
**2 pegadinhas reais do Scion nativo ao customizar harnesses (`v0.4.0-preview.5`):**
1. **Template não escolhe imagem:** se você escrever `image:` dentro de um `scion-agent.yaml` de Template, o Scion **ignora com warning**. A regra de arquitetura do Scion é estrita: *Template define o cargo/prompt; Harness Config e Settings definem a imagem*.
2. **Quando uma mudança no `harness-config` chega a um agente já vivo:** o bundle de provisionamento (`config.yaml` e `provision.py`) é re-hidratado a cada `scion start`, mas arquivos dentro de `home/` (ex.: `.claude/settings.json`) só são copiados na **criação** ou ao **reencarnar** o agente (`reincarnate`).
:::

#### C. O que muda do Scion Nativo para o `gcp-fde-factories`

| Dimensão | Scion Nativo (Normal ou Custom Manual) | Plataforma `gcp-fde-factories` |
| :--- | :--- | :--- |
| **Descoberta do que falta no repo** | Manual: você percebe quando o agente falha com `command not found`. | **Automática (`< 2 s`, 0 tokens):** `factory_onboard.py scan` cruza manifests/CI do repo contra `packs/<pack>/toolchain-manifest.json`. |
| **Quando gerar imagem extra** | Decisão manual por tentativa e erro. | **Árvore determinística:** `0` faltantes → zero Dockerfile extra; faltantes leves → `Dockerfile.customer`; faltantes pesados de QA → `Dockerfile.customer-tester` separado. |
| **Camada intermediária do pack** | Só `core-base` → `scion-base` → `scion-<harness>`. | Acrescenta **Camada 2** (`core-gcp-fde/images/base.Dockerfile` + pack): `gh`/`git-lfs` pinados, `core.hooksPath=/dev/null`, `HUSKY=0`, `PATH` fixo em bash/zsh e ferramentas do pack. |
| **Segurança do Dockerfile custom** | Responsabilidade 100% do autor. | **Linter estrito de 4 regras** (`ADR-020`, fail-closed) + build isolado em Sandbox (`sandbox_builder`) + teste `--network=none` como `USER scion` + wrapper PID 1 (`HC15-F2`). |
| **Multi-fábrica (1 Hub → N repos)** | Risco de sobrescrever `harness-config` global se não nomear manualmente. | **Namespace automático por fábrica:** `<pack>-<slug>-<hash6>-antigravity-vertex` (e `-tester-`) + digest `@sha256:` imutável. |
| **Evolução no Dia 2** | Você precisa lembrar de atualizar imagens quando o time adota nova lib/CLI. | **`factory_onboard.py drift`** compara o repo atual contra `.factory/factory.yaml` e aponta novos binários adicionados. |

---

### 9.4 Como o `gcp-fde-factories` Identifica, Decide e Inclui Coisas Customizadas

Nossa pilha de containers usa **3 camadas imutáveis (`@sha256:`)**:
1. **Camada 1 — Imagem Lean de CI (`<pack>-runtime@sha256`):** baseada em `python:3.12-slim-bookworm`, usada só pelos Verdict Gates e Janitors no GitHub Actions.
2. **Camada 2 — Imagem de Harness do Pack (`<pack>-antigravity-runtime@sha256`):** construída por `stage-release-kit.sh` sobre a imagem oficial do Scion + `core-gcp-fde/images/base.Dockerfile` (`gh`, `git-lfs`, bloqueio de git hooks maliciosos `core.hooksPath=/dev/null` e `HUSKY=0`, persistência de `/opt/gcp-fde/.venv/bin` em bash e zsh) + dependências do pack declaradas em `packs/<pack>/toolchain-manifest.json`.
3. **Camada 3 — `.factory/Dockerfile.customer` (e opcional `.factory/Dockerfile.customer-tester`):** camada **condicional e exclusiva daquele repositório**, criada somente quando o repositório precisa de algo que não existe na Camada 2.

#### Passo 1 — Como identificamos o que falta (Dia 0 com `scan` e Dia 2 com `drift`)
Quando o seu AI Coding Agent roda `factory_onboard.py scan --repo ~/loja-pagamentos`, o scanner (`scripts/lib/onboard_scanner.py`) lê manifests (`pyproject.toml`, `package.json`, `go.mod`, `pom.xml`, `.python-version`, `.nvmrc`), workflows de CI e Makefiles em `< 2 s` (0 tokens LLM) e compara o conjunto de binários detectados com `baked_binaries` de `packs/<pack>/toolchain-manifest.json`, separando tudo em **4 baldes determinísticos**:

| Balde do Scanner | Critério | O Que Acontece no `emit` |
| :--- | :--- | :--- |
| **`baked_binaries`** | Já está pré-instalado na Camada 2 do pack (ex.: `python`, `uv`, `pytest`, `git`, `jq`, `curl`, `bash`; no `adk` também `adk`, `agents-cli`, `a2a-sdk`). | **Nada a fazer.** Nenhum Dockerfile extra é gerado. |
| **`missing_binaries`** | Falta na Camada 2 e está na **allowlist de 12 receitas pinadas** (`scripts/lib/dockerfile_recipes.py`). | Gera `.factory/Dockerfile.customer` automaticamente, resolvendo pré-requisitos em ordem topológica (ex.: pedir `pnpm` instala `node` antes; pedir `mvn` instala `jdk` antes). |
| **`heavy_test_binaries`** | Ferramentas pesadas de QA/E2E (`playwright`, `playwright-node`, e no pack `adk` também `jdk`/`mvn` quando usados em testes). | **Isola em `.factory/Dockerfile.customer-tester`** (herdando da imagem core), atribuída **apenas aos papéis `qa-tester` e `test-engineer`** — mantendo devs, revisores e coordenador leves e rápidos. |
| **`unsupported_binaries`** | Binário detectado que **não** está nas 12 receitas automáticas (ex.: `protoc`, `cargo`, `terraform`, CLI corporativo interno). | Registra um item **`GAP-TOOLCHAIN-<BIN>`** no backlog e alerta o usuário na entrevista `/grill-me` (Pergunta 6) para adicionar a receita manual em `.factory/Dockerfile.customer` + `toolchain.verify_binaries`. |

:::tip
**Allowlist das 12 receitas automáticas pinadas (`INSTALL_RECIPES`):** `poetry`, `ruff`, `mypy`, `node`, `npm`, `pnpm`, `eslint`, `playwright`, `playwright-node`, `go`, `jdk` e `mvn`. Todas já embutem versões fixas, permissões corretas para `USER scion` (como `PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers` com `chmod -R a+rX`) e comandos de smoke-check.
:::

#### Passo 2 — Exemplos concretos de decisão na `loja-pagamentos`
- **Cenário A — API Python simples só com `pytest`:** `missing_binaries: []` e `heavy_test_binaries: []`. **Nenhuma Camada 3 é criada** (o `emit` nem exige `--pack-image`) e todos os agentes usam direto `generic-antigravity-runtime@sha256` da Camada 2.
- **Cenário B — `loja-pagamentos` usa `ruff`, `mypy` e testes E2E com `playwright`:** `scan` classifica `missing_binaries: [mypy, ruff]` e `heavy_test_binaries: [playwright]`. O `emit` gera **dois arquivos**:
  - `.factory/Dockerfile.customer` (instala `mypy` + `ruff`, vira o harness padrão dos devs/revisores).
  - `.factory/Dockerfile.customer-tester` (herda o anterior e instala `playwright` + Chromium em `/opt/playwright-browsers`, usado exclusivamente pelo harness `-tester-` de `qa-tester` / `test-engineer`).
- **Cenário C — `loja-pagamentos` precisa de algo específico fora das 12 receitas (ex.: `protoc` ou CLI interno):** você (ou seu AI Coding Agent) escreve/edita `.factory/Dockerfile.customer` manualmente, declara o comando em `toolchain.verify_binaries` no `.factory/factory.yaml` e valida antes do commit com:
  ```bash
  python3 core-gcp-fde/scripts/factory_onboard.py validate-dockerfile \
    --dockerfile ~/loja-pagamentos/.factory/Dockerfile.customer \
    --verify-binaries "ruff --version,protoc --version" --strict
  ```
- **Cenário D — Dia 2 (o time adiciona uma nova ferramenta meses depois):** rode `factory_onboard.py drift --repo ~/loja-pagamentos`. O detector (`detect_repo_drift()`) compara o scan atual com `.factory/factory.yaml`, acusa `New repository binaries detected since onboarding`, você atualiza `.factory/Dockerfile.customer` num PR e roda Stage 03 `apply` para rebuildar e re-pinar o `@sha256:`.

---

### 9.5 Pipeline Seguro de Build & Pin no Stage 03 (`ADR-020` & `HC15-F2`)

Exemplo real de `.factory/Dockerfile.customer` aprovado pelas **4 regras fail-closed** do linter (`scripts/lib/dockerfile_linter.py`):

```dockerfile
# Regra 1: base herdada por digest @sha256 (ou ARG BASE_IMAGE injetado pelo Stage 03)
ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# Regra 2: zero curl|sh (inclusive em heredocs), zero secrets em ENV/ARG e zero COPY .env
USER root
RUN pip install --no-cache-dir ruff==0.9.9 mypy==1.15.0

# Regra 3: retornar obrigatoriamente para USER literal nao-root (scion)
USER scion
# Regra 4: smoke-check apos USER scion executando cada comando de toolchain.verify_binaries
RUN ruff --version && mypy --version && sciontool --version
```

Quando você executa `deploy/03-hub-bootstrap/bootstrap-hub-project.sh apply`, o pipeline protege o Hub em **6 etapas automáticas**:
1. **Contexto limpo do Git:** faz `git archive origin/<base_branch>` — arquivos locais não commitados no laptop nunca entram no build.
2. **Linter estrito por padrão (`strict_dockerfile=True`):** qualquer violação das 4 regras bloqueia o `apply` antes de chamar o Cloud Build.
3. **Build isolado no projeto Sandbox (`sandbox_builder` SA):** a imagem do cliente é compilada e armazenada no Artifact Registry do **Sandbox** (nunca com a SA do Hub). Em topologias de 2 projetos sem Sandbox, o script falha fechado até você confirmar explicitamente com `--allow-hub-customer-image-build`.
4. **Verificação offline (`docker build --network=none`):** gera `.scion-verify.Dockerfile` rodando cada comando de `toolchain.verify_binaries` como `USER scion` sem acesso à rede — provando que tudo roda sem root e sem baixar nada em runtime.
5. **Wrapper PID 1 *metadata-only* (`HC15-F2`):** após a verificação offline passar, o Stage 03 empilha `.scion-runtime.Dockerfile` contendo apenas `FROM <imagem-verificada>` + `USER root` (**zero `RUN`**). Por quê? Porque o entrypoint PID 1 do Scion (`sciontool init`, Capítulo 7) precisa iniciar como root por milissegundos para remapear `SCION_HOST_UID/GID` em `/workspace` e `/home/scion`, e imediatamente dropar privilégios para `USER scion` antes de lançar o harness!
6. **Pin `@sha256:` com namespace exclusivo no Hub:** resolve o digest imutável da imagem compilada e sincroniza harness-configs exclusivos daquela fábrica (`sw-loja-pagamentos-<hash6>-antigravity-vertex` e, se houver `tester_dockerfile`, `sw-loja-pagamentos-<hash6>-tester-antigravity-vertex`), garantindo isolamento total entre múltiplas fábricas no mesmo Hub.
