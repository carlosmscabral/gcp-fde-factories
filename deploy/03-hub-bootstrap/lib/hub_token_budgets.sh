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

_is_valid_limits_envelope() {
  # Verifies GET /api/v1/admin/limits returned a JSON array (or items/limits array) of objects.
  jq -e '
    ((if type == "array" then . elif type == "object" and (.items | type) == "array" then .items elif type == "object" and (.limits | type) == "array" then .limits else null end)) as $arr
    | ($arr | type) == "array" and all($arr[]; type == "object")
  ' <<< "${1:-}" >/dev/null 2>&1
}

_is_valid_entitlements_envelope() {
  # Verifies an entitlements response is a JSON array (or items/entitlements array) of objects.
  jq -e '
    ((if type == "array" then . elif type == "object" and (.items | type) == "array" then .items elif type == "object" and (.entitlements | type) == "array" then .entitlements else null end)) as $arr
    | ($arr | type) == "array" and all($arr[]; type == "object")
  ' <<< "${1:-}" >/dev/null 2>&1
}

_extract_superseding_system_entitlement() {
  # Returns "unlimited" or the highest integer when a system-scoped system_default grant beats cap_value (most-generous-wins).
  # Matches Scion v0.5.0 pkg/hub/quota.go matchesScope: any scopeType == "system" applies regardless of scopeId.
  local entitlements_json="$1" cap_value="$2"
  jq -r --argjson cap "$cap_value" '
    (if type == "array" then . else (.items // .entitlements // []) end)
    | map(select(
        (.scopeType // "") == "system"
        and (.subjectType // "") == "system_default"
        and ((.subjectId // "") == "")
        and ((.value | type) == "number")
      ) | .value)
    | if any(. <= 0) then "unlimited"
      else (map(select(. > $cap)) | if length > 0 then (max | tostring) else empty end)
      end
  ' <<< "$entitlements_json" 2>/dev/null || true
}

_warn_if_system_quota_supersedes() {
  # Warns when a Hub-wide system_default grant defeats a positive project cap because Scion merges most-generous-wins.
  local limit_name="$1" cap_value="$2" entitlements_json="$3"
  [[ "$cap_value" =~ ^[0-9]+$ && "$cap_value" -gt 0 ]] || return 0
  local eff=""
  eff="$(_extract_superseding_system_entitlement "$entitlements_json" "$cap_value")"
  if [[ -n "$eff" ]]; then
    AQ_OVERRIDDEN_BY_SYSTEM="true"
    echo "WARNING: ${limit_name} project grant (${cap_value}) is overridden by a more generous system-scoped system_default grant (effective=${eff}). Scion evaluates bindings most-generous-wins (ADR-026)." >&2
  fi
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
    | map(select(
        (.scopeType // "") == "project"
        and (.scopeId // "") == $pid
        and (.subjectType // "") == "system_default"
        and ((.subjectId // "") == "")
      ))
    | .[0] // empty
  ' <<< "$entitlements_json" 2>/dev/null || true
}

_count_project_entitlements() {
  # Counts matching system_default project-scoped entitlements so callers fail closed on duplicate rows.
  local entitlements_json="$1" proj_id="$2"
  jq -r --arg pid "$proj_id" '
    (if type == "array" then . else (.items // .entitlements // []) end)
    | map(select(
        (.scopeType // "") == "project"
        and (.scopeId // "") == $pid
        and (.subjectType // "") == "system_default"
        and ((.subjectId // "") == "")
      ))
    | length
  ' <<< "$entitlements_json" 2>/dev/null || echo "0"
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
    _tb_handle_error "$fail_closed" "POST /api/v1/admin/limits/${limit_id}/entitlements returned HTTP ${HUB_HTTP_STATUS}. Check Hub logs and retry."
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
    _tb_handle_error "$fail_closed" "GET /api/v1/admin/limits/${limit_id}/entitlements returned HTTP ${HUB_HTTP_STATUS}. Check Hub logs and retry."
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
    _tb_handle_error "$eff_fail_closed" "PUT /api/v1/admin/entitlements/${ent_id} returned HTTP ${HUB_HTTP_STATUS}. Check Hub logs and retry."
    return $?
  done
}

_fetch_limits_matching_names() {
  # Polls GET /api/v1/admin/limits briefly until every required system-seeded limit name appears.
  local max_attempts="$1"
  shift
  local required_names=("$@")
  local poll_sleep="${TOKEN_BUDGETS_SEED_POLL_SECONDS:-2}"
  local attempt=1
  while [[ "$attempt" -le "$max_attempts" ]]; do
    if ! hub_api_request "GET" "/api/v1/admin/limits"; then
      return 2
    fi
    if [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      return 3
    fi
    if ! _is_valid_limits_envelope "$HUB_HTTP_BODY"; then
      return 4
    fi
    local all_present="true" req_name=""
    for req_name in "${required_names[@]+"${required_names[@]}"}"; do
      if [[ -n "$req_name" && -z "$(_extract_limit_id "$HUB_HTTP_BODY" "$req_name")" ]]; then
        all_present="false"
        break
      fi
    done
    if [[ "$all_present" == "true" ]]; then
      return 0
    fi
    if [[ "$attempt" -lt "$max_attempts" && "$poll_sleep" -gt 0 ]]; then
      sleep "$poll_sleep"
    fi
    attempt=$((attempt + 1))
  done
  return 0
}

_fetch_limits_with_seed_poll() {
  # Polls GET /api/v1/admin/limits briefly so newly enabled tokenomics.token_budgets seeding converges before failing closed.
  local need_day="$1" need_month="$2" max_attempts="${3:-3}"
  local req_names=()
  [[ "$need_day" == "true" ]] && req_names+=("llm_tokens_per_project_day")
  [[ "$need_month" == "true" ]] && req_names+=("llm_tokens_per_project_month")
  _fetch_limits_matching_names "$max_attempts" "${req_names[@]+"${req_names[@]}"}"
}

reconcile_project_token_budgets() {
  # Reconciles limits.token_budgets onto one Scion Hub project UUID for dedicated and shared Hubs (ADR-026).
  local repo_cfg="$1" proj_id="${2:-}"
  local configured daily monthly action unmeasured
  TB_FAILED="false"
  TB_OVERRIDDEN="false"
  TB_CLEARED_STALE="false"

  local CFG_TB_CONFIGURED="false" CFG_TB_DAILY="0" CFG_TB_MONTHLY="0" CFG_TB_ACTION="pause_new" CFG_TB_UNMEASURED="allow"
  eval "$(load_cfg_env "$repo_cfg" "" "CFG_TB_CONFIGURED,CFG_TB_DAILY,CFG_TB_MONTHLY,CFG_TB_ACTION,CFG_TB_UNMEASURED")"
  local configured="$CFG_TB_CONFIGURED" daily="$CFG_TB_DAILY" monthly="$CFG_TB_MONTHLY" action="$CFG_TB_ACTION" unmeasured="$CFG_TB_UNMEASURED"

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
      _tb_handle_error "$needs_enforcement" "Hub does not expose /api/v1/admin/limits (HTTP ${HUB_HTTP_STATUS}); upgrade to Scion v0.4.0+ and enable tokenomics.token_budgets." || {
        echo "TOKEN BUDGETS: FAILED"
        return 1
      }
    else
      _tb_handle_error "$needs_enforcement" "GET /api/v1/admin/limits returned HTTP ${HUB_HTTP_STATUS}. Check Hub logs and retry." || {
        echo "TOKEN BUDGETS: FAILED"
        return 1
      }
    fi
    echo "TOKEN BUDGETS: NOT ENFORCED (override)"
    return 0
  fi
  if [[ "$poll_rc" -eq 4 ]]; then
    _tb_handle_error "$needs_enforcement" "GET /api/v1/admin/limits returned a malformed JSON envelope (expected array or items/limits array). Project token budgets were not reconciled." || {
      echo "TOKEN BUDGETS: FAILED"
      return 1
    }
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

_aq_handle_error() {
  # Fails closed on agent quota reconciliation errors unless ALLOW_MISSING_PROJECT_LIMITS=true is set.
  local msg="$1"
  if [[ "${ALLOW_MISSING_PROJECT_LIMITS:-false}" == "true" ]]; then
    echo "WARNING: ${msg} (continuing because --allow-missing-project-limits is set)." >&2
    AQ_OVERRIDDEN="true"
    return 0
  fi
  echo "ERROR: ${msg}" >&2
  AQ_FAILED="true"
  return 1
}

_post_project_agent_quota() {
  # Creates one project-scoped system_default agent quota entitlement without tokenAction (Scion v0.5.0 rejects it).
  local limit_id="$1" limit_name="$2" proj_id="$3" cap_value="$4" ent_payload="$5"
  if ! hub_api_request "POST" "/api/v1/admin/limits/${limit_id}/entitlements" "$ent_payload"; then
    _aq_handle_error "Transport error creating agent quota entitlement for '${limit_name}' on project ${proj_id}."
    return $?
  fi
  if [[ "$HUB_HTTP_STATUS" == "403" ]]; then
    _aq_handle_error "Hub returned HTTP 403 creating agent quota entitlement for '${limit_name}' (caller requires quota:create scope, INV-18)."
    return $?
  fi
  if [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    _aq_handle_error "POST /api/v1/admin/limits/${limit_id}/entitlements returned HTTP ${HUB_HTTP_STATUS}. Check Hub logs and retry."
    return $?
  fi
  local ent_id
  ent_id="$(jq -r '.id // .entitlement.id // "created"' <<< "$HUB_HTTP_BODY" 2>/dev/null || echo "created")"
  echo "SET AGENT QUOTA: ${limit_name}=${cap_value} (project=${proj_id}, entitlement=${ent_id})"
  return 0
}

_reconcile_single_project_agent_quota() {
  # Reconciles one project-scoped agent quota entitlement with three explicit states: omitted, clear (DELETE), or set (>= 0).
  # In Scion v0.5.0, value 0 means explicit unlimited and overrides a lower global cap, so clear uses DELETE instead of PUT 0.
  local proj_id="$1" limit_name="$2" state="$3" cap_value="$4" limits_json="$5"
  if [[ "$state" == "omitted" ]]; then
    return 0
  fi
  if [[ "$state" != "clear" && "$state" != "set" ]]; then
    _aq_handle_error "Invalid agent quota state '${state}' for '${limit_name}'."
    return $?
  fi
  if [[ "$state" == "set" && ! "$cap_value" =~ ^[0-9]+$ ]]; then
    _aq_handle_error "Invalid agent quota value '${cap_value}' for '${limit_name}' (expected integer >= 0)."
    return $?
  fi

  if ! _is_valid_limits_envelope "$limits_json"; then
    _aq_handle_error "GET /api/v1/admin/limits returned a malformed JSON envelope for '${limit_name}' (expected array or items/limits array)."
    return $?
  fi
  if [[ "$state" == "clear" ]]; then
    AQ_ANY_CLEAR="true"
  elif [[ "$cap_value" -gt 0 ]]; then
    AQ_ANY_POSITIVE="true"
  else
    AQ_ANY_ZERO="true"
  fi

  local limit_id=""
  limit_id="$(_extract_limit_id "$limits_json" "$limit_name")"
  if [[ -z "$limit_id" ]]; then
    if [[ "$state" == "clear" ]]; then
      echo "SKIP agent quota delete: ${limit_name} (no Hub limit definition present)."
      return 0
    fi
    _aq_handle_error "System-seeded Hub limit '${limit_name}' not found (upgrade Hub to Scion v0.5.0+ and verify quota seeding)."
    return $?
  fi
  if ! _valid_hub_id "$limit_id"; then
    _aq_handle_error "Hub returned unsafe limit id for '${limit_name}'."
    return $?
  fi

  if ! hub_api_request "GET" "/api/v1/admin/limits/${limit_id}/entitlements"; then
    _aq_handle_error "Transport error listing entitlements for '${limit_name}' (${limit_id})."
    return $?
  fi
  if [[ "$HUB_HTTP_STATUS" == "403" ]]; then
    _aq_handle_error "Hub returned HTTP 403 listing entitlements for '${limit_name}' (caller requires quota:read scope, INV-18)."
    return $?
  fi
  if [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    _aq_handle_error "GET /api/v1/admin/limits/${limit_id}/entitlements returned HTTP ${HUB_HTTP_STATUS}. Check Hub logs and retry."
    return $?
  fi
  if ! _is_valid_entitlements_envelope "$HUB_HTTP_BODY"; then
    _aq_handle_error "GET /api/v1/admin/limits/${limit_id}/entitlements returned a malformed JSON envelope for '${limit_name}'."
    return $?
  fi

  local latest_ent_json="$HUB_HTTP_BODY"
  local match_count="0" existing_ent=""
  match_count="$(_count_project_entitlements "$latest_ent_json" "$proj_id")"
  if [[ "$match_count" -gt 1 ]]; then
    _aq_handle_error "Hub returned ${match_count} system_default project entitlements for '${limit_name}' on project ${proj_id}. Refusing ambiguous write."
    return $?
  fi
  existing_ent="$(_extract_project_entitlement_json "$latest_ent_json" "$proj_id")"

  if [[ "$state" == "clear" ]]; then
    if [[ -z "$existing_ent" ]]; then
      echo "SKIP agent quota delete: ${limit_name} already absent (project=${proj_id})."
      return 0
    fi
    # Confirm ownership via a second read before DELETE because DELETE accepts no If-Match CAS header.
    local ent_id="" scope_type="" scope_id="" subj_type="" subj_id=""
    ent_id="$(jq -r '.id // empty' <<< "$existing_ent")"
    scope_type="$(jq -r '.scopeType // ""' <<< "$existing_ent")"
    scope_id="$(jq -r '.scopeId // ""' <<< "$existing_ent")"
    subj_type="$(jq -r '.subjectType // ""' <<< "$existing_ent")"
    subj_id="$(jq -r '.subjectId // ""' <<< "$existing_ent")"
    if [[ "$scope_type" != "project" || "$scope_id" != "$proj_id" || "$subj_type" != "system_default" || -n "$subj_id" ]]; then
      _aq_handle_error "Refusing DELETE on entitlement for '${limit_name}': ownership does not match system_default project ${proj_id}."
      return $?
    fi
    if ! _valid_hub_id "$ent_id"; then
      _aq_handle_error "Hub returned unsafe entitlement id for '${limit_name}'."
      return $?
    fi
    if ! hub_api_request "GET" "/api/v1/admin/limits/${limit_id}/entitlements" || [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]] || ! _is_valid_entitlements_envelope "$HUB_HTTP_BODY"; then
      _aq_handle_error "Failed pre-delete ownership verification for '${limit_name}' (HTTP ${HUB_HTTP_STATUS:-0}, invalid status or JSON envelope)."
      return $?
    fi
    local pre_ent="" pre_id=""
    pre_ent="$(_extract_project_entitlement_json "$HUB_HTTP_BODY" "$proj_id")"
    if [[ -z "$pre_ent" ]]; then
      echo "SKIP agent quota delete: ${limit_name} removed concurrently (project=${proj_id})."
      return 0
    fi
    pre_id="$(jq -r '.id // empty' <<< "$pre_ent")"
    if [[ "$pre_id" != "$ent_id" ]]; then
      _aq_handle_error "Entitlement id changed before DELETE for '${limit_name}'. Retry Stage 03 apply."
      return $?
    fi
    if ! hub_api_request "DELETE" "/api/v1/admin/entitlements/${ent_id}"; then
      _aq_handle_error "Transport error deleting entitlement '${ent_id}' for '${limit_name}'."
      return $?
    fi
    if [[ "$HUB_HTTP_STATUS" == "403" ]]; then
      _aq_handle_error "Hub returned HTTP 403 deleting entitlement '${ent_id}' for '${limit_name}' (caller requires quota:delete scope, INV-18)."
      return $?
    fi
    if [[ "$HUB_HTTP_STATUS" != "404" && ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      _aq_handle_error "DELETE /api/v1/admin/entitlements/${ent_id} returned HTTP ${HUB_HTTP_STATUS}. Check Hub logs and retry."
      return $?
    fi
    # Verify absence after DELETE (including 404) because DELETE accepts no If-Match CAS header.
    if ! hub_api_request "GET" "/api/v1/admin/limits/${limit_id}/entitlements" || [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]] || ! _is_valid_entitlements_envelope "$HUB_HTTP_BODY"; then
      _aq_handle_error "Failed post-delete verification for '${limit_name}' (HTTP ${HUB_HTTP_STATUS:-0}, invalid status or JSON envelope)."
      return $?
    fi
    if [[ -n "$(_extract_project_entitlement_json "$HUB_HTTP_BODY" "$proj_id")" ]]; then
      _aq_handle_error "Entitlement for '${limit_name}' on project ${proj_id} remained present after DELETE."
      return $?
    fi
    echo "DELETED AGENT QUOTA: ${limit_name} (project=${proj_id}, entitlement=${ent_id})"
    return 0
  fi

  local ent_payload
  ent_payload="$(jq -n --arg pid "$proj_id" --argjson val "$cap_value" \
    '{subjectType:"system_default",subjectId:"",scopeType:"project",scopeId:$pid,value:$val}')"

  if [[ -z "$existing_ent" ]]; then
    _post_project_agent_quota "$limit_id" "$limit_name" "$proj_id" "$cap_value" "$ent_payload" || return $?
    _warn_if_system_quota_supersedes "$limit_name" "$cap_value" "$latest_ent_json"
    return 0
  fi

  local ent_id="" cur_val="" updated_at=""
  ent_id="$(jq -r '.id // empty' <<< "$existing_ent")"
  cur_val="$(jq -r 'if .value == null then "" else (.value | tostring) end' <<< "$existing_ent")"
  updated_at="$(jq -r '.updatedAt // .updated_at // ""' <<< "$existing_ent")"
  if [[ "$cur_val" == "$cap_value" ]]; then
    echo "SKIP agent quota: ${limit_name}=${cap_value} already reconciled (entitlement=${ent_id})."
    _warn_if_system_quota_supersedes "$limit_name" "$cap_value" "$latest_ent_json"
    return 0
  fi

  # Retry once on HTTP 412 or 428 optimistic concurrency conflicts after refreshing updatedAt (never send headerless PUT).
  local attempt if_match_hdr=""
  for attempt in 1 2; do
    if ! _valid_hub_id "$ent_id"; then
      _aq_handle_error "Hub returned unsafe entitlement id for '${limit_name}'."
      return $?
    fi
    if ! _valid_rfc3339 "$updated_at"; then
      _aq_handle_error "Hub omitted valid RFC3339 updatedAt for entitlement '${ent_id}' (${limit_name}). Refusing PUT without If-Match."
      return $?
    fi
    if_match_hdr="If-Match: \"${updated_at}\""
    if ! hub_api_request "PUT" "/api/v1/admin/entitlements/${ent_id}" "$ent_payload" "$if_match_hdr"; then
      _aq_handle_error "Transport error updating entitlement '${ent_id}' for '${limit_name}'."
      return $?
    fi
    if [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      echo "UPDATED AGENT QUOTA: ${limit_name}=${cap_value} (was ${cur_val}; project=${proj_id}, entitlement=${ent_id})"
      _warn_if_system_quota_supersedes "$limit_name" "$cap_value" "$latest_ent_json"
      return 0
    fi
    if [[ ( "$HUB_HTTP_STATUS" == "412" || "$HUB_HTTP_STATUS" == "428" ) && "$attempt" -eq 1 ]]; then
      echo "RETRY agent quota: HTTP ${HUB_HTTP_STATUS} precondition mismatch on entitlement ${ent_id}. Refreshing updatedAt." >&2
      if ! hub_api_request "GET" "/api/v1/admin/limits/${limit_id}/entitlements" || [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]] || ! _is_valid_entitlements_envelope "$HUB_HTTP_BODY"; then
        _aq_handle_error "Failed to refresh entitlements for '${limit_name}' (HTTP ${HUB_HTTP_STATUS:-0}, invalid status or JSON envelope)."
        return $?
      fi
      latest_ent_json="$HUB_HTTP_BODY"
      match_count="$(_count_project_entitlements "$latest_ent_json" "$proj_id")"
      if [[ "$match_count" -gt 1 ]]; then
        _aq_handle_error "Hub returned ${match_count} system_default project entitlements for '${limit_name}' on refresh. Refusing ambiguous write."
        return $?
      fi
      existing_ent="$(_extract_project_entitlement_json "$latest_ent_json" "$proj_id")"
      if [[ -z "$existing_ent" ]]; then
        _post_project_agent_quota "$limit_id" "$limit_name" "$proj_id" "$cap_value" "$ent_payload" || return $?
        _warn_if_system_quota_supersedes "$limit_name" "$cap_value" "$latest_ent_json"
        return 0
      fi
      ent_id="$(jq -r '.id // empty' <<< "$existing_ent")"
      cur_val="$(jq -r 'if .value == null then "" else (.value | tostring) end' <<< "$existing_ent")"
      updated_at="$(jq -r '.updatedAt // .updated_at // ""' <<< "$existing_ent")"
      if [[ "$cur_val" == "$cap_value" ]]; then
        echo "SKIP agent quota: ${limit_name}=${cap_value} converged concurrently (entitlement=${ent_id})."
        _warn_if_system_quota_supersedes "$limit_name" "$cap_value" "$latest_ent_json"
        return 0
      fi
      continue
    fi
    if [[ "$HUB_HTTP_STATUS" == "403" ]]; then
      _aq_handle_error "Hub returned HTTP 403 updating entitlement '${ent_id}' for '${limit_name}' (caller requires quota:update scope, INV-18)."
      return $?
    fi
    _aq_handle_error "PUT /api/v1/admin/entitlements/${ent_id} returned HTTP ${HUB_HTTP_STATUS}. Check Hub logs and retry."
    return $?
  done
}

reconcile_project_agent_quotas() {
  # Reconciles limits.max_agents_per_project and limits.max_never_suspend_agents_per_project onto one project UUID (ADR-026).
  # Omitted keys leave existing Hub entitlements untouched with zero API calls.
  local repo_cfg="$1" proj_id="${2:-}"
  AQ_FAILED="false"
  AQ_OVERRIDDEN="false"
  AQ_OVERRIDDEN_BY_SYSTEM="false"
  AQ_ANY_POSITIVE="false"
  AQ_ANY_ZERO="false"
  AQ_ANY_CLEAR="false"

  local cfg_env=""
  if ! cfg_env="$(load_cfg_env "$repo_cfg" "" "CFG_AQ_MAX_AGENTS_STATE,CFG_AQ_MAX_AGENTS_VALUE,CFG_AQ_MAX_NEVER_SUSPEND_STATE,CFG_AQ_MAX_NEVER_SUSPEND_VALUE")" || [[ -z "$cfg_env" ]]; then
    _aq_handle_error "Failed to extract project agent quota settings from parsed factory config." || {
      echo "AGENT QUOTAS: FAILED"
      return 1
    }
    echo "AGENT QUOTAS: NOT ENFORCED (override)"
    return 0
  fi
  local CFG_AQ_MAX_AGENTS_STATE="__unset__" CFG_AQ_MAX_AGENTS_VALUE=""
  local CFG_AQ_MAX_NEVER_SUSPEND_STATE="__unset__" CFG_AQ_MAX_NEVER_SUSPEND_VALUE=""
  eval "$cfg_env"
  if [[ ! "$CFG_AQ_MAX_AGENTS_STATE" =~ ^(omitted|clear|set)$ || ! "$CFG_AQ_MAX_NEVER_SUSPEND_STATE" =~ ^(omitted|clear|set)$ ]]; then
    _aq_handle_error "Parsed factory config omitted valid agent quota state fields." || {
      echo "AGENT QUOTAS: FAILED"
      return 1
    }
    echo "AGENT QUOTAS: NOT ENFORCED (override)"
    return 0
  fi

  if [[ "$CFG_AQ_MAX_AGENTS_STATE" == "omitted" && "$CFG_AQ_MAX_NEVER_SUSPEND_STATE" == "omitted" ]]; then
    echo "SKIP agent quotas: limits.max_agents_per_project and limits.max_never_suspend_agents_per_project omitted (existing entitlements untouched)."
    echo "AGENT QUOTAS: UNMANAGED"
    return 0
  fi

  if [[ -z "$proj_id" ]]; then
    _aq_handle_error "Hub project UUID unresolved; cannot reconcile declared project agent quotas." || {
      echo "AGENT QUOTAS: FAILED"
      return 1
    }
    echo "AGENT QUOTAS: NOT ENFORCED (override)"
    return 0
  fi
  validate_uuid_or_fail "$proj_id" "reconcile_project_agent_quotas" || return 1

  if ! has_hub_api_auth; then
    _aq_handle_error "SCION_HUB_TOKEN is unset; cannot reconcile declared project agent quotas (export SCION_HUB_TOKEN with quota:read/create/update/delete scopes, or pass --auth-mode iap-sa)." || {
      echo "AGENT QUOTAS: FAILED"
      return 1
    }
    echo "AGENT QUOTAS: NOT ENFORCED (override)"
    return 0
  fi

  local req_names=() max_polls=1 poll_rc=0
  [[ "$CFG_AQ_MAX_AGENTS_STATE" == "set" ]] && req_names+=("max_agents_per_project")
  [[ "$CFG_AQ_MAX_NEVER_SUSPEND_STATE" == "set" ]] && req_names+=("max_never_suspend_agents_per_project")
  if [[ "${#req_names[@]}" -gt 0 ]]; then
    max_polls=3
  fi
  _fetch_limits_matching_names "$max_polls" "${req_names[@]+"${req_names[@]}"}" || poll_rc=$?
  if [[ "$poll_rc" -eq 2 ]]; then
    _aq_handle_error "Transport error querying /api/v1/admin/limits; project agent quotas were not reconciled." || {
      echo "AGENT QUOTAS: FAILED"
      return 1
    }
    echo "AGENT QUOTAS: NOT ENFORCED (override)"
    return 0
  fi
  if [[ "$poll_rc" -eq 3 ]]; then
    if [[ "$HUB_HTTP_STATUS" == "403" ]]; then
      _aq_handle_error "Hub returned HTTP 403 on GET /api/v1/admin/limits (caller requires quota:read scope, INV-18). Project agent quotas were not reconciled." || {
        echo "AGENT QUOTAS: FAILED"
        return 1
      }
    elif [[ "$HUB_HTTP_STATUS" == "404" || "$HUB_HTTP_STATUS" == "501" ]]; then
      _aq_handle_error "Hub does not expose /api/v1/admin/limits (HTTP ${HUB_HTTP_STATUS}); upgrade Hub to Scion v0.5.0+." || {
        echo "AGENT QUOTAS: FAILED"
        return 1
      }
    else
      _aq_handle_error "GET /api/v1/admin/limits returned HTTP ${HUB_HTTP_STATUS}. Check Hub logs and retry." || {
        echo "AGENT QUOTAS: FAILED"
        return 1
      }
    fi
    echo "AGENT QUOTAS: NOT ENFORCED (override)"
    return 0
  fi
  if [[ "$poll_rc" -eq 4 ]]; then
    _aq_handle_error "GET /api/v1/admin/limits returned a malformed JSON envelope (expected array or items/limits array). Project agent quotas were not reconciled." || {
      echo "AGENT QUOTAS: FAILED"
      return 1
    }
    echo "AGENT QUOTAS: NOT ENFORCED (override)"
    return 0
  fi

  local limits_json="$HUB_HTTP_BODY"
  _reconcile_single_project_agent_quota "$proj_id" "max_agents_per_project" "$CFG_AQ_MAX_AGENTS_STATE" "$CFG_AQ_MAX_AGENTS_VALUE" "$limits_json" || true
  _reconcile_single_project_agent_quota "$proj_id" "max_never_suspend_agents_per_project" "$CFG_AQ_MAX_NEVER_SUSPEND_STATE" "$CFG_AQ_MAX_NEVER_SUSPEND_VALUE" "$limits_json" || true

  if [[ "$AQ_FAILED" == "true" ]]; then
    echo "AGENT QUOTAS: FAILED"
    return 1
  fi
  if [[ "$AQ_OVERRIDDEN" == "true" ]]; then
    echo "AGENT QUOTAS: NOT ENFORCED (override)"
  elif [[ "$AQ_OVERRIDDEN_BY_SYSTEM" == "true" ]]; then
    echo "AGENT QUOTAS: RECONCILED (OVERRIDDEN BY SYSTEM GRANT)"
  elif [[ "$AQ_ANY_POSITIVE" == "true" ]]; then
    echo "AGENT QUOTAS: ENFORCED"
  elif [[ "$AQ_ANY_ZERO" == "true" ]]; then
    echo "AGENT QUOTAS: UNLIMITED"
  elif [[ "$AQ_ANY_CLEAR" == "true" ]]; then
    echo "AGENT QUOTAS: CLEARED"
  else
    echo "AGENT QUOTAS: UNMANAGED"
  fi
  return 0
}
