#!/usr/bin/env bash
# Stage 03 lifecycle subcommands (preflight, plan, backup, platform-init, apply, overlay-sync, rollback).
# Sourced by bootstrap-hub-project.sh.

do_preflight() {
  require_cmd scion
  require_cmd jq
  local version_out KIT_SCION_TESTED_NL="" KIT_PACK=""
  eval "$(load_manifest_env "$KIT_DIR/manifest.json" "KIT_SCION_TESTED_NL,KIT_PACK")"
  version_out="$(scion version 2>&1 | grep -Eo 'v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.]+)?' | head -n 1 | sed 's/\.$//' || true)"
  if ! grep -Fxq "$version_out" <<< "$KIT_SCION_TESTED_NL"; then
    echo "PREFLIGHT FAILED: Scion version '${version_out:-unknown}' is not in compat.yaml closed tested list." >&2
    exit 1
  fi
  echo "PREFLIGHT OK: Scion $version_out matched compat.yaml tested list."
  if [[ ! -d ".scion" && ( -z "$TARGET_REPO" || ! -d "$TARGET_REPO/.scion" ) ]]; then
    if [[ -n "$TARGET_REPO" ]] && has_hub_api_auth; then
      echo "PREFLIGHT NOTE: No local .scion grove detected in $(pwd). Apply will register and link the remote Hub project via API (Dockerless mode)."
    else
      echo "PREFLIGHT NOTE: No local .scion grove detected in $(pwd). Run apply from a linked Scion project directory, pass --auth-mode iap-sa, or export SCION_HUB_TOKEN for Dockerless remote linking."
    fi
  fi
  if [[ "${AUTH_MODE:-token}" == "iap-sa" && -n "${CANONICAL_HUB_URL:-}" && "$HUB_URL" != "$CANONICAL_HUB_URL" ]]; then
    local status_out=""
    status_out="$(scion hub status --hub "$HUB_URL")"
    printf '%s\n' "${status_out//"$HUB_URL"/"$CANONICAL_HUB_URL"}"
  else
    scion hub status --hub "$HUB_URL"
  fi
  if [[ "$ACTION" == "preflight" || "$ACTION" == "apply" ]]; then
    local pre_pack="$KIT_PACK" pre_cfg CFG_EXISTING_HUB="false"
    if [[ -n "$TARGET_REPO" && ( -n "$CONFIG_PATH" || -f "$TARGET_REPO/.factory/factory.yaml" || -f "$TARGET_REPO/.factory/hub-project.yaml" ) ]]; then
      pre_cfg="$(parse_repo_cfg "$pre_pack")"
      eval "$(load_cfg_env "$pre_cfg" "" "CFG_EXISTING_HUB")"
      if [[ "$ACTION" == "preflight" ]]; then
        if [[ "$CFG_EXISTING_HUB" == "true" ]]; then
          check_never_suspend_experiment "check"
        else
          echo "PREFLIGHT NOTE: Dedicated Hub (existing_hub=false) enables lifecycle.never_suspend during Stage 03 apply."
        fi
      fi
      # Pre-mutation checks prevent partial Hub state when placeholders, gcloud auth, or monorepo .scion fail (P1-9, P1-11).
      if [[ -L "${TARGET_REPO}/.scion" || -L "${TARGET_REPO}/.scion/settings.yaml" || -L "${TARGET_REPO}/.scion/project-id" || -L "${TARGET_REPO}/.scion/factory-owner" ]]; then
        echo "PREFLIGHT FAILED: refusing symlinked ${TARGET_REPO}/.scion metadata path (INV-17)." >&2
        exit 1
      fi
      if is_monorepo_factory_cfg "$pre_cfg" && [[ -f "${TARGET_REPO}/.scion/settings.yaml" || -f "${TARGET_REPO}/.scion/project-id" ]]; then
        local pre_slug pre_pid
        pre_slug="$(compute_target_project_slug "$pre_cfg")"
        pre_pid="$(read_root_scion_project_id "$TARGET_REPO" || true)"
        if ! has_hub_api_auth && ! root_scion_tokenless_owned "$TARGET_REPO" "$pre_slug" "$pre_pid"; then
          if ! ( [[ -n "$PROJECT_SLUG" ]] && is_valid_uuid "$PROJECT_SLUG" ); then
            echo "PREFLIGHT FAILED: Monorepo factory '${pre_slug}' detected root ${TARGET_REPO}/.scion (${pre_pid:-unknown}), but SCION_HUB_TOKEN is unset and ownership does not match (P1-9, P0-2)." >&2
            echo "  Export SCION_HUB_TOKEN or pass --project <hub-project-uuid> explicitly before running apply." >&2
            exit 1
          fi
        fi
      fi
      check_kit_harness_placeholders "$pre_cfg"
      # Run shared monorepo sibling collision and optional Stage 02 delta_watchers parity checks before any Hub mutation (G9).
      local sib_cmd=("${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --check-sibling-collisions --repo "$TARGET_REPO" --expected-pack "$pre_pack")
      if [[ -n "${CONFIG_PATH:-}" ]]; then sib_cmd+=(--config "$CONFIG_PATH"); fi
      if [[ -n "${STAGE02_OUTPUTS_JSON:-}" && -f "$STAGE02_OUTPUTS_JSON" ]]; then sib_cmd+=(--stage02-outputs "$STAGE02_OUTPUTS_JSON"); fi
      if [[ -n "${PROJECT_SLUG:-}" ]] && is_valid_uuid "$PROJECT_SLUG"; then sib_cmd+=(--project-id "$PROJECT_SLUG"); fi
      "${sib_cmd[@]}" || exit 1
      check_customer_image_prereqs "$pre_cfg" "$pre_pack"
    else
      if [[ "$ACTION" == "preflight" ]]; then
        check_never_suspend_experiment "check"
      fi
      pre_cfg="$(parse_repo_cfg "$pre_pack")"
      check_kit_harness_placeholders "$pre_cfg"
    fi
  fi
}

compute_effective_hc_prefix() {
  # Resolves the isolated harness-config prefix shared between plan and apply when a custom Dockerfile is declared (P2-13).
  local pack_prefix="$1" repo_cfg="$2"
  local hc_prefix="$pack_prefix" CFG_MONO_PREFIX="" CFG_SLUG="" CFG_DF_REL="" CFG_TESTER_DF_REL="" origin_url="" origin_hash=""
  eval "$(load_cfg_env "$repo_cfg" "$pack_prefix" "CFG_MONO_PREFIX,CFG_SLUG,CFG_DF_REL,CFG_TESTER_DF_REL")"
  local mono_prefix="$CFG_MONO_PREFIX" cfg_slug="${CFG_SLUG:-customer}" df_declared="$CFG_DF_REL" tester_df_declared="$CFG_TESTER_DF_REL"
  if [[ -n "$df_declared" || -n "$tester_df_declared" ]]; then
    hc_prefix="${pack_prefix}-${cfg_slug}"
    if [[ -n "$mono_prefix" && "$mono_prefix" != "$pack_prefix" ]]; then
      hc_prefix="${hc_prefix}-${mono_prefix}"
    fi
    origin_url="$(read_raw_git_origin_url "$TARGET_REPO")"
    if [[ -n "$origin_url" ]]; then
      origin_hash="$(printf '%s' "$origin_url" | "${FDE_PYTHON:-python3}" -c 'import hashlib, sys; print(hashlib.sha256(sys.stdin.read().strip().encode()).hexdigest()[:6])')"
      hc_prefix="${hc_prefix}-${origin_hash}"
    fi
    if [[ "$hc_prefix" == "$pack_prefix" ]]; then
      echo "APPLY FAILED: Custom Dockerfile resolved to shared pack harness prefix '${pack_prefix}'." >&2
      return 1
    fi
  fi
  printf '%s\n' "$hc_prefix"
}

resolve_managed_skills_file() {
  # Resolves operator-local XDG state outside the repo working tree with INV-17 symlink guards (R2-M1).
  # Pass --no-mkdir during dry-run previews so the check creates no local directories (ISSUE-110).
  local proj_key="${1:-default}" extra_args=()
  if [[ "${DRY_RUN:-false}" == "true" ]]; then
    extra_args=(--no-mkdir)
  fi
  "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" \
    --managed-skills-path \
    --hub-url "${CANONICAL_HUB_URL:-${HUB_URL:-default-hub}}" \
    --project-key "$proj_key" \
    ${extra_args[@]+"${extra_args[@]}"}
}

sync_project_template_rendered() {
  # Single unified template sync path for apply, overlay-sync, and rollback (ADR-019, H2).
  # In dry-run mode, still renders into a temporary directory to validate templates fail-closed without uploading (ISSUE-110).
  local src_tpl_dir="$1" tname="$2" extra_uris_json="$3" existing_hub="$4" max_dur="$5" max_turns="$6" max_calls="$7" full_roles_json="$8" exclude_skills_json="${9:-[]}" tpl_action_hint="${10:-sync}"
  local is_exempt="false" stage_root="" staged_tpl=""
  is_exempt="$(jq -r --arg t "$tname" 'index($t) != null' <<< "${full_roles_json:-[]}")"
  stage_root="$(mktemp -d)"
  TMP_CLEANUP_DIRS+=("$stage_root")
  staged_tpl="${stage_root}/${tname}"
  local render_args=(
    "$SCRIPT_DIR/parse_hub_project.py"
    --render-template-src "$src_tpl_dir"
    --render-template-dst "$staged_tpl"
    --extra-skill-uris-json "${extra_uris_json:-[]}"
    --exclude-skills-json "${exclude_skills_json:-[]}"
  )
  if [[ "$existing_hub" == "true" ]]; then
    render_args+=(
      --stamp-worker-limits
      --max-duration "$max_dur"
      --max-turns "$max_turns"
      --max-model-calls "$max_calls"
    )
  fi
  if [[ "$is_exempt" == "true" ]]; then
    render_args+=(--exempt-worker-limits)
  fi
  "${FDE_PYTHON:-python3}" "${render_args[@]}"
  if [[ "${DRY_RUN:-false}" == "true" ]]; then
    echo "DRY-RUN template sync [${tpl_action_hint}]: ${tname} (scope=project, existing_hub=${existing_hub}, extra_skills=${extra_uris_json})"
    return 0
  fi
  scion templates sync "$staged_tpl" --name "$tname" --scope project "${PROJ_FLAGS[@]}" --hub "$HUB_URL"
}

reconcile_project_skills_section() {
  # Reconciles one managed section (pack_skills or overlay_skills) using exact SkillBaseURI matching,
  # scope-constrained removals, add-before-remove ordering, concurrent 409 tolerance, and explicit
  # error checking on every jq/python call (M-F3-a, M-F3-b, R2-M1, R2-L1).
  local section="$1" desired_uris_json="$2" known_base_uris_json="$3" allowed_removal_bases_json="$4" allowed_proj_prefix="$5" proj_key="$6" existing_skills_json="$7"
  shift 7
  local skill_flags=("$@")
  local state_file="" plan_json=""
  state_file="$(resolve_managed_skills_file "$proj_key")" || return 1
  plan_json="$("${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" \
    --plan-skill-reconcile \
    --skills-section "$section" \
    --desired-uris-json "$desired_uris_json" \
    --known-base-uris-json "$known_base_uris_json" \
    --allowed-removal-bases-json "$allowed_removal_bases_json" \
    --allowed-project-prefix "$allowed_proj_prefix" \
    --managed-skills-file "$state_file" \
    --project-key "$proj_key" <<< "$existing_skills_json")" || return 1

  local to_add_lines=""
  to_add_lines="$(jq -r '(.to_add // [])[]' <<< "$plan_json")" || return 1
  if [[ "${DRY_RUN:-false}" == "true" ]]; then
    local planned_changes=0 dry_uri="" dry_rem_lines="" dry_rem_target="" dry_rem_uri=""
    while IFS= read -r dry_uri; do
      [[ -n "$dry_uri" ]] || continue
      echo "DRY-RUN project skill attach: ${dry_uri} (section=${section})"
      planned_changes=$((planned_changes + 1))
    done <<< "$to_add_lines"
    dry_rem_lines="$(jq -r '(.to_remove // [])[] | [.target, .skillUri] | @tsv' <<< "$plan_json")" || return 1
    while IFS=$'\t' read -r dry_rem_target dry_rem_uri; do
      [[ -n "$dry_rem_target" ]] || continue
      echo "DRY-RUN project skill remove: ${dry_rem_uri} (${dry_rem_target}, section=${section})"
      planned_changes=$((planned_changes + 1))
    done <<< "$dry_rem_lines"
    if [[ "$planned_changes" -eq 0 ]]; then
      echo "DRY-RUN project skills (${section}): no changes."
    fi
    return 0
  fi
  local add_uri="" add_out="" add_rc=0 added_or_removed="false"
  while IFS= read -r add_uri; do
    [[ -n "$add_uri" ]] || continue
    added_or_removed="true"
    add_rc=0
    add_out="$(scion project skills add "$add_uri" "${skill_flags[@]}" --hub "$HUB_URL" 2>&1)" || add_rc=$?
    if [[ "$add_rc" -eq 0 ]]; then
      [[ -n "$add_out" ]] && printf '%s\n' "$add_out"
    elif grep -qiE '409|conflict|already exists' <<< "$add_out"; then
      echo "SKIP project skill attach (concurrent peer already attached ${add_uri})."
    else
      printf '%s\n' "$add_out" >&2
      return "$add_rc"
    fi
  done <<< "$to_add_lines"

  local rem_count="0"
  rem_count="$(jq '(.to_remove // []) | length' <<< "$plan_json")" || return 1
  if [[ "$added_or_removed" == "true" || "$rem_count" -gt 0 ]]; then
    local post_add_json=""
    post_add_json="$(jq -c '.post_add_uris // []' <<< "$plan_json")" || return 1
    "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" \
      --save-managed-skills \
      --skills-section "$section" \
      --desired-uris-json "$post_add_json" \
      --managed-skills-file "$state_file" \
      --project-key "$proj_key" || return 1
  fi

  local to_remove_lines=""
  to_remove_lines="$(jq -r '(.to_remove // [])[] | [.target, .skillUri] | @tsv' <<< "$plan_json")" || return 1
  local rem_target="" rem_uri="" rem_out="" rem_rc=0
  while IFS=$'\t' read -r rem_target rem_uri; do
    [[ -n "$rem_target" ]] || continue
    rem_rc=0
    rem_out="$(scion project skills remove "$rem_target" "${skill_flags[@]}" --hub "$HUB_URL" 2>&1)" || rem_rc=$?
    if [[ "$rem_rc" -eq 0 ]]; then
      echo "REMOVED STALE PROJECT SKILL: ${rem_uri} (${rem_target})"
    else
      echo "APPLY FAILED: Failed to remove stale project skill '${rem_uri}' (${rem_target}) after attaching replacement: $(redact_cli_err "$rem_out")" >&2
      return "$rem_rc"
    fi
  done <<< "$to_remove_lines"

  local final_json=""
  final_json="$(jq -c '.final_uris // []' <<< "$plan_json")" || return 1
  "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" \
    --save-managed-skills \
    --skills-section "$section" \
    --desired-uris-json "$final_json" \
    --managed-skills-file "$state_file" \
    --project-key "$proj_key" || return 1
}

do_plan() {
  do_preflight
  local KIT_PACK="" KIT_PACK_PREFIX="" KIT_FULL_ROLE_TEMPLATES_JSON="[]" repo_cfg coord_tpl hc_prefix
  local CFG_DISABLED_ROLES_JSON="[]" CFG_MODE="" CFG_DEPLOY_TARGET="" CFG_EXISTING_HUB="false" CFG_MAX_DURATION="2h" CFG_MAX_TURNS="60" CFG_MAX_MODEL_CALLS="150" CFG_CI_GATE="auto" CFG_RESOLVED_CI_GATE="verdict-gate" CFG_KZ_COORD="" CFG_CLAUDE_MG_ENABLED="false" CFG_DF_REL="" CFG_TESTER_DF_REL="" CFG_KZ_ENABLED="true" CFG_KZ_CRON="0 0 * * *" CFG_KZ_TZ="America/Sao_Paulo" CFG_TB_CONFIGURED="false" CFG_TB_DAILY="0" CFG_TB_MONTHLY="0" CFG_TB_ACTION="pause_new" CFG_TB_UNMEASURED="allow" CFG_AQ_MAX_AGENTS_STATE="__unset__" CFG_AQ_MAX_AGENTS_VALUE="" CFG_AQ_MAX_NEVER_SUSPEND_STATE="__unset__" CFG_AQ_MAX_NEVER_SUSPEND_VALUE=""
  eval "$(load_manifest_env "$KIT_DIR/manifest.json" "KIT_PACK,KIT_PACK_PREFIX,KIT_FULL_ROLE_TEMPLATES_JSON")"
  local pack_name="$KIT_PACK" pack_prefix="$KIT_PACK_PREFIX"
  repo_cfg="$(parse_repo_cfg "$pack_name")"
  local plan_cfg_env=""
  if ! plan_cfg_env="$(load_cfg_env "$repo_cfg" "$pack_prefix" "CFG_DISABLED_ROLES_JSON,CFG_MODE,CFG_DEPLOY_TARGET,CFG_EXISTING_HUB,CFG_MAX_DURATION,CFG_MAX_TURNS,CFG_MAX_MODEL_CALLS,CFG_CI_GATE,CFG_RESOLVED_CI_GATE,CFG_KZ_COORD,CFG_CLAUDE_MG_ENABLED,CFG_DF_REL,CFG_TESTER_DF_REL,CFG_KZ_ENABLED,CFG_KZ_CRON,CFG_KZ_TZ,CFG_TB_CONFIGURED,CFG_TB_DAILY,CFG_TB_MONTHLY,CFG_TB_ACTION,CFG_TB_UNMEASURED,CFG_AQ_MAX_AGENTS_STATE,CFG_AQ_MAX_AGENTS_VALUE,CFG_AQ_MAX_NEVER_SUSPEND_STATE,CFG_AQ_MAX_NEVER_SUSPEND_VALUE")" || [[ -z "$plan_cfg_env" ]]; then
    echo "PLAN FAILED: could not extract configuration fields from parsed factory config." >&2
    return 1
  fi
  eval "$plan_cfg_env"
  if [[ ! "$CFG_AQ_MAX_AGENTS_STATE" =~ ^(omitted|clear|set)$ || ! "$CFG_AQ_MAX_NEVER_SUSPEND_STATE" =~ ^(omitted|clear|set)$ ]]; then
    echo "PLAN FAILED: parsed config omitted valid agent quota state fields." >&2
    return 1
  fi
  local disabled_roles_json="$CFG_DISABLED_ROLES_JSON" mode="$CFG_MODE" deploy_target="$CFG_DEPLOY_TARGET"
  coord_tpl="${pack_prefix}-coordinator"
  local coord_name="$CFG_KZ_COORD"
  hc_prefix="$(compute_effective_hc_prefix "$pack_prefix" "$repo_cfg")"
  local claude_mg_enabled="$CFG_CLAUDE_MG_ENABLED" df_declared="$CFG_DF_REL" tester_df_declared="$CFG_TESTER_DF_REL"
  local kz_enabled="$CFG_KZ_ENABLED" kz_cron="$CFG_KZ_CRON" kz_tz="$CFG_KZ_TZ"

  echo "=== PLAN: Pack Templates (Prefix-Scoped, Roster-Filtered, Effective Limits) ==="
  for tpl_dir in "$KIT_DIR"/templates/*; do
    [[ -d "$tpl_dir" ]] || continue
    local tname role_short is_disabled is_exempt lim_desc
    tname="$(basename "$tpl_dir")"
    role_short="${tname#"${pack_prefix}-"}"
    is_disabled="$(jq -r --arg full "$tname" --arg short "$role_short" 'index($full) != null or index($short) != null' <<< "$disabled_roles_json")"
    if [[ "$is_disabled" == "true" ]]; then
      echo "${tname} [SKIP - disabled in roster]"
    else
      is_exempt="$(jq -r --arg t "$tname" 'index($t) != null' <<< "$KIT_FULL_ROLE_TEMPLATES_JSON")"
      local desc_args=(
        "$SCRIPT_DIR/parse_hub_project.py"
        --describe-template-limits "$tpl_dir"
        --max-duration "$CFG_MAX_DURATION"
        --max-turns "$CFG_MAX_TURNS"
        --max-model-calls "$CFG_MAX_MODEL_CALLS"
      )
      if [[ "$CFG_EXISTING_HUB" == "true" ]]; then
        desc_args+=(--existing-hub)
      fi
      if [[ "$is_exempt" == "true" ]]; then
        desc_args+=(--exempt-worker-limits)
      fi
      lim_desc="$("${FDE_PYTHON:-python3}" "${desc_args[@]}")"
      echo "${tname} [${lim_desc}]"
    fi
  done
  echo "=== PLAN: Hub Skill Bank Skills ==="
  jq -r '.skills[] | "\(.name)@\(.version)"' "$KIT_DIR/manifest.json"
  echo "=== PLAN: Overlay Skills and Customer Images ==="
  echo "dockerfile=${df_declared:-none} tester_dockerfile=${tester_df_declared:-none}"
  local ov_lines=""
  ov_lines="$(jq -r '(.overlay_skills // [])[] | if (.roles // [] | length) > 0 then "\(.dir) [roles: \((.roles // []) | join(", "))]" else .dir end' <<< "$repo_cfg")"
  if [[ -n "$ov_lines" ]]; then
    printf '%s\n' "$ov_lines"
  else
    echo "overlay_skills=none"
  fi
  if [[ -d "$KIT_DIR/harness-configs" ]]; then
    echo "=== PLAN: Harness Configs (prefix=${hc_prefix}) ==="
    for hc_dir in "$KIT_DIR"/harness-configs/*; do
      [[ -d "$hc_dir" && -f "$hc_dir/config.yaml" ]] || continue
      local src_hc_name resolved_hc_name
      src_hc_name="$(basename "$hc_dir")"
      resolved_hc_name="${hc_prefix}-${src_hc_name#"${pack_prefix}-"}"
      if [[ "$src_hc_name" == *"-claude-vertex" && "$claude_mg_enabled" != "true" ]]; then
        echo "${resolved_hc_name} [SKIP - claude_model_garden_enabled=false]"
      else
        echo "${resolved_hc_name}"
      fi
    done
    if [[ -n "$tester_df_declared" ]]; then
      if [[ "${SKIP_CUSTOMER_IMAGE_BUILD:-false}" == "true" && -z "${HARNESS_IMAGE_TESTER:-}" ]]; then
        echo "${hc_prefix}-tester-antigravity-vertex [SKIP - --skip-customer-image-build set]"
      else
        echo "${hc_prefix}-tester-antigravity-vertex"
      fi
    fi
  fi
  echo "=== PLAN: Execution Mode, CI Gate, and Coordinator Standby ==="
  echo "mode=${mode} deploy_target=${deploy_target:-default} existing_hub=${CFG_EXISTING_HUB} ci_gate=${CFG_CI_GATE} resolved_ci_gate=${CFG_RESOLVED_CI_GATE}"
  if [[ "$mode" == "sandbox-direct" && "$deploy_target" != "none" ]]; then
    echo "sandbox_service_accounts=register"
  else
    echo "sandbox_service_accounts=skip"
  fi
  if will_start_coordinator_for_cfg "$pack_prefix" "$repo_cfg"; then
    echo "coordinator_auto_start=enabled (${coord_name}, standby via --task-file)"
  else
    echo "coordinator_auto_start=skip (${coord_name})"
  fi
  echo "coordinator_template=${coord_tpl}"
  echo "=== PLAN: Kaizen Schedule ==="
  echo "kaizen=enabled:${kz_enabled} cron:${kz_cron} tz:${kz_tz} agent:${coord_name}"
  echo "=== PLAN: Project-Scoped Scion Native Token Budgets (ADR-026) ==="
  if [[ "$CFG_TB_CONFIGURED" == "true" ]]; then
    echo "token_budgets=daily:${CFG_TB_DAILY} monthly:${CFG_TB_MONTHLY} action:${CFG_TB_ACTION} unmeasured:${CFG_TB_UNMEASURED}"
  else
    echo "token_budgets=not configured (unlimited)"
  fi
  echo "=== PLAN: Project-Scoped Scion Native Agent Quotas (ADR-026) ==="
  echo "agent_quotas=max_agents_per_project:${CFG_AQ_MAX_AGENTS_STATE}${CFG_AQ_MAX_AGENTS_VALUE:+:${CFG_AQ_MAX_AGENTS_VALUE}} max_never_suspend_agents_per_project:${CFG_AQ_MAX_NEVER_SUSPEND_STATE}${CFG_AQ_MAX_NEVER_SUSPEND_VALUE:+:${CFG_AQ_MAX_NEVER_SUSPEND_VALUE}}"
  echo "=== PLAN: Current Hub Template Status ==="
  scion templates status --hub "$HUB_URL" || true
}

do_backup() {
  local ts dir pulled=0 bkp_proj_id="${RESOLVED_HUB_PROJECT_ID:-}"
  local bkp_existing_hub="false" bkp_max_dur="" bkp_max_turns="" bkp_max_calls=""
  local bkp_proj_flags=()
  if [[ "${#PROJ_FLAGS[@]}" -gt 0 ]]; then
    bkp_proj_flags=("${PROJ_FLAGS[@]}")
  fi
  # Resolve project ID on standalone `backup` (mutating PROJ_FLAGS) and tolerantly on `apply` without mutating caller PROJ_FLAGS (M-3, N-6, N1).
  if [[ -n "$TARGET_REPO" && ( -n "$CONFIG_PATH" || -f "$TARGET_REPO/.factory/factory.yaml" || -f "$TARGET_REPO/.factory/hub-project.yaml" ) ]]; then
    local KIT_PACK="" KIT_PACK_PREFIX="" bkp_cfg CFG_EXISTING_HUB="false" CFG_MAX_DURATION="" CFG_MAX_TURNS="" CFG_MAX_MODEL_CALLS=""
    eval "$(load_manifest_env "$KIT_DIR/manifest.json" "KIT_PACK,KIT_PACK_PREFIX")"
    bkp_cfg="$(parse_repo_cfg "$KIT_PACK")"
    eval "$(load_cfg_env "$bkp_cfg" "$KIT_PACK_PREFIX" "CFG_EXISTING_HUB,CFG_MAX_DURATION,CFG_MAX_TURNS,CFG_MAX_MODEL_CALLS")"
    bkp_existing_hub="$CFG_EXISTING_HUB"
    bkp_max_dur="$CFG_MAX_DURATION"
    bkp_max_turns="$CFG_MAX_TURNS"
    bkp_max_calls="$CFG_MAX_MODEL_CALLS"
    if [[ -z "$bkp_proj_id" ]]; then
      if [[ -n "$PROJECT_SLUG" ]] && ! is_valid_uuid "$PROJECT_SLUG" && ! has_hub_api_auth; then
        # Without Hub API auth, a non-UUID --project slug cannot be verified against root .scion; leave bkp_proj_id empty (R3-B1/L1).
        bkp_proj_id=""
      elif [[ "$ACTION" == "backup" ]]; then
        ensure_fresh_iap_jwt || exit 1
        bkp_proj_id="$(resolve_project_id "$bkp_cfg")"
        if [[ -n "$bkp_proj_id" ]]; then
          if [[ -n "$PROJECT_SLUG" ]] && is_valid_uuid "$PROJECT_SLUG" && [[ "$PROJECT_SLUG" != "$bkp_proj_id" ]]; then
            echo "BACKUP FAILED: explicit --project UUID '${PROJECT_SLUG}' conflicts with resolved repository project '${bkp_proj_id}'." >&2
            exit 1
          fi
          RESOLVED_HUB_PROJECT_ID="$bkp_proj_id"
          export SCION_HUB_PROJECT_ID="$bkp_proj_id"
          PROJ_FLAGS=(--project "$bkp_proj_id")
          bkp_proj_flags=(--project "$bkp_proj_id")
        fi
      else
        if has_hub_api_auth; then
          ensure_fresh_iap_jwt || exit 1
        fi
        bkp_proj_id="$(resolve_project_id "$bkp_cfg" 2>/dev/null || true)"
        if [[ -n "$bkp_proj_id" ]] && ! is_valid_uuid "$bkp_proj_id"; then
          bkp_proj_id=""
        fi
        if [[ -n "$bkp_proj_id" ]]; then
          # Always query project settings with the exact UUID recorded in backup-manifest.json without mutating caller PROJ_FLAGS (N1, R3-B1).
          bkp_proj_flags=(--project "$bkp_proj_id")
        fi
      fi
    fi
  fi
  if [[ -n "$PROJECT_SLUG" ]] && is_valid_uuid "$PROJECT_SLUG" && [[ -n "$bkp_proj_id" && "$PROJECT_SLUG" != "$bkp_proj_id" ]]; then
    echo "BACKUP FAILED: explicit --project UUID '${PROJECT_SLUG}' conflicts with resolved repository project '${bkp_proj_id}'." >&2
    exit 1
  fi
  if [[ -z "$bkp_proj_id" && -n "$PROJECT_SLUG" ]]; then
    # Record explicit --project UUID even without --repo so M-3 cross-project rollback guard stays active.
    if is_valid_uuid "$PROJECT_SLUG"; then
      bkp_proj_id="$PROJECT_SLUG"
    elif [[ "$ACTION" == "backup" ]] && has_hub_api_auth; then
      ensure_fresh_iap_jwt || exit 1
      bkp_proj_id="$(SIBLING_ROOT_SETTINGS_IGNORED="true" resolve_project_id || true)"
    fi
  fi
  if [[ -n "$bkp_proj_id" ]]; then
    validate_uuid_or_fail "$bkp_proj_id" "do_backup" || exit 1
    bkp_proj_flags=(--project "$bkp_proj_id")
  fi
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  # Store default backups outside TARGET_REPO in a unique per-run 0700 directory so concurrent runs never collide (HC14-F1).
  if [[ -n "$BACKUP_DIR" ]]; then
    dir="$BACKUP_DIR"
  else
    local bkp_root="${TMPDIR:-/tmp}/scion-hub-backups"
    if [[ -L "$bkp_root" ]]; then
      echo "BACKUP FAILED: refusing symlinked backup root ${bkp_root} (INV-17)." >&2
      exit 1
    fi
    if [[ ! -d "$bkp_root" ]]; then
      mkdir -m 0700 -p "$bkp_root"
    fi
    dir="$(mktemp -d "${bkp_root}/${ts}-XXXXXX")"
  fi
  if [[ -L "$dir" ]]; then
    echo "BACKUP FAILED: refusing symlinked backup directory ${dir} (INV-17)." >&2
    exit 1
  fi
  if [[ ! -d "$dir" ]]; then
    mkdir -m 0700 -p "$dir"
  fi
  local meta_name=""
  for meta_name in templates project_settings.json backup-manifest.json .backup-in-progress gcp_iam.txt agent_defaults.txt templates_list.txt; do
    if [[ -L "$dir/$meta_name" ]]; then
      echo "BACKUP FAILED: refusing symlinked path ${dir}/${meta_name} (INV-17)." >&2
      exit 1
    fi
    if [[ "$meta_name" != "templates" && -d "$dir/$meta_name" ]]; then
      echo "BACKUP FAILED: refusing directory at backup metadata file path ${dir}/${meta_name}." >&2
      exit 1
    fi
  done
  if [[ -f "$dir/backup-manifest.json" ]]; then
    if ! jq -s -e 'length == 1 and (.[0] | type == "object")' "$dir/backup-manifest.json" >/dev/null 2>&1; then
      echo "BACKUP FAILED: existing ${dir}/backup-manifest.json is corrupt or contains multiple JSON objects." >&2
      exit 1
    fi
    local prev_pid=""
    prev_pid="$(jq -r '.project_id // empty' "$dir/backup-manifest.json")" || exit 1
    if [[ -n "$prev_pid" && -n "$bkp_proj_id" && "$prev_pid" != "$bkp_proj_id" ]]; then
      echo "BACKUP FAILED: refusing to reuse backup directory ${dir} owned by project '${prev_pid}' for project '${bkp_proj_id}'." >&2
      exit 1
    fi
  fi
  mkdir -p "$dir/templates"
  local tmp_mark=""
  tmp_mark="$(mktemp "$dir/.backup-in-progress.XXXXXX")"
  if ! printf '%s\n' "$ts" > "$tmp_mark" || ! mv -f "$tmp_mark" "$dir/.backup-in-progress"; then
    rm -f "$tmp_mark"
    echo "BACKUP FAILED: Could not create in-progress marker in ${dir}." >&2
    exit 1
  fi
  echo "=== BACKUP: Exporting Hub settings and existing templates to $dir ==="
  scion hub settings get --section gcp_iam --hub "$HUB_URL" > "$dir/gcp_iam.txt"
  scion hub settings get --section agent_defaults --hub "$HUB_URL" > "$dir/agent_defaults.txt"
  # Stage project-scoped settings JSON in a 0600 temp file and publish it right before the manifest commit (Q11-N6).
  # Keep Hub-wide txt files audit-only. Remove any stale project_settings.json on commit when snapshotting fails or skips.
  local proj_settings_saved="false" ps_out="" ps_err="" ps_err_file="" ps_rc=0 ps_val_err="" ps_val_rc=0 tmp_ps=""
  if [[ -z "$bkp_proj_id" ]]; then
    echo "WARNING: Skipping project_settings.json snapshot because Hub project UUID is unresolved (pass --project <UUID>, --repo, or Hub API auth)." >&2
  else
    ps_err_file="$(mktemp)"
    ps_out="$(scion project settings get ${bkp_proj_flags[@]+"${bkp_proj_flags[@]}"} --format json --hub "$HUB_URL" 2>"$ps_err_file")" || ps_rc=$?
    ps_err="$(cat "$ps_err_file" 2>/dev/null || true)"
    rm -f "$ps_err_file"
    if [[ "$ps_rc" -eq 0 ]]; then
      ps_err_file="$(mktemp)"
      "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --validate-project-settings <<< "$ps_out" >/dev/null 2>"$ps_err_file" || ps_val_rc=$?
      ps_val_err="$(cat "$ps_err_file" 2>/dev/null || true)"
      rm -f "$ps_err_file"
    fi
    if [[ "$ps_rc" -eq 0 && "$ps_val_rc" -eq 0 ]]; then
      tmp_ps="$(mktemp "$dir/.project_settings.XXXXXX")"
      if printf '%s\n' "$ps_out" > "$tmp_ps"; then
        proj_settings_saved="true"
      else
        rm -f "$tmp_ps"
        echo "BACKUP FAILED: Could not stage ${dir}/project_settings.json." >&2
        exit 1
      fi
    else
      echo "WARNING: Could not snapshot valid project settings JSON (rollback will restore templates only): $(redact_cli_err "${ps_err:-${ps_val_err:-invalid project settings payload}}")" >&2
    fi
  fi
  scion templates list "${PROJ_FLAGS[@]}" --hub "$HUB_URL" > "$dir/templates_list.txt"
  for tpl_dir in "$KIT_DIR"/templates/*; do
    [[ -d "$tpl_dir" ]] || continue
    local name
    name="$(basename "$tpl_dir")"
    if scion templates pull "$name" "${PROJ_FLAGS[@]}" --hub "$HUB_URL" --to "$dir/templates/$name" 2>/dev/null; then
      pulled=$((pulled + 1))
    fi
  done
  local tmp_mf=""
  tmp_mf="$(mktemp "$dir/.backup-manifest.XXXXXX")"
  if ! jq -n --arg ts "$ts" --argjson templates_backed_up "$pulled" --arg proj_id "${bkp_proj_id:-}" \
    --arg existing_hub "$bkp_existing_hub" --arg max_dur "$bkp_max_dur" \
    --arg max_turns "$bkp_max_turns" --arg max_calls "$bkp_max_calls" \
    --arg proj_settings_saved "$proj_settings_saved" \
    '{timestamp_utc: $ts, templates_backed_up: $templates_backed_up, settings_saved: true, project_settings_saved: ($proj_settings_saved == "true"), project_id: $proj_id, existing_hub: ($existing_hub == "true"), max_duration: $max_dur, max_turns: (if $max_turns != "" then ($max_turns | tonumber) else null end), max_model_calls: (if $max_calls != "" then ($max_calls | tonumber) else null end)}' \
    > "$tmp_mf"; then
    rm -f "$tmp_ps" "$tmp_mf"
    echo "BACKUP FAILED: Could not stage ${dir}/backup-manifest.json." >&2
    exit 1
  fi
  if [[ -n "$tmp_ps" ]]; then
    if ! mv -f "$tmp_ps" "$dir/project_settings.json"; then
      rm -f "$tmp_ps" "$tmp_mf"
      echo "BACKUP FAILED: Could not publish ${dir}/project_settings.json." >&2
      exit 1
    fi
  else
    rm -f "$dir/project_settings.json"
  fi
  if ! mv -f "$tmp_mf" "$dir/backup-manifest.json"; then
    rm -f "$tmp_mf"
    echo "BACKUP FAILED: Could not write ${dir}/backup-manifest.json." >&2
    exit 1
  fi
  rm -f "$dir/.backup-in-progress"
  echo "BACKUP COMPLETE: $dir (templates_backed_up=$pulled, project_settings_saved=$proj_settings_saved)"
}


do_platform_init() {
  # Phase A one-time Hub initialization for 1-Hub->N-Factories deployments (H4, M2).
  do_preflight
  apply_hub_global_governance \
    "${PLATFORM_DEFAULT_MAX_DURATION:-2h}" \
    "${PLATFORM_DEFAULT_MAX_TURNS:-60}" \
    "${PLATFORM_DEFAULT_MAX_MODEL_CALLS:-150}" \
    "${PLATFORM_AUTO_SUSPEND_IDLE:-true}"
  echo "PLATFORM INIT COMPLETE."
}

do_apply() {
  do_preflight
  local KIT_PACK="" KIT_PACK_PREFIX="" KIT_CATALOG_SKILLS_JSON="[]" KIT_FULL_ROLE_TEMPLATES_JSON="[]" repo_cfg
  local CFG_MODE="" CFG_DEPLOY_TARGET="" CFG_EXISTING_HUB="false" CFG_MAX_DURATION="" CFG_MAX_TURNS="" CFG_MAX_MODEL_CALLS="" CFG_AUTO_SUSPEND="true" CFG_EXCLUDE_SKILLS_JSON="[]" CFG_DISABLED_ROLES_JSON="[]" CFG_DEFAULT_HARNESS="antigravity-vertex" CFG_CLAUDE_MG_ENABLED="false" CFG_CLAUDE_REVIEW_MODEL="" CFG_CLAUDE_MODEL_GARDEN_URL="" CFG_GEMINI_LOC="global" CFG_CLAUDE_REG="global" CFG_MONO_ENABLED="false" CFG_INTAKE_ENABLED="false" CFG_KZ_ENABLED="true" CFG_KZ_CRON="" CFG_KZ_TZ="" CFG_KZ_COORD="" CFG_RESOLVED_CI_GATE="verdict-gate"
  eval "$(load_manifest_env "$KIT_DIR/manifest.json" "KIT_PACK,KIT_PACK_PREFIX,KIT_CATALOG_SKILLS_JSON,KIT_FULL_ROLE_TEMPLATES_JSON")"
  local pack_name="$KIT_PACK" pack_prefix="$KIT_PACK_PREFIX"
  repo_cfg="$(parse_repo_cfg "$pack_name")"
  eval "$(load_cfg_env "$repo_cfg" "$pack_prefix" "CFG_MODE,CFG_DEPLOY_TARGET,CFG_EXISTING_HUB,CFG_MAX_DURATION,CFG_MAX_TURNS,CFG_MAX_MODEL_CALLS,CFG_AUTO_SUSPEND,CFG_EXCLUDE_SKILLS_JSON,CFG_DISABLED_ROLES_JSON,CFG_DEFAULT_HARNESS,CFG_CLAUDE_MG_ENABLED,CFG_CLAUDE_REVIEW_MODEL,CFG_CLAUDE_MODEL_GARDEN_URL,CFG_GEMINI_LOC,CFG_CLAUDE_REG,CFG_MONO_ENABLED,CFG_INTAKE_ENABLED,CFG_KZ_ENABLED,CFG_KZ_CRON,CFG_KZ_TZ,CFG_KZ_COORD,CFG_RESOLVED_CI_GATE")"
  local existing_hub_pre="$CFG_EXISTING_HUB"
  if [[ -n "$TARGET_REPO" ]]; then
    check_remote_factory_landed "$repo_cfg"
  fi
  # Enforce lifecycle.never_suspend check on shared Hubs only when apply will actually start a Coordinator (M3).
  if [[ "$existing_hub_pre" == "true" ]] && will_start_coordinator_for_cfg "$pack_prefix" "$repo_cfg"; then
    if [[ "$ALLOW_HUB_EXPERIMENT_ENABLE" == "true" ]]; then
      check_never_suspend_experiment "auto-enable"
    else
      check_never_suspend_experiment "check"
    fi
  fi
  ensure_remote_hub_project "$repo_cfg"

  local mode="$CFG_MODE" max_dur="$CFG_MAX_DURATION" max_turns="$CFG_MAX_TURNS" max_calls="$CFG_MAX_MODEL_CALLS" auto_susp="$CFG_AUTO_SUSPEND" exclude_json="$CFG_EXCLUDE_SKILLS_JSON"

  do_backup

  # 1. Publish pack skills with content-derived prerelease versions and reconcile project-attached skills
  # via exact SkillBaseURI add-before-remove and managed-skills tracking (H3, M-F3-a, M-F3-b).
  local early_proj_id="${RESOLVED_HUB_PROJECT_ID:-}"
  if [[ -z "$early_proj_id" ]]; then
    ensure_fresh_iap_jwt || exit 1
    early_proj_id="$(resolve_project_id "$repo_cfg" || true)"
  fi
  local pack_skill_proj_key="${early_proj_id:-${PROJECT_SLUG:-default}}"
  local existing_skills_json desired_pack_uris_list="" known_pack_bases_list=""
  existing_skills_json="$(scion --format json project skills list "${PROJ_FLAGS[@]}" --hub "$HUB_URL")"
  while IFS=$'\t' read -r sname sver sattach; do
    [[ -n "$sname" ]] || continue
    local skill_dir="$KIT_DIR/skills/$sname"
    [[ -d "$skill_dir" ]] || continue
    known_pack_bases_list+="${known_pack_bases_list:+$'\n'}skill://scion/global/${sname}"
    if scion skills resolve "skill://scion/global/${sname}@${sver}" --hub "$HUB_URL" >/dev/null 2>&1; then
      echo "SKIP publish: ${sname}@${sver} already published in Hub Skill Bank."
    else
      local pub_out="" pub_rc=0
      pub_out="$(scion skills publish "$skill_dir" --scope global --version "$sver" --hub "$HUB_URL" 2>&1)" || pub_rc=$?
      if [[ "$pub_rc" -eq 0 ]]; then
        printf '%s\n' "$pub_out"
      elif grep -qiE '409|conflict|already exists|already published' <<< "$pub_out"; then
        local resolved_after="false"
        for _try in 1 2 3 4 5; do
          if scion skills resolve "skill://scion/global/${sname}@${sver}" --hub "$HUB_URL" >/dev/null 2>&1; then
            resolved_after="true"
            break
          fi
          sleep "${SCION_RETRY_SLEEP_SECONDS:-1}"
        done
        if [[ "$resolved_after" == "true" ]]; then
          echo "SKIP publish (concurrent peer published ${sname}@${sver})."
        else
          printf '%s\n' "$pub_out" >&2
          return "$pub_rc"
        fi
      else
        printf '%s\n' "$pub_out" >&2
        return "$pub_rc"
      fi
    fi
    local is_excluded
    is_excluded="$(jq -r --arg n "$sname" 'index($n) != null' <<< "$exclude_json")"
    if [[ "$sattach" == "true" && "$is_excluded" != "true" ]]; then
      desired_pack_uris_list+="${desired_pack_uris_list:+$'\n'}skill://scion/global/${sname}@${sver}"
    fi
  done < <(jq -r '.skills[] | [.name, .version, ((if has("attach_to_project") then .attach_to_project else true end) | tostring)] | @tsv' "$KIT_DIR/manifest.json")

  local desired_pack_uris_json known_pack_bases_json allowed_pack_bases_json
  desired_pack_uris_json="$(jq -R -s -c 'split("\n") | map(select(length > 0))' <<< "$desired_pack_uris_list")"
  known_pack_bases_json="$(jq -R -s -c 'split("\n") | map(select(length > 0))' <<< "$known_pack_bases_list")"
  allowed_pack_bases_json="$(jq -c 'map("skill://scion/global/" + .)' <<< "${KIT_CATALOG_SKILLS_JSON:-[]}")"
  reconcile_project_skills_section \
    "pack_skills" \
    "$desired_pack_uris_json" \
    "$known_pack_bases_json" \
    "$allowed_pack_bases_json" \
    "skill://scion/global/" \
    "$pack_skill_proj_key" \
    "$existing_skills_json" \
    "${PROJ_FLAGS[@]}"

  # 2. Lint, build, verify_binaries, and digest-pin custom .factory/[<prefix>/]Dockerfile.customer when declared,
  # then materialize Vertex AI project/region + real harness image and sync to Scion Hub.
  build_and_pin_customer_dockerfile "$repo_cfg" "$pack_name" "$pack_prefix"

  local default_harness="$CFG_DEFAULT_HARNESS" claude_mg_enabled="$CFG_CLAUDE_MG_ENABLED" claude_review_model="${CFG_CLAUDE_REVIEW_MODEL:-claude (tier: large from compat.yaml)}" claude_mg_url="${CFG_CLAUDE_MODEL_GARDEN_URL:-https://console.cloud.google.com/vertex-ai/publishers/anthropic/model-garden}" gemini_loc="$CFG_GEMINI_LOC" claude_reg="$CFG_CLAUDE_REG" existing_hub="$CFG_EXISTING_HUB" mono_enabled="$CFG_MONO_ENABLED" inf_proj="" hc_prefix="$pack_prefix"
  local LZ_INFERENCE_PROJECT_ID="" LZ_SANDBOX_PROJECT_ID="" LZ_COORDINATOR_SA_EMAIL="" LZ_WORKER_SA_EMAIL="" LZ_SANDBOX_DEPLOYER_SA_EMAIL="" LZ_SANDBOX_EVALUATOR_SA_EMAIL=""
  hc_prefix="$(compute_effective_hc_prefix "$pack_prefix" "$repo_cfg")"
  if [[ -n "$LANDING_ZONE_JSON" && -f "$LANDING_ZONE_JSON" ]]; then
    eval "$(load_lz_env "$LANDING_ZONE_JSON" "LZ_INFERENCE_PROJECT_ID,LZ_SANDBOX_PROJECT_ID,LZ_COORDINATOR_SA_EMAIL,LZ_WORKER_SA_EMAIL,LZ_SANDBOX_DEPLOYER_SA_EMAIL,LZ_SANDBOX_EVALUATOR_SA_EMAIL")"
    inf_proj="$LZ_INFERENCE_PROJECT_ID"
  fi

  if [[ -d "$KIT_DIR/harness-configs" ]]; then
    # Stage harness configs in project-local .scion/ with --scope global only when the repo has a real linked
    # Scion grove marker so managed-skills.json never misclassifies an unlinked repo on Day 1 or Day 2 (HC13-F6).
    local global_hc_root="${HOME}/.scion/harness-configs"
    local hc_sync_flags=(--global)
    local repo_has_scion_grove="false"
    if [[ -n "$TARGET_REPO" && ( -f "$TARGET_REPO/.scion/settings.yaml" || -f "$TARGET_REPO/.scion/project-id" || -f "$TARGET_REPO/.scion/grove-id" ) ]]; then
      repo_has_scion_grove="true"
      global_hc_root="${TARGET_REPO}/.scion/harness-configs"
      hc_sync_flags=(--scope global)
    fi
    mkdir -p "$global_hc_root"
    for hc_dir in "$KIT_DIR"/harness-configs/*; do
      [[ -d "$hc_dir" && -f "$hc_dir/config.yaml" ]] || continue
      local src_hc_name hc_name img_override=""
      src_hc_name="$(basename "$hc_dir")"
      hc_name="${hc_prefix}-${src_hc_name#"${pack_prefix}-"}"
      if [[ "$src_hc_name" == *"-claude-vertex" && "$claude_mg_enabled" != "true" ]]; then
        echo "SKIP harness-config: $hc_name (harnesses.claude_model_garden_enabled=false; using Vertex AI Gemini 1P)."
        continue
      fi
      if [[ "$src_hc_name" == *"-claude-vertex" ]]; then
        img_override="$HARNESS_IMAGE_CLAUDE"
        echo "VERTEX MODEL GARDEN CHECKPOINT: confirm ${claude_review_model} is manually enabled at ${claude_mg_url}?project=${inf_proj:-YOUR_INFERENCE_PROJECT} (region=${claude_reg})."
      elif [[ "$src_hc_name" == *"-antigravity-vertex" ]]; then
        img_override="$HARNESS_IMAGE_ANTIGRAVITY"
      fi
      rm -rf "${global_hc_root:?}/${hc_name}"
      local base_harness base_yaml_args=()
      base_harness="$("${FDE_PYTHON:-python3}" -c 'import sys, yaml; print((yaml.safe_load(open(sys.argv[1])) or {}).get("harness", ""))' "$hc_dir/config.yaml")"
      if [[ -n "$base_harness" ]] && scion harness-config pull "$base_harness" --to "${global_hc_root}/${hc_name}" --hub "$HUB_URL" >/dev/null 2>&1; then
        base_yaml_args=(--base-harness-yaml "${global_hc_root}/${hc_name}/config.yaml")
      else
        cp -r "$hc_dir" "${global_hc_root}/${hc_name}"
      fi
      "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" \
        --render-harness-src "$hc_dir/config.yaml" \
        --render-harness-dst "${global_hc_root}/${hc_name}/config.yaml" \
        "${base_yaml_args[@]}" \
        --inference-project "$inf_proj" \
        --gemini-location "$gemini_loc" \
        --claude-region "$claude_reg" \
        --pin-image "$img_override"
      local hc_out="" hc_rc=0
      if [[ "$repo_has_scion_grove" == "true" ]]; then
        hc_out="$(cd "$TARGET_REPO" && scion harness-config sync "$hc_name" "${hc_sync_flags[@]}" --hub "$HUB_URL" 2>&1)" || hc_rc=$?
      else
        hc_out="$(scion harness-config sync "$hc_name" "${hc_sync_flags[@]}" --hub "$HUB_URL" 2>&1)" || hc_rc=$?
      fi
      if [[ "$hc_rc" -eq 0 ]]; then
        printf '%s\n' "$hc_out"
      elif grep -qiE '409|conflict|already exists' <<< "$hc_out"; then
        sleep "${SCION_START_RETRY_SLEEP_SECONDS:-2}"
        if [[ "$repo_has_scion_grove" == "true" ]]; then
          (cd "$TARGET_REPO" && scion harness-config sync "$hc_name" "${hc_sync_flags[@]}" --hub "$HUB_URL")
        else
          scion harness-config sync "$hc_name" "${hc_sync_flags[@]}" --hub "$HUB_URL"
        fi
      else
        printf '%s\n' "$hc_out" >&2
        return "$hc_rc"
      fi
    done
    # Sync dedicated heavy tester harness-config when toolchain.tester_dockerfile built HARNESS_IMAGE_TESTER (H2).
    if [[ -n "$HARNESS_IMAGE_TESTER" && -f "$KIT_DIR/harness-configs/${pack_prefix}-antigravity-vertex/config.yaml" ]]; then
      local tester_hc_name="${hc_prefix}-tester-antigravity-vertex"
      local tester_src="$KIT_DIR/harness-configs/${pack_prefix}-antigravity-vertex"
      rm -rf "${global_hc_root:?}/${tester_hc_name}"
      local tester_base_args=()
      if scion harness-config pull "antigravity" --to "${global_hc_root}/${tester_hc_name}" --hub "$HUB_URL" >/dev/null 2>&1; then
        tester_base_args=(--base-harness-yaml "${global_hc_root}/${tester_hc_name}/config.yaml")
      else
        cp -r "$tester_src" "${global_hc_root}/${tester_hc_name}"
      fi
      "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" \
        --render-harness-src "$tester_src/config.yaml" \
        --render-harness-dst "${global_hc_root}/${tester_hc_name}/config.yaml" \
        "${tester_base_args[@]}" \
        --inference-project "$inf_proj" \
        --gemini-location "$gemini_loc" \
        --claude-region "$claude_reg" \
        --pin-image "$HARNESS_IMAGE_TESTER"
      if [[ "$repo_has_scion_grove" == "true" ]]; then
        (cd "$TARGET_REPO" && scion harness-config sync "$tester_hc_name" "${hc_sync_flags[@]}" --hub "$HUB_URL")
      else
        scion harness-config sync "$tester_hc_name" "${hc_sync_flags[@]}" --hub "$HUB_URL"
      fi
      echo "SYNCED TESTER HARNESS-CONFIG: ${tester_hc_name}"
    fi
    # Never overwrite Hub-global default_harness_config on shared Hubs or when using a per-factory custom image (H4, M10).
    if [[ "$existing_hub" == "true" || "$hc_prefix" != "$pack_prefix" ]]; then
      echo "SKIP hub-global default_harness_config update (existing_hub=${existing_hub}, hc_prefix=${hc_prefix}; agents pass --harness-config explicitly)."
    else
      scion hub settings set default_harness_config "${hc_prefix}-${default_harness}" --hub "$HUB_URL"
    fi
  fi

  # 3. Sync templates directly when no --repo is provided. When --repo is set, defer to do_overlay_sync
  # so every enabled template renders in a single atomic pass with role-scoped overlays and worker limits (R2-L2).
  local disabled_roles_json="$CFG_DISABLED_ROLES_JSON"
  if [[ -z "$TARGET_REPO" ]]; then
    for tpl_dir in "$KIT_DIR"/templates/*; do
      [[ -d "$tpl_dir" ]] || continue
      local tname role_short is_disabled
      tname="$(basename "$tpl_dir")"
      role_short="${tname#"${pack_prefix}-"}"
      is_disabled="$(jq -r --arg full "$tname" --arg short "$role_short" 'index($full) != null or index($short) != null' <<< "$disabled_roles_json")"
      if [[ "$is_disabled" == "true" ]]; then
        echo "SKIP template (disabled in roster): $tname"
        continue
      fi
      # Sync explicitly into project scope so sibling factories on a shared Hub never overwrite global templates (P1-8).
      sync_project_template_rendered \
        "$tpl_dir" \
        "$tname" \
        "[]" \
        "$existing_hub" \
        "$max_dur" \
        "$max_turns" \
        "$max_calls" \
        "$KIT_FULL_ROLE_TEMPLATES_JSON" \
        "$exclude_json"
    done
  fi

  # 4. Register and verify factory SAs idempotently (never register sandbox_janitor on the Hub).
  local resolved_proj_id coord_sa="" worker_sa="" deploy_target="$CFG_DEPLOY_TARGET"
  ensure_fresh_iap_jwt || exit 1
  resolved_proj_id="$(resolve_project_id "$repo_cfg")"
  if [[ -n "$resolved_proj_id" ]]; then
    RESOLVED_HUB_PROJECT_ID="$resolved_proj_id"
    export SCION_HUB_PROJECT_ID="$resolved_proj_id"
  fi
  if [[ -n "$LANDING_ZONE_JSON" ]]; then
    local inf_p="$LZ_INFERENCE_PROJECT_ID" sbx_p="$LZ_SANDBOX_PROJECT_ID" dep_sa="$LZ_SANDBOX_DEPLOYER_SA_EMAIL" eval_sa="$LZ_SANDBOX_EVALUATOR_SA_EMAIL"
    coord_sa="$LZ_COORDINATOR_SA_EMAIL"
    worker_sa="$LZ_WORKER_SA_EMAIL"
    [[ -n "$inf_p" && -n "$worker_sa" ]] || { echo "APPLY FAILED: landing-zone outputs must include inference_project_id and worker_sa_email." >&2; exit 1; }

    local id_proj_flags=("${PROJ_FLAGS[@]}")
    if [[ -n "${SCION_HUB_PROJECT_ID:-}" ]]; then
      id_proj_flags=()
    fi
    if [[ -n "$coord_sa" ]]; then
      register_and_verify_sa "$coord_sa" "$inf_p" "factory-coordinator"
    fi
    register_and_verify_sa "$worker_sa" "$inf_p" "factory-worker"
    scion project identity default set "$worker_sa" "${id_proj_flags[@]}" --hub "$HUB_URL"

    if [[ "$mode" == "sandbox-direct" && "$deploy_target" != "none" ]]; then
      [[ -n "$sbx_p" && -n "$dep_sa" ]] || {
        echo "APPLY FAILED: sandbox-direct with deploy_target='${deploy_target:-default}' requires sandbox_project_id and sandbox_deployer_sa_email in landing-zone outputs." >&2
        exit 1
      }
      register_and_verify_sa "$dep_sa" "$sbx_p" "${pack_prefix}-deployer"
      if [[ -n "$eval_sa" ]]; then
        register_and_verify_sa "$eval_sa" "$sbx_p" "${pack_prefix}-evaluator"
      elif [[ "$pack_name" != "generic" ]]; then
        echo "APPLY FAILED: pack '${pack_name}' in sandbox-direct mode requires sandbox_evaluator_sa_email." >&2
        exit 1
      fi
    else
      echo "SKIP Sandbox Deployer/Evaluator SA registration (mode=${mode}, deploy_target=${deploy_target:-default})."
    fi
  fi

  # 5. Apply Hub-global security, FinOps, and telemetry settings ONLY on dedicated Hubs (existing_hub=false, H4).
  # On shared Hubs (existing_hub=true), preserve Hub globals and apply per-project cost ceilings fail-closed (M1).
  local proj_limit_target="${PROJECT_SLUG:-${RESOLVED_HUB_PROJECT_ID:-${resolved_proj_id:-}}}"
  local isolated_hc=""
  if [[ "$hc_prefix" != "$pack_prefix" ]]; then
    isolated_hc="${hc_prefix}-${default_harness}"
  fi
  if [[ "$existing_hub" == "true" ]]; then
    echo "SKIP Hub-global settings, experiments, and telemetry updates (existing_hub=true; managed once via platform-init)."
    apply_project_scoped_limits "$proj_limit_target" "$max_dur" "$max_turns" "$max_calls" "$isolated_hc"
  else
    apply_hub_global_governance "$max_dur" "$max_turns" "$max_calls" "$auto_susp"
    # Clear any legacy project defaultMax* clamps left behind from a prior existing_hub=true apply (M-F2-a).
    clear_legacy_project_limit_clamps "$proj_limit_target" "$max_dur" "$max_turns" "$max_calls" "false"
    # Set project-scoped default_harness_config on dedicated Hubs when custom images isolate hc_prefix (TB-F4, M4).
    if [[ -n "$isolated_hc" ]]; then
      set_project_default_harness_config "$proj_limit_target" "$isolated_hc" "warn"
    fi
  fi
  # Reconcile project-scoped Scion native token budgets on both dedicated and shared Hubs (ADR-026, fail-closed H1).
  local tb_proj_id="${RESOLVED_HUB_PROJECT_ID:-${resolved_proj_id:-}}"
  if [[ -z "$tb_proj_id" && -n "$PROJECT_SLUG" ]]; then
    ensure_fresh_iap_jwt || exit 1
    tb_proj_id="$(resolve_project_id "$repo_cfg")"
  fi
  if ! reconcile_project_token_budgets "$repo_cfg" "$tb_proj_id"; then
    echo "APPLY FAILED: limits.token_budgets declared or stale caps could not be reconciled (export SCION_HUB_TOKEN with quota:read/create/update scopes or pass --allow-missing-project-limits)." >&2
    exit 1
  fi
  # Reconcile project-scoped Scion native agent quotas without tokenAction (omitted stays untouched, null deletes, 0 sets unlimited).
  if ! reconcile_project_agent_quotas "$repo_cfg" "$tb_proj_id"; then
    echo "APPLY FAILED: limits.max_agents_per_project or limits.max_never_suspend_agents_per_project could not be reconciled (export SCION_HUB_TOKEN with quota:read/create/update/delete scopes or pass --allow-missing-project-limits)." >&2
    exit 1
  fi

  # Set project-scope Vertex AI env vars (--always) via native Scion CLI (fallback to REST PUT only if CLI lacks --always)
  # so container-side harness provisioners receive inference_project_id across Lite VM and GKE topologies (HC-01 F24, HC-02 F8).
  if [[ -n "$inf_proj" ]]; then
    local proj_id="${RESOLVED_HUB_PROJECT_ID:-${resolved_proj_id:-}}"
    if [[ -z "$proj_id" && -n "$PROJECT_SLUG" ]]; then
      ensure_fresh_iap_jwt || exit 1
      proj_id="$(resolve_project_id "$repo_cfg")"
    fi
    local env_target="${PROJECT_SLUG:-$proj_id}"
    if [[ -n "$env_target" ]]; then
      local kv k v env_payload
      for kv in "GOOGLE_CLOUD_PROJECT=${inf_proj}" "GOOGLE_CLOUD_QUOTA_PROJECT=${inf_proj}" "GOOGLE_CLOUD_LOCATION=${gemini_loc}" "GOOGLE_GENAI_USE_VERTEXAI=true" "AGY_ADC_AUTH=true"; do
        k="${kv%%=*}"; v="${kv#*=}"
        if scion hub env set --project="$env_target" --always "${k}=${v}" --hub "$HUB_URL" >/dev/null 2>&1; then
          echo "SET PROJECT ENV: ${k}=${v}"
        elif [[ -n "$proj_id" ]] && has_hub_api_auth; then
          env_payload="$(jq -n --arg val "$v" '{value:$val,injectionMode:"always"}')"
          if hub_api_request "PUT" "/api/v1/projects/${proj_id}/env/${k}" "$env_payload" && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
            echo "SET PROJECT ENV: ${k}=${v}"
          else
            echo "WARNING: Failed to set project env ${k} via REST fallback (HTTP ${HUB_HTTP_STATUS:-err})." >&2
          fi
        else
          echo "WARNING: Failed to set project env ${k} via 'scion hub env set' and SCION_HUB_TOKEN is unset for REST fallback." >&2
        fi
      done
    fi
    if [[ -n "$proj_id" ]]; then
      warn_github_token_injection_mode "$proj_id"
      ensure_delta_watcher_hub_rbac "$proj_id" "$CFG_INTAKE_ENABLED"
    fi
  fi

  if [[ -n "$TARGET_REPO" ]]; then
    do_overlay_sync
  fi
  if [[ "${PROJECT_LIMIT_CLAMPS_PRESERVED:-false}" == "true" ]] && will_start_coordinator_for_cfg "$pack_prefix" "$repo_cfg"; then
    echo "APPLY FAILED: Refusing to start Coordinator while --preserve-project-limit-clamps kept project defaultMax* clamps active on '${proj_limit_target}' (R2-H1)." >&2
    echo "  Pass --no-start-coordinator or clear the clamps first: scion project settings unset --project=${proj_limit_target} default_max_duration default_max_turns default_max_model_calls --hub \"${CANONICAL_HUB_URL:-$HUB_URL}\"" >&2
    exit 1
  fi
  # Start Coordinator before scheduling recurring messages targeting it (Scion v0.4.0 validates agent existence, HC13-F4).
  ensure_coordinator_started "$pack_prefix" "$default_harness" "$repo_cfg" "${coord_sa:-$worker_sa}" "$hc_prefix"

  # 6. Schedule daily closed-loop Kaizen by default on every project (sibling-safe in monorepos/shared Hubs, H3).
  ensure_kaizen_schedule \
    "$pack_prefix" \
    "$CFG_KZ_ENABLED" \
    "$CFG_KZ_CRON" \
    "$CFG_KZ_TZ" \
    "$CFG_KZ_COORD" \
    "$existing_hub" \
    "$mono_enabled"
  warn_adk_ge_license_preflight "$pack_name"
  print_github_ci_variables "$pack_name" "$CFG_RESOLVED_CI_GATE"
  print_delta_watcher_alignment "$repo_cfg" "$pack_prefix" "${resolved_proj_id:-}"
  echo "APPLY COMPLETE."
}

do_overlay_sync() {
  [[ -n "$TARGET_REPO" ]] || { echo "--repo is required for overlay-sync" >&2; exit 2; }
  local KIT_PACK="" KIT_PACK_PREFIX="" KIT_PACK_SKILLS_JSON="[]" KIT_FULL_ROLE_TEMPLATES_JSON="[]"
  local CFG_DISABLED_ROLES_JSON="[]" CFG_EXCLUDE_SKILLS_JSON="[]" CFG_EXISTING_HUB="false" CFG_MAX_DURATION="2h" CFG_MAX_TURNS="60" CFG_MAX_MODEL_CALLS="150"
  local repo_cfg proj_id existing_skills_json count=0
  eval "$(load_manifest_env "$KIT_DIR/manifest.json" "KIT_PACK,KIT_PACK_PREFIX,KIT_PACK_SKILLS_JSON,KIT_FULL_ROLE_TEMPLATES_JSON")"
  local pack_name="$KIT_PACK" pack_prefix="$KIT_PACK_PREFIX" pack_skills_json="$KIT_PACK_SKILLS_JSON"
  repo_cfg="$(parse_repo_cfg "$pack_name")"
  eval "$(load_cfg_env "$repo_cfg" "$pack_prefix" "CFG_DISABLED_ROLES_JSON,CFG_EXCLUDE_SKILLS_JSON,CFG_EXISTING_HUB,CFG_MAX_DURATION,CFG_MAX_TURNS,CFG_MAX_MODEL_CALLS")"
  local disabled_roles_json="$CFG_DISABLED_ROLES_JSON"

  # Scion v0.4 requires the Hub project UUID in project-scoped skill URIs:
  # skill://scion/project/<project_id>/<name>@<version> (HC-03 F2, P0-2).
  ensure_fresh_iap_jwt || exit 1
  proj_id="$(resolve_project_id "$repo_cfg")"
  if [[ -n "$proj_id" ]]; then
    RESOLVED_HUB_PROJECT_ID="$proj_id"
    export SCION_HUB_PROJECT_ID="$proj_id"
    if [[ "${#PROJ_FLAGS[@]}" -eq 0 ]]; then
      PROJ_FLAGS=(--project "$proj_id")
    fi
  fi
  local ov_proj_flags=("${PROJ_FLAGS[@]}")
  if [[ -n "${SCION_HUB_PROJECT_ID:-}" ]]; then
    ov_proj_flags=()
  fi
  # Fail closed if project skills list fails so transient errors never wipe managed-skills state (Rule 11).
  existing_skills_json="$(scion --format json project skills list "${ov_proj_flags[@]}" --hub "$HUB_URL")"

  local role_map_dir role_map_tsv desired_overlay_uris_list="" known_overlay_bases_list=""
  role_map_dir="$(mktemp -d)"
  TMP_CLEANUP_DIRS+=("$role_map_dir")
  role_map_tsv="${role_map_dir}/role_uris.tsv"
  : > "$role_map_tsv"

  while IFS=$'\t' read -r rel_dir sver roles_json; do
    [[ -n "$rel_dir" ]] || continue
    local sdir="$TARGET_REPO/$rel_dir"
    [[ -d "$sdir" ]] || { echo "Missing declared overlay skill directory: $sdir" >&2; exit 1; }
    "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" \
      --check-overlay-skill "$sdir" \
      --pack-skills-json "$pack_skills_json" \
      --roles-json "${roles_json:-[]}" \
      --pack "$pack_name"
    local sname derived_ver base_uri uri role_count
    sname="$(basename "$sdir")"
    derived_ver="$("${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --derive-skill-version "$sdir" --base-version "$sver")"
    if [[ -n "$proj_id" ]]; then
      base_uri="skill://scion/project/${proj_id}/${sname}"
    else
      base_uri="skill://scion/project/${sname}"
    fi
    uri="${base_uri}@${derived_ver}"
    known_overlay_bases_list+="${known_overlay_bases_list:+$'\n'}${base_uri}"
    if scion skills resolve "$uri" --hub "$HUB_URL" >/dev/null 2>&1; then
      echo "SKIP overlay publish: ${sname}@${derived_ver} already published."
    elif [[ "${DRY_RUN:-false}" == "true" ]]; then
      echo "DRY-RUN overlay publish: ${sname}@${derived_ver} (${rel_dir}, scope=project)"
    else
      local ov_pub_out="" ov_pub_rc=0
      ov_pub_out="$(scion skills publish "$sdir" --scope project --version "$derived_ver" "${ov_proj_flags[@]}" --hub "$HUB_URL" 2>&1)" || ov_pub_rc=$?
      if [[ "$ov_pub_rc" -eq 0 ]]; then
        [[ -n "$ov_pub_out" ]] && printf '%s\n' "$ov_pub_out"
      elif grep -qiE '409|conflict|already exists|already published' <<< "$ov_pub_out"; then
        echo "SKIP overlay publish (concurrent peer published ${sname}@${derived_ver})."
      else
        printf '%s\n' "$ov_pub_out" >&2
        return "$ov_pub_rc"
      fi
    fi
    role_count="$(jq 'length' <<< "${roles_json:-[]}")"
    if [[ "$role_count" -eq 0 ]]; then
      desired_overlay_uris_list+="${desired_overlay_uris_list:+$'\n'}${uri}"
    else
      # Role-scoped overlay skills stay out of project-wide injection and bind only to matching templates (--scope project).
      local target_role
      while IFS= read -r target_role; do
        [[ -n "$target_role" ]] || continue
        printf '%s\t%s\n' "$target_role" "$uri" >> "$role_map_tsv"
      done < <(jq -r '.[]' <<< "$roles_json")
    fi
    count=$((count + 1))
  done < <(jq -r '.overlay_skills[] | [.dir, .version, ((.roles // []) | tojson)] | @tsv' <<< "$repo_cfg")

  local ov_proj_key="${proj_id:-${PROJECT_SLUG:-default}}"
  local ov_allowed_prefix="skill://scion/project/"
  if [[ -n "$proj_id" ]]; then
    ov_allowed_prefix="skill://scion/project/${proj_id}/"
  fi
  local desired_overlay_uris_json known_overlay_bases_json
  desired_overlay_uris_json="$(jq -R -s -c 'split("\n") | map(select(length > 0))' <<< "$desired_overlay_uris_list")"
  known_overlay_bases_json="$(jq -R -s -c 'split("\n") | map(select(length > 0))' <<< "$known_overlay_bases_list")"
  reconcile_project_skills_section \
    "overlay_skills" \
    "$desired_overlay_uris_json" \
    "$known_overlay_bases_json" \
    "[]" \
    "$ov_allowed_prefix" \
    "$ov_proj_key" \
    "$existing_skills_json" \
    "${ov_proj_flags[@]}"

  # Re-render ALL enabled templates via the unified renderer so standalone overlay-sync preserves
  # shared-Hub worker max_* limits and clears stale role-scoped overlay URIs on roles: [x] -> [] flips (H2).
  local role_map_json="{}"
  if [[ -s "$role_map_tsv" ]]; then
    role_map_json="$("${FDE_PYTHON:-python3}" - "$role_map_tsv" "$pack_prefix" <<'PYEOF'
import collections, json, sys
by_tpl = collections.defaultdict(list)
prefix = sys.argv[2]
with open(sys.argv[1], encoding="utf-8") as fh:
    for line in fh:
        parts = line.rstrip("\n").split("\t")
        if len(parts) != 2:
            continue
        role, uri = parts
        tname = role if role.startswith(f"{prefix}-") else f"{prefix}-{role}"
        if uri not in by_tpl[tname]:
            by_tpl[tname].append(uri)
print(json.dumps(dict(by_tpl)))
PYEOF
    )"
  fi

  local existing_tpl_names_json=""
  if [[ "${DRY_RUN:-false}" == "true" ]]; then
    local tpl_list_raw="" tpl_list_rc=0
    tpl_list_raw="$(scion --format json templates list --all ${PROJ_FLAGS[@]+"${PROJ_FLAGS[@]}"} --hub "$HUB_URL" 2>/dev/null)" || tpl_list_rc=$?
    if [[ "$tpl_list_rc" -eq 0 && -n "${tpl_list_raw//[[:space:]]/}" ]] && jq -e 'type == "array" or type == "object"' <<< "$tpl_list_raw" >/dev/null 2>&1; then
      existing_tpl_names_json="$(jq -c '(if type == "array" then . else (.templates // .items // []) end) | map(select((.scope // "project") == "project") | (.name // .slug // empty))' <<< "$tpl_list_raw" 2>/dev/null || echo "")"
    else
      echo "WARNING: Could not list existing templates for dry-run comparison (rc=${tpl_list_rc}). Reporting template actions as [sync]." >&2
    fi
  fi

  local tpl_dir tname role_short is_disabled uris_json tpl_action_hint
  for tpl_dir in "$KIT_DIR"/templates/*; do
    [[ -d "$tpl_dir" ]] || continue
    tname="$(basename "$tpl_dir")"
    role_short="${tname#"${pack_prefix}-"}"
    is_disabled="$(jq -r --arg full "$tname" --arg short "$role_short" 'index($full) != null or index($short) != null' <<< "$disabled_roles_json")"
    uris_json="$(jq -c --arg t "$tname" '.[$t] // []' <<< "$role_map_json")"
    if [[ "$is_disabled" == "true" ]]; then
      echo "SKIP template (disabled in roster): $tname"
      if [[ "$uris_json" != "[]" ]]; then
        echo "SKIP role-scoped overlay sync (disabled in roster): $tname"
      fi
      continue
    fi
    tpl_action_hint="sync"
    if [[ -n "$existing_tpl_names_json" ]]; then
      if [[ "$(jq -r --arg t "$tname" 'index($t) != null' <<< "$existing_tpl_names_json")" == "true" ]]; then
        tpl_action_hint="update"
      else
        tpl_action_hint="create"
      fi
    fi
    sync_project_template_rendered \
      "$tpl_dir" \
      "$tname" \
      "$uris_json" \
      "$CFG_EXISTING_HUB" \
      "$CFG_MAX_DURATION" \
      "$CFG_MAX_TURNS" \
      "$CFG_MAX_MODEL_CALLS" \
      "$KIT_FULL_ROLE_TEMPLATES_JSON" \
      "$CFG_EXCLUDE_SKILLS_JSON" \
      "$tpl_action_hint"
    if [[ "$uris_json" != "[]" ]]; then
      if [[ "${DRY_RUN:-false}" == "true" ]]; then
        echo "DRY-RUN ROLE-SCOPED OVERLAY SKILLS: ${tname} <- ${uris_json}"
      else
        echo "ATTACHED ROLE-SCOPED OVERLAY SKILLS: ${tname} <- ${uris_json}"
      fi
    fi
  done

  if [[ "${DRY_RUN:-false}" == "true" ]]; then
    echo "OVERLAY SYNC DRY-RUN COMPLETE (skills_checked=$count, no changes applied)."
  else
    echo "OVERLAY SYNC COMPLETE (skills_synced=$count)."
  fi
}

_apply_unmeasured_policy_rollback() {
  # Restores or unsets usageUnmeasuredPolicy separately from core keys so HTTP 412 (experiment_disabled)
  # for tokenomics.token_budgets degrades to a warning without masking HTTP 403 or other failures (F2, C).
  local op="$1" restored="$2" core_done="$3" val="${4:-}"
  local rc_out="" rc_code=0 verb="restoring"
  if [[ "$op" == "set" ]]; then
    rc_out="$(scion project settings set "${PROJ_FLAGS[@]}" usageUnmeasuredPolicy "$val" --hub "$HUB_URL" 2>&1)" || rc_code=$?
  else
    verb="unsetting"
    rc_out="$(scion project settings unset "${PROJ_FLAGS[@]}" usageUnmeasuredPolicy --hub "$HUB_URL" 2>&1)" || rc_code=$?
  fi
  if [[ "$rc_code" -eq 0 ]]; then
    return 0
  fi
  if grep -qi 'experiment_disabled' <<< "$rc_out" \
    && grep -qi 'tokenomics\.token_budgets' <<< "$rc_out" \
    && grep -q '412' <<< "$rc_out" \
    && ! grep -qiE '403|permission denied|forbidden' <<< "$rc_out"; then
    echo "WARNING: Skipped ${verb} usageUnmeasuredPolicy because Hub experiment tokenomics.token_budgets is disabled (HTTP 412). Templates and core settings were restored." >&2
    return 2
  fi
  echo "ROLLBACK FAILED (templates restored=${restored}; core settings done=${core_done}; usageUnmeasuredPolicy ${op} failed): $(redact_cli_err "$rc_out")" >&2
  return 1
}

do_rollback() {
  [[ -n "$BACKUP_DIR" && ! -L "$BACKUP_DIR" && -d "$BACKUP_DIR/templates" && ! -L "$BACKUP_DIR/templates" ]] || {
    echo "--backup-dir (non-symlink directory containing templates/) is required for rollback" >&2
    exit 2
  }
  if [[ -e "$BACKUP_DIR/.backup-in-progress" || -L "$BACKUP_DIR/.backup-in-progress" ]]; then
    echo "ROLLBACK FAILED: backup directory ${BACKUP_DIR} contains an incomplete or interrupted backup (.backup-in-progress)." >&2
    exit 1
  fi
  if [[ -L "$BACKUP_DIR/backup-manifest.json" || -L "$BACKUP_DIR/project_settings.json" ]]; then
    echo "ROLLBACK FAILED: refusing symlinked metadata file inside ${BACKUP_DIR} (INV-17)." >&2
    exit 1
  fi
  if [[ -d "$BACKUP_DIR/backup-manifest.json" || -d "$BACKUP_DIR/project_settings.json" ]]; then
    echo "ROLLBACK FAILED: refusing directory at metadata file path inside ${BACKUP_DIR}." >&2
    exit 1
  fi
  local KIT_PACK="" KIT_PACK_PREFIX="" KIT_FULL_ROLE_TEMPLATES_JSON="[]"
  eval "$(load_manifest_env "$KIT_DIR/manifest.json" "KIT_PACK,KIT_PACK_PREFIX,KIT_FULL_ROLE_TEMPLATES_JSON")"
  local rb_proj_id="" manifest_pid="" effective_rb_pid=""
  local rb_existing_hub="false" rb_has_existing_hub_field="false" rb_max_dur="" rb_max_turns="" rb_max_calls="" rb_exclude_json="[]"
  local rb_has_proj_settings_field="false" rb_proj_settings_saved="false"
  if [[ -f "$BACKUP_DIR/backup-manifest.json" ]]; then
    if ! jq -s -e 'length == 1 and (.[0] | type == "object")' "$BACKUP_DIR/backup-manifest.json" >/dev/null 2>&1; then
      echo "ROLLBACK FAILED: ${BACKUP_DIR}/backup-manifest.json is corrupt or not a single JSON object." >&2
      exit 1
    fi
    if ! jq -e '((has("project_settings_saved") | not) or (.project_settings_saved | type == "boolean")) and ((has("existing_hub") | not) or (.existing_hub | type == "boolean"))' "$BACKUP_DIR/backup-manifest.json" >/dev/null 2>&1; then
      echo "ROLLBACK FAILED: ${BACKUP_DIR}/backup-manifest.json has non-boolean existing_hub or project_settings_saved." >&2
      exit 1
    fi
    manifest_pid="$(jq -r '.project_id // empty' "$BACKUP_DIR/backup-manifest.json")" || exit 1
    rb_has_existing_hub_field="$(jq -r 'has("existing_hub")' "$BACKUP_DIR/backup-manifest.json")" || exit 1
    rb_existing_hub="$(jq -r 'if .existing_hub == true then "true" else "false" end' "$BACKUP_DIR/backup-manifest.json")" || exit 1
    rb_has_proj_settings_field="$(jq -r 'has("project_settings_saved")' "$BACKUP_DIR/backup-manifest.json")" || exit 1
    rb_proj_settings_saved="$(jq -r 'if .project_settings_saved == true then "true" else "false" end' "$BACKUP_DIR/backup-manifest.json")" || exit 1
    rb_max_dur="$(jq -r '.max_duration // empty' "$BACKUP_DIR/backup-manifest.json")" || exit 1
    rb_max_turns="$(jq -r '.max_turns // empty' "$BACKUP_DIR/backup-manifest.json")" || exit 1
    rb_max_calls="$(jq -r '.max_model_calls // empty' "$BACKUP_DIR/backup-manifest.json")" || exit 1
    if [[ -n "$manifest_pid" ]]; then
      validate_uuid_or_fail "$manifest_pid" "do_rollback (backup-manifest.json)" || exit 1
    fi
  fi
  if [[ -n "$TARGET_REPO" && ( -n "$CONFIG_PATH" || -f "$TARGET_REPO/.factory/factory.yaml" || -f "$TARGET_REPO/.factory/hub-project.yaml" ) ]]; then
    local rb_cfg CFG_EXISTING_HUB="false" CFG_MAX_DURATION="" CFG_MAX_TURNS="" CFG_MAX_MODEL_CALLS="" CFG_EXCLUDE_SKILLS_JSON="[]"
    rb_cfg="$(parse_repo_cfg "$KIT_PACK")"
    eval "$(load_cfg_env "$rb_cfg" "$KIT_PACK_PREFIX" "CFG_EXISTING_HUB,CFG_MAX_DURATION,CFG_MAX_TURNS,CFG_MAX_MODEL_CALLS,CFG_EXCLUDE_SKILLS_JSON")"
    rb_existing_hub="$CFG_EXISTING_HUB"
    rb_max_dur="$CFG_MAX_DURATION"
    rb_max_turns="$CFG_MAX_TURNS"
    rb_max_calls="$CFG_MAX_MODEL_CALLS"
    rb_exclude_json="$CFG_EXCLUDE_SKILLS_JSON"
    ensure_fresh_iap_jwt || exit 1
    rb_proj_id="$(resolve_project_id "$rb_cfg")"
  else
    if [[ "$rb_has_existing_hub_field" != "true" ]]; then
      echo "WARNING: Legacy backup-manifest.json lacks 'existing_hub' metadata (R2-L3). On shared Hubs, re-run rollback with --repo <target-repo-dir> so worker limits are re-stamped onto restored templates." >&2
    fi
    if [[ -n "$PROJECT_SLUG" ]]; then
      # Never let cwd ./.scion override an explicit --project <slug> when running rollback without --repo (N-3).
      if is_valid_uuid "$PROJECT_SLUG"; then
        rb_proj_id="$PROJECT_SLUG"
      elif has_hub_api_auth; then
        ensure_fresh_iap_jwt || exit 1
        rb_proj_id="$(SIBLING_ROOT_SETTINGS_IGNORED="true" resolve_project_id)"
      fi
    fi
  fi
  # Refuse mismatch when operator supplies an explicit --project UUID differing from the resolved repo project (GPT#B).
  if [[ -n "$PROJECT_SLUG" ]] && is_valid_uuid "$PROJECT_SLUG" && [[ -n "$rb_proj_id" && "$PROJECT_SLUG" != "$rb_proj_id" ]]; then
    echo "ROLLBACK FAILED: explicit --project UUID '${PROJECT_SLUG}' conflicts with resolved repository project '${rb_proj_id}'." >&2
    exit 1
  fi
  # Refuse cross-factory rollback when backup-manifest.json belongs to a different Hub project UUID (M-3).
  if [[ -n "$manifest_pid" && -n "$rb_proj_id" && "$manifest_pid" != "$rb_proj_id" ]]; then
    echo "ROLLBACK FAILED: Backup manifest project_id '${manifest_pid}' conflicts with target project '${rb_proj_id}'." >&2
    exit 1
  fi
  if [[ "$rb_existing_hub" == "true" && ( -z "$rb_max_dur" || -z "$rb_max_turns" || -z "$rb_max_calls" ) ]]; then
    echo "ROLLBACK FAILED: Shared-Hub rollback requires worker limits from --repo factory.yaml or backup-manifest.json so restored worker templates stay capped (H2)." >&2
    exit 1
  fi
  # Keep explicit --project <slug> authoritative when tokenless rollback has no verified UUID (N-3).
  if [[ -n "$PROJECT_SLUG" && -z "$rb_proj_id" ]]; then
    PROJ_FLAGS=(--project "$PROJECT_SLUG")
  else
    effective_rb_pid="${rb_proj_id:-$manifest_pid}"
    if [[ -n "$effective_rb_pid" ]]; then
      validate_uuid_or_fail "$effective_rb_pid" "do_rollback" || exit 1
      RESOLVED_HUB_PROJECT_ID="$effective_rb_pid"
      export SCION_HUB_PROJECT_ID="$effective_rb_pid"
      PROJ_FLAGS=(--project "$effective_rb_pid")
    fi
  fi
  # Plan and validate project settings restore completely before running any templates sync mutation.
  local core_set_args=() core_set_keys=() core_unset_args=() clamp_notes=()
  local unmeasured_set_val="" unmeasured_unset="false" settings_skip_warn="" settings_changed=0
  if [[ "$rb_proj_settings_saved" == "true" ]]; then
    if [[ ! -f "$BACKUP_DIR/project_settings.json" ]]; then
      echo "ROLLBACK FAILED: backup-manifest.json declares project_settings_saved=true but project_settings.json is missing." >&2
      exit 1
    fi
    if [[ -z "$manifest_pid" ]]; then
      echo "ROLLBACK FAILED: cannot restore project settings without a recorded project_id UUID in backup-manifest.json." >&2
      exit 1
    fi
    if [[ -z "$effective_rb_pid" || "$effective_rb_pid" != "$manifest_pid" || "${#PROJ_FLAGS[@]}" -eq 0 ]]; then
      echo "ROLLBACK FAILED: cannot verify target project UUID before restoring project_settings.json (pass --project <UUID>, --repo, or Hub API auth to resolve a slug)." >&2
      exit 1
    fi
    local live_ps="" live_ps_err="" ps_err_file="" live_ps_rc=0 ps_plan="" ps_plan_err="" ps_plan_rc=0
    ps_err_file="$(mktemp)"
    live_ps="$(scion project settings get "${PROJ_FLAGS[@]}" --format json --hub "$HUB_URL" 2>"$ps_err_file")" || live_ps_rc=$?
    live_ps_err="$(cat "$ps_err_file" 2>/dev/null || true)"
    rm -f "$ps_err_file"
    if [[ "$live_ps_rc" -ne 0 ]]; then
      echo "ROLLBACK FAILED: Could not inspect live project settings before restore: $(redact_cli_err "${live_ps_err:-$live_ps}")" >&2
      exit 1
    fi
    ps_err_file="$(mktemp)"
    ps_plan="$("${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --plan-settings-restore --backup-settings "$BACKUP_DIR/project_settings.json" <<< "$live_ps" 2>"$ps_err_file")" || ps_plan_rc=$?
    ps_plan_err="$(cat "$ps_err_file" 2>/dev/null || true)"
    rm -f "$ps_err_file"
    if [[ "$ps_plan_rc" -ne 0 ]]; then
      echo "ROLLBACK FAILED: Could not plan project settings restore: $(redact_cli_err "${ps_plan_err:-$ps_plan}")" >&2
      exit 1
    fi
    local set_lines="" unset_lines="" clamp_lines="" sk="" sv="" uk="" cn=""
    set_lines="$(jq -r '(.set_pairs // [])[] | [.key, .value] | @tsv' <<< "$ps_plan")" || {
      echo "ROLLBACK FAILED: Could not decode set_pairs from project settings restore plan." >&2
      exit 1
    }
    unset_lines="$(jq -r '(.unset_keys // [])[]' <<< "$ps_plan")" || {
      echo "ROLLBACK FAILED: Could not decode unset_keys from project settings restore plan." >&2
      exit 1
    }
    clamp_lines="$(jq -r '(.restored_limit_clamps // [])[]' <<< "$ps_plan")" || {
      echo "ROLLBACK FAILED: Could not decode restored_limit_clamps from project settings restore plan." >&2
      exit 1
    }
    while IFS=$'\t' read -r sk sv; do
      [[ -n "$sk" ]] || continue
      if [[ "$sk" == "usageUnmeasuredPolicy" ]]; then
        unmeasured_set_val="$sv"
      else
        core_set_args+=("$sk" "$sv")
        core_set_keys+=("$sk")
      fi
    done <<< "$set_lines"
    while IFS= read -r uk; do
      [[ -n "$uk" ]] || continue
      if [[ "$uk" == "usageUnmeasuredPolicy" ]]; then
        unmeasured_unset="true"
      else
        core_unset_args+=("$uk")
      fi
    done <<< "$unset_lines"
    while IFS= read -r cn; do
      [[ -n "$cn" ]] && clamp_notes+=("$cn")
    done <<< "$clamp_lines"
  elif [[ -f "$BACKUP_DIR/project_settings.json" ]]; then
    settings_skip_warn="WARNING: Ignoring unrecorded or stale project_settings.json because backup-manifest.json does not declare project_settings_saved=true (restored templates only)."
  elif [[ "$rb_has_proj_settings_field" == "true" ]]; then
    settings_skip_warn="WARNING: Backup recorded project_settings_saved=false (restored templates only). Hub-wide gcp_iam.txt and agent_defaults.txt stay audit-only."
  else
    settings_skip_warn="WARNING: Backup lacks project_settings.json (restored templates only). Hub-wide gcp_iam.txt and agent_defaults.txt stay audit-only."
  fi
  local restored=0
  for tpl_dir in "$BACKUP_DIR"/templates/*; do
    [[ -d "$tpl_dir" ]] || continue
    local tname
    tname="$(basename "$tpl_dir")"
    sync_project_template_rendered \
      "$tpl_dir" \
      "$tname" \
      "[]" \
      "$rb_existing_hub" \
      "${rb_max_dur:-2h}" \
      "${rb_max_turns:-60}" \
      "${rb_max_calls:-150}" \
      "$KIT_FULL_ROLE_TEMPLATES_JSON" \
      "$rb_exclude_json"
    restored=$((restored + 1))
  done
  if [[ "$restored" -eq 0 ]]; then
    echo "ROLLBACK FAILED: backup at $BACKUP_DIR contains 0 backed-up templates (first-install backup cannot roll back automatically)." >&2
    exit 1
  fi
  local settings_status="skipped"
  if [[ "$rb_proj_settings_saved" == "true" ]]; then
    local rc_out="" rc_code=0
    if [[ "${#core_set_args[@]}" -gt 0 ]]; then
      rc_code=0
      rc_out="$(scion project settings set "${PROJ_FLAGS[@]}" "${core_set_args[@]}" --hub "$HUB_URL" 2>&1)" || rc_code=$?
      if [[ "$rc_code" -ne 0 ]]; then
        echo "ROLLBACK FAILED (templates restored=${restored}; core project settings set failed for keys: ${core_set_keys[*]}): $(redact_cli_err "$rc_out")" >&2
        exit 1
      fi
      settings_changed=$((settings_changed + ${#core_set_keys[@]}))
    fi
    if [[ "${#core_unset_args[@]}" -gt 0 ]]; then
      rc_code=0
      rc_out="$(scion project settings unset "${PROJ_FLAGS[@]}" "${core_unset_args[@]}" --hub "$HUB_URL" 2>&1)" || rc_code=$?
      if [[ "$rc_code" -ne 0 ]]; then
        echo "ROLLBACK FAILED (templates restored=${restored}; core set done=${settings_changed}; core unset failed for keys: ${core_unset_args[*]}): $(redact_cli_err "$rc_out")" >&2
        exit 1
      fi
      settings_changed=$((settings_changed + ${#core_unset_args[@]}))
    fi
    # Apply usageUnmeasuredPolicy separately because Scion returns HTTP 412 (experiment_disabled) when tokenomics.token_budgets is off.
    if [[ -n "$unmeasured_set_val" ]]; then
      rc_code=0
      _apply_unmeasured_policy_rollback "set" "$restored" "$settings_changed" "$unmeasured_set_val" || rc_code=$?
      if [[ "$rc_code" -eq 0 ]]; then
        settings_changed=$((settings_changed + 1))
      elif [[ "$rc_code" -ne 2 ]]; then
        exit 1
      fi
    elif [[ "$unmeasured_unset" == "true" ]]; then
      rc_code=0
      _apply_unmeasured_policy_rollback "unset" "$restored" "$settings_changed" || rc_code=$?
      if [[ "$rc_code" -eq 0 ]]; then
        settings_changed=$((settings_changed + 1))
      elif [[ "$rc_code" -ne 2 ]]; then
        exit 1
      fi
    fi
    if [[ "${#clamp_notes[@]}" -gt 0 ]]; then
      local clamp_note=""
      for clamp_note in "${clamp_notes[@]}"; do
        echo "WARNING: Restored pre-backup project limit clamp ${clamp_note}. Review ADR-019 clamps before restarting the Coordinator (fde-factory doctor fails shared-Hub projects with active defaultMax* clamps)." >&2
      done
    fi
    settings_status="$settings_changed"
  else
    echo "$settings_skip_warn" >&2
  fi
  echo "ROLLBACK COMPLETE from $BACKUP_DIR (templates_restored=$restored, settings_restored=$settings_status)."
}
