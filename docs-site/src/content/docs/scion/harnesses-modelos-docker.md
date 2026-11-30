---
title: "Harnesses, Modelos & Imagens Docker"
description: "Harness vs. Harness Config, roteamento Vertex AI por tiers semânticos (cross-model vs. cross-vendor) e pilha Docker em 3 camadas."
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
| **`cross-model`** | **Sim (Dia 1)** | `antigravity-vertex` · `extra-large` (`100`) | `antigravity-vertex` · `large` (`100`) | Apenas Vertex AI Gemini 1P (`claude_model_garden_enabled: false`) |
| **`cross-vendor`** | Opt-In | `antigravity-vertex` · `extra-large` (`100`) | `claude-vertex` · `large` (`75`) | Habilitar Claude manualmente no Vertex Model Garden + `claude_model_garden_enabled: true` |
| **`single-family`** | Lab | `antigravity-vertex` · `extra-large` (`100`) | Mesma família (exige aviso explícito no PR) | Apenas Vertex AI Gemini 1P |

Você pode ajustar **qualquer papel** livremente em `.factory/factory.yaml` (ou durante o `/grill-me`, como colocar `developer` em `medium` com `thinking_level: 30` para reduzir custo/latência). Por segurança (*fail-closed*, `INV-10`), tentar usar `cross-vendor` ou `claude-vertex` com `claude_model_garden_enabled: false` falha antes mesmo de tocar o Hub.

### 9.3 Pilha Docker em 3 Camadas e `.factory/Dockerfile.customer`

1. **Camada 1 — Imagem Lean de CI (`<pack>-runtime@sha256`):** baseada em `python:3.12-slim-bookworm`, usada só pelos Verdict Gates e Janitors no GitHub Actions.
2. **Camada 2 — Imagem de Harness do Pack (`<pack>-antigravity-runtime@sha256`):** gerada por `stage-release-kit.sh` no Cloud Build, contendo `sciontool`, `git >= 2.48`, `USER scion` (`UID 1000`) e as ferramentas do pack.
3. **Camada 3 — `.factory/Dockerfile.customer` (opcional):** só é criada se o seu repositório precisar de ferramentas ausentes na imagem do pack (ex.: `go`, `rust`, `ruff`, `playwright`). Se não faltar nenhum binário, **nenhum Dockerfile extra é necessário** (e o `emit` nem pede `--pack-image`).

Exemplo real de `.factory/Dockerfile.customer` seguindo as **4 regras fail-closed** do linter (`ADR-020`):

```dockerfile
# Regra 1: base herdada por digest @sha256 (passado pelo Stage 03 via --build-arg BASE_IMAGE=...)
ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# Regra 2: zero curl|sh ou secrets/.env copiados para a imagem
USER root
RUN pip install --no-cache-dir ruff==0.9.9

# Regra 3: retornar obrigatoriamente para USER scion (non-root)
USER scion
# Regra 4: smoke-check apos USER scion validando cada binario em toolchain.verify_binaries
RUN ruff --version && sciontool --version
```

No `apply`, o Stage 03 baixa o contexto direto de `origin/<base_branch>` (`git archive`), constrói a imagem no projeto Sandbox isolado (`sandbox_builder`), executa `toolchain.verify_binaries` dentro de `docker build --network=none` como `USER scion` e grava o digest `@sha256:` imutável no harness-config da fábrica.
