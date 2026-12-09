#!/usr/bin/env bash
# Stage 03 lifecycle subcommands (preflight, plan, backup, platform-init, apply, overlay-sync, rollback).
# Sourced by bootstrap-hub-project.sh.

do_preflight() {
  require_cmd scion
  require_cmd jq
  local version_out tested_list
  version_out="$(scion version 2>&1 | grep -Eo 'v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.]+)?' | head -n 1 | sed 's/\.$//' || true)"
  tested_list="$(jq -re '.scion_tested[]' "$KIT_DIR/manifest.json")"
  if ! grep -Fxq "$version_out" <<< "$tested_list"; then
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
    local pre_pack pre_cfg pre_existing_hub
    pre_pack="$(jq -re '.pack' "$KIT_DIR/manifest.json")"
    if [[ -n "$TARGET_REPO" && ( -n "$CONFIG_PATH" || -f "$TARGET_REPO/.factory/factory.yaml" || -f "$TARGET_REPO/.factory/hub-project.yaml" ) ]]; then
      pre_cfg="$(parse_repo_cfg "$pre_pack")"
      pre_existing_hub="$(jq -r '(.existing_hub // false) | tostring' <<< "$pre_cfg")"
      if [[ "$ACTION" == "preflight" ]]; then
        if [[ "$pre_existing_hub" == "true" ]]; then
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
  local hc_prefix="$pack_prefix" mono_prefix="" cfg_slug="" df_declared="" tester_df_declared="" origin_url="" origin_hash=""
  mono_prefix="$(jq -r 'if .monorepo.enabled then (.monorepo.agent_prefix // "") else "" end' <<< "$repo_cfg")"
  cfg_slug="$(jq -r '(.slug // "") | if . == "" then "customer" else . end' <<< "$repo_cfg")"
  df_declared="$(jq -r '.toolchain.dockerfile // ""' <<< "$repo_cfg")"
  tester_df_declared="$(jq -r '.toolchain.tester_dockerfile // ""' <<< "$repo_cfg")"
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

do_plan() {
  do_preflight
  local pack_name pack_prefix repo_cfg disabled_roles_json mode deploy_target coord_tpl coord_name hc_prefix
  local claude_mg_enabled df_declared tester_df_declared kz_enabled kz_cron kz_tz
  pack_name="$(jq -re '.pack' "$KIT_DIR/manifest.json")"
  pack_prefix="$(jq -re '.pack_prefix // .pack' "$KIT_DIR/manifest.json")"
  repo_cfg="$(parse_repo_cfg "$pack_name")"
  disabled_roles_json="$(jq -c '.roster.disabled_roles // []' <<< "$repo_cfg")"
  mode="$(jq -re '.mode' <<< "$repo_cfg")"
  deploy_target="$(jq -r '.deploy_target // ""' <<< "$repo_cfg")"
  coord_tpl="${pack_prefix}-coordinator"
  coord_name="$(jq -re --arg p "$pack_prefix" '.kaizen.coordinator_agent // ($p + "-coordinator")' <<< "$repo_cfg")"
  hc_prefix="$(compute_effective_hc_prefix "$pack_prefix" "$repo_cfg")"
  claude_mg_enabled="$(jq -r '(.harnesses.claude_model_garden_enabled // false) | tostring' <<< "$repo_cfg")"
  df_declared="$(jq -r '.toolchain.dockerfile // ""' <<< "$repo_cfg")"
  tester_df_declared="$(jq -r '.toolchain.tester_dockerfile // ""' <<< "$repo_cfg")"
  kz_enabled="$(jq -r '(if .kaizen.enabled == null then true else .kaizen.enabled end) | tostring' <<< "$repo_cfg")"
  kz_cron="$(jq -r '.kaizen.schedule_cron // "0 9 * * 1-5"' <<< "$repo_cfg")"
  kz_tz="$(jq -r '.kaizen.time_zone // "America/Sao_Paulo"' <<< "$repo_cfg")"

  echo "=== PLAN: Pack Templates (Prefix-Scoped, Roster-Filtered) ==="
  for tpl_dir in "$KIT_DIR"/templates/*; do
    [[ -d "$tpl_dir" ]] || continue
    local tname role_short is_disabled
    tname="$(basename "$tpl_dir")"
    role_short="${tname#"${pack_prefix}-"}"
    is_disabled="$(jq -r --arg full "$tname" --arg short "$role_short" 'index($full) != null or index($short) != null' <<< "$disabled_roles_json")"
    if [[ "$is_disabled" == "true" ]]; then
      echo "${tname} [SKIP - disabled in roster]"
    else
      echo "${tname}"
    fi
  done
  echo "=== PLAN: Hub Skill Bank Skills ==="
  ls -1 "$KIT_DIR/skills"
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
  echo "=== PLAN: Execution Mode and Coordinator Standby ==="
  echo "mode=${mode} deploy_target=${deploy_target:-default}"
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
  if [[ "$(jq -r '(.limits.token_budgets.configured // false) | tostring' <<< "$repo_cfg")" == "true" ]]; then
    echo "token_budgets=daily:$(jq -r '.limits.token_budgets.project_daily_tokens // 0' <<< "$repo_cfg") monthly:$(jq -r '.limits.token_budgets.project_monthly_tokens // 0' <<< "$repo_cfg") action:$(jq -r '.limits.token_budgets.action // "pause_new"' <<< "$repo_cfg") unmeasured:$(jq -r '.limits.token_budgets.unmeasured_harness_policy // "allow"' <<< "$repo_cfg")"
  else
    echo "token_budgets=not configured (unlimited)"
  fi
  echo "=== PLAN: Current Hub Template Status ==="
  scion templates status --hub "$HUB_URL" || true
}

do_backup() {
  local ts dir pulled=0 bkp_proj_id="${RESOLVED_HUB_PROJECT_ID:-}"
  # Resolve project ID only on standalone `backup` so `apply` keeps operator --project authoritative (M-3, N-6).
  if [[ "$ACTION" == "backup" && -z "$bkp_proj_id" && -n "$TARGET_REPO" && ( -n "$CONFIG_PATH" || -f "$TARGET_REPO/.factory/factory.yaml" || -f "$TARGET_REPO/.factory/hub-project.yaml" ) ]]; then
    local bkp_pack bkp_cfg
    bkp_pack="$(jq -re '.pack' "$KIT_DIR/manifest.json")"
    bkp_cfg="$(parse_repo_cfg "$bkp_pack")"
    bkp_proj_id="$(resolve_project_id "$bkp_cfg")"
    if [[ -n "$bkp_proj_id" ]]; then
      RESOLVED_HUB_PROJECT_ID="$bkp_proj_id"
      export SCION_HUB_PROJECT_ID="$bkp_proj_id"
      PROJ_FLAGS=(--project "$bkp_proj_id")
    fi
  fi
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  # Store default backups outside TARGET_REPO so apply never leaves untracked .backups/ in customer repos (HC14-F1).
  dir="${BACKUP_DIR:-${TMPDIR:-/tmp}/scion-hub-backups/$ts}"
  mkdir -p "$dir/templates"
  echo "=== BACKUP: Exporting Hub settings and existing templates to $dir ==="
  scion hub settings get --section gcp_iam --hub "$HUB_URL" > "$dir/gcp_iam.txt"
  scion hub settings get --section agent_defaults --hub "$HUB_URL" > "$dir/agent_defaults.txt"
  scion templates list "${PROJ_FLAGS[@]}" --hub "$HUB_URL" > "$dir/templates_list.txt"
  for tpl_dir in "$KIT_DIR"/templates/*; do
    [[ -d "$tpl_dir" ]] || continue
    local name
    name="$(basename "$tpl_dir")"
    if scion templates pull "$name" "${PROJ_FLAGS[@]}" --hub "$HUB_URL" --to "$dir/templates/$name" 2>/dev/null; then
      pulled=$((pulled + 1))
    fi
  done
  jq -n --arg ts "$ts" --argjson templates_backed_up "$pulled" --arg proj_id "${bkp_proj_id:-}" \
    '{timestamp_utc: $ts, templates_backed_up: $templates_backed_up, settings_saved: true, project_id: $proj_id}' \
    > "$dir/backup-manifest.json"
  echo "BACKUP COMPLETE: $dir (templates_backed_up=$pulled)"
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
  local pack_name pack_prefix repo_cfg mode max_dur max_turns max_calls auto_susp exclude_json existing_hub_pre
  pack_name="$(jq -re '.pack' "$KIT_DIR/manifest.json")"
  pack_prefix="$(jq -re '.pack_prefix // .pack' "$KIT_DIR/manifest.json")"
  repo_cfg="$(parse_repo_cfg "$pack_name")"
  existing_hub_pre="$(jq -r '(.existing_hub // false) | tostring' <<< "$repo_cfg")"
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

  mode="$(jq -re '.mode' <<< "$repo_cfg")"
  max_dur="$(jq -re '.limits.default_max_duration' <<< "$repo_cfg")"
  max_turns="$(jq -re '.limits.default_max_turns' <<< "$repo_cfg")"
  max_calls="$(jq -re '.limits.default_max_model_calls // 150' <<< "$repo_cfg")"
  auto_susp="$(jq -re '(if .limits.auto_suspend_idle == null then true else .limits.auto_suspend_idle end) | tostring' <<< "$repo_cfg")"
  exclude_json="$(jq -c '.exclude_skills' <<< "$repo_cfg")"

  do_backup

  # 1. Publish pack skills first and attach non-excluded project skills pinned to exact versions.
  # Handle concurrent shared-Hub 409 conflicts idempotently when multiple factories apply simultaneously (HC-09 F1).
  local existing_skills_json
  existing_skills_json="$(scion --format json project skills list "${PROJ_FLAGS[@]}" --hub "$HUB_URL")"
  while IFS=$'\t' read -r sname sver sattach; do
    [[ -n "$sname" ]] || continue
    local skill_dir="$KIT_DIR/skills/$sname"
    [[ -d "$skill_dir" ]] || continue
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
      if ! jq -e --arg n "$sname" '(if type == "array" then . else (.entries // .skills // .items // []) end) | any(. == $n or (.name? == $n) or (.skillName? == $n) or (.skillSlug? == $n) or ((.uri? // .skillUri? // "") | contains("/" + $n)))' <<< "$existing_skills_json" >/dev/null 2>&1; then
        scion project skills add "skill://scion/global/${sname}@${sver}" "${PROJ_FLAGS[@]}" --hub "$HUB_URL"
      fi
    fi
  done < <(jq -r '.skills[] | [.name, .version, ((if has("attach_to_project") then .attach_to_project else true end) | tostring)] | @tsv' "$KIT_DIR/manifest.json")

  # 2. Lint, build, verify_binaries, and digest-pin custom .factory/[<prefix>/]Dockerfile.customer when declared,
  # then materialize Vertex AI project/region + real harness image and sync to Scion Hub.
  build_and_pin_customer_dockerfile "$repo_cfg" "$pack_name" "$pack_prefix"

  local default_harness claude_mg_enabled gemini_loc claude_reg existing_hub mono_enabled="false" inf_proj="" hc_prefix="$pack_prefix"
  default_harness="$(jq -re '.harnesses.default // "antigravity-vertex"' <<< "$repo_cfg")"
  claude_mg_enabled="$(jq -re '(.harnesses.claude_model_garden_enabled // false) | tostring' <<< "$repo_cfg")"
  gemini_loc="$(jq -re '.harnesses.vertex_gemini_location // "global"' <<< "$repo_cfg")"
  claude_reg="$(jq -re '.harnesses.vertex_claude_region // "global"' <<< "$repo_cfg")"
  existing_hub="$(jq -r '(.existing_hub // false) | tostring' <<< "$repo_cfg")"
  mono_enabled="$(jq -r '(.monorepo.enabled // false) | tostring' <<< "$repo_cfg")"
  hc_prefix="$(compute_effective_hc_prefix "$pack_prefix" "$repo_cfg")"
  if [[ -n "$LANDING_ZONE_JSON" && -f "$LANDING_ZONE_JSON" ]]; then
    inf_proj="$(jq -r '.inference_project_id.value // empty' "$LANDING_ZONE_JSON")"
  fi

  if [[ -d "$KIT_DIR/harness-configs" ]]; then
    # Stage harness configs in project-local .scion/ with --scope global whenever the repo is linked
    # so stale ~/.scion/harness-configs from another factory never leak across Hubs (HC13-F6).
    local global_hc_root="${HOME}/.scion/harness-configs"
    local hc_sync_flags=(--global)
    if [[ -n "$TARGET_REPO" && -d "$TARGET_REPO/.scion" ]]; then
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
        echo "VERTEX MODEL GARDEN CHECKPOINT: confirm claude-opus-5-5 is manually enabled at https://console.cloud.google.com/vertex-ai/publishers/anthropic/model-garden/claude-opus-5-5?project=${inf_proj:-YOUR_INFERENCE_PROJECT} (region=${claude_reg})."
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
      if [[ -n "$TARGET_REPO" && -d "$TARGET_REPO/.scion" ]]; then
        hc_out="$(cd "$TARGET_REPO" && scion harness-config sync "$hc_name" "${hc_sync_flags[@]}" --hub "$HUB_URL" 2>&1)" || hc_rc=$?
      else
        hc_out="$(scion harness-config sync "$hc_name" "${hc_sync_flags[@]}" --hub "$HUB_URL" 2>&1)" || hc_rc=$?
      fi
      if [[ "$hc_rc" -eq 0 ]]; then
        printf '%s\n' "$hc_out"
      elif grep -qiE '409|conflict|already exists' <<< "$hc_out"; then
        sleep "${SCION_START_RETRY_SLEEP_SECONDS:-2}"
        if [[ -n "$TARGET_REPO" && -d "$TARGET_REPO/.scion" ]]; then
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
      if [[ -n "$TARGET_REPO" && -d "$TARGET_REPO/.scion" ]]; then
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

  # 3. Sync local templates filtered by roster.disabled_roles (zero upstream source URL).
  local disabled_roles_json
  disabled_roles_json="$(jq -c '.roster.disabled_roles // []' <<< "$repo_cfg")"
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
    scion templates sync "$tpl_dir" --name "$tname" --scope project "${PROJ_FLAGS[@]}" --hub "$HUB_URL"
  done

  # 4. Register and verify factory SAs idempotently (never register sandbox_janitor on the Hub).
  local resolved_proj_id coord_sa="" worker_sa="" deploy_target
  deploy_target="$(jq -r '.deploy_target // ""' <<< "$repo_cfg")"
  resolved_proj_id="$(resolve_project_id "$repo_cfg")"
  if [[ -n "$resolved_proj_id" ]]; then
    RESOLVED_HUB_PROJECT_ID="$resolved_proj_id"
    export SCION_HUB_PROJECT_ID="$resolved_proj_id"
  fi
  if [[ -n "$LANDING_ZONE_JSON" ]]; then
    local inf_p sbx_p dep_sa eval_sa
    inf_p="$(jq -re '.inference_project_id.value' "$LANDING_ZONE_JSON")"
    sbx_p="$(jq -r '.sandbox_project_id.value // empty' "$LANDING_ZONE_JSON")"
    coord_sa="$(jq -r '.coordinator_sa_email.value // empty' "$LANDING_ZONE_JSON")"
    worker_sa="$(jq -re '.worker_sa_email.value' "$LANDING_ZONE_JSON")"
    dep_sa="$(jq -r '.sandbox_deployer_sa_email.value // empty' "$LANDING_ZONE_JSON")"
    eval_sa="$(jq -r '.sandbox_evaluator_sa_email.value // empty' "$LANDING_ZONE_JSON")"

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
    # Set project-scoped default_harness_config on dedicated Hubs when custom images isolate hc_prefix (TB-F4, M4).
    if [[ -n "$isolated_hc" ]]; then
      set_project_default_harness_config "$proj_limit_target" "$isolated_hc" "warn"
    fi
  fi
  # Reconcile project-scoped Scion native token budgets on both dedicated and shared Hubs (ADR-026, fail-closed H1).
  local tb_proj_id="${RESOLVED_HUB_PROJECT_ID:-${resolved_proj_id:-}}"
  if [[ -z "$tb_proj_id" && -n "$PROJECT_SLUG" ]]; then
    tb_proj_id="$(resolve_project_id "$repo_cfg")"
  fi
  if ! reconcile_project_token_budgets "$repo_cfg" "$tb_proj_id"; then
    echo "APPLY FAILED: limits.token_budgets declared or stale caps could not be reconciled (export SCION_HUB_TOKEN with quota:read/create/update scopes or pass --allow-missing-project-limits)." >&2
    exit 1
  fi

  # Set project-scope Vertex AI env vars (--always) via native Scion CLI (fallback to REST PUT only if CLI lacks --always)
  # so container-side harness provisioners receive inference_project_id across Lite VM and GKE topologies (HC-01 F24, HC-02 F8).
  if [[ -n "$inf_proj" ]]; then
    local proj_id="${RESOLVED_HUB_PROJECT_ID:-${resolved_proj_id:-}}"
    if [[ -z "$proj_id" && -n "$PROJECT_SLUG" ]]; then
      proj_id="$(resolve_project_id "$repo_cfg")"
    fi
    local env_target="${PROJECT_SLUG:-$proj_id}"
    if [[ -n "$env_target" ]]; then
      local kv k v env_payload
      for kv in "GOOGLE_CLOUD_PROJECT=${inf_proj}" "GOOGLE_CLOUD_QUOTA_PROJECT=${inf_proj}" "GOOGLE_CLOUD_LOCATION=${gemini_loc}" "GOOGLE_GENAI_USE_VERTEXAI=true" "AGY_ADC_AUTH=true"; do
        k="${kv%%=*}"; v="${kv#*=}"
        if scion hub env set --project="$env_target" --always "${k}=${v}" --hub "$HUB_URL" >/dev/null 2>&1; then
          echo "SET PROJECT ENV: ${k}=${v}"
        elif [[ -n "$proj_id" && -n "${SCION_HUB_TOKEN:-}" ]]; then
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
      local intake_enabled
      intake_enabled="$(jq -r '(.intake.enabled // false) | tostring' <<< "$repo_cfg")"
      warn_github_token_injection_mode "$proj_id"
      ensure_delta_watcher_hub_rbac "$proj_id" "$intake_enabled"
    fi
  fi

  if [[ -n "$TARGET_REPO" ]]; then
    do_overlay_sync
  fi
  # Start Coordinator before scheduling recurring messages targeting it (Scion v0.4.0-preview.4 validates agent existence, HC13-F4).
  ensure_coordinator_started "$pack_prefix" "$default_harness" "$repo_cfg" "${coord_sa:-$worker_sa}" "$hc_prefix"

  # 6. Schedule daily closed-loop Kaizen by default on every project (sibling-safe in monorepos/shared Hubs, H3).
  ensure_kaizen_schedule \
    "$pack_prefix" \
    "$(jq -re '.kaizen.enabled | tostring' <<< "$repo_cfg")" \
    "$(jq -re '.kaizen.schedule_cron' <<< "$repo_cfg")" \
    "$(jq -re '.kaizen.time_zone' <<< "$repo_cfg")" \
    "$(jq -re '.kaizen.coordinator_agent' <<< "$repo_cfg")" \
    "$existing_hub" \
    "$mono_enabled"
  warn_adk_ge_license_preflight "$pack_name"
  print_github_ci_variables "$pack_name"
  print_delta_watcher_alignment "$repo_cfg" "$pack_prefix" "${resolved_proj_id:-}"
  echo "APPLY COMPLETE."
}

do_overlay_sync() {
  [[ -n "$TARGET_REPO" ]] || { echo "--repo is required for overlay-sync" >&2; exit 2; }
  local pack_name pack_prefix repo_cfg pack_skills_json disabled_roles_json proj_id existing_skills_json count=0
  pack_name="$(jq -re '.pack' "$KIT_DIR/manifest.json")"
  pack_prefix="$(jq -re '.pack_prefix // .pack' "$KIT_DIR/manifest.json")"
  pack_skills_json="$(jq -c '[.skills[].name]' "$KIT_DIR/manifest.json")"
  repo_cfg="$(parse_repo_cfg "$pack_name")"
  disabled_roles_json="$(jq -c '.roster.disabled_roles // []' <<< "$repo_cfg")"

  # Scion v0.4 requires the Hub project UUID in project-scoped skill URIs:
  # skill://scion/project/<project_id>/<name>@<version> (HC-03 F2, P0-2).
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
  existing_skills_json="$(scion --format json project skills list "${ov_proj_flags[@]}" --hub "$HUB_URL" 2>/dev/null || echo '[]')"

  local role_map_dir role_map_tsv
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
    local sname uri role_count
    sname="$(basename "$sdir")"
    if [[ -n "$proj_id" ]]; then
      uri="skill://scion/project/${proj_id}/${sname}@${sver}"
    else
      uri="skill://scion/project/${sname}@${sver}"
    fi
    if scion skills resolve "$uri" --hub "$HUB_URL" >/dev/null 2>&1; then
      echo "SKIP overlay publish: ${sname}@${sver} already published."
    else
      scion skills publish "$sdir" --scope project --version "$sver" "${ov_proj_flags[@]}" --hub "$HUB_URL"
    fi
    role_count="$(jq 'length' <<< "${roles_json:-[]}")"
    if [[ "$role_count" -eq 0 ]]; then
      if ! jq -e --arg u "$uri" --arg n "$sname" '(if type == "array" then . else (.entries // .skills // .items // []) end) | any((.skillUri? // .uri? // "") == $u or (.skillName? // .name? // "") == $n)' <<< "$existing_skills_json" >/dev/null 2>&1; then
        scion project skills add "$uri" "${ov_proj_flags[@]}" --hub "$HUB_URL"
      else
        echo "SKIP overlay attach: ${uri} already attached."
      fi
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

  if [[ -s "$role_map_tsv" ]]; then
    local target_role uris_json tname is_disabled staged_tpl
    while IFS=$'\t' read -r target_role uris_json; do
      [[ -n "$target_role" ]] || continue
      if [[ "$target_role" == "${pack_prefix}-"* ]]; then
        tname="$target_role"
      else
        tname="${pack_prefix}-${target_role}"
      fi
      is_disabled="$(jq -r --arg full "$tname" --arg short "$target_role" 'index($full) != null or index($short) != null' <<< "$disabled_roles_json")"
      if [[ "$is_disabled" == "true" ]]; then
        echo "SKIP role-scoped overlay sync (disabled in roster): $tname"
        continue
      fi
      if [[ ! -d "$KIT_DIR/templates/$tname" ]]; then
        echo "WARNING: Role-scoped overlay target template '$tname' not found in Release Kit; skipping." >&2
        continue
      fi
      staged_tpl="${role_map_dir}/templates/${tname}"
      "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" \
        --inject-template-src "$KIT_DIR/templates/$tname" \
        --inject-template-dst "$staged_tpl" \
        --extra-skill-uris-json "$uris_json"
      scion templates sync "$staged_tpl" --name "$tname" --scope project "${PROJ_FLAGS[@]}" --hub "$HUB_URL"
      echo "ATTACHED ROLE-SCOPED OVERLAY SKILLS: ${tname} <- ${uris_json}"
    done < <("${FDE_PYTHON:-python3}" - "$role_map_tsv" <<'PYEOF'
import collections, json, sys
by_role = collections.defaultdict(list)
with open(sys.argv[1], encoding="utf-8") as fh:
    for line in fh:
        parts = line.rstrip("\n").split("\t")
        if len(parts) == 2 and parts[1] not in by_role[parts[0]]:
            by_role[parts[0]].append(parts[1])
for role, uris in sorted(by_role.items()):
    print(f"{role}\t{json.dumps(uris)}")
PYEOF
    )
  fi

  echo "OVERLAY SYNC COMPLETE (skills_synced=$count)."
}

do_rollback() {
  [[ -n "$BACKUP_DIR" && -d "$BACKUP_DIR/templates" ]] || { echo "--backup-dir is required for rollback" >&2; exit 2; }
  local rb_proj_id="" manifest_pid="" effective_rb_pid=""
  if [[ -f "$BACKUP_DIR/backup-manifest.json" ]]; then
    manifest_pid="$(jq -r '.project_id // empty' "$BACKUP_DIR/backup-manifest.json" 2>/dev/null || true)"
  fi
  if [[ -n "$TARGET_REPO" && ( -n "$CONFIG_PATH" || -f "$TARGET_REPO/.factory/factory.yaml" || -f "$TARGET_REPO/.factory/hub-project.yaml" ) ]]; then
    local rb_pack rb_cfg
    rb_pack="$(jq -re '.pack' "$KIT_DIR/manifest.json")"
    rb_cfg="$(parse_repo_cfg "$rb_pack")"
    rb_proj_id="$(resolve_project_id "$rb_cfg")"
  elif [[ -n "$PROJECT_SLUG" ]]; then
    # Never let cwd ./.scion override an explicit --project <slug> when running rollback without --repo (N-3).
    if is_valid_uuid "$PROJECT_SLUG"; then
      rb_proj_id="$PROJECT_SLUG"
    elif has_hub_api_auth; then
      rb_proj_id="$(SIBLING_ROOT_SETTINGS_IGNORED="true" resolve_project_id)"
    fi
  fi
  # Refuse cross-factory rollback when backup-manifest.json belongs to a different Hub project UUID (M-3).
  if [[ -n "$manifest_pid" && -n "$rb_proj_id" && "$manifest_pid" != "$rb_proj_id" ]]; then
    echo "ROLLBACK FAILED: Backup manifest project_id '${manifest_pid}' conflicts with target project '${rb_proj_id}'." >&2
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
  local restored=0
  for tpl_dir in "$BACKUP_DIR"/templates/*; do
    [[ -d "$tpl_dir" ]] || continue
    local tname
    tname="$(basename "$tpl_dir")"
    scion templates sync "$tpl_dir" --name "$tname" --scope project "${PROJ_FLAGS[@]}" --hub "$HUB_URL"
    restored=$((restored + 1))
  done
  if [[ "$restored" -eq 0 ]]; then
    echo "ROLLBACK FAILED: backup at $BACKUP_DIR contains 0 backed-up templates (first-install backup cannot roll back automatically)." >&2
    exit 1
  fi
  echo "ROLLBACK COMPLETE from $BACKUP_DIR (templates_restored=$restored)."
}
