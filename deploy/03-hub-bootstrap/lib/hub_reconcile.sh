#!/usr/bin/env bash
# Hub governance, Service Account registration, Kaizen scheduling, Coordinator launch, and Delta Watcher RBAC.
# Sourced by bootstrap-hub-project.sh.

print_delta_watcher_alignment() {
  # Prints copy-ready Stage 02 Delta Watcher variables synchronized with .factory/factory.yaml intake and coordinator_agent (UX-C2).
  local repo_cfg="$1" pack_prefix="$2" proj_id="${3:-}"
  local dw_enabled dw_provider dw_cap dw_rel dw_hold dw_scope dw_cron dw_tz dw_paused coord_name
  dw_enabled="$(jq -r '(.intake.enabled // false) | tostring' <<< "$repo_cfg")"
  [[ "$dw_enabled" == "true" ]] || return 0
  dw_provider="$(jq -r '.intake.provider // "github"' <<< "$repo_cfg")"
  dw_cap="$(jq -r '.intake.max_concurrent_issues // 2' <<< "$repo_cfg")"
  dw_rel="$(jq -r '.intake.release_label // "factory:ready"' <<< "$repo_cfg")"
  dw_hold="$(jq -r '.intake.hold_label // "factory:hold"' <<< "$repo_cfg")"
  dw_scope="$(jq -r '.intake.scope_label // ""' <<< "$repo_cfg")"
  dw_cron="$(jq -r '.intake.cadence_cron // "*/5 * * * *"' <<< "$repo_cfg")"
  dw_tz="$(jq -r '.intake.time_zone // "America/Sao_Paulo"' <<< "$repo_cfg")"
  dw_paused="$(jq -r '(.intake.paused // false) | tostring' <<< "$repo_cfg")"
  coord_name="$(jq -r --arg p "$pack_prefix" '.kaizen.coordinator_agent // ($p + "-coordinator")' <<< "$repo_cfg")"
  echo "=== NEXT STEP: Stage 02 External Delta Watcher Alignment (provider=${dw_provider}) ==="
  if [[ "$dw_provider" != "github" ]]; then
    echo "  NOTE: External Delta Watcher natively polls GitHub. For '${dw_provider}', keep enable_delta_watcher = false and trigger runs manually via Hub UI/CLI."
    return 0
  fi
  echo "  enable_delta_watcher                = true"
  echo "  delta_watcher_coordinator_agent     = \"${coord_name}\""
  if [[ -n "$proj_id" ]]; then echo "  delta_watcher_scion_project_id      = \"${proj_id}\""; fi
  echo "  delta_watcher_max_concurrent_issues = ${dw_cap}"
  echo "  delta_watcher_release_label         = \"${dw_rel}\""
  echo "  delta_watcher_hold_label            = \"${dw_hold}\""
  if [[ -n "$dw_scope" ]]; then echo "  delta_watcher_scope_label           = \"${dw_scope}\""; fi
  echo "  delta_watcher_cadence_cron          = \"${dw_cron}\""
  echo "  delta_watcher_time_zone             = \"${dw_tz}\""
  echo "  delta_watcher_paused                = ${dw_paused}"
  if [[ -n "$proj_id" ]]; then
    local dw_proj="<HUB_PROJECT_ID>" dw_reg="<REGION>" dw_pfx="<NAME_PREFIX>"
    if [[ -n "${LANDING_ZONE_JSON:-}" && -f "$LANDING_ZONE_JSON" ]]; then
      dw_proj="$(jq -r '.hub_project_id.value // "<HUB_PROJECT_ID>"' "$LANDING_ZONE_JSON")"
      dw_reg="$(jq -r '.region.value // "<REGION>"' "$LANDING_ZONE_JSON")"
      dw_pfx="$(jq -r '.name_prefix.value // "<NAME_PREFIX>"' "$LANDING_ZONE_JSON")"
    fi
    echo "  # Quick Day-0 env sync (avoids waiting for a full Stage 02 terraform apply):"
    echo "  # gcloud run services update ${dw_pfx}-delta-watcher --project=${dw_proj} --region=${dw_reg} --update-env-vars=SCION_HUB_PROJECT_ID=${proj_id},DELTA_WATCHER_COORDINATOR_AGENT=${coord_name}"
  fi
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
  local dw_sa
  dw_sa="$(jq -r '.delta_watcher_sa_email.value // empty' "$LANDING_ZONE_JSON")"
  [[ -n "$dw_sa" ]] || return 0

  # Lookup existing user and role records without creating new Hub entries when intake is disabled (P1-7, M5).
  local dw_uid="" users_json="" roles_json="" role_id="" lookup_ok="true"
  if hub_api_request "GET" "/api/v1/users" 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    users_json="$HUB_HTTP_BODY"
  else
    lookup_ok="false"
  fi
  if [[ -n "$users_json" ]]; then
    dw_uid="$(jq -r --arg e "$dw_sa" '(.users // .items // [])[] | select(.email == $e) | .id' <<< "$users_json" | head -n 1 || true)"
  fi

  if [[ "$intake_enabled" != "true" ]]; then
    local revoke_failed="false"
    if [[ "$lookup_ok" != "true" ]]; then
      echo "WARNING: Could not query Hub /api/v1/users (HTTP ${HUB_HTTP_STATUS:-err}) to verify or revoke stale Delta Watcher RBAC bindings on project ${proj_id}." >&2
      return 0
    fi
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
    fi
    if [[ "$lookup_ok" == "true" && "$revoke_failed" == "false" ]]; then
      echo "SKIP DELTA WATCHER RBAC: intake.enabled=false (least privilege preserved for project ${proj_id})."
    fi
    return 0
  fi

  if [[ -z "$dw_uid" ]]; then
    dw_uid="$(scion hub users provision "$dw_sa" --display-name "External Delta Watcher" --json --hub "$HUB_URL" 2>/dev/null | jq -r '.id // .user.id // empty' || true)"
  fi
  if [[ -z "$dw_uid" ]]; then
    echo "WARNING: Could not provision Delta Watcher user '${dw_sa}' on Hub. Skipping role binding." >&2
    return 0
  fi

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
  # Checks Discovery Engine project licenseConfigs on ADK sandboxes before waves start (HC-12 GE preflight).
  # Uses operator gcloud credentials via 0600 curl config (zero argv token exposure, L1).
  local pack_name="$1"
  [[ "$pack_name" == "adk" && -n "$LANDING_ZONE_JSON" && -f "$LANDING_ZONE_JSON" ]] || return 0
  command -v gcloud >/dev/null 2>&1 || return 0
  command -v curl >/dev/null 2>&1 || return 0
  local sbx_p sbx_num token lc_json active_cnt auth_cfg
  sbx_p="$(jq -r '.sandbox_project_id.value // empty' "$LANDING_ZONE_JSON")"
  sbx_num="$(jq -r '.sandbox_project_number.value // empty' "$LANDING_ZONE_JSON")"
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
  local pack_name="$1"
  [[ -n "$LANDING_ZONE_JSON" && -f "$LANDING_ZONE_JSON" ]] || return 0
  local wif_prov sbx_p sbx_num eval_sa jan_sa rt_img var_prefix
  wif_prov="$(jq -r '.github_wif_provider_name.value // empty' "$LANDING_ZONE_JSON")"
  sbx_p="$(jq -r '.sandbox_project_id.value // empty' "$LANDING_ZONE_JSON")"
  sbx_num="$(jq -r '.sandbox_project_number.value // empty' "$LANDING_ZONE_JSON")"
  eval_sa="$(jq -r '.sandbox_evaluator_sa_email.value // empty' "$LANDING_ZONE_JSON")"
  jan_sa="$(jq -r '.sandbox_janitor_sa_email.value // empty' "$LANDING_ZONE_JSON")"
  rt_img="$(jq -r --arg k "${pack_name}-runtime" '.images[$k] // empty' "$KIT_DIR/manifest.json")"
  case "$pack_name" in
    adk) var_prefix="ADK" ;;
    gecx) var_prefix="GECX" ;;
    generic) var_prefix="GENERIC" ;;
    *) return 0 ;;
  esac
  echo "=== NEXT STEP: GitHub Actions Verdict Gate Repository Variables (${pack_name}) ==="
  if [[ -n "$sbx_p" ]]; then echo "  gh variable set ${var_prefix}_SANDBOX_PROJECT_ID --body \"${sbx_p}\""; fi
  if [[ -n "$sbx_num" ]]; then echo "  gh variable set ${var_prefix}_SANDBOX_PROJECT_NUMBER --body \"${sbx_num}\""; fi
  if [[ -n "$eval_sa" ]]; then echo "  gh variable set ${var_prefix}_EVALUATOR_SA_EMAIL --body \"${eval_sa}\""; fi
  if [[ -n "$jan_sa" ]]; then echo "  gh variable set ${var_prefix}_JANITOR_SA_EMAIL --body \"${jan_sa}\""; fi
  if [[ -n "$rt_img" ]]; then echo "  gh variable set ${var_prefix}_RUNTIME_IMAGE_DIGEST --body \"${rt_img}\""; fi
  if [[ -n "$wif_prov" ]]; then echo "  gh variable set GCP_WIF_PROVIDER --body \"${wif_prov}\""; fi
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
  kz_msg="Run daily closed-loop Kaizen cycle: run git fetch --quiet origin (read-only) then python3 /opt/gcp-fde/kaizen_collect.py --repo . --standing-ref origin/HEAD --history-dir \"\$HOME/.local/state/gcp-fde/kaizen/${kz_coord}/snapshots\" --out /scion-volumes/scratchpad/kaizen-snapshot.json --exit-if-idle. If exit code is 3 (KAIZEN IDLE), log the quiet skip and stop without spawning ${pack_prefix}-kaizen-analyst. Otherwise spawn ${pack_prefix}-kaizen-analyst (--role baseline, ${kz_sa_hint}), publish report and Artifact, then retire it."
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
  # Scion v0.4.0-preview.4+ returns HTTP 404 if --agent does not exist on the Hub.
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
  # Prints a copy-pasteable `scion` command substituting the canonical Hub URL so loopback session URLs never print (ADV-L7).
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
  local coord_name coord_tpl coord_harness coord_model coord_thinking disabled_json coord_disabled brief_rel cfg_rel
  coord_name="$(jq -re --arg p "$pack_prefix" '.kaizen.coordinator_agent // ($p + "-coordinator")' <<< "$repo_cfg")"
  coord_tpl="${pack_prefix}-coordinator"
  coord_harness="$(jq -r --arg d "$default_harness" '.model_routing.coordinator.harness // $d' <<< "$repo_cfg")"
  coord_harness="${hc_prefix}-${coord_harness}"
  coord_model="$(jq -r '.model_routing.coordinator.model // empty' <<< "$repo_cfg")"
  coord_thinking="$(jq -r '.model_routing.coordinator.thinking_level // empty' <<< "$repo_cfg")"
  disabled_json="$(jq -c '.roster.disabled_roles // []' <<< "$repo_cfg")"
  coord_disabled="$(jq -r --arg full "$coord_tpl" 'index("coordinator") != null or index($full) != null' <<< "$disabled_json")"
  brief_rel="$(jq -r '.coordinator_brief_rel // ".factory/coordinator-bootstrap-brief.md"' <<< "$repo_cfg")"
  cfg_rel="$(jq -r '.config_rel_path // ".factory/factory.yaml"' <<< "$repo_cfg")"

  if [[ "$coord_disabled" == "true" ]]; then
    echo "SKIP coordinator start: coordinator role is disabled in roster.disabled_roles."
    return 0
  fi

  # Defense in depth (P1-11): refuse starting the Coordinator on the pack base image when toolchain.dockerfile is declared.
  local df_declared_coord pack_name_coord pack_base_coord
  df_declared_coord="$(jq -r '.toolchain.dockerfile // ""' <<< "$repo_cfg")"
  pack_name_coord="$(jq -re '.pack' "$KIT_DIR/manifest.json")"
  pack_base_coord="$(jq -r --arg k "${pack_name_coord}-antigravity-runtime" '.images[$k] // empty' "$KIT_DIR/manifest.json")"
  if [[ -n "$df_declared_coord" && "$coord_harness" == *"-antigravity-vertex" ]]; then
    if ! is_valid_custom_antigravity_image "$HARNESS_IMAGE_ANTIGRAVITY" "$pack_base_coord"; then
      echo "APPLY FAILED: Refusing to start coordinator '${coord_name}' on pack base image when toolchain.dockerfile ('${df_declared_coord}') is declared (P1-11)." >&2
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
    if [[ "$existing_status" == "stopped" || "$existing_status" == "suspended" ]]; then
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
  local s02_deny_policy="" env_deny_policy="${GCP_IAM_DENY_UNKNOWN_POLICY:-}" resolved_deny_policy="" current_hub_policy=""
  if [[ -n "${STAGE02_OUTPUTS_JSON:-}" ]]; then
    if [[ ! -f "$STAGE02_OUTPUTS_JSON" ]]; then
      echo "ERROR: --stage02-outputs file not found: ${STAGE02_OUTPUTS_JSON}" >&2
      return 1
    fi
    s02_deny_policy="$(jq -r '.gcp_iam_deny_unknown_policy.value // .gcp_iam_deny_unknown_policy // empty' "$STAGE02_OUTPUTS_JSON")"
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
  # Require core Decisions/Artifacts experiments fail-closed (ADV-M19).
  for _core_exp in web.decisions hub.artifacts; do
    scion hub experiments enable "$_core_exp" --hub "$HUB_URL"
  done
  for _opt_exp in web.artifact_review_editor hub.artifact_archive; do
    scion hub experiments enable "$_opt_exp" --hub "$HUB_URL" \
      || echo "WARNING: Optional experiment ${_opt_exp} unavailable on ${CANONICAL_HUB_URL:-$HUB_URL}." >&2
  done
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
  if [[ -n "${STAGE02_OUTPUTS_JSON:-}" && -f "$STAGE02_OUTPUTS_JSON" ]]; then
    local s02_hub_admin="" lz_hub_admin="" cur_admins_raw="" get_rc=0 py_rc=0 desired_admins_json=""
    s02_hub_admin="$(jq -r '.hub_admin_sa_email.value // empty' "$STAGE02_OUTPUTS_JSON")"
    if [[ -n "${LANDING_ZONE_JSON:-}" && -f "$LANDING_ZONE_JSON" ]]; then
      lz_hub_admin="$(jq -r '.hub_admin_sa_email.value // empty' "$LANDING_ZONE_JSON")"
    fi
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
          else
            echo "WARNING: Could not update server.hub.admin_emails via API on ${CANONICAL_HUB_URL:-$HUB_URL} (recreate VM or update /home/scion/.scion/settings.yaml for Day-2 IAP changes, ADV-M2)." >&2
          fi
        fi
      fi
    fi
  fi
  if [[ -n "$LANDING_ZONE_JSON" && -f "$LANDING_ZONE_JSON" ]]; then
    local hub_p
    hub_p="$(jq -r '.hub_project_id.value // empty' "$LANDING_ZONE_JSON")"
    if [[ -n "$hub_p" ]]; then
      scion hub settings set telemetry.enabled true --hub "$HUB_URL"
      scion hub settings set telemetry.cloud.enabled true --hub "$HUB_URL"
      scion hub settings set telemetry.cloud.provider gcp --hub "$HUB_URL"
      scion hub settings set telemetry.cloud.gcp_project_id "$hub_p" --hub "$HUB_URL"
    fi
  fi
}

