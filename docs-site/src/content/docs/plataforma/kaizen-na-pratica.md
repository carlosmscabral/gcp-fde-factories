---
title: "Motor Kaizen Closed-Loop na Prática"
description: "Walkthrough completo de uma noite do kaizen-analyst na loja-pagamentos: coleta 0-token, verificação de rollback/anti-reward-hacking, Escada de 4 Degraus, delegação Option A e gate humano."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
Fábricas de software degradam se falhas repetidas de CI, retrabalho de revisão e erros de ferramenta não forem eliminados na raiz — mas deixar um LLM lendo logs o dia inteiro queima cota e gera PRs barulhentos. Por isso nosso motor **Kaizen Closed-Loop** (`ADR-007`, `INV-11`) separa **coleta determinística (0 tokens)**, **diagnóstico governado em `--role baseline`** e **verificação automática com critério de rollback no ciclo seguinte**.

![Uma Noite do Kaizen Analyst na loja-pagamentos — Loop Fechado 00:00 BRT](/gcp-fde-factories/assets/10_kaizen_closed_loop_walkthrough.png)

Abaixo está uma **noite completa de operação real** do `kaizen-analyst` no nosso exemplo fictício **`loja-pagamentos`**, cobrindo praticamente todos os mecanismos da engine:

## Passo 1 — `00:00 BRT`: Disparo, Escopo de Permissões e Coleta 0-Token (`kaizen_collect.py`)
1. O schedule **`daily-kaizen`** (`0 0 * * * America/Sao_Paulo`, desabilitável via `kaizen.enabled: false`) acorda `@sw-coordinator` (`--wake`).
2. `@sw-coordinator` cria o agente efêmero `kaizen-2026-12-01` com **`-t sw-kaizen-analyst --role baseline`** (usando SA `factory-worker` ou, se `kaizen.enable_gcp_obs: true`, a SA read-only `kaizen-viewer`).
3. Em **`--role baseline`**, o analista **não tem permissão para criar agentes, alterar templates/skills no Hub nem fazer merge** — qualquer tentativa retorna `HTTP 403`.
4. Antes de gastar qualquer raciocínio de LLM, ele roda o coletor determinístico (0 tokens):
   ```bash
   python3 /opt/gcp-fde/kaizen_collect.py \
     --repo . \
     --toolchain-manifest /opt/gcp-fde/generic-toolchain-manifest.json \
     --history-dir .factory/kaizen/snapshots \
     --out /scion-volumes/scratchpad/kaizen-snapshot.json
   ```
5. O script produz um snapshot compacto validado por `schemas/kaizen-snapshot.schema.json`, degradando graciosamente se alguma fonte opcional estiver desligada (`skipped` nunca bloqueia a coleta):

```json
{
  "sources_status": {
    "hub_metrics": "ok", "scion_control_plane": "ok", "github_ci": "ok",
    "scratchpad": "ok", "repo_drift": "ok", "gcp_observability": "skipped"
  },
  "proposal_verifications": [
    {
      "proposal_id": "KZ-2026-11-24-01", "implemented_pr_number": 38,
      "status": "verified_pass", "prs_observed": 5, "window_required": 5,
      "measured_value": 1.6, "revert_command": null,
      "reason": "avg_review_rounds caiu de 3.4 para 1.6 (meta <= 2.0) mantendo qualidade."
    },
    {
      "proposal_id": "KZ-2026-11-27-02", "implemented_pr_number": 41,
      "status": "invalidated_regression", "prs_observed": 3, "window_required": 3,
      "measured_value": 1.4, "revert_command": "git revert 8c41e9a2...",
      "reason": "lead_time caiu, mas taxa live-gcp-verified caiu -0.12 (> tolerancia 0.05)."
    }
  ],
  "hub_metrics": { "tool_error_rates": [{ "tool": "pytest", "calls": 42, "errors": 16, "error_rate": 0.38 }] },
  "control_plane": { "stalled_agents": [], "limits_exceeded_agents": ["dev-pix-pr44"] },
  "github_ci": { "merged_prs": 6, "avg_review_rounds": 2.9, "failed_ci_runs": 4, "hygiene_issues_open": 1 },
  "scratchpad": { "workarounds_expiring_soon": [{ "id": "WRK-003", "component": "sw-developer", "days_remaining": 7 }] },
  "repo_drift": { "drift_detected": true, "missing_binaries": ["mypy"] }
}
```

## Passo 2 — Checagem Closed-Loop Primeiro (`kaizen_verifier.py` + Anti-Reward-Hacking)
A **primeira obrigação** do `kaizen-analyst` é ler `proposal_verifications` antes de propor qualquer novidade:
- **`KZ-2026-11-24-01` → `verified_pass`:** o PR #38 (marcado com `Kaizen-Ref: KZ-2026-11-24-01`) atingiu a janela de 5 PRs reduzindo rodadas de revisão de `3.4 → 1.6`. Melhoria confirmada!
- **`KZ-2026-11-27-02` → `invalidated_regression`:** o PR #41 encurtou instruções para acelerar o `avg_lead_time_hours`, mas derrubou `live-gcp-verified` em `-12%` (acima da tolerância de `5%`). O guardião **anti-reward-hacking** invalida a melhoria e força o analista a colocar o `git revert 8c41e9a2...` **no topo do relatório** — nunca aceitamos "ganhar velocidade" enfraquecendo `code-reviewer`, reduzindo `evals/` ou relaxando IAM/Sandbox.

## Passo 3 — Aplicando a Escada de 4 Degraus (Do Menor ao Maior Custo de Contexto)
Com os dados medidos na mão, `kaizen-2026-12-01` também executa `factory_onboard.py validate --repo .` (para checar links quebrados do Knowledge Plane e `wave_0`) e classifica cada problema na **Escada de 4 Degraus** — sempre preferindo código determinístico a engordar prompts:

| Degrau | Custo no Prompt | Achado na `loja-pagamentos` | Proposta Gerada pelo `kaizen-analyst` |
| :--- | :--- | :--- | :--- |
| **1. Código Determinístico (Poka-Yoke)** | **0 tokens** | `pytest` falhando em 38% das chamadas porque testes novos esquecem a assinatura HMAC no webhook Pix. | **`KZ-2026-12-01-01`:** adicionar fixture determinística + check no CI (`ruff`/lint) em vez de adicionar mais texto ao prompt do dev. |
| **2. Calibração de Harness / Runtime** | **0 linhas** | `dev-pix-pr44` bateu `limits_exceeded` (`40` turnos) e `repo_drift` acusou `mypy` recém-adicionado ao `pyproject.toml`. | **`KZ-2026-12-01-02`:** ajustar `default_max_turns: 40 → 60` em `.factory/factory.yaml` e incluir `mypy` em `.factory/Dockerfile.customer` (+ abrir issue `priority:hygiene` para `WRK-003` vencendo em 7 dias). |
| **3. Cirurgia de Prompt (`-`/`+`)** | **Cirúrgico** *(teto 1.800 linhas)* | Revisões apontam PRs grandes demais misturando refactor com feature (algo que linter não captura). | Propor diff unificado curto (`-`/`+` de 4 linhas) em `AGENTS.md` (ou em `packs/<pack>/templates/<role>/delta.md` como *Reverse Kaizen* no catálogo central — **nunca** edita `vendor/` diretamente; bugs upstream recebem tag `[UPSTREAM-CANDIDATE]` e override temporário em `WORKAROUNDS.yaml` com TTL de 90 dias). |
| **4. Nova Skill / Ferramenta (Delegação Option A)** | **Delegado** | Gargalo recorrente em regras de conciliação Pix/Bacen onde Degraus 1–3 não bastam. | Como está em `--role baseline` (não pode spawnar agentes), escreve `/scion-volumes/scratchpad/kaizen-research-brief.md` e envia `scion message @sw-coordinator` pedindo para spawnar **`sw-researcher`** (`--role baseline`). Depois valida a candidata em `candidate_skill_sheet` (`source_url`, `commit_sha40` de 40 hex, licença `MIT` ou `Apache-2.0`, `security_audit`, `budget_impact_lines <= 300`). |

## Passo 4 — Saída Estruturada, Permissões e Gate Humano (Nunca Aplica Sozinho)
Ao finalizar a análise, `kaizen-2026-12-01` grava **3 entregáveis padronizados** e encerra o turno:
1. **Relatório Markdown legível:** `/scion-volumes/scratchpad/kaizen-reports/2026-12-01.md` (com o `git revert` de regressões no topo).
2. **Propostas JSONL validadas contra `schemas/kaizen-proposal.schema.json`:** append em `/scion-volumes/scratchpad/kaizen-proposals.jsonl` exigindo critério de rollback avaliável por máquina e atestado anti-reward-hacking:
   ```json
   {
     "schema_version": "1",
     "proposal_id": "KZ-2026-12-01-01",
     "created_date_brt": "2026-12-01",
     "status": "proposed",
     "ladder_step": 1,
     "target_metric": "tool_error_rate",
     "baseline_value": 0.38,
     "rollback_criterion": {
       "window_merged_prs": 5, "operator": "<=", "target_value": 0.15,
       "expected_delta_description": "Reduzir falhas de pytest por assinatura HMAC para <= 15%.",
       "revert_target": "tests/conftest.py"
     },
     "anti_reward_hacking_attestation": {
       "preserves_code_reviewer": true, "preserves_evals_coverage": true, "preserves_iam_boundaries": true
     }
   }
   ```
3. **Scion Artifact publicado no Hub (`scion://artifact/...`):** o PO/Tech Lead revisa direto na Web UI com Track Changes.

Em seguida, **`@sw-coordinator` encerra (`stop`) o `kaizen-2026-12-01`** e apresenta o resumo no Chat. Nenhuma alteração entra sozinha em produção:
- **Permissões × Governança GitOps:** embora no Scion `v0.4` o Coordinator (`--role full`) possua tecnicamente `project:template:write` e `project:skill:write` no escopo do projeto (nunca no catálogo global e sem `delete`), na nossa plataforma **toda mudança permanente nasce via no máximo 1 PR focado** com o trailer **`Kaizen-Ref: KZ-2026-12-01-01`** aguardando **aprovação/merge humano**. Assim preservamos o Git como fonte única da verdade (zero drift) e permitimos que o `kaizen_verifier.py` detecte o merge e meça o impacto real automaticamente na noite seguinte.
- **Regras exclusivas do time sem forkar o pack (`overlay_skills`):** quando o time aprova uma skill específica (ex.: `skills/pix-bacen-rules/SKILL.md`), basta declará-la em `overlay_skills` no `.factory/factory.yaml` e rodar `bootstrap-hub-project.sh overlay-sync` para publicá-la no Hub sem tocar nos packs L1/L2.
- **E sugerir novos agentes / papéis?** O Kaizen já sugere ativar papéis existentes do pack (`roster.enabled_roles`) ou escalar `reviewer_replicas` (Degrau 2); propor a criação de um **template inédito do zero** fica hoje como recomendação textual no relatório/Artifact para decisão e autoria humana.
