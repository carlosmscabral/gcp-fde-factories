---
title: "Operação & Triage Dia 2"
description: "Painel de bolso do Dia 2, tabela empírica de troubleshooting (HC-01 a Q-02) e checklist de teardown bottom-up até $0."
editUrl: "https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs/AGENT_AUTHORING_AND_OPERATIONS.md"
---
:::note[Importante]
**Regra #1 de Triage:** nunca delete e recrie um agente travado como primeira reação (você pode perder alterações não enviadas). Inspecione sempre com `scion look <agente>` e `scion logs <agente>` primeiro.
:::

| Sintoma | Causa Mais Provável | Ação Correta |
| :--- | :--- | :--- |
| **`403 Permission denied` no Vertex AI (3 projetos)** | Faltou `GOOGLE_CLOUD_QUOTA_PROJECT=<inf_proj>` (`ADR-013`) ou cota/role `vertexInferencePredict`. | Exporte `SCION_HUB_TOKEN`, rode `bootstrap-hub-project.sh apply --landing-zone ...` e confirme `SET PROJECT ENV:`. |
| **`403` no Cloud Run / Agent Engine ao anexar SA** | Org policy `disableCrossProjectServiceAccountUsage` bloqueou SA de outro projeto. | Use `<name_prefix>-adk-runtime@<sbx>` (`ADR-013`) ou topologia de 1 projeto. |
| **`PREFLIGHT FAILED: lifecycle.never_suspend`** | Experimento desligado em Hub compartilhado (`existing_hub: true`). | Rode Phase A `platform-init` (ou passe `--allow-hub-experiment-enable` como admin do Hub). |
| **`APPLY FAILED: Hub project slug already exists`** | Proteção contra vínculo silencioso em Hub compartilhado (`H2`). | Confirme explicitamente passando `--project <slug>` (e `--broker <id>` se houver múltiplos brokers). |
| **`LIMITS_EXCEEDED`** | Agente bateu `default_max_turns`, `default_max_model_calls` ou `default_max_duration`. | Revise progresso com `scion look`, ajuste o teto se fizer sentido e envie `scion message <agente> "continue"`. |
| **Prompt `y/n` travado no TTY** | Ferramenta interativa aguardando confirmação. | Envie `scion keys <agente> "Enter"` (uma tecla por chamada; nunca `--raw`). |
| **`error (crashed)` / exit `137`** | OOM ou falha de processo pesado. | Tente `scion resume --force <agente>` ou isole builds pesados em `Dockerfile.customer-tester`. |
| **`no_runtime_broker` (422)** | Reconexão temporária após restart da VM. | Aguarde 30–60 s e confira `scion runtime-broker status`. |
| **`skill_resolution_failed`** | Skill ausente no Skill Bank ou symlink proibido. | Confira `scion skills list` e re-execute `bootstrap-hub-project.sh apply`. |
| **Workers deletados caem em `unattributed_overhead`** | `server.hub.soft_delete_retention` não configurado no Hub (`Q02-F2`). | Rode `scion hub settings set server.hub.soft_delete_retention 168h` (ou Phase A `platform-init`). |
| **`unit_economics` exibe `calls_only` e tokens `null`** | Harness degradou para contagem de chamadas (ex.: `agy 1.5.20`) ou modelo sem preço público GA. | Comportamento esperado e honesto (`INV-22`): use `model_calls` / `phase_calls` e nunca trate `null` como `0`. |
| **`::warning title=BigQuery export::` no Verdict Gate** | Imagem runtime antiga sem `/opt/gcp-fde/bq_export.py`, falha de WIF em `FACTORY_BQ_WRITER_SA_EMAIL` (inclusive `bigquery_wif_workflow_refs` fixado só no branch padrão) ou dataset ausente. | Não bloqueia o PR (`INV-18`) e o Git JSON segue como fonte de verdade. Atualize o digest da imagem runtime, rode `fde-factory doctor --mode post-hub` e reexporte com `bq_export.py` (o `MERGE` é idempotente). |
| **`terraform apply` falha ao criar o dataset BigQuery com CMEK** | A permissão da chave KMS para o agente de serviço do BigQuery ainda não propagou (cerca de 60 s) ou a chave está em outra localização. | Rode `terraform apply` mais uma vez. Se persistir, use uma chave na mesma localização de `bigquery_location`. |

**Teardown *bottom-up* (até `$0`, `INV-16`):** confirme `git push` de todas as branches → encerre workers → `eng-manager` → `<prefix>-coordinator` → faça backup opcional (`bootstrap-hub-project.sh backup`) → destrua Stage 02 primeiro, depois Stage 01. Com `enable_bigquery_analytics = true`, aplique antes `bigquery_force_destroy = true` no Stage 01, porque as tabelas core têm `deletion_protection`.

### 12.5 Plano Analítico BigQuery Opcional e Playbooks do PO (`ADR-024`)

O Git guarda o Veredito, o snapshot do Kaizen e o comentário de Unit Economics de cada PR. Isso basta para revisar **um** PR. Mas a PO da `loja-pagamentos`, que divide o Hub com outras 4 fábricas, quer respostas de 12 meses: *"o custo por PR verificado caiu depois do `KZ-2026-11-24-01`?"* ou *"quais testes oscilam no mesmo commit?"*. Para isso existe o **Plano Analítico BigQuery opt-in** (`ADR-024`, `INV-23`), desligado por padrão (`enable_bigquery_analytics = false`).

#### O que o Stage 01 cria (só com `enable_bigquery_analytics = true`)

| Recurso no `hub_project_id` | Detalhe |
| :--- | :--- |
| **Dataset core `factory_analytics`** (`bigquery_dataset_id`) | Localização padrão igual a `region`, time travel de 7 dias, expiração de partição padrão de 365 dias e CMEK opcional (`bigquery_kms_key_name`). |
| **Dataset `factory_analytics_staging`** | Tabelas efêmeras de carga com TTL de 1 h. |
| **4 tabelas particionadas** | `unit_economics_work_items` (`snapshot_date`), `pr_verdicts` (`created_at_utc`), `eval_and_test_cases` (`executed_at_utc`) e `kaizen_proposals_lifecycle` (`proposed_at_utc`). |
| **3 views** | `v_po_weekly_summary`, `v_flaky_tests_30d` e `v_billing_reconciled_pr_cost` (esta só quando `billing_export_table_fqn` está preenchido). |
| **SA `<prefix>-bq-writer@` + Custom Role `factoryAnalyticsWriter`** | Única escritora, com 3 permissões sem delete (`bigquery.tables.get`, `tables.getData`, `tables.updateData`). Matriz completa de quem lê e quem escreve na seção 10.3. |

#### Como os dados chegam (sem nunca quebrar o PR)

1. **Verdict Gate (CI):** depois do `VERDICT PASS`, o job impersona `<prefix>-bq-writer@` via WIF e roda `/opt/gcp-fde/bq_export.py --verdict ... --strict-bq` na imagem runtime por digest. O step usa `timeout-minutes: 5` e `continue-on-error: true`. Em qualquer falha, ele mostra `::warning title=BigQuery export::` e uma linha no `$GITHUB_STEP_SUMMARY`, sem bloquear o PR. Além do `GCP_WIF_PROVIDER` que o gate já usa, basta configurar as variáveis de repositório `FACTORY_BQ_PROJECT`, `FACTORY_BQ_DATASET` e `FACTORY_BQ_WRITER_SA_EMAIL`.
2. **Operador (estação de trabalho):** exporta snapshots do Kaizen, propostas, JUnit e relatórios de eval com `kaizen_collect.py --export-bq` ou `bq_export.py`, impersonando a SA como membro de `analytics_writer_operator_members`. Nunca dentro dos containers dos agentes.
3. **Ingestão Zero-PII:** allowlist por coluna, enums, hash do trecho parametrizado do nome do caso e detecção de CPF/CNPJ/telefone e segredos. Sem `--strict-bq`, uma linha suspeita vai para quarentena (`rows_rejected`) e a exportação segue. Depois vêm a carga em lote gratuita no `_staging`, o `MERGE` idempotente limitado por partição e por `maximumBytesBilled` e a limpeza do staging. Streaming insert nunca é usado, e reexportar o mesmo artefato não duplica linhas.

```bash
# Operador: pre-visualiza as linhas sanitizadas e o MERGE sem rede (remova --dry-run para gravar)
python3 /opt/gcp-fde/bq_export.py \
  --bq-project <HUB_PROJECT_ID> --bq-dataset factory_analytics \
  --repo-slug owner/loja-pagamentos --pack generic \
  --snapshot .factory/kaizen/snapshots/2026-12-01.json \
  --verdict .factory/verdicts/pr-17.json \
  --junit-xml reports/junit.xml --eval-report reports/golden-eval.json \
  --run-attempt 1 \
  --impersonate-sa <prefix>-bq-writer@<HUB_PROJECT_ID>.iam.gserviceaccount.com \
  --dry-run
```

#### Playbooks do PO (zero frontend para manter)

Pré-requisito: a PO está em `analytics_viewer_members`, que recebe `roles/bigquery.jobUser` no Hub e `roles/bigquery.dataViewer` no dataset.

1. **Looker Studio:** Criar → Fonte de dados → conector **BigQuery** → projeto `<HUB_PROJECT_ID>` → dataset `factory_analytics` → view `v_po_weekly_summary`. Use as credenciais do leitor (*Viewer's credentials*) para cada PO consultar com o próprio IAM. Gráfico sugerido: série temporal de `verified_prs` e `estimated_cost_usd` por `week_start`, com filtro por `repo_slug`.
2. **Connected Sheets:** no Google Sheets, Dados → Conectores de dados → Conectar ao BigQuery → `factory_analytics.v_flaky_tests_30d`. Monte uma tabela dinâmica por `suite_name` com `same_commit_flips` e agende a atualização semanal.
3. **Conversational Analytics do BigQuery:** crie um *data agent* que enxerga **só as 3 views** (nunca as tabelas brutas). Dê instruções como *"`estimated_cost_usd` é estimativa de preço público de lista, não fatura"* e *"nunca some `unit_economics_work_items` entre snapshots"*. Pergunta de exemplo: *"Quais 5 testes da loja-pagamentos mais oscilaram no mesmo commit nos últimos 30 dias?"*

:::caution
**Nunca some `unit_economics_work_items` entre snapshots.** Cada linha cobre uma janela móvel (`window_label`, ex.: `7d`). Somar snapshots diários conta o mesmo token várias vezes. Use `v_po_weekly_summary`, que já guarda só o snapshot mais recente de cada semana.
:::

#### Consultas SQL Prontas (Sobre as 3 Views)

```sql
-- 1. Custo estimado por PR verificado nas ultimas 12 semanas (preco publico de lista, nao fatura)
SELECT week_start, repo_slug, verified_prs, estimated_cost_usd,
  SAFE_DIVIDE(estimated_cost_usd, verified_prs) AS est_cost_usd_per_verified_pr,
  pricing_basis
FROM `<HUB_PROJECT_ID>.factory_analytics.v_po_weekly_summary`
WHERE week_start >= DATE_SUB(CURRENT_DATE('America/Sao_Paulo'), INTERVAL 12 WEEK)
ORDER BY week_start DESC, repo_slug;

-- 2. Tendencia de first-pass, rodadas de revisao, retrabalho e overhead nao atribuido
SELECT week_start, pack,
  ROUND(100 * first_pass_rate, 1) AS first_pass_pct,
  median_review_rounds, p90_review_rounds,
  ROUND(avg_rework_ratio, 3) AS avg_rework_ratio,
  ROUND(unattributed_overhead_share, 3) AS overhead_share
FROM `<HUB_PROJECT_ID>.factory_analytics.v_po_weekly_summary`
WHERE repo_slug = 'owner/loja-pagamentos'
ORDER BY week_start;

-- 3. Top 20 testes flaky de verdade (oscilam no mesmo commit em reruns de CI)
SELECT repo_slug, suite_name, case_id, run_count,
  ROUND(pass_rate, 3) AS pass_rate, same_commit_flips, flip_count, p95_duration_ms
FROM `<HUB_PROJECT_ID>.factory_analytics.v_flaky_tests_30d`
WHERE is_flaky
ORDER BY same_commit_flips DESC, flip_count DESC
LIMIT 20;

-- 4. Queda da nota do juiz em evals GOLDEN contra os 30 dias anteriores
SELECT repo_slug, suite_name, case_id,
  ROUND(avg_judge_score, 3) AS avg_judge_score,
  ROUND(prev_30d_avg_judge_score, 3) AS prev_30d_avg_judge_score,
  ROUND(judge_score_delta, 3) AS judge_score_delta
FROM `<HUB_PROJECT_ID>.factory_analytics.v_flaky_tests_30d`
WHERE judge_score_delta < -0.05
ORDER BY judge_score_delta;

-- 5. Fatura reconciliada por work item em novembro (Fase 3, exige billing_export_table_fqn)
SELECT repo_slug, record_type,
  COALESCE(work_item, '(overhead)') AS work_item_or_overhead,
  billing_currency,
  ROUND(SUM(reconciled_invoiced_usd), 2) AS invoiced_usd_total
FROM `<HUB_PROJECT_ID>.factory_analytics.v_billing_reconciled_pr_cost`
WHERE snapshot_date BETWEEN DATE '2026-11-01' AND DATE '2026-11-30'
GROUP BY repo_slug, record_type, work_item_or_overhead, billing_currency
ORDER BY invoiced_usd_total DESC;
```

#### Reconciliação com a Fatura (Fase 3, Opcional)

- **Ligação:** preencha `billing_export_table_fqn` com a tabela da exportação do Cloud Billing para o BigQuery (ex.: `<BILLING_PROJECT_ID>.<billing_dataset>.gcp_billing_export_v1_<BILLING_ACCOUNT_ID>`). `billing_export_location` precisa ser igual a `bigquery_location`. Se a exportação de billing estiver em `US`, o dataset analítico também precisa ficar em `US` (`bigquery_location = "US"`).
- **Sem acesso à fatura bruta:** com `enable_billing_export_authorized_view = true`, o Stage 01 autoriza `v_billing_reconciled_pr_cost` como Authorized View no dataset de billing. Assim os POs leem o custo reconciliado sem ler a exportação bruta. O principal do Terraform precisa poder atualizar esse dataset (`bigquery.datasets.update`).
- **Como a view aloca:** ela soma custo mais créditos dos SKUs de Vertex AI e de parceiros Claude (Anthropic) por dia e por `inference_project_id`, numa janela de 400 dias. Converte para USD com `currency_conversion_rate` e mostra a moeda original em `billing_currency`. Depois divide o valor do dia entre as linhas de `work_item` e de `unattributed_overhead` pela participação no custo estimado (`allocation_basis = estimated_cost_share`) ou, sem estimativa, pela participação em `model_calls`.

#### Guardrails de Custo

- **Por job:** cada `MERGE` do exportador roda com `maximumBytesBilled` explícito.
- **Por servidor (opcional):** `bigquery_query_quota_mib_per_user_per_day` e `bigquery_query_quota_mib_per_project_per_day` criam limites diários de MiB consultados no `hub_project_id` para todo detentor de `jobUser` (SA escritora, `kaizen-viewer` e POs). O limite por projeto vale para toda carga que divide o Hub, então dimensione com folga. O principal do Terraform passa a precisar de `serviceusage.quotas.update`.
