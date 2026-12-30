#!/usr/bin/env bash
# Hub governance, Service Account registration, Kaizen scheduling, Coordinator launch, and Delta Watcher RBAC.
# Sourced by bootstrap-hub-project.sh.

print_delta_watcher_alignment() {
  # Prints copy-ready Stage 02 Delta Watcher variables synchronized with .factory/[<prefix>/]factory.yaml intake and coordinator_agent (UX-C2, #92).
  local repo_cfg="$1" pack_prefix="$2" proj_id="${3:-}" cfg_rel_override="${4:-}"
  local CFG_SLUG="" CFG_CONFIG_REL_PATH=".factory/factory.yaml" CFG_INTAKE_ENABLED="false" CFG_INTAKE_PROVIDER="github" CFG_INTAKE_CAP="4" CFG_INTAKE_REL="factory:ready" CFG_INTAKE_HOLD="factory:hold" CFG_INTAKE_SCOPE="" CFG_INTAKE_VETO_LABELS_JSON='["type:epic","owner:human","epic","type/epic","kind/epic"]' CFG_INTAKE_CRON="*/5 * * * *" CFG_INTAKE_TZ="America/Sao_Paulo" CFG_INTAKE_PAUSED="false" CFG_KZ_COORD="${pack_prefix}-coordinator"
  eval "$(load_cfg_env "$repo_cfg" "$pack_prefix" "CFG_SLUG,CFG_CONFIG_REL_PATH,CFG_INTAKE_ENABLED,CFG_INTAKE_PROVIDER,CFG_INTAKE_CAP,CFG_INTAKE_REL,CFG_INTAKE_HOLD,CFG_INTAKE_SCOPE,CFG_INTAKE_VETO_LABELS_JSON,CFG_INTAKE_CRON,CFG_INTAKE_TZ,CFG_INTAKE_PAUSED,CFG_KZ_COORD")"
  [[ "$CFG_INTAKE_ENABLED" == "true" ]] || return 0
  local cfg_rel="${cfg_rel_override:-$CFG_CONFIG_REL_PATH}"
  cfg_rel="${cfg_rel#./}"
  local map_key="${CFG_SLUG:-$pack_prefix}"
  map_key="$(printf '%s' "$map_key" | tr '[:upper:]_' '[:lower:]-' | tr -cd 'a-z0-9-' | sed 's/^-*//;s/-*$//')"
  [[ -n "$map_key" ]] || map_key="factory"
  local dw_proj="<HUB_PROJECT_ID>" dw_reg="<REGION>" dw_pfx="<NAME_PREFIX>"
  if [[ -n "${LANDING_ZONE_JSON:-}" && -f "$LANDING_ZONE_JSON" ]]; then
    local LZ_HUB_PROJECT_ID="" LZ_REGION="" LZ_NAME_PREFIX=""
    eval "$(load_lz_env "$LANDING_ZONE_JSON" "LZ_HUB_PROJECT_ID,LZ_REGION,LZ_NAME_PREFIX")"
    dw_proj="${LZ_HUB_PROJECT_ID:-<HUB_PROJECT_ID>}"
    dw_reg="${LZ_REGION:-<REGION>}"
    dw_pfx="${LZ_NAME_PREFIX:-<NAME_PREFIX>}"
  fi
  echo "=== NEXT STEP: Stage 02 External Delta Watcher Alignment (provider=${CFG_INTAKE_PROVIDER}) ==="
  if [[ "$CFG_INTAKE_PROVIDER" != "github" ]]; then
    echo "  NOTE: External Delta Watcher natively polls GitHub. For '${CFG_INTAKE_PROVIDER}', keep enable_delta_watcher = false and trigger runs manually via Hub UI/CLI."
    return 0
  fi
  echo "  # Singleton mode (1 watcher on this Hub):"
  echo "  enable_delta_watcher                = true"
  echo "  delta_watcher_coordinator_agent     = \"${CFG_KZ_COORD}\""
  if [[ -n "$proj_id" ]]; then echo "  delta_watcher_scion_project_id      = \"${proj_id}\""; fi
  echo "  delta_watcher_config_path           = \"${cfg_rel}\""
  echo "  delta_watcher_max_concurrent_issues = ${CFG_INTAKE_CAP}"
  echo "  delta_watcher_release_label         = \"${CFG_INTAKE_REL}\""
  echo "  delta_watcher_hold_label            = \"${CFG_INTAKE_HOLD}\""
  echo "  delta_watcher_veto_labels           = ${CFG_INTAKE_VETO_LABELS_JSON}"
  if [[ -n "$CFG_INTAKE_SCOPE" ]]; then echo "  delta_watcher_scope_label           = \"${CFG_INTAKE_SCOPE}\""; fi
  echo "  delta_watcher_cadence_cron          = \"${CFG_INTAKE_CRON}\""
  echo "  delta_watcher_time_zone             = \"${CFG_INTAKE_TZ}\""
  echo "  delta_watcher_paused                = ${CFG_INTAKE_PAUSED}"
  echo "  # Multi-project map mode (set enable_delta_watcher = false in Stage 02, keep enable_delta_watcher = true in Stage 01):"
  "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --format-hcl-map-hint \
    --pack-prefix "$pack_prefix" \
    --project-id "$proj_id" \
    --name-prefix "$dw_pfx" <<< "$repo_cfg"
  if [[ -n "$proj_id" ]]; then
    echo "  # Quick Day-0 env sync (singleton: ${dw_pfx}-delta-watcher, map mode: ${dw_pfx}-${map_key}-delta-watcher):"
    echo "  # gcloud run jobs update ${dw_pfx}-delta-watcher --project=${dw_proj} --region=${dw_reg} --update-env-vars=SCION_HUB_PROJECT_ID=${proj_id},DELTA_WATCHER_COORDINATOR_AGENT=${CFG_KZ_COORD}"
    echo "  # Map-mode cutover or owner-field change: pause the scheduler, drain running executions, run --migrate-owner via gcloud run jobs execute (see docs/UPGRADE_AND_MAINTENANCE.md §11.5), then resume."
    echo "  # Note (Q10-F7): cloud-init writes settings.yaml only at VM creation. For 2-pass or existing VMs, set server.auth.default_user_role='viewer' and allowed_emails (or pre-configure oidc_allowed_gcp_projects + oidc_allowed_sa_emails on Pass 1), restart scion-hub.service, and verify /healthz before the first tick (see docs/UPGRADE_AND_MAINTENANCE.md)."
  fi
}

_ensure_delta_watcher_viewer_role() {
  # Enforces hub-viewer system role on existing *.gserviceaccount.com Delta Watcher users so they cannot create projects (Q10-F7).
  # Returns 1 (fail-closed) when an active SA stays above viewer, lacks a valid role, or PATCH fails unrecoverably.
  local dw_sa="$1" dw_uid="$2" dw_role="$3" dw_status="$4"
  [[ -n "$dw_uid" && "$dw_sa" == *.gserviceaccount.com ]] || return 0
  if [[ "$dw_status" == "invited" ]]; then
    echo "NOTE: Delta Watcher user '${dw_sa}' is 'invited'. Scion assigns its role at first sign-in from server.auth.default_user_role (Stage 02 requires 'viewer' when enable_delta_watcher=true or delta_watchers is non-empty. On pre-existing Hubs, re-run Stage 03 apply after the first tick)."
    return 0
  fi
  if [[ "$dw_role" == "viewer" ]]; then
    echo "VERIFIED DELTA WATCHER SYSTEM ROLE: ${dw_sa} -> viewer (${dw_uid})"
    return 0
  fi
  if [[ "$dw_role" == "member" ]]; then
    HUB_HTTP_STATUS=""
    if hub_api_request "PATCH" "/api/v1/users/${dw_uid}" '{"role":"viewer"}' 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      echo "DEMOTED DELTA WATCHER SYSTEM ROLE: ${dw_sa} -> viewer (${dw_uid})"
      return 0
    fi
    if [[ "${HUB_HTTP_STATUS:-}" == "409" ]]; then
      local re_status="" re_role=""
      HUB_HTTP_STATUS=""
      if hub_api_request "GET" "/api/v1/users" 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
        re_status="$(jq -r --arg id "$dw_uid" 'if type == "object" then first((.users // .items // [])[]? | select(type == "object" and .id == $id) | (.status // "")) // "" else "" end' <<< "$HUB_HTTP_BODY" 2>/dev/null || true)"
        re_role="$(jq -r --arg id "$dw_uid" 'if type == "object" then first((.users // .items // [])[]? | select(type == "object" and .id == $id) | (.role // "")) // "" else "" end' <<< "$HUB_HTTP_BODY" 2>/dev/null || true)"
      fi
      if [[ "$re_status" == "invited" ]]; then
        echo "WARNING: Hub returned HTTP 409 for '${dw_sa}' and confirmed status='invited'. Ensure server.auth.default_user_role='viewer' or re-run Stage 03 apply after the first tick." >&2
        return 0
      fi
      if [[ "$re_role" == "viewer" ]]; then
        echo "VERIFIED DELTA WATCHER SYSTEM ROLE: ${dw_sa} -> viewer (${dw_uid})"
        return 0
      fi
      echo "ERROR: Hub rejected PATCH role='viewer' for '${dw_sa}' with HTTP 409 while status='${re_status:-unknown}' role='${re_role:-unknown}'." >&2
      return 1
    fi
    echo "ERROR: Failed to demote Delta Watcher user '${dw_sa}' from 'member' to 'viewer' (HTTP ${HUB_HTTP_STATUS:-err}). Refusing to leave member privileges active." >&2
    return 1
  fi
  echo "ERROR: Delta Watcher user '${dw_sa}' (${dw_uid}) has unexpected status='${dw_status:-unknown}' role='${dw_role:-missing}' (expected 'viewer'). Refusing to proceed silently." >&2
  return 1
}

ensure_delta_watcher_hub_rbac() {
  # Pre-registers the External Delta Watcher SA as a Hub user and grants a 2-permission project role
  # (agent.message and agent.read only) strictly when intake.enabled=true, revoking all stale bindings on opt-out (HC13-F7, P1-7, M5).
  local proj_id="$1" intake_enabled="${2:-false}"
  if [[ -z "$proj_id" || -z "$LANDING_ZONE_JSON" || ! -f "$LANDING_ZONE_JSON" ]] || ! has_hub_api_auth; then
    if [[ "$intake_enabled" != "true" && -n "$proj_id" ]]; then
      echo "NOTE: intake.enabled=false on project ${proj_id}. Pass --landing-zone and SCION_HUB_TOKEN if revoking any prior Delta Watcher RBAC bindings."
    fi
    return 0
  fi
  validate_uuid_or_fail "$proj_id" "ensure_delta_watcher_hub_rbac" || return 0
  local LZ_DELTA_WATCHER_SA_EMAIL=""
  eval "$(load_lz_env "$LANDING_ZONE_JSON" "LZ_DELTA_WATCHER_SA_EMAIL")"
  local dw_sa="$LZ_DELTA_WATCHER_SA_EMAIL"
  [[ -n "$dw_sa" ]] || return 0

  # Lookup existing user and role records without creating new Hub entries when intake is disabled (P1-7, M5).
  local dw_uid="" dw_role="" dw_status="" users_json="" roles_json="" role_id="" lookup_ok="true"
  if hub_api_request "GET" "/api/v1/users" 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    users_json="$HUB_HTTP_BODY"
  else
    lookup_ok="false"
  fi
  if [[ -n "$users_json" ]]; then
    dw_uid="$(jq -r --arg e "$dw_sa" '(.users // .items // [])[] | select(.email == $e) | .id' <<< "$users_json" | head -n 1 || true)"
    dw_role="$(jq -r --arg e "$dw_sa" '(.users // .items // [])[] | select(.email == $e) | (.role // "")' <<< "$users_json" | head -n 1 || true)"
    dw_status="$(jq -r --arg e "$dw_sa" '(.users // .items // [])[] | select(.email == $e) | (.status // "")' <<< "$users_json" | head -n 1 || true)"
  fi

  if [[ "$intake_enabled" != "true" ]]; then
    local revoke_failed="false"
    if [[ "$lookup_ok" != "true" ]]; then
      echo "WARNING: Could not query Hub /api/v1/users (HTTP ${HUB_HTTP_STATUS:-err}) to verify or revoke stale Delta Watcher RBAC bindings on project ${proj_id}." >&2
      return 0
    fi
    local demote_failed="false"
    if [[ -n "$dw_uid" ]]; then
      if hub_api_request "GET" "/api/v1/admin/roles" 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
        roles_json="$HUB_HTTP_BODY"
      else
        lookup_ok="false"
        echo "WARNING: Could not query Hub /api/v1/admin/roles (HTTP ${HUB_HTTP_STATUS:-err}) to verify stale Delta Watcher RBAC bindings on project ${proj_id}." >&2
      fi
      if [[ -n "$roles_json" ]]; then
        role_id="$(jq -r '(.roles // .items // [])[] | select(.name == "delta-watcher-messenger") | .id' <<< "$roles_json" | head -n 1 || true)"
      fi
      if [[ -n "$role_id" ]]; then
        local off_bindings="" off_bind_ids="" off_bind_id=""
        if hub_api_request "GET" "/api/v1/admin/role-bindings?principalType=user&principalId=${dw_uid}" 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
          off_bindings="$HUB_HTTP_BODY"
        else
          lookup_ok="false"
          echo "WARNING: Could not query Hub /api/v1/admin/role-bindings (HTTP ${HUB_HTTP_STATUS:-err}) to verify stale Delta Watcher RBAC bindings on project ${proj_id}." >&2
        fi
        if [[ -n "$off_bindings" ]]; then
          off_bind_ids="$(jq -r --arg rid "$role_id" --arg pid "$proj_id" \
            '(.bindings // .items // [])[] | select(.roleDefinitionId == $rid and .scopeType == "project" and .scopeId == $pid) | .id' \
            <<< "$off_bindings" || true)"
        fi
        while IFS= read -r off_bind_id; do
          [[ -n "$off_bind_id" ]] || continue
          if hub_api_request "DELETE" "/api/v1/admin/role-bindings/${off_bind_id}" 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^(2[0-9][0-9]|404)$ ]]; then
            echo "REVOKED STALE DELTA WATCHER RBAC: ${dw_sa} -> delta-watcher-messenger on project ${proj_id} (${off_bind_id})"
          else
            revoke_failed="true"
            echo "WARNING: Failed to revoke stale Delta Watcher RBAC binding '${off_bind_id}' on project ${proj_id} (HTTP ${HUB_HTTP_STATUS:-err})." >&2
          fi
        done <<< "$off_bind_ids"
      fi
      # Also demote the Hub-wide system role on Day-2 opt-out after revoking project bindings (Q10-F7, C-01).
      if ! _ensure_delta_watcher_viewer_role "$dw_sa" "$dw_uid" "$dw_role" "$dw_status"; then
        demote_failed="true"
      fi
    fi
    if [[ "$demote_failed" == "true" ]]; then
      return 1
    fi
    if [[ "$lookup_ok" == "true" && "$revoke_failed" == "false" ]]; then
      echo "SKIP DELTA WATCHER RBAC: intake.enabled=false (least privilege preserved for project ${proj_id})."
    fi
    return 0
  fi

  if [[ -z "$dw_uid" ]]; then
    local prov_json=""
    prov_json="$(scion hub users provision "$dw_sa" --display-name "External Delta Watcher" --json --hub "$HUB_URL" 2>/dev/null || true)"
    if [[ -n "$prov_json" ]]; then
      dw_uid="$(jq -r '.id // .user.id // empty' <<< "$prov_json" 2>/dev/null || true)"
      dw_role="$(jq -r '.role // .user.role // ""' <<< "$prov_json" 2>/dev/null || true)"
      dw_status="$(jq -r '.status // .user.status // ""' <<< "$prov_json" 2>/dev/null || true)"
    fi
  fi
  if [[ -z "$dw_uid" ]]; then
    echo "WARNING: Could not provision Delta Watcher user '${dw_sa}' on Hub. Skipping role binding." >&2
    return 0
  fi

  # Enforce hub-viewer system role fail-closed before binding delta-watcher-messenger (Q10-F7).
  _ensure_delta_watcher_viewer_role "$dw_sa" "$dw_uid" "$dw_role" "$dw_status" || return 1

  # Ensure the custom 2-permission project role exists (agent.message + agent.read only).
  if hub_api_request "GET" "/api/v1/admin/roles" 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    roles_json="$HUB_HTTP_BODY"
  fi
  if [[ -n "$roles_json" ]]; then
    role_id="$(jq -r '(.roles // .items // [])[] | select(.name == "delta-watcher-messenger") | .id' <<< "$roles_json" | head -n 1 || true)"
  fi
  if [[ -z "$role_id" ]]; then
    if hub_api_request "POST" "/api/v1/admin/roles" '{"name":"delta-watcher-messenger","description":"Least-privilege External Delta Watcher wake-only role","scopeType":"project","permissions":["agent.message","agent.read"]}' 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      role_id="$(jq -r '.id // .role.id // empty' <<< "$HUB_HTTP_BODY" || true)"
    fi
  fi
  if [[ -z "$role_id" ]]; then
    echo "WARNING: Hub /api/v1/admin/roles unavailable. Bind delta-watcher-messenger manually for '${dw_sa}'." >&2
    return 0
  fi

  # Bind delta-watcher-messenger strictly to this project UUID if not already present.
  local bindings_json="" existing_binding=""
  if hub_api_request "GET" "/api/v1/admin/role-bindings?principalType=user&principalId=${dw_uid}" 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    bindings_json="$HUB_HTTP_BODY"
  fi
  if [[ -n "$bindings_json" ]]; then
    existing_binding="$(jq -r --arg rid "$role_id" --arg pid "$proj_id" \
      '(.bindings // .items // [])[] | select(.roleDefinitionId == $rid and .scopeType == "project" and .scopeId == $pid) | .id' \
      <<< "$bindings_json" | head -n 1 || true)"
  fi
  if [[ -n "$existing_binding" ]]; then
    echo "EXISTING DELTA WATCHER RBAC: ${dw_sa} -> delta-watcher-messenger on project ${proj_id} (${existing_binding})"
    return 0
  fi
  local bind_payload
  bind_payload="$(jq -n --arg u "$dw_uid" --arg r "$role_id" --arg p "$proj_id" \
    '{principalType:"user",principalId:$u,roleDefinitionId:$r,scopeType:"project",scopeId:$p}')"
  if ! hub_api_request "POST" "/api/v1/admin/role-bindings" "$bind_payload"; then
    echo "WARNING: Transport error binding delta-watcher-messenger on project ${proj_id}." >&2
    return 0
  fi
  if [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    echo "WARNING: Binding delta-watcher-messenger returned HTTP ${HUB_HTTP_STATUS}." >&2
    return 0
  fi
  echo "BOUND DELTA WATCHER RBAC: ${dw_sa} -> delta-watcher-messenger (agent.message, agent.read) on project ${proj_id}"
}

warn_adk_ge_license_preflight() {
  # Checks Discovery Engine project licenseConfigs only when an ADK repository opts into Gemini Enterprise (ge_manifest.json).
  # Uses operator gcloud credentials via 0600 curl config (zero argv token exposure, L1).
  local pack_name="$1"
  [[ "$pack_name" == "adk" && -n "$LANDING_ZONE_JSON" && -f "$LANDING_ZONE_JSON" ]] || return 0
  if [[ -z "${TARGET_REPO:-}" || ! -f "${TARGET_REPO}/ge_manifest.json" ]]; then
    return 0
  fi
  command -v gcloud >/dev/null 2>&1 || return 0
  command -v curl >/dev/null 2>&1 || return 0
  local LZ_SANDBOX_PROJECT_ID="" LZ_SANDBOX_PROJECT_NUMBER="" token lc_json active_cnt auth_cfg
  eval "$(load_lz_env "$LANDING_ZONE_JSON" "LZ_SANDBOX_PROJECT_ID,LZ_SANDBOX_PROJECT_NUMBER")"
  local sbx_p="$LZ_SANDBOX_PROJECT_ID" sbx_num="$LZ_SANDBOX_PROJECT_NUMBER"
  [[ -n "$sbx_p" ]] || return 0
  token="$(gcloud auth print-access-token 2>/dev/null || true)"
  [[ -n "$token" ]] || return 0
  auth_cfg="$(mktemp)"
  chmod 0600 "$auth_cfg"
  printf 'header = "Authorization: Bearer %s"\n' "$token" > "$auth_cfg"
  lc_json="$(curl -sf --max-time 15 -K "$auth_cfg" -H "x-goog-user-project: ${sbx_p}" \
    "https://discoveryengine.googleapis.com/v1alpha/projects/${sbx_num:-$sbx_p}/locations/global/licenseConfigs" 2>/dev/null || true)"
  rm -f "$auth_cfg"
  [[ -n "$lc_json" ]] || return 0
  active_cnt="$(jq -r '[(.licenseConfigs // [])[] | select((.state // "") == "ACTIVE")] | length' <<< "$lc_json" 2>/dev/null || echo "")"
  if [[ "$active_cnt" == "0" ]]; then
    echo "WARNING: Sandbox project '${sbx_p}' (${sbx_num:-unknown}) has 0 ACTIVE Gemini Enterprise licenseConfigs." >&2
    echo "  Vertex AI Agent Engine deploys and ge_export.py export will succeed, but live GE App agents:create will return HTTP 400 (licensing, not IAM)." >&2
    echo "  Distribute an active billingAccountLicenseConfig to the Sandbox project before expecting live GE App registration." >&2
  fi
  return 0
}

print_github_ci_variables() {
  # Prints copy-ready GitHub Actions variable commands matching the pack's Verdict Gate workflow (HC-10 F5, L5).
  # Skips printing WIF/Sandbox variables when git_flow.ci_gate resolved to l1-only or none and no verdict-gate file exists.
  # Keeps WIF/Sandbox variables and emits an explicit INV-07 wiring warning for brownfield gecx/adk (R2-M2).
  local pack_name="$1" resolved_ci_gate="${2:-verdict-gate}"
  [[ -n "$LANDING_ZONE_JSON" && -f "$LANDING_ZONE_JSON" ]] || return 0
  if [[ "$resolved_ci_gate" == "l1-only" || "$resolved_ci_gate" == "none" ]]; then
    if [[ -z "${TARGET_REPO:-}" || ! -f "${TARGET_REPO}/.github/workflows/${pack_name}-verdict-gate.yml" ]]; then
      echo "=== NEXT STEP: GitHub Actions CI (${pack_name}, ci_gate=${resolved_ci_gate}) ==="
      echo "  No GitHub Actions WIF or Sandbox repository variables required for ci_gate=${resolved_ci_gate}."
      return 0
    fi
  fi
  local LZ_GITHUB_WIF_PROVIDER_NAME="" LZ_SANDBOX_PROJECT_ID="" LZ_SANDBOX_PROJECT_NUMBER="" LZ_SANDBOX_DEPLOYER_SA_EMAIL="" LZ_SANDBOX_EVALUATOR_SA_EMAIL="" LZ_SANDBOX_JANITOR_SA_EMAIL="" KIT_PACK_RUNTIME_IMAGE="" var_prefix=""
  eval "$(load_lz_env "$LANDING_ZONE_JSON" "LZ_GITHUB_WIF_PROVIDER_NAME,LZ_SANDBOX_PROJECT_ID,LZ_SANDBOX_PROJECT_NUMBER,LZ_SANDBOX_DEPLOYER_SA_EMAIL,LZ_SANDBOX_EVALUATOR_SA_EMAIL,LZ_SANDBOX_JANITOR_SA_EMAIL")"
  eval "$(load_manifest_env "$KIT_DIR/manifest.json" "KIT_PACK_RUNTIME_IMAGE")"
  case "$pack_name" in
    adk) var_prefix="ADK" ;;
    gecx) var_prefix="GECX" ;;
    generic) var_prefix="GENERIC" ;;
    *) return 0 ;;
  esac
  echo "=== NEXT STEP: GitHub Actions Verdict Gate Repository Variables (${pack_name}) ==="
  if [[ "$resolved_ci_gate" == "verdict-gate-manual" ]]; then
    echo "WARNING: INV-07 Verdict Gate is NOT active yet on this brownfield '${pack_name}' repository." >&2
    echo "  Copy packs/${pack_name}/repo-scaffold/.github/workflows/${pack_name}-verdict-gate.yml into .github/workflows/ or set git_flow.ci_gate: verdict-gate and re-run emit." >&2
  fi
  if [[ -n "$LZ_SANDBOX_PROJECT_ID" ]]; then echo "  gh variable set ${var_prefix}_SANDBOX_PROJECT_ID --body \"${LZ_SANDBOX_PROJECT_ID}\""; fi
  if [[ -n "$LZ_SANDBOX_PROJECT_NUMBER" ]]; then echo "  gh variable set ${var_prefix}_SANDBOX_PROJECT_NUMBER --body \"${LZ_SANDBOX_PROJECT_NUMBER}\""; fi
  if [[ "$pack_name" == "gecx" && -n "$LZ_SANDBOX_DEPLOYER_SA_EMAIL" ]]; then echo "  gh variable set GECX_DEPLOYER_SA_EMAIL --body \"${LZ_SANDBOX_DEPLOYER_SA_EMAIL}\""; fi
  if [[ -n "$LZ_SANDBOX_EVALUATOR_SA_EMAIL" ]]; then echo "  gh variable set ${var_prefix}_EVALUATOR_SA_EMAIL --body \"${LZ_SANDBOX_EVALUATOR_SA_EMAIL}\""; fi
  if [[ -n "$LZ_SANDBOX_JANITOR_SA_EMAIL" ]]; then echo "  gh variable set ${var_prefix}_JANITOR_SA_EMAIL --body \"${LZ_SANDBOX_JANITOR_SA_EMAIL}\""; fi
  if [[ -n "$KIT_PACK_RUNTIME_IMAGE" ]]; then echo "  gh variable set ${var_prefix}_RUNTIME_IMAGE_DIGEST --body \"${KIT_PACK_RUNTIME_IMAGE}\""; fi
  if [[ -n "$LZ_GITHUB_WIF_PROVIDER_NAME" ]]; then echo "  gh variable set GCP_WIF_PROVIDER --body \"${LZ_GITHUB_WIF_PROVIDER_NAME}\""; fi
  return 0
}

register_and_verify_sa() {
  local sa_email="$1" project_id="$2" label="$3"
  local sa_list_json existing_id sa_id
  local sa_proj_flags=("${PROJ_FLAGS[@]}")
  # Omit --project on `scion service-accounts` when SCION_HUB_PROJECT_ID is exported (HC-02 F5).
  if [[ -n "${SCION_HUB_PROJECT_ID:-}" ]]; then
    sa_proj_flags=()
  fi
  sa_list_json="$(scion --format json service-accounts list "${sa_proj_flags[@]}" --hub "$HUB_URL")"
  existing_id="$(jq -r --arg email "$sa_email" '((if type == "array" then . else (.serviceAccounts // .items // []) end)[] | select(.email == $email) | .id) // empty' <<< "$sa_list_json" | head -n 1)"
  if [[ -n "$existing_id" ]]; then
    sa_id="$existing_id"
    echo "EXISTING SA: $label ($sa_email -> $sa_id)"
  else
    sa_id="$(scion service-accounts add "$sa_email" --gcp-project "$project_id" --name "$label" "${sa_proj_flags[@]}" --hub "$HUB_URL" --format json | jq -re '.id')"
  fi
  scion service-accounts verify "$sa_id" "${sa_proj_flags[@]}" --hub "$HUB_URL" --format json | jq -e '.verified == true' >/dev/null
  echo "VERIFIED SA: $label ($sa_email)"
}

ensure_kaizen_schedule() {
  local pack_prefix="$1" kz_enabled="$2" kz_cron="$3" kz_tz="$4" kz_coord="$5" existing_hub="${6:-false}" mono_enabled="${7:-false}"
  local sched_name="daily-kaizen"
  # Scope schedule name per coordinator in monorepo or shared-Hub factories so sibling schedules never clobber each other (H3).
  if [[ ( "$mono_enabled" == "true" || "$existing_hub" == "true" ) && -n "$kz_coord" && "$kz_coord" != "coordinator" && "$kz_coord" != "${pack_prefix}-coordinator" ]]; then
    sched_name="daily-kaizen-${kz_coord}"
  fi
  # Shared type-safe jq helpers handling Scion v0.4.0 JSON-string payload, object payload, and legacy top-level fields (N2).
  local jq_sched_helpers='
    def sched_items:
      if type == "array" then .
      elif (.schedules | type) == "object" then (.schedules.schedules // [])
      elif (.schedules | type) == "array" then .schedules
      else (.items // [])
      end;
    def parsed_payload:
      if (.payload | type) == "object" then .payload
      elif (.payload | type) == "string" then (try (.payload | fromjson | if type == "object" then . else {} end) catch {})
      else {}
      end;
    def sched_agent($fallback):
      (.agent // .agentName // .targetAgent // (parsed_payload | .agentName // .agent // .targetAgent) // $fallback);
    def sched_message:
      (.message // (parsed_payload | .message) // "");
  '
  if [[ "$kz_enabled" != "true" ]]; then
    # Fail closed if schedule list or deletion fails on Day-2 opt-out so the Coordinator never keeps waking silently (B-14, M-4).
    local off_json="" off_stale_ids="" off_id="" off_rc=0
    off_json="$(scion --format json schedule list --show recurring "${PROJ_FLAGS[@]}" --hub "$HUB_URL" 2>/dev/null)" || off_rc=$?
    if [[ "$off_rc" -ne 0 ]]; then
      echo "ERROR: Failed to list recurring schedules during kaizen.enabled=false opt-out (rc=${off_rc}). Refusing to report Kaizen disabled while a stale schedule may still be active (B-14)." >&2
      return 1
    fi
    off_stale_ids="$(jq -r --arg sn "$sched_name" --arg coord "$kz_coord" "${jq_sched_helpers}"'(sched_items[] | select((.name == $sn or ($sn == "daily-kaizen" and .name == "weekly-kaizen")) and (sched_agent($coord) == $coord)) | .id) // empty' <<< "$off_json" 2>/dev/null || true)"
    while IFS= read -r off_id; do
      [[ -n "$off_id" ]] || continue
      if scion schedule delete "$off_id" "${PROJ_FLAGS[@]}" --hub "$HUB_URL" >/dev/null 2>&1; then
        echo "DELETED STALE KAIZEN SCHEDULE: ${sched_name} (${off_id})"
      else
        echo "ERROR: Failed to delete stale Kaizen schedule '${sched_name}' (${off_id}) during kaizen.enabled=false opt-out (B-14)." >&2
        return 1
      fi
    done <<< "$off_stale_ids"
    echo "KAIZEN SCHEDULE: explicitly disabled via factory config (kaizen.enabled=false)."
    return 0
  fi
  local sched_json existing_match stale_ids kz_sa_hint="worker SA" kz_msg=""
  # Keep runtime history and durable state inside the Coordinator's private $HOME scoped by coordinator slug (N1, N4).
  kz_msg="Run daily closed-loop Kaizen cycle: run git fetch --quiet origin (read-only) then python3 /opt/gcp-fde/kaizen_collect.py --repo . --standing-ref origin/HEAD --history-dir \"\$HOME/.local/state/gcp-fde/kaizen/${kz_coord}/snapshots\" --out /scion-volumes/scratchpad/kaizen-snapshot.json --exit-if-idle. If exit code is 3 (KAIZEN IDLE), log the quiet skip and stop without spawning ${pack_prefix}-kaizen-analyst. If exit code is 4 (retryable state conflict), retry the collector once then stop if it does not exit 0. If exit code is any other non-zero value, stop without spawning ${pack_prefix}-kaizen-analyst or reading --out. Only when exit code is 0, verify the exact per-run <snapshot_path> and sha256 printed by KAIZEN SNAPSHOT READY: <snapshot_path> (sha256=<hex>[, run_id=<run_id>]), run python3 /opt/gcp-fde/pr_unit_economics.py --snapshot <snapshot_path> --repo . --post-pr-comments || true, then spawn ${pack_prefix}-kaizen-analyst (--role baseline, ${kz_sa_hint}) reading <snapshot_path>, publish report and Artifact, then retire it. After ${pack_prefix}-kaizen-analyst completes successfully, if KAIZEN SNAPSHOT READY printed run_id=<run_id>, run python3 /opt/gcp-fde/kaizen_collect.py --history-dir \"\$HOME/.local/state/gcp-fde/kaizen/${kz_coord}/snapshots\" --ack-feedback --run-id <run_id> (skip on failure so unreviewed directives retry)."
  sched_json="$(scion --format json schedule list --show recurring "${PROJ_FLAGS[@]}" --hub "$HUB_URL")"
  # Reconcile idempotently matching schedule name, target coordinator agent, cron, tz, message body, AND active status (H3, HC15-F4, ISSUE-58, N2).
  existing_match="$(jq -r --arg sn "$sched_name" --arg coord "$kz_coord" --arg c "$kz_cron" --arg tz "$kz_tz" --arg msg "$kz_msg" "${jq_sched_helpers}"'(sched_items[] | select(.name == $sn and (sched_agent($coord) == $coord) and ((.cronExpr // $c) == $c) and ((.timeZone // $tz) == $tz) and (sched_message == $msg) and ((.status // "active") == "active")) | .id) // empty' <<< "$sched_json" 2>/dev/null | head -n 1 || true)"
  if [[ -n "$existing_match" ]]; then
    echo "SKIP schedule: ${sched_name} ($existing_match) already registered (${kz_cron} ${kz_tz} -> ${kz_coord})."
    return 0
  fi
  stale_ids="$(jq -r --arg sn "$sched_name" --arg coord "$kz_coord" "${jq_sched_helpers}"'(sched_items[] | select((.name == $sn or ($sn == "daily-kaizen" and .name == "weekly-kaizen")) and (sched_agent($coord) == $coord)) | .id) // empty' <<< "$sched_json" 2>/dev/null || true)"
  while IFS= read -r stale_id; do
    [[ -n "$stale_id" ]] || continue
    if ! scion schedule delete "$stale_id" "${PROJ_FLAGS[@]}" --hub "$HUB_URL" >/dev/null 2>&1; then
      echo "ERROR: Failed to delete stale Kaizen schedule '${sched_name}' (${stale_id}) before recreation (B-14)." >&2
      return 1
    fi
  done <<< "$stale_ids"
  local sched_cmd=(
    schedule create-recurring
    --name "$sched_name"
    --cron "$kz_cron"
    --time-zone "$kz_tz"
    --type message
    --agent "$kz_coord"
    --wake
    --message "$kz_msg"
    ${PROJ_FLAGS[@]+"${PROJ_FLAGS[@]}"}
    --hub "$HUB_URL"
  )
  # Scion v0.4.0 returns HTTP 404 if --agent does not exist on the Hub.
  # When coordinator start was skipped and the agent does not exist yet, print the ready schedule command instead of failing (HC16-F4).
  if [[ "${COORDINATOR_START_SKIPPED:-false}" == "true" ]]; then
    local agents_json coord_exists=""
    agents_json="$(scion --format json list ${PROJ_FLAGS[@]+"${PROJ_FLAGS[@]}"} --hub "$HUB_URL" 2>/dev/null || echo '[]')"
    coord_exists="$(jq -r --arg n "$kz_coord" '((if type == "array" then . else (.agents // .items // []) end)[] | select(.name == $n or .slug == $n) | .name // .slug) // empty' <<< "$agents_json" 2>/dev/null | head -n 1 || true)"
    if [[ -z "$coord_exists" ]]; then
      echo "SKIP schedule: ${sched_name} deferred because coordinator '${kz_coord}' does not exist yet (--no-start-coordinator). After starting ${kz_coord}, re-run apply or execute:"
      print_canonical_scion_cmd "${sched_cmd[@]}"
      return 0
    fi
  fi
  scion "${sched_cmd[@]}"
  echo "SCHEDULED KAIZEN: ${sched_name} (${kz_cron} ${kz_tz} -> ${kz_coord} --wake)"
}

print_canonical_scion_cmd() {
  # Prints a copy-pasteable `scion` command substituting the canonical Hub URL (ADV-L7).
  local arg canonical="${CANONICAL_HUB_URL:-$HUB_URL}"
  printf '  scion'
  for arg in "$@"; do
    if [[ "$arg" == "$HUB_URL" ]]; then
      printf ' %q' "$canonical"
    else
      printf ' %q' "$arg"
    fi
  done
  printf '\n'
}

ensure_coordinator_started() {
  COORDINATOR_START_SKIPPED="false"
  local pack_prefix="$1" default_harness="$2" repo_cfg="$3" worker_sa="$4" hc_prefix="${5:-$1}"
  local CFG_KZ_COORD="" CFG_COORD_HARNESS="" CFG_COORD_MODEL="" CFG_COORD_THINKING="" CFG_DISABLED_ROLES_JSON="[]" CFG_BRIEF_REL=".factory/coordinator-bootstrap-brief.md" CFG_CONFIG_REL_PATH=".factory/factory.yaml" CFG_DF_REL=""
  eval "$(load_cfg_env "$repo_cfg" "$pack_prefix" "CFG_KZ_COORD,CFG_COORD_HARNESS,CFG_COORD_MODEL,CFG_COORD_THINKING,CFG_DISABLED_ROLES_JSON,CFG_BRIEF_REL,CFG_CONFIG_REL_PATH,CFG_DF_REL")"
  local coord_name="$CFG_KZ_COORD"
  local coord_tpl="${pack_prefix}-coordinator"
  local coord_harness="${hc_prefix}-${CFG_COORD_HARNESS:-$default_harness}"
  local coord_model="$CFG_COORD_MODEL"
  local coord_thinking="$CFG_COORD_THINKING"
  local coord_disabled
  coord_disabled="$(jq -r --arg full "$coord_tpl" 'index("coordinator") != null or index($full) != null' <<< "$CFG_DISABLED_ROLES_JSON")"
  local brief_rel="$CFG_BRIEF_REL" cfg_rel="$CFG_CONFIG_REL_PATH"

  if [[ "$coord_disabled" == "true" ]]; then
    echo "SKIP coordinator start: coordinator role is disabled in roster.disabled_roles."
    return 0
  fi

  # Defense in depth (P1-11): refuse starting the Coordinator on the pack base image when toolchain.dockerfile is declared.
  local KIT_PACK_AGY_IMAGE=""
  eval "$(load_manifest_env "$KIT_DIR/manifest.json" "KIT_PACK_AGY_IMAGE")"
  if [[ -n "$CFG_DF_REL" && "$coord_harness" == *"-antigravity-vertex" ]]; then
    if ! is_valid_custom_antigravity_image "$HARNESS_IMAGE_ANTIGRAVITY" "$KIT_PACK_AGY_IMAGE"; then
      echo "APPLY FAILED: Refusing to start coordinator '${coord_name}' on pack base image when toolchain.dockerfile ('${CFG_DF_REL}') is declared (P1-11)." >&2
      exit 1
    fi
  fi

  # Never pass -w <monorepo.subdir> on coordinator start (C1): keep full repo mounted so
  # .factory/ and AGENTS.md stay readable, and rely on coordinator-bootstrap-brief.md for subdir scope.
  local start_args=(start "$coord_name" -t "$coord_tpl" --role full --harness-config "$coord_harness")
  if [[ -n "$coord_model" ]]; then
    start_args+=(--model "$coord_model")
  fi
  if [[ -n "$coord_thinking" ]]; then
    start_args+=(--thinking-level "$coord_thinking")
  fi
  if [[ -n "$worker_sa" ]]; then
    start_args+=(--service-account "$worker_sa")
  fi
  local has_brief="false"
  if [[ -n "$TARGET_REPO" && -f "$TARGET_REPO/$brief_rel" ]]; then
    has_brief="true"
    start_args+=(--task-file "$TARGET_REPO/$brief_rel")
  else
    start_args+=("Read ${cfg_rel} and AGENTS.md. Post a concise standby readiness summary in Scion Chat and run sciontool status blocked until the Product Owner approves execution.")
  fi
  start_args+=(--wait-timeout 2m --non-interactive ${PROJ_FLAGS[@]+"${PROJ_FLAGS[@]}"} --hub "$HUB_URL")
  # Append --never-suspend before any deferred print so copy-paste commands protect the Coordinator too (TB-F6).
  if scion_supports_never_suspend; then
    start_args+=(--never-suspend)
  fi

  # Auto-start only on v0.6.0+ repos with a standby brief (or explicit --start-coordinator),
  # preventing unexpected agent spawns when re-applying legacy v0.5.0 repos (H3).
  if [[ "$START_COORDINATOR" == "false" || -z "$TARGET_REPO" || ( "$START_COORDINATOR" == "auto" && "$has_brief" != "true" ) ]]; then
    COORDINATOR_START_SKIPPED="true"
    echo "COORDINATOR START SKIPPED (opt-out, no --repo, or legacy repo without .factory/coordinator-bootstrap-brief.md). Ready command:"
    print_canonical_scion_cmd "${start_args[@]}"
    return 0
  fi

  # Fail-closed idempotency check (H2): never spawn a duplicate if scion list fails or returns non-JSON.
  local list_json list_rc=0 existing_coord
  list_json="$(scion --format json list ${PROJ_FLAGS[@]+"${PROJ_FLAGS[@]}"} --hub "$HUB_URL" 2>/dev/null)" || list_rc=$?
  if [[ "$list_rc" -ne 0 ]] || ! jq -e 'type == "array" or type == "object"' <<< "$list_json" >/dev/null 2>&1; then
    echo "WARNING: scion list failed or returned non-JSON (rc=${list_rc}). Skipping automatic coordinator start to prevent duplicate spawns. Run manually:" >&2
    print_canonical_scion_cmd "${start_args[@]}" >&2
    return 0
  fi

  existing_coord="$(jq -r \
    --arg n "$coord_name" \
    --arg pid "${SCION_HUB_PROJECT_ID:-}" \
    --arg pslug "${PROJECT_SLUG:-}" \
    '((if type == "array" then . else (.agents // .items // []) end)[]
      | select((.name == $n or .slug == $n)
        and (
          ($pid == "" and $pslug == "")
          or ((.projectId // .project_id // .projectSlug // .project_slug // .project // "") == "")
          or ($pid != "" and (.projectId // .project_id // .project // "") == $pid)
          or ($pslug != "" and (.projectSlug // .project_slug // .project // "") == $pslug)
        ))
      | .name // .slug) // empty' <<< "$list_json" | head -n 1 || true)"
  if [[ -n "$existing_coord" ]]; then
    local existing_status
    existing_status="$(jq -r \
      --arg n "$coord_name" \
      --arg pid "${SCION_HUB_PROJECT_ID:-}" \
      --arg pslug "${PROJECT_SLUG:-}" \
      '((if type == "array" then . else (.agents // .items // []) end)[]
        | select((.name == $n or .slug == $n)
          and (
            ($pid == "" and $pslug == "")
            or ((.projectId // .project_id // .projectSlug // .project_slug // .project // "") == "")
            or ($pid != "" and (.projectId // .project_id // .project // "") == $pid)
            or ($pslug != "" and (.projectSlug // .project_slug // .project // "") == $pslug)
          ))
        | (.phase // .status // .state // "")) // empty' <<< "$list_json" | head -n 1 | tr '[:upper:]' '[:lower:]' || true)"
    if [[ "${PROJECT_LIMIT_CLAMPS_CLEARED:-false}" == "true" ]]; then
      local reinc_proj_flag=""
      if [[ -n "${SCION_HUB_PROJECT_ID:-${PROJECT_SLUG:-}}" ]]; then
        reinc_proj_flag=" --project ${SCION_HUB_PROJECT_ID:-$PROJECT_SLUG}"
      fi
      echo "EXISTING COORDINATOR (${existing_status:-active}): ${coord_name} — legacy project defaultMax* clamps were cleared. Resuming preserves the old creation-time InlineConfig clamp (ADR-019, R3-M1)."
      echo "  Preview re-resolved config: scion reincarnate ${coord_name} --dry-run${reinc_proj_flag} --hub \"${CANONICAL_HUB_URL:-$HUB_URL}\""
      echo "  Migrate Coordinator:        scion reincarnate ${coord_name}${reinc_proj_flag} --hub \"${CANONICAL_HUB_URL:-$HUB_URL}\""
      echo "  Also reincarnate any pre-existing eng-manager or worker agents created under the old clamp."
    elif [[ "$existing_status" == "stopped" || "$existing_status" == "suspended" ]]; then
      echo "EXISTING COORDINATOR (${existing_status}): ${coord_name} -> revive via 'scion resume ${coord_name} --hub \"${CANONICAL_HUB_URL:-$HUB_URL}\"' (Scion v0.4 returns 409 on start)."
    else
      echo "SKIP coordinator start: ${coord_name} already exists on Hub."
    fi
    return 0
  fi

  if [[ "${GITHUB_TOKEN_MISSING_WARNING:-false}" == "true" ]]; then
    echo "WARNING: Starting Coordinator '${coord_name}' without an active GitHub App or project GITHUB_TOKEN (injection-mode=always)." >&2
    echo "  Private repository clones will fail until you configure Scion GitHub App or project secret GITHUB_TOKEN (or re-run with --no-start-coordinator first)." >&2
  fi

  scion "${start_args[@]}"
  echo "COORDINATOR STARTED (standby mode): ${coord_name} (template=${coord_tpl}, harness=${coord_harness})"
}

apply_hub_global_governance() {
  # Applies Hub-wide IAM policy, limits, lifecycle experiments, broker governance, and GCP telemetry (Phase A 1x).
  local max_dur="$1" max_turns="$2" max_calls="$3" auto_susp="$4"
  # Note: default_agent_role is read-only through the Scion v0.4 server-config API
  # (dbUnwrittenLayer1Paths) and is enforced per template and via Stage 02 settings.yaml.
  # Resolve gcp_iam_deny_unknown_policy from Stage 02 output or explicit env without silently
  # downgrading an active fail-closed Hub posture to fail-open (B-1, HC-01 F17b).
  local s02_deny_policy="" s02_hub_admin="" env_deny_policy="${GCP_IAM_DENY_UNKNOWN_POLICY:-}" resolved_deny_policy="" current_hub_policy=""
  if [[ -n "${STAGE02_OUTPUTS_JSON:-}" ]]; then
    if [[ ! -f "$STAGE02_OUTPUTS_JSON" ]]; then
      echo "ERROR: --stage02-outputs file not found: ${STAGE02_OUTPUTS_JSON}" >&2
      return 1
    fi
    local S02_GCP_IAM_DENY_UNKNOWN_POLICY="" S02_HUB_ADMIN_SA_EMAIL=""
    eval "$(load_s02_env "$STAGE02_OUTPUTS_JSON" "S02_GCP_IAM_DENY_UNKNOWN_POLICY,S02_HUB_ADMIN_SA_EMAIL")"
    s02_deny_policy="$S02_GCP_IAM_DENY_UNKNOWN_POLICY"
    s02_hub_admin="$S02_HUB_ADMIN_SA_EMAIL"
  fi
  if [[ -n "$s02_deny_policy" && -n "$env_deny_policy" && "$s02_deny_policy" != "$env_deny_policy" ]]; then
    echo "ERROR: Conflicting gcp_iam_deny_unknown_policy: Stage 02 outputs declare '${s02_deny_policy}' while GCP_IAM_DENY_UNKNOWN_POLICY='${env_deny_policy}' (B-1 fail-closed)." >&2
    return 1
  fi
  resolved_deny_policy="${s02_deny_policy:-$env_deny_policy}"
  local deny_get_rc=0 skip_deny_set="false"
  if [[ -z "$resolved_deny_policy" ]]; then
    current_hub_policy="$(scion hub settings get server.hub.gcp_iam_deny_unknown_policy --hub "$HUB_URL" 2>/dev/null | tr -d '"\r\n ')" || deny_get_rc=$?
    if [[ "$deny_get_rc" -ne 0 || -z "$current_hub_policy" ]]; then
      echo "WARNING: Could not read server.hub.gcp_iam_deny_unknown_policy from ${CANONICAL_HUB_URL:-$HUB_URL} (rc=${deny_get_rc}). Skipping update fail-closed to preserve active Hub posture (B-13)." >&2
      skip_deny_set="true"
    elif [[ "$current_hub_policy" == "fail-closed" || "$current_hub_policy" == *"fail-closed"* ]]; then
      resolved_deny_policy="fail-closed"
    elif [[ "$current_hub_policy" == "fail-open" || "$current_hub_policy" == *"fail-open"* ]]; then
      resolved_deny_policy="fail-open"
    else
      echo "WARNING: Unrecognized server.hub.gcp_iam_deny_unknown_policy response '${current_hub_policy}'. Skipping update fail-closed (B-13)." >&2
      skip_deny_set="true"
    fi
  fi
  if [[ "$skip_deny_set" != "true" && "$resolved_deny_policy" != "fail-open" && "$resolved_deny_policy" != "fail-closed" ]]; then
    echo "ERROR: Invalid gcp_iam_deny_unknown_policy '${resolved_deny_policy}'. Expected fail-open or fail-closed." >&2
    return 1
  fi
  scion hub settings set server.hub.gcp_iam_check_mode enforce --hub "$HUB_URL"
  if [[ "$skip_deny_set" != "true" ]]; then
    scion hub settings set server.hub.gcp_iam_deny_unknown_policy "$resolved_deny_policy" --hub "$HUB_URL"
  fi
  scion hub settings set default_gcp_identity_mode block --hub "$HUB_URL"
  scion hub settings set default_max_duration "$max_dur" --hub "$HUB_URL"
  scion hub settings set default_max_turns "$max_turns" --hub "$HUB_URL"
  scion hub settings set default_max_model_calls "$max_calls" --hub "$HUB_URL"
  scion hub settings set server.hub.auto_suspend_idle "$auto_susp" --hub "$HUB_URL"
  # Retain soft-deleted agent metadata for 7d so `scion list --deleted` preserves work_item labels (ADR-023, Q02-F2).
  scion hub settings set server.hub.soft_delete_retention "${SOFT_DELETE_RETENTION:-168h}" --hub "$HUB_URL" \
    || echo "WARNING: Could not set server.hub.soft_delete_retention on ${CANONICAL_HUB_URL:-$HUB_URL}." >&2
  if [[ "$auto_susp" == "true" ]]; then
    scion hub experiments enable lifecycle.idle_suspend --hub "$HUB_URL"
  fi
  scion hub experiments enable lifecycle.never_suspend --hub "$HUB_URL" \
    || echo "WARNING: Could not enable lifecycle.never_suspend on ${CANONICAL_HUB_URL:-$HUB_URL}." >&2
  # Require web.decisions fail-closed (hub.artifacts graduated in Scion v0.5.0, ADV-M19).
  scion hub experiments enable web.decisions --hub "$HUB_URL"
  # Keep hub.artifact_archive idempotently enabled (web.artifact_review_editor graduated in Scion v0.5.0).
  scion hub experiments enable hub.artifact_archive --hub "$HUB_URL" \
    || echo "WARNING: Optional experiment hub.artifact_archive unavailable on ${CANONICAL_HUB_URL:-$HUB_URL}." >&2
  # Enable Scion native Tokenomics & agent_policy run controls when supported by Hub (ADR-021, v0.4.0+).
  for _fin_exp in tokenomics.usage_ledger tokenomics.token_budgets agent_policy.limit_ceilings agent_policy.duration_backstop; do
    if scion hub experiments enable "$_fin_exp" --hub "$HUB_URL" >/dev/null 2>&1; then
      echo "ENABLED NATIVE FINOPS EXPERIMENT: ${_fin_exp}"
    else
      echo "NOTE: Native FinOps experiment ${_fin_exp} not available on this Hub version." >&2
    fi
  done
  scion hub experiments list --format json --hub "$HUB_URL" >/dev/null 2>&1 || true
  scion hub experiments enable hub.admin_managed_brokers --hub "$HUB_URL" \
    || echo "WARNING: Could not enable hub.admin_managed_brokers on ${CANONICAL_HUB_URL:-$HUB_URL}." >&2
  if [[ "${ENFORCE_ADMIN_MANAGED_BROKERS:-false}" == "true" ]]; then
    scion hub settings set broker_policy.admin_managed_only true --hub "$HUB_URL"
  fi
  # Reconcile server.hub.admin_emails for Day-2 IAP upgrades and enable_iap_proxy true -> false downgrades (ADV-M2, ADV-R1).
  local LZ_HUB_ADMIN_SA_EMAIL="" LZ_HUB_PROJECT_ID=""
  if [[ -n "${LANDING_ZONE_JSON:-}" && -f "$LANDING_ZONE_JSON" ]]; then
    eval "$(load_lz_env "$LANDING_ZONE_JSON" "LZ_HUB_ADMIN_SA_EMAIL,LZ_HUB_PROJECT_ID")"
  fi
  if [[ -n "${STAGE02_OUTPUTS_JSON:-}" && -f "$STAGE02_OUTPUTS_JSON" ]]; then
    local lz_hub_admin="$LZ_HUB_ADMIN_SA_EMAIL" cur_admins_raw="" get_rc=0 py_rc=0 desired_admins_json=""
    if [[ -n "$s02_hub_admin" || -n "$lz_hub_admin" ]]; then
      cur_admins_raw="$(scion hub settings get server.hub.admin_emails --format json --hub "$HUB_URL" 2>/dev/null)" || get_rc=$?
      if [[ "$get_rc" -ne 0 || -z "${cur_admins_raw//[[:space:]]/}" ]]; then
        echo "WARNING: Could not read server.hub.admin_emails from ${CANONICAL_HUB_URL:-$HUB_URL} (rc=${get_rc}). Skipping admin_emails reconciliation fail-closed so existing human admins are preserved (ADV-R1)." >&2
      else
        desired_admins_json="$("${FDE_PYTHON:-python3}" - "$cur_admins_raw" "$s02_hub_admin" "$lz_hub_admin" <<'PYEOF'
import json, sys
raw, want_add, known_sa = sys.argv[1].strip(), sys.argv[2].strip(), sys.argv[3].strip()
try:
    parsed = json.loads(raw)
except json.JSONDecodeError:
    raise SystemExit(1)
if isinstance(parsed, list):
    raw_list = parsed
elif isinstance(parsed, dict):
    if isinstance(parsed.get("value"), list):
        raw_list = parsed["value"]
    elif isinstance(parsed.get("admin_emails"), list):
        raw_list = parsed["admin_emails"]
    else:
        raise SystemExit(1)
else:
    raise SystemExit(1)
cur = [str(x).strip() for x in raw_list if isinstance(x, str) and x.strip()]
updated = list(cur)
if want_add:
    if want_add not in updated:
        updated.append(want_add)
elif known_sa and known_sa in updated:
    updated = [e for e in updated if e != known_sa]
# Fail closed if any pre-existing admin outside known_sa would be dropped (ADV-R1).
preserved = {e for e in cur if e != known_sa}
if not preserved.issubset(set(updated)):
    raise SystemExit(1)
if updated != cur:
    print(json.dumps(updated))
PYEOF
)" || py_rc=$?
        if [[ "$py_rc" -ne 0 ]]; then
          echo "WARNING: Unrecognized server.hub.admin_emails JSON payload on ${CANONICAL_HUB_URL:-$HUB_URL}. Skipping admin_emails reconciliation fail-closed to protect existing admins (ADV-R1)." >&2
        elif [[ -n "$desired_admins_json" ]]; then
          if scion hub settings set server.hub.admin_emails "$desired_admins_json" --hub "$HUB_URL" >/dev/null 2>&1; then
            echo "RECONCILED HUB SETTING: server.hub.admin_emails=${desired_admins_json}"
            if [[ -n "$s02_hub_admin" ]]; then
              echo "NOTE: $(print_hub_admin_promote_hint "$s02_hub_admin")"
            fi
          else
            echo "WARNING: Could not update server.hub.admin_emails via API on ${CANONICAL_HUB_URL:-$HUB_URL} (recreate VM or update /home/scion/.scion/settings.yaml for Day-2 IAP changes, ADV-M2)." >&2
          fi
        fi
      fi
      # Always emit the opt-out revocation reminder when Stage 02 clears hub_admin_sa_email, even if admin_emails is already clean or unreadable.
      if [[ -z "$s02_hub_admin" && -n "$lz_hub_admin" ]]; then
        echo "WARNING: ${lz_hub_admin} is absent from Stage 02 outputs (IAP opt-out). Removing an SA from server.hub.admin_emails does NOT revoke its admin-api super-admin binding in Scion v0.5.0 (scion admin has no demote subcommand). Confirm another human super-admin has interactive session access, run PATCH /api/v1/users/{id} with '{\"role\":\"viewer\"}' from that interactive session (removes super-admin bindings and syncs grants in one transaction because self-demotion and removing the last super-admin are rejected), verify both user role and role-bindings, and repeat after any Hub restore." >&2
      fi
    fi
  fi
  if [[ -n "$LZ_HUB_PROJECT_ID" ]]; then
    # Scion reads telemetry.cloud.cloud_logging only at startup from hub.env/settings.yaml. A changed API value returns HTTP 422 (startup_only_key_rejected).
    scion hub settings set telemetry.enabled true --hub "$HUB_URL"
    scion hub settings set telemetry.cloud.enabled true --hub "$HUB_URL"
    scion hub settings set telemetry.cloud.provider gcp --hub "$HUB_URL"
    scion hub settings set telemetry.cloud.gcp_project_id "$LZ_HUB_PROJECT_ID" --hub "$HUB_URL"
  fi
}

