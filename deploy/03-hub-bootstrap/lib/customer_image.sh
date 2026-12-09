#!/usr/bin/env bash
# Layer 3 customer Dockerfile linting, isolated build, and remote-landing verification helpers.
# Sourced by bootstrap-hub-project.sh.

warn_github_token_injection_mode() {
  # Checks whether the Hub project already uses an active Scion GitHub App (zero-PAT short-lived tokens)
  # before warning about missing GITHUB_TOKEN with injectionMode=always (HC-10 F4, Scion v0.4.0-preview.4, H3).
  GITHUB_TOKEN_MISSING_WARNING="false"
  local proj_id="$1"
  [[ -n "$proj_id" ]] && has_hub_api_auth || return 0
  validate_uuid_or_fail "$proj_id" "warn_github_token_injection_mode" || return 0
  local proj_json="" gh_install_id="" gh_app_state=""
  if hub_api_request "GET" "/api/v1/projects/${proj_id}" 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    proj_json="$HUB_HTTP_BODY"
  fi
  if [[ -n "$proj_json" ]]; then
    gh_install_id="$(jq -r '(.githubInstallationId // .github_installation_id // .project.githubInstallationId // .project.github_installation_id // "") | tostring' <<< "$proj_json" 2>/dev/null || echo "")"
    gh_app_state="$(jq -r '
      (.githubAppStatus // .github_app_status // .project.githubAppStatus // .project.github_app_status // "")
      | if type == "object" then (.state // "") else tostring end
    ' <<< "$proj_json" 2>/dev/null || echo "")"
    if [[ "$gh_install_id" =~ ^[1-9][0-9]*$ && "$gh_app_state" == "ok" ]]; then
      echo "GITHUB APP ACTIVE: project ${proj_id} uses short-lived Scion GitHub App tokens (installation=${gh_install_id}; PAT not required)."
      return 0
    fi
  fi
  local sec_json="" mode=""
  if hub_api_request "GET" "/api/v1/secrets?scope=project&scopeId=${proj_id}" 2>/dev/null && [[ "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
    sec_json="$HUB_HTTP_BODY"
  fi
  [[ -n "$sec_json" ]] || return 0
  mode="$(jq -r '((.secrets // .)[]? | select(.key == "GITHUB_TOKEN") | (.injectionMode // .injection_mode)) // empty' <<< "$sec_json" | head -n 1 || true)"
  if [[ "$mode" != "always" ]]; then
    GITHUB_TOKEN_MISSING_WARNING="true"
    echo "WARNING: Project has no active GitHub App (state='${gh_app_state:-unset}') and GITHUB_TOKEN has injectionMode='${mode:-missing}' (expected 'always' for private clones)." >&2
    echo "  Recommended (zero-PAT): configure Scion GitHub App in Hub Admin UI (/admin/server-config -> GitHub App)." >&2
    echo "  Fallback (PAT, reads stdin so token stays out of argv): gh auth token | scion hub secret set --project=\"${proj_id}\" GITHUB_TOKEN - --hub \"${CANONICAL_HUB_URL:-$HUB_URL}\"" >&2
    echo "  Fallback (PAT): scion hub secret update --project=\"${proj_id}\" GITHUB_TOKEN --injection-mode always --hub \"${CANONICAL_HUB_URL:-$HUB_URL}\"" >&2
  fi
}

resolve_repo_base_branch() {
  # Resolves the git base branch from factory config or origin tracking refs (shared by landed-check and git archive).
  local target_cfg_rel="${1:-}"
  local remote_head base_branch=""
  if [[ -n "$target_cfg_rel" && -f "$TARGET_REPO/$target_cfg_rel" ]]; then
    base_branch="$("${FDE_PYTHON:-python3}" -c 'import sys, yaml; d=yaml.safe_load(open(sys.argv[1])) or {}; print(((d.get("git_flow") or {}).get("base_branch")) or "")' "$TARGET_REPO/$target_cfg_rel" 2>/dev/null || true)"
  fi
  if [[ -z "$base_branch" ]]; then
    remote_head="$(git -C "$TARGET_REPO" symbolic-ref -q --short refs/remotes/origin/HEAD 2>/dev/null || true)"
    base_branch="${remote_head#origin/}"
  fi
  if [[ -z "$base_branch" ]]; then
    for cand in main master; do
      if git -C "$TARGET_REPO" rev-parse --verify "refs/remotes/origin/${cand}" >/dev/null 2>&1; then
        base_branch="$cand"
        break
      fi
    done
  fi
  printf '%s' "$base_branch"
}

check_remote_factory_landed() {
  # Verifies the resolved factory config and any toolchain Dockerfiles are pushed to origin/<base_branch>
  # BEFORE mutating Hub state or submitting Cloud Build archives (UX-C1, M1, Wave 2 M9).
  local repo_cfg="${1:-}"
  [[ -n "$TARGET_REPO" && -d "$TARGET_REPO" ]] || return 0
  [[ "$ALLOW_UNPUSHED_FACTORY" != "true" ]] || return 0
  command -v git >/dev/null 2>&1 || return 0
  git -C "$TARGET_REPO" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
  git -C "$TARGET_REPO" remote get-url origin >/dev/null 2>&1 || return 0

  local target_cfg_rel="" schema_ver="2" df_rel="" tester_df_rel=""
  if [[ -n "$repo_cfg" ]]; then
    target_cfg_rel="$(jq -r '.config_rel_path // ""' <<< "$repo_cfg")"
    schema_ver="$(jq -r '.schema_version // "2"' <<< "$repo_cfg")"
    df_rel="$(jq -r '.toolchain.dockerfile // ""' <<< "$repo_cfg")"
    tester_df_rel="$(jq -r '.toolchain.tester_dockerfile // ""' <<< "$repo_cfg")"
  fi
  if [[ -z "$target_cfg_rel" ]]; then
    target_cfg_rel="${CONFIG_PATH:-.factory/factory.yaml}"
  fi

  local base_branch
  base_branch="$(resolve_repo_base_branch "$target_cfg_rel")"
  [[ -n "$base_branch" ]] || return 0

  # Refresh remote tracking ref best-effort so recently merged PRs do not trigger stale local failures (M1).
  git -C "$TARGET_REPO" fetch origin "$base_branch" --quiet 2>/dev/null || true

  if git -C "$TARGET_REPO" rev-parse --verify "refs/remotes/origin/${base_branch}" >/dev/null 2>&1; then
    local required_paths=("$target_cfg_rel")
    if [[ "$schema_ver" == "2" ]]; then
      [[ -n "$df_rel" ]] && required_paths+=("$df_rel")
      [[ -n "$tester_df_rel" ]] && required_paths+=("$tester_df_rel")
    fi
    local req_rel
    for req_rel in "${required_paths[@]}"; do
      if ! git -C "$TARGET_REPO" ls-tree -r --name-only "refs/remotes/origin/${base_branch}" -- "$req_rel" 2>/dev/null | grep -q .; then
        echo "APPLY FAILED: ${req_rel} is not landed on origin/${base_branch}." >&2
        echo "  Remote Scion containers and Cloud Build archives use origin/${base_branch} and will not see local-only .factory/ files." >&2
        echo "  If you just merged the PR on GitHub, run: git -C \"$TARGET_REPO\" fetch origin ${base_branch}" >&2
        echo "  Otherwise run: factory_onboard.py emit --pr (or pass --allow-unpushed-factory for local tests)." >&2
        exit 1
      fi
      if [[ -f "$TARGET_REPO/$req_rel" ]] && ! git -C "$TARGET_REPO" diff --quiet "refs/remotes/origin/${base_branch}" -- "$req_rel" 2>/dev/null; then
        echo "WARNING: Local ${req_rel} differs from origin/${base_branch}. Push/merge changes so remote builds and containers match." >&2
      fi
    done
  fi
}

_build_one_customer_dockerfile() {
  # Lints, archives, builds via isolated Cloud Build, verifies binaries inside `docker build --network=none`
  # as non-root `scion` (never executing the customer image as a Cloud Build step, C1), and prints the pinned digest ref.
  # Uses a unique immutable build tag and explicit failure checks so failed rebuilds never pin a stale digest (P0-5).
  local df_rel="$1" verify_json="$2" base_img="$3" build_project="$4" region="$5" build_ar="$6" build_sa="$7" sa_project="$8" staging_bkt="$9" image_name="${10}" base_branch="${11}"
  local df_abs="$TARGET_REPO/$df_rel"
  [[ -f "$df_abs" ]] || { echo "APPLY FAILED: Declared Dockerfile '${df_rel}' does not exist." >&2; return 1; }

  echo "=== CUSTOMER DOCKERFILE LINT (4-rule fail-closed): ${df_rel} ===" >&2
  if ! "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" \
    --lint-dockerfile "$df_abs" \
    --verify-binaries-json "$verify_json" >&2; then
    return 1
  fi

  local build_tag="b-$(date -u +%Y%m%dT%H%M%SZ)-$$-${RANDOM}"
  local tmp_ctx tmp_cb target_tag="${build_ar}/${image_name}:${build_tag}"
  tmp_ctx="$(mktemp -d)" || return 1
  tmp_cb="$(mktemp -d)" || { rm -rf "$tmp_ctx"; return 1; }

  # Archive strictly from refs/remotes/origin/<base_branch> unless --allow-unpushed-factory is set (M9).
  if [[ "$ALLOW_UNPUSHED_FACTORY" != "true" ]] \
    && command -v git >/dev/null 2>&1 \
    && git -C "$TARGET_REPO" rev-parse --is-inside-work-tree >/dev/null 2>&1 \
    && [[ -n "$base_branch" ]] \
    && git -C "$TARGET_REPO" rev-parse --verify "refs/remotes/origin/${base_branch}" >/dev/null 2>&1; then
    echo "=== ARCHIVING COMMITTED CONTEXT FROM origin/${base_branch} (M9) ===" >&2
    if ! (git -C "$TARGET_REPO" archive "refs/remotes/origin/${base_branch}" | tar -x -C "$tmp_ctx"); then
      echo "APPLY FAILED: Could not archive origin/${base_branch} for ${df_rel}." >&2
      rm -rf "$tmp_ctx" "$tmp_cb"
      return 1
    fi
  else
    if ! (tar -C "$TARGET_REPO" --exclude='.git' --exclude='.scion' -cf - . | tar -x -C "$tmp_ctx"); then
      echo "APPLY FAILED: Could not archive local build context for ${df_rel}." >&2
      rm -rf "$tmp_ctx" "$tmp_cb"
      return 1
    fi
  fi
  if [[ ! -f "$tmp_ctx/$df_rel" ]]; then
    echo "APPLY FAILED: ${df_rel} missing in archived build context." >&2
    rm -rf "$tmp_ctx" "$tmp_cb"
    return 1
  fi

  # Build a network-isolated verification Dockerfile (USER scion, C1) plus a metadata-only Scion PID 1
  # wrapper (.scion-runtime.Dockerfile) restoring USER root so sciontool init remaps SCION_HOST_UID/GID
  # on /workspace and /home/scion before dropping privileges to scion (HC15-F2, matches stage-release-kit.sh).
  if ! "${FDE_PYTHON:-python3}" - "$tmp_cb/cloudbuild.yaml" "$tmp_ctx/.scion-verify.Dockerfile" "$tmp_ctx/.scion-runtime.Dockerfile" "$df_rel" "$base_img" "$target_tag" "$verify_json" <<'PYEOF'
import json, pathlib, re, shlex, sys, yaml

cb_path, verify_df_path, runtime_df_path, df_rel, base_img, target_tag, verify_raw = sys.argv[1:8]
VERIFY_RE = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,31}( (--version|-version|version|--help|playwright --version))?$")
verify_cmds = json.loads(verify_raw) if verify_raw else []
local_build_tag = "scion-customer-local:build"

lines = [f"FROM {local_build_tag}", "USER scion"]
for cmd in verify_cmds:
    s = str(cmd).strip()
    if not VERIFY_RE.fullmatch(s):
        raise SystemExit(f"ERROR: Unsafe toolchain.verify_binaries command rejected: {s!r}")
    argv = shlex.split(s)
    lines.append(f"RUN {json.dumps(argv)}")
if not verify_cmds:
    lines.append('RUN ["id"]')
pathlib.Path(verify_df_path).write_text("\n".join(lines) + "\n", encoding="utf-8")

# Metadata-only wrapper (zero RUN instructions) matching upstream scion-antigravity/scion-claude FINAL_USER=root (HC15-F2).
pathlib.Path(runtime_df_path).write_text(
    f"FROM {local_build_tag}\nUSER root\n",
    encoding="utf-8",
)

cb = {
    "steps": [
        {
            "name": "gcr.io/cloud-builders/docker",
            "id": "build-customer-runtime",
            "args": ["build", "-f", df_rel, "--build-arg", f"BASE_IMAGE={base_img}", "-t", local_build_tag, "."],
        },
        {
            "name": "gcr.io/cloud-builders/docker",
            "id": "verify-binaries-network-none",
            "args": ["build", "--network=none", "-f", ".scion-verify.Dockerfile", "."],
        },
        {
            "name": "gcr.io/cloud-builders/docker",
            "id": "wrap-scion-pid1-user-root",
            "args": ["build", "--network=none", "-f", ".scion-runtime.Dockerfile", "-t", target_tag, "."],
        },
    ],
    "images": [target_tag],
    "options": {"logging": "CLOUD_LOGGING_ONLY"},
}
pathlib.Path(cb_path).write_text(yaml.safe_dump(cb, sort_keys=False), encoding="utf-8")
PYEOF
  then
    rm -rf "$tmp_ctx" "$tmp_cb"
    return 1
  fi

  local gcloud_flags=()
  if [[ -n "$GCLOUD_CONFIG" ]]; then
    gcloud_flags+=(--configuration="$GCLOUD_CONFIG")
  fi
  echo "=== CUSTOMER DOCKERFILE BUILD + ISOLATED VERIFY_BINARIES: ${df_rel} -> ${target_tag} (project=${build_project}, sa=${build_sa}) ===" >&2
  if ! gcloud "${gcloud_flags[@]}" builds submit "$tmp_ctx" \
    --project="$build_project" \
    --region="$region" \
    --config="$tmp_cb/cloudbuild.yaml" \
    --service-account="projects/${sa_project}/serviceAccounts/${build_sa}" \
    --gcs-source-staging-dir="gs://${staging_bkt}/customer-images/${image_name}" \
    --quiet >&2; then
    echo "APPLY FAILED: Customer Dockerfile Cloud Build failed for ${df_rel} (${target_tag})." >&2
    rm -rf "$tmp_ctx" "$tmp_cb"
    return 1
  fi

  local digest=""
  if ! digest="$(gcloud "${gcloud_flags[@]}" artifacts docker images describe "$target_tag" \
    --project="$build_project" --format='value(image_summary.digest)')"; then
    echo "APPLY FAILED: Could not describe built customer image ${target_tag}." >&2
    rm -rf "$tmp_ctx" "$tmp_cb"
    return 1
  fi
  rm -rf "$tmp_ctx" "$tmp_cb"
  if [[ ! "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    echo "APPLY FAILED: Could not resolve @sha256 digest for ${target_tag} (got '${digest:-empty}')." >&2
    return 1
  fi
  printf '%s' "${build_ar}/${image_name}@${digest}"
}

check_kit_harness_placeholders() {
  # Rejects unstamped REPLACE_HUB_PROJECT or REPLACE_PACK_RUNTIME placeholders before apply mutates the Hub (P1-9).
  local repo_cfg="$1"
  [[ -d "$KIT_DIR/harness-configs" ]] || return 0
  local claude_mg_enabled
  claude_mg_enabled="$(jq -r '(.harnesses.claude_model_garden_enabled // false) | tostring' <<< "$repo_cfg")"
  local hc_dir src_hc_name cfg_file
  for hc_dir in "$KIT_DIR"/harness-configs/*; do
    [[ -d "$hc_dir" && -f "$hc_dir/config.yaml" ]] || continue
    src_hc_name="$(basename "$hc_dir")"
    cfg_file="$hc_dir/config.yaml"
    if [[ "$src_hc_name" == *"-claude-vertex" ]]; then
      [[ "$claude_mg_enabled" == "true" ]] || continue
      if [[ -n "$HARNESS_IMAGE_CLAUDE" && "$HARNESS_IMAGE_CLAUDE" != *"REPLACE_HUB_PROJECT"* && "$HARNESS_IMAGE_CLAUDE" != *"REPLACE_PACK_RUNTIME"* ]]; then
        continue
      fi
    elif [[ "$src_hc_name" == *"-antigravity-vertex" ]]; then
      if [[ -n "$HARNESS_IMAGE_ANTIGRAVITY" && "$HARNESS_IMAGE_ANTIGRAVITY" != *"REPLACE_HUB_PROJECT"* && "$HARNESS_IMAGE_ANTIGRAVITY" != *"REPLACE_PACK_RUNTIME"* ]]; then
        continue
      fi
    fi
    if grep -qE 'REPLACE_HUB_PROJECT|REPLACE_PACK_RUNTIME' "$cfg_file"; then
      echo "PREFLIGHT FAILED: Release Kit harness-config '${cfg_file}' contains unstamped placeholder image (REPLACE_HUB_PROJECT or REPLACE_PACK_RUNTIME)." >&2
      echo "  Run scripts/stage-release-kit.sh first or pass --harness-image-antigravity (and --harness-image-claude if enabled)." >&2
      exit 1
    fi
  done
}

is_valid_custom_antigravity_image() {
  # Returns 0 when candidate is a real @sha256 digest distinct from the pack base image digest (P1-11, L6).
  local candidate="$1" pack_base_img="$2"
  [[ -n "$candidate" && "$candidate" =~ @sha256:[0-9a-f]{64}$ && "$candidate" != *"REPLACE_HUB_PROJECT"* && "$candidate" != *"REPLACE_PACK_RUNTIME"* ]] || return 1
  if [[ -n "$pack_base_img" ]]; then
    local cand_digest="${candidate##*@}"
    local base_digest="${pack_base_img##*@}"
    if [[ "$candidate" == "$pack_base_img" || ( "$base_digest" =~ ^sha256:[0-9a-f]{64}$ && "$cand_digest" == "$base_digest" ) ]]; then
      return 1
    fi
  fi
  return 0
}

check_customer_image_prereqs() {
  # Verifies gcloud auth, Landing Zone build outputs, Dockerfile lint, and non-base override before Hub mutation (P1-9, P1-11, M2).
  local repo_cfg="$1" pack_name="$2"
  local schema_ver df_rel tester_df_rel verify_json tester_verify_json pack_base_img
  schema_ver="$(jq -r '.schema_version // "2"' <<< "$repo_cfg")"
  [[ "$schema_ver" == "2" ]] || return 0
  df_rel="$(jq -r '.toolchain.dockerfile // ""' <<< "$repo_cfg")"
  tester_df_rel="$(jq -r '.toolchain.tester_dockerfile // ""' <<< "$repo_cfg")"
  [[ ( -n "$df_rel" || -n "$tester_df_rel" ) && -n "$TARGET_REPO" ]] || return 0

  verify_json="$(jq -c '.toolchain.verify_binaries // []' <<< "$repo_cfg")"
  tester_verify_json="$(jq -c '.toolchain.tester_verify_binaries // []' <<< "$repo_cfg")"
  [[ -n "$df_rel" ]] && "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --lint-dockerfile "$TARGET_REPO/$df_rel" --verify-binaries-json "$verify_json"
  [[ -n "$tester_df_rel" ]] && "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --lint-dockerfile "$TARGET_REPO/$tester_df_rel" --verify-binaries-json "$tester_verify_json"

  pack_base_img="$(jq -r --arg k "${pack_name}-antigravity-runtime" '.images[$k] // empty' "$KIT_DIR/manifest.json")"
  if [[ "$SKIP_CUSTOMER_IMAGE_BUILD" == "true" ]]; then
    if [[ -n "$df_rel" ]] && ! is_valid_custom_antigravity_image "$HARNESS_IMAGE_ANTIGRAVITY" "$pack_base_img"; then
      echo "PREFLIGHT FAILED: toolchain.dockerfile ('${df_rel}') is declared, but --skip-customer-image-build was passed without a pre-built custom --harness-image-antigravity @sha256 digest (P1-11)." >&2
      echo "  Refusing to fall back silently to the pack base image without declared toolchain binaries." >&2
      exit 1
    fi
    return 0
  fi

  # Skip gcloud auth checks whenever --landing-zone is absent because Cloud Build cannot run without it (M2).
  if [[ -z "$LANDING_ZONE_JSON" || ! -f "$LANDING_ZONE_JSON" ]]; then
    if [[ "$ACTION" == "apply" && -n "$df_rel" ]] && ! is_valid_custom_antigravity_image "$HARNESS_IMAGE_ANTIGRAVITY" "$pack_base_img"; then
      echo "APPLY FAILED: toolchain.dockerfile ('${df_rel}') is declared, but --landing-zone outputs JSON is missing and no custom pre-built --harness-image-antigravity @sha256 digest was provided (P1-11)." >&2
      echo "  Pass --landing-zone <outputs.json> to build the customer image, or pass --skip-customer-image-build with a pre-built --harness-image-antigravity digest." >&2
      exit 1
    fi
    if [[ "$ACTION" == "preflight" ]]; then
      echo "PREFLIGHT NOTE: --landing-zone outputs JSON not passed. Provide --landing-zone during apply to run customer Dockerfile Cloud Build."
    fi
    return 0
  fi

  require_cmd gcloud
  local gcloud_flags=()
  [[ -n "$GCLOUD_CONFIG" ]] && gcloud_flags+=(--configuration="$GCLOUD_CONFIG")
  if ! gcloud "${gcloud_flags[@]}" auth print-access-token >/dev/null 2>&1; then
    echo "PREFLIGHT FAILED: gcloud authentication is required to build declared customer Dockerfile (${df_rel:-$tester_df_rel}) (P1-9)." >&2
    echo "  Run 'gcloud auth login' or pass --gcloud-config <config-name> before apply." >&2
    exit 1
  fi

  local hub_p hub_ar hub_sa sbx_p sbx_ar sbx_sa staging_bkt base_img
  hub_p="$(jq -r '.hub_project_id.value // empty' "$LANDING_ZONE_JSON")"
  hub_ar="$(jq -r '.artifact_registry_url.value // empty' "$LANDING_ZONE_JSON")"
  hub_sa="$(jq -r '.release_builder_sa_email.value // empty' "$LANDING_ZONE_JSON")"
  sbx_p="$(jq -r '.sandbox_project_id.value // empty' "$LANDING_ZONE_JSON")"
  sbx_ar="$(jq -r '.sandbox_artifact_registry_url.value // empty' "$LANDING_ZONE_JSON")"
  sbx_sa="$(jq -r '.sandbox_builder_sa_email.value // empty' "$LANDING_ZONE_JSON")"
  staging_bkt="$(jq -r '.sandbox_staging_bucket.value // empty' "$LANDING_ZONE_JSON")"
  base_img="${HARNESS_IMAGE_ANTIGRAVITY:-$pack_base_img}"
  if [[ ! "$base_img" =~ @sha256:[0-9a-f]{64}$ || "$base_img" == *"REPLACE_HUB_PROJECT"* ]]; then
    echo "PREFLIGHT FAILED: Base antigravity image '${base_img:-missing}' is not pinned to a real @sha256 digest." >&2
    exit 1
  fi
  [[ -n "$staging_bkt" ]] || { echo "PREFLIGHT FAILED: Missing sandbox_staging_bucket in landing-zone outputs." >&2; exit 1; }
  if [[ -n "$sbx_p" && -n "$sbx_ar" && -n "$sbx_sa" ]]; then
    return 0
  elif [[ "$ALLOW_HUB_CUSTOMER_IMAGE_BUILD" == "true" ]]; then
    [[ -n "$hub_p" && -n "$hub_ar" && -n "$hub_sa" ]] || { echo "PREFLIGHT FAILED: Missing Hub builder outputs in landing-zone JSON." >&2; exit 1; }
  else
    echo "PREFLIGHT FAILED: Refusing to build customer Dockerfile with Hub release_builder SA (costela H3 / C1)." >&2
    echo "  Provision the isolated Sandbox project (enable_sandbox_project=true), OR pass --allow-hub-customer-image-build on 2-project Hubs." >&2
    exit 1
  fi
}

build_and_pin_customer_dockerfile() {
  # Runs only for schema_version 2 (M4). Builds core Dockerfile.customer (and optional Dockerfile.customer-tester, H2)
  # using the isolated Sandbox Cloud Build SA when available, or fails closed on 2-project Hubs unless
  # --allow-hub-customer-image-build is explicitly passed (C1, costela H3).
  local repo_cfg="$1" pack_name="$2" pack_prefix="$3"
  local schema_ver df_rel tester_df_rel verify_json tester_verify_json pack_base_img
  schema_ver="$(jq -r '.schema_version // "2"' <<< "$repo_cfg")"
  [[ "$schema_ver" == "2" ]] || return 0
  df_rel="$(jq -r '.toolchain.dockerfile // ""' <<< "$repo_cfg")"
  tester_df_rel="$(jq -r '.toolchain.tester_dockerfile // ""' <<< "$repo_cfg")"
  [[ ( -n "$df_rel" || -n "$tester_df_rel" ) && -n "$TARGET_REPO" ]] || return 0

  verify_json="$(jq -c '.toolchain.verify_binaries // []' <<< "$repo_cfg")"
  tester_verify_json="$(jq -c '.toolchain.tester_verify_binaries // []' <<< "$repo_cfg")"
  pack_base_img="$(jq -r --arg k "${pack_name}-antigravity-runtime" '.images[$k] // empty' "$KIT_DIR/manifest.json")"
  if [[ "$SKIP_CUSTOMER_IMAGE_BUILD" == "true" ]]; then
    [[ -n "$df_rel" ]] && "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --lint-dockerfile "$TARGET_REPO/$df_rel" --verify-binaries-json "$verify_json"
    [[ -n "$tester_df_rel" ]] && "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --lint-dockerfile "$TARGET_REPO/$tester_df_rel" --verify-binaries-json "$tester_verify_json"
    if [[ -n "$df_rel" ]] && ! is_valid_custom_antigravity_image "$HARNESS_IMAGE_ANTIGRAVITY" "$pack_base_img"; then
      echo "APPLY FAILED: Refusing --skip-customer-image-build without a custom digest-pinned --harness-image-antigravity when toolchain.dockerfile ('${df_rel}') is declared (P1-11)." >&2
      exit 1
    fi
    if [[ -n "$tester_df_rel" ]]; then
      echo "WARNING: Skipping tester harness-config image build for '${tester_df_rel}' (--skip-customer-image-build set). Tester role spawns fail until the tester image exists on the Hub." >&2
    fi
    echo "SKIP customer image build (--skip-customer-image-build set with explicit custom image)."
    return 0
  fi
  if [[ -z "$LANDING_ZONE_JSON" || ! -f "$LANDING_ZONE_JSON" ]]; then
    [[ -n "$df_rel" ]] && "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --lint-dockerfile "$TARGET_REPO/$df_rel" --verify-binaries-json "$verify_json"
    [[ -n "$tester_df_rel" ]] && "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --lint-dockerfile "$TARGET_REPO/$tester_df_rel" --verify-binaries-json "$tester_verify_json"
    if [[ -n "$df_rel" ]] && ! is_valid_custom_antigravity_image "$HARNESS_IMAGE_ANTIGRAVITY" "$pack_base_img"; then
      echo "APPLY FAILED: Refusing to skip customer Dockerfile Cloud Build without --landing-zone or a custom digest-pinned --harness-image-antigravity (P1-11)." >&2
      exit 1
    fi
    if [[ -n "$tester_df_rel" ]]; then
      echo "WARNING: Skipping tester Dockerfile Cloud Build (no --landing-zone outputs JSON provided). Tester role spawns fail until the tester image is built." >&2
    else
      echo "WARNING: Skipping customer Dockerfile Cloud Build (no --landing-zone outputs JSON provided)." >&2
    fi
    return 0
  fi

  local hub_p region hub_ar hub_sa sbx_p sbx_ar sbx_sa staging_bkt base_img
  local build_project build_ar build_sa sa_project
  hub_p="$(jq -r '.hub_project_id.value // empty' "$LANDING_ZONE_JSON")"
  region="$(jq -r '.region.value // "us-central1"' "$LANDING_ZONE_JSON")"
  hub_ar="$(jq -r '.artifact_registry_url.value // empty' "$LANDING_ZONE_JSON")"
  hub_sa="$(jq -r '.release_builder_sa_email.value // empty' "$LANDING_ZONE_JSON")"
  sbx_p="$(jq -r '.sandbox_project_id.value // empty' "$LANDING_ZONE_JSON")"
  sbx_ar="$(jq -r '.sandbox_artifact_registry_url.value // empty' "$LANDING_ZONE_JSON")"
  sbx_sa="$(jq -r '.sandbox_builder_sa_email.value // empty' "$LANDING_ZONE_JSON")"
  staging_bkt="$(jq -r '.sandbox_staging_bucket.value // empty' "$LANDING_ZONE_JSON")"
  base_img="${HARNESS_IMAGE_ANTIGRAVITY:-$(jq -r --arg k "${pack_name}-antigravity-runtime" '.images[$k] // empty' "$KIT_DIR/manifest.json")}"

  if [[ ! "$base_img" =~ @sha256:[0-9a-f]{64}$ ]]; then
    echo "APPLY FAILED: Base antigravity image '${base_img:-missing}' is not pinned to an immutable @sha256 digest (H1-j)." >&2
    exit 1
  fi
  [[ -n "$staging_bkt" ]] || { echo "APPLY FAILED: Missing sandbox_staging_bucket in landing-zone outputs." >&2; exit 1; }

  if [[ -n "$sbx_p" && -n "$sbx_ar" && -n "$sbx_sa" ]]; then
    build_project="$sbx_p"
    build_ar="$sbx_ar"
    build_sa="$sbx_sa"
    sa_project="$sbx_p"
  elif [[ "$ALLOW_HUB_CUSTOMER_IMAGE_BUILD" == "true" ]]; then
    [[ -n "$hub_p" && -n "$hub_ar" && -n "$hub_sa" ]] || { echo "APPLY FAILED: Missing Hub builder outputs in landing-zone JSON." >&2; exit 1; }
    build_project="$hub_p"
    build_ar="$hub_ar"
    build_sa="$hub_sa"
    sa_project="$hub_p"
    echo "WARNING: Building customer Dockerfile inside Hub project '${hub_p}' (--allow-hub-customer-image-build set; no Sandbox project provisioned)." >&2
  else
    echo "APPLY FAILED: Refusing to build customer Dockerfile with Hub release_builder SA (costela H3 / C1)." >&2
    echo "  Provision the isolated Sandbox project (enable_sandbox_project=true), OR pass --allow-hub-customer-image-build on 2-project Hubs." >&2
    exit 1
  fi

  local cfg_slug mono_prefix origin_url="" origin_hash="" img_slug base_branch target_cfg_rel
  cfg_slug="$(jq -r '(.slug // "") | if . == "" then "customer" else . end' <<< "$repo_cfg")"
  mono_prefix="$(jq -r 'if .monorepo.enabled then (.monorepo.agent_prefix // "") else "" end' <<< "$repo_cfg")"
  target_cfg_rel="$(jq -r '.config_rel_path // ""' <<< "$repo_cfg")"
  base_branch="$(resolve_repo_base_branch "$target_cfg_rel")"
  origin_url="$(read_raw_git_origin_url "$TARGET_REPO")"
  if [[ -n "$origin_url" ]]; then
    origin_hash="$(printf '%s' "$origin_url" | "${FDE_PYTHON:-python3}" -c 'import hashlib, sys; print(hashlib.sha256(sys.stdin.read().strip().encode()).hexdigest()[:6])')"
  fi
  img_slug="${cfg_slug}${mono_prefix:+-$mono_prefix}${origin_hash:+-$origin_hash}"

  if [[ -n "$df_rel" ]]; then
    HARNESS_IMAGE_ANTIGRAVITY="$(_build_one_customer_dockerfile "$df_rel" "$verify_json" "$base_img" "$build_project" "$region" "$build_ar" "$build_sa" "$sa_project" "$staging_bkt" "${img_slug}-antigravity" "$base_branch")" || exit 1
    echo "PINNED CUSTOMER RUNTIME IMAGE: ${HARNESS_IMAGE_ANTIGRAVITY}"
  fi
  if [[ -n "$tester_df_rel" ]]; then
    # Chain the tester image onto the built core customer runtime when present so core tools are inherited.
    local tester_base_img="${HARNESS_IMAGE_ANTIGRAVITY:-$base_img}"
    HARNESS_IMAGE_TESTER="$(_build_one_customer_dockerfile "$tester_df_rel" "$tester_verify_json" "$tester_base_img" "$build_project" "$region" "$build_ar" "$build_sa" "$sa_project" "$staging_bkt" "${img_slug}-tester-antigravity" "$base_branch")" || exit 1
    echo "PINNED CUSTOMER TESTER IMAGE: ${HARNESS_IMAGE_TESTER}"
  fi
}

