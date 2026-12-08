#!/usr/bin/env bash
# Reconciles project-scoped Scion native token budgets and unmeasured harness policy (ADR-026).
# Sourced by bootstrap-hub-project.sh. Uses hub_api_request from lib/hub_api.sh so tokens stay out of argv.
# Fails closed when caps are declared or stale caps cannot be cleared, unless ALLOW_MISSING_PROJECT_LIMITS=true.

_valid_hub_id() {
  # Rejects path-traversal or control characters in Hub-returned identifiers before URL interpolation.
  [[ "${1:-}" =~ ^[A-Za-z0-9_-]{1,128}$ ]]
}

_valid_rfc3339() {
  # Rejects CR/LF or malformed timestamps before interpolating updatedAt into an If-Match HTTP header.
  [[ "${1:-}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})$ ]]
}

_tb_handle_error() {
  # Fails closed when fail_closed=true unless ALLOW_MISSING_PROJECT_LIMITS=true explicitly downgrades to WARNING.
  local fail_closed="$1" msg="$2"
  if [[ "$fail_closed" == "true" ]]; then
    if [[ "${ALLOW_MISSING_PROJECT_LIMITS:-false}" == "true" ]]; then
      echo "WARNING: ${msg} (continuing because --allow-missing-project-limits is set)." >&2
      TB_OVERRIDDEN="true"
      return 0
    fi
    echo "ERROR: ${msg}" >&2
    TB_FAILED="true"
    return 1
  fi
  echo "WARNING: ${msg}" >&2
  return 0
}

_extract_limit_id() {
  # Resolves a system-seeded limit definition ID by name across known Hub JSON envelopes (items, limits, array).
  local limits_json="$1" limit_name="$2"
  jq -r --arg n "$limit_name" '
    (if type == "array" then . else (.items // .limits // []) end)[]
    | select((.name // "") == $n) | .id // empty
  ' <<< "$limits_json" 2>/dev/null | head -n 1 || true
}

_extract_project_entitlement_json() {
  # Selects the system_default project-scoped entitlement matching proj_id across known Hub JSON envelopes.
  local entitlements_json="$1" proj_id="$2"
  jq -c --arg pid "$proj_id" '
    (if type == "array" then . else (.items // .entitlements // []) end)
    | map(select((.scopeType // "") == "project" and (.scopeId // "") == $pid and (.subjectType // "") == "system_default"))
    | .[0] // empty
  ' <<< "$entitlements_json" 2>/dev/null || true
}

_post_project_entitlement() {
  # Creates a new project-scoped system_default entitlement under an existing system-seeded limit definition.
  local limit_id="$1" limit_name="$2" proj_id="$3" cap_value="$4" token_action="$5" ent_payload="$6" fail_closed="$7"
  if ! hub_api_request "POST" "/api/v1/admin/limits/${limit_id}/entitlements" "$ent_payload"; then
    _tb_handle_error "$fail_closed" "Transport error creating entitlement for '${limit_name}' on project ${proj_id}."
    return $?
  fi
  if [[ "$HUB_HTTP_STATUS" == "403" ]]; then
    _tb_handle_error "$fail_closed" "Hub returned HTTP 403 creating entitlement for '${limit_name}' (caller requires quota:create scope, INV-18)."
    return $?
  fi
  if [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    _tb_handle_error "$fail_closed" "POST /api/v1/admin/limits/${limit_id}/entitlements returned HTTP ${HUB_HTTP_STATUS}: ${HUB_HTTP_BODY:0:200}"
    return $?
  fi
  local ent_id
  ent_id="$(jq -r '.id // .entitlement.id // "created"' <<< "$HUB_HTTP_BODY" 2>/dev/null || echo "created")"
  echo "SET TOKEN BUDGET: ${limit_name}=${cap_value} action=${token_action} (project=${proj_id}, entitlement=${ent_id})"
  return 0
}

_reconcile_single_project_token_limit() {
  # Reconciles one system-seeded project-scoped LLM token limit entitlement without creating reserved definitions client-side.
  local proj_id="$1" limit_name="$2" cap_value="$3" token_action="$4" limits_json="$5" fail_closed="$6" clear_mode="${7:-false}"
  local limit_id=""
  limit_id="$(_extract_limit_id "$limits_json" "$limit_name")"

  if [[ -z "$limit_id" ]]; then
    if [[ "$cap_value" -eq 0 ]]; then
      echo "SKIP token budget: ${limit_name}=unlimited (no Hub limit definition present)."
      return 0
    fi
    _tb_handle_error "$fail_closed" "System-seeded Hub limit '${limit_name}' not found (verify 'tokenomics.token_budgets' experiment is enabled and seeded on this Hub)."
    return $?
  fi
  if ! _valid_hub_id "$limit_id"; then
    _tb_handle_error "$fail_closed" "Hub returned unsafe limit id '${limit_id}' for '${limit_name}'."
    return $?
  fi

  if ! hub_api_request "GET" "/api/v1/admin/limits/${limit_id}/entitlements"; then
    _tb_handle_error "$fail_closed" "Transport error listing entitlements for '${limit_name}' (${limit_id})."
    return $?
  fi
  if [[ "$HUB_HTTP_STATUS" == "403" ]]; then
    _tb_handle_error "$fail_closed" "Hub returned HTTP 403 listing entitlements for '${limit_name}' (caller requires quota:read scope, INV-18)."
    return $?
  fi
  if [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    _tb_handle_error "$fail_closed" "GET /api/v1/admin/limits/${limit_id}/entitlements returned HTTP ${HUB_HTTP_STATUS}: ${HUB_HTTP_BODY:0:200}"
    return $?
  fi

  local existing_ent="" ent_id="" cur_val="" cur_action="" updated_at="" eff_action="$token_action"
  existing_ent="$(_extract_project_entitlement_json "$HUB_HTTP_BODY" "$proj_id")"

  if [[ -z "$existing_ent" ]]; then
    if [[ "$cap_value" -eq 0 ]]; then
      if [[ "$clear_mode" != "true" ]]; then
        echo "SKIP token budget: ${limit_name}=unlimited (no project entitlement present)."
      fi
      return 0
    fi
    local ent_payload
    ent_payload="$(jq -n --arg pid "$proj_id" --argjson val "$cap_value" --arg act "$token_action" \
      '{subjectType:"system_default",subjectId:"",scopeType:"project",scopeId:$pid,value:$val,tokenAction:$act}')"
    _post_project_entitlement "$limit_id" "$limit_name" "$proj_id" "$cap_value" "$token_action" "$ent_payload" "$fail_closed"
    return $?
  fi

  ent_id="$(jq -r '.id // empty' <<< "$existing_ent")"
  cur_val="$(jq -r '(.value // 0) | tostring' <<< "$existing_ent")"
  cur_action="$(jq -r '.tokenAction // .token_action // "pause_new"' <<< "$existing_ent")"
  updated_at="$(jq -r '.updatedAt // .updated_at // ""' <<< "$existing_ent")"
  if [[ "$cur_val" == "$cap_value" && ( "$cap_value" -eq 0 || "$cur_action" == "$token_action" ) ]]; then
    if [[ "$clear_mode" != "true" ]]; then
      echo "SKIP token budget: ${limit_name}=${cap_value} action=${cur_action} already reconciled (entitlement=${ent_id})."
    fi
    return 0
  fi

  # Clearing a previously enforced positive cap back to 0 must fail closed so stale caps never linger silently (M1).
  local eff_fail_closed="$fail_closed"
  if [[ "$cap_value" -eq 0 && "$cur_val" != "0" ]]; then
    eff_fail_closed="true"
    eff_action="$cur_action"
  fi
  local ent_payload
  ent_payload="$(jq -n --arg pid "$proj_id" --argjson val "$cap_value" --arg act "$eff_action" \
    '{subjectType:"system_default",subjectId:"",scopeType:"project",scopeId:$pid,value:$val,tokenAction:$act}')"

  # Retry once on HTTP 412 or 428 optimistic concurrency conflicts by refreshing updatedAt from the Hub (never send headerless PUT).
  local attempt if_match_hdr=""
  for attempt in 1 2; do
    if ! _valid_hub_id "$ent_id"; then
      _tb_handle_error "$eff_fail_closed" "Hub returned unsafe entitlement id '${ent_id}' for '${limit_name}'."
      return $?
    fi
    if ! _valid_rfc3339 "$updated_at"; then
      _tb_handle_error "$eff_fail_closed" "Hub omitted valid RFC3339 updatedAt for entitlement '${ent_id}' (${limit_name}); refusing PUT without If-Match."
      return $?
    fi
    if_match_hdr="If-Match: \"${updated_at}\""
    if ! hub_api_request "PUT" "/api/v1/admin/entitlements/${ent_id}" "$ent_payload" "$if_match_hdr"; then
      _tb_handle_error "$eff_fail_closed" "Transport error updating entitlement '${ent_id}' for '${limit_name}'."
      return $?
    fi
    if [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      if [[ "$cap_value" -eq 0 ]]; then
        TB_CLEARED_STALE="true"
        echo "CLEARED TOKEN BUDGET: ${limit_name}=0 (was ${cur_val}; project=${proj_id}, entitlement=${ent_id})"
      else
        echo "UPDATED TOKEN BUDGET: ${limit_name}=${cap_value} action=${eff_action} (project=${proj_id}, entitlement=${ent_id})"
      fi
      return 0
    fi
    if [[ ( "$HUB_HTTP_STATUS" == "412" || "$HUB_HTTP_STATUS" == "428" ) && "$attempt" -eq 1 ]]; then
      echo "RETRY token budget: HTTP ${HUB_HTTP_STATUS} precondition mismatch on entitlement ${ent_id}; refreshing updatedAt." >&2
      if ! hub_api_request "GET" "/api/v1/admin/limits/${limit_id}/entitlements" || [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
        _tb_handle_error "$eff_fail_closed" "Failed to refresh entitlements for '${limit_name}' after HTTP ${HUB_HTTP_STATUS}."
        return $?
      fi
      existing_ent="$(_extract_project_entitlement_json "$HUB_HTTP_BODY" "$proj_id")"
      if [[ -z "$existing_ent" ]]; then
        if [[ "$cap_value" -eq 0 ]]; then
          echo "SKIP token budget: ${limit_name}=unlimited (entitlement removed concurrently)."
          return 0
        fi
        _post_project_entitlement "$limit_id" "$limit_name" "$proj_id" "$cap_value" "$eff_action" "$ent_payload" "$eff_fail_closed"
        return $?
      fi
      ent_id="$(jq -r '.id // empty' <<< "$existing_ent")"
      updated_at="$(jq -r '.updatedAt // .updated_at // ""' <<< "$existing_ent")"
      continue
    fi
    if [[ "$HUB_HTTP_STATUS" == "403" ]]; then
      local stale_prefix=""
      if [[ "$cap_value" -eq 0 && "$cur_val" != "0" ]]; then
        stale_prefix="STALE TOKEN BUDGET STILL ENFORCED (${limit_name}=${cur_val}): "
      fi
      _tb_handle_error "$eff_fail_closed" "${stale_prefix}Hub returned HTTP 403 updating entitlement '${ent_id}' (caller requires quota:update scope, INV-18)."
      return $?
    fi
    _tb_handle_error "$eff_fail_closed" "PUT /api/v1/admin/entitlements/${ent_id} returned HTTP ${HUB_HTTP_STATUS}: ${HUB_HTTP_BODY:0:200}"
    return $?
  done
}

_fetch_limits_with_seed_poll() {
  # Polls GET /api/v1/admin/limits briefly so newly enabled tokenomics.token_budgets seeding converges before failing closed.
  local need_day="$1" need_month="$2" max_attempts="${3:-3}"
  local poll_sleep="${TOKEN_BUDGETS_SEED_POLL_SECONDS:-2}"
  local attempt=1
  while [[ "$attempt" -le "$max_attempts" ]]; do
    if ! hub_api_request "GET" "/api/v1/admin/limits"; then
      return 2
    fi
    if [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      return 3
    fi
    local has_day="ok" has_month="ok"
    if [[ "$need_day" == "true" && -z "$(_extract_limit_id "$HUB_HTTP_BODY" "llm_tokens_per_project_day")" ]]; then
      has_day=""
    fi
    if [[ "$need_month" == "true" && -z "$(_extract_limit_id "$HUB_HTTP_BODY" "llm_tokens_per_project_month")" ]]; then
      has_month=""
    fi
    if [[ -n "$has_day" && -n "$has_month" ]]; then
      return 0
    fi
    if [[ "$attempt" -lt "$max_attempts" && "$poll_sleep" -gt 0 ]]; then
      sleep "$poll_sleep"
    fi
    attempt=$((attempt + 1))
  done
  return 0
}

reconcile_project_token_budgets() {
  # Reconciles limits.token_budgets onto one Scion Hub project UUID for dedicated and shared Hubs (ADR-026).
  local repo_cfg="$1" proj_id="${2:-}"
  local configured daily monthly action unmeasured
  TB_FAILED="false"
  TB_OVERRIDDEN="false"
  TB_CLEARED_STALE="false"

  configured="$(jq -r '(.limits.token_budgets.configured // false) | tostring' <<< "$repo_cfg")"
  daily="$(jq -r '(.limits.token_budgets.project_daily_tokens // 0) | tostring' <<< "$repo_cfg")"
  monthly="$(jq -r '(.limits.token_budgets.project_monthly_tokens // 0) | tostring' <<< "$repo_cfg")"
  action="$(jq -r '.limits.token_budgets.action // "pause_new"' <<< "$repo_cfg")"
  unmeasured="$(jq -r '.limits.token_budgets.unmeasured_harness_policy // "allow"' <<< "$repo_cfg")"

  # When token_budgets is omitted or null, declaratively clear any stale positive project entitlements if SCION_HUB_TOKEN is set (M1).
  if [[ "$configured" != "true" ]]; then
    if [[ -z "$proj_id" ]] || ! has_hub_api_auth; then
      echo "SKIP token budgets: limits.token_budgets not declared in factory config."
      echo "TOKEN BUDGETS: UNMANAGED"
      return 0
    fi
    validate_uuid_or_fail "$proj_id" "reconcile_project_token_budgets" || return 1
    if ! hub_api_request "GET" "/api/v1/admin/limits" || [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      echo "SKIP token budgets: limits.token_budgets not declared in factory config."
      echo "TOKEN BUDGETS: UNMANAGED"
      return 0
    fi
    local limits_json="$HUB_HTTP_BODY"
    _reconcile_single_project_token_limit "$proj_id" "llm_tokens_per_project_day" "0" "notify_only" "$limits_json" "false" "true" || true
    _reconcile_single_project_token_limit "$proj_id" "llm_tokens_per_project_month" "0" "notify_only" "$limits_json" "false" "true" || true
    if [[ "$TB_FAILED" == "true" ]]; then
      echo "TOKEN BUDGETS: FAILED"
      return 1
    fi
    if [[ "$TB_OVERRIDDEN" == "true" ]]; then
      echo "TOKEN BUDGETS: NOT ENFORCED (override)"
    elif [[ "$TB_CLEARED_STALE" == "true" ]]; then
      echo "TOKEN BUDGETS: UNLIMITED (declaratively cleared)"
    else
      echo "SKIP token budgets: limits.token_budgets not declared in factory config."
      echo "TOKEN BUDGETS: UNMANAGED"
    fi
    return 0
  fi

  local needs_enforcement="false"
  if [[ "$daily" -gt 0 || "$monthly" -gt 0 || "$unmeasured" == "deny" ]]; then
    needs_enforcement="true"
  fi

  if [[ -z "$proj_id" ]]; then
    _tb_handle_error "$needs_enforcement" "Hub project UUID unresolved; cannot reconcile declared limits.token_budgets." || {
      echo "TOKEN BUDGETS: FAILED"
      return 1
    }
    echo "TOKEN BUDGETS: NOT ENFORCED (override)"
    return 0
  fi
  validate_uuid_or_fail "$proj_id" "reconcile_project_token_budgets" || return 1

  # Apply usageUnmeasuredPolicy via Scion CLI using PROJECT_SLUG when available to match apply_project_scoped_limits (L9).
  local settings_target="${PROJECT_SLUG:-$proj_id}" set_err=""
  local unmeasured_fail="false"
  if [[ "$unmeasured" == "deny" ]]; then
    unmeasured_fail="true"
  fi
  if set_err="$(scion project settings set --project="$settings_target" usageUnmeasuredPolicy "$unmeasured" --hub "$HUB_URL" 2>&1)"; then
    echo "SET PROJECT SETTING: usageUnmeasuredPolicy=${unmeasured} (project=${settings_target})"
  else
    _tb_handle_error "$unmeasured_fail" "Could not set usageUnmeasuredPolicy=${unmeasured} on project ${settings_target} (requires project:update scope): ${set_err}" || true
  fi

  if ! has_hub_api_auth; then
    _tb_handle_error "$needs_enforcement" "SCION_HUB_TOKEN is unset; cannot reconcile limits.token_budgets with Hub (export SCION_HUB_TOKEN with quota:read, quota:create, and quota:update scopes, or pass --auth-mode iap-sa)." || {
      echo "TOKEN BUDGETS: FAILED"
      return 1
    }
    if [[ "$TB_OVERRIDDEN" == "true" ]]; then
      echo "TOKEN BUDGETS: NOT ENFORCED (override)"
    else
      echo "TOKEN BUDGETS: UNLIMITED (SCION_HUB_TOKEN unset; skipped stale-cap check)"
    fi
    return 0
  fi

  local need_day="false" need_month="false" poll_rc=0
  [[ "$daily" -gt 0 ]] && need_day="true"
  [[ "$monthly" -gt 0 ]] && need_month="true"
  local max_polls=1
  if [[ "$need_day" == "true" || "$need_month" == "true" ]]; then
    max_polls=3
  fi
  _fetch_limits_with_seed_poll "$need_day" "$need_month" "$max_polls" || poll_rc=$?
  if [[ "$poll_rc" -eq 2 ]]; then
    _tb_handle_error "$needs_enforcement" "Transport error querying /api/v1/admin/limits; project token budgets were not reconciled." || {
      echo "TOKEN BUDGETS: FAILED"
      return 1
    }
    echo "TOKEN BUDGETS: NOT ENFORCED (override)"
    return 0
  fi
  if [[ "$poll_rc" -eq 3 ]]; then
    if [[ "$HUB_HTTP_STATUS" == "403" ]]; then
      _tb_handle_error "$needs_enforcement" "Hub returned HTTP 403 on GET /api/v1/admin/limits (caller requires quota:read scope, INV-18). Project token budgets were not reconciled." || {
        echo "TOKEN BUDGETS: FAILED"
        return 1
      }
    elif [[ "$HUB_HTTP_STATUS" == "404" || "$HUB_HTTP_STATUS" == "501" ]]; then
      _tb_handle_error "$needs_enforcement" "Hub does not expose /api/v1/admin/limits (HTTP ${HUB_HTTP_STATUS}); upgrade to Scion v0.4.0-preview.5+ and enable tokenomics.token_budgets." || {
        echo "TOKEN BUDGETS: FAILED"
        return 1
      }
    else
      _tb_handle_error "$needs_enforcement" "GET /api/v1/admin/limits returned HTTP ${HUB_HTTP_STATUS}: ${HUB_HTTP_BODY:0:200}" || {
        echo "TOKEN BUDGETS: FAILED"
        return 1
      }
    fi
    echo "TOKEN BUDGETS: NOT ENFORCED (override)"
    return 0
  fi

  local limits_json="$HUB_HTTP_BODY"
  local day_fail="false" month_fail="false"
  [[ "$daily" -gt 0 ]] && day_fail="true"
  [[ "$monthly" -gt 0 ]] && month_fail="true"
  _reconcile_single_project_token_limit "$proj_id" "llm_tokens_per_project_day" "$daily" "$action" "$limits_json" "$day_fail" || true
  _reconcile_single_project_token_limit "$proj_id" "llm_tokens_per_project_month" "$monthly" "$action" "$limits_json" "$month_fail" || true

  if [[ "$TB_FAILED" == "true" ]]; then
    echo "TOKEN BUDGETS: FAILED"
    return 1
  fi

  # Read back effective project budget status so operators verify enforcement and capture budget IDs for :override.
  if hub_api_request "GET" "/api/v1/projects/${proj_id}/usage/budgets" && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    local summary_lines=""
    summary_lines="$(jq -r '
      (if type == "array" then . else (.budgets // .items // []) end)[]
      | "  - \(.limit_name // .limitName // .name // .budgetName // .limitId // "budget"): state=\(.state // .status // "unknown") action=\(.token_action // .tokenAction // "unknown") consumed=\(.consumed // .currentUsage // .used // 0)/\(.cap // .limit // .value // 0) reset=\(.window_end_utc // .windowEndUtc // .resetsAt // "00:00Z") id=\(.id // "pending")"
    ' <<< "$HUB_HTTP_BODY" 2>/dev/null || true)"
    if [[ -n "$summary_lines" ]]; then
      echo "ACTIVE PROJECT TOKEN BUDGETS (project=${proj_id}):"
      printf '%s\n' "$summary_lines"
    else
      echo "ACTIVE PROJECT TOKEN BUDGETS (project=${proj_id}): none active (unlimited or tokenomics.token_budgets disabled)."
    fi
  elif [[ "$HUB_HTTP_STATUS" == "403" ]]; then
    echo "WARNING: Hub returned HTTP 403 reading /api/v1/projects/${proj_id}/usage/budgets (INV-18)." >&2
  fi

  if [[ "$TB_OVERRIDDEN" == "true" ]]; then
    echo "TOKEN BUDGETS: NOT ENFORCED (override)"
  elif [[ "$daily" -gt 0 || "$monthly" -gt 0 || "$unmeasured" == "deny" ]]; then
    echo "TOKEN BUDGETS: ENFORCED"
  else
    echo "TOKEN BUDGETS: UNLIMITED"
  fi
  return 0
}
