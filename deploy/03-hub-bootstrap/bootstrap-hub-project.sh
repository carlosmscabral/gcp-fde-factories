#!/usr/bin/env bash
# Stage 03 Hub Bootstrap thin composition root (Contract 2: platform-init/preflight/plan/backup/apply/rollback/overlay-sync).
# Parses CLI flags safely, normalizes paths, sources modular lib/*.sh helpers, and dispatches the requested action.
set -euo pipefail
# Propagate errexit into command substitutions so failed helper builds never fall through (P0-5).
shopt -s inherit_errexit 2>/dev/null || true

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Resolve an explicit Python interpreter without mutating PATH from CWD or world-writable parents (B-10).
# Callers may pass FDE_PYTHON=/abs/path/to/python3. Otherwise prefer active PATH python3 or root-owned /opt/gcp-fde/.venv.
resolve_fde_python() {
  if [[ -n "${FDE_PYTHON:-}" ]]; then
    if [[ "${FDE_PYTHON}" != /* || ! -x "${FDE_PYTHON}" ]]; then
      echo "ERROR: FDE_PYTHON must be an absolute path to an executable Python interpreter: '${FDE_PYTHON}'." >&2
      exit 1
    fi
    return 0
  fi
  if command -v python3 >/dev/null 2>&1 && python3 -c "import yaml, jsonschema" >/dev/null 2>&1; then
    FDE_PYTHON="$(command -v python3)"
    return 0
  fi
  if [[ -x "/opt/gcp-fde/.venv/bin/python3" ]] && /opt/gcp-fde/.venv/bin/python3 -c "import yaml, jsonschema" >/dev/null 2>&1; then
    FDE_PYTHON="/opt/gcp-fde/.venv/bin/python3"
    return 0
  fi
  local repo_root=""
  repo_root="$(cd "${SCRIPT_DIR}/../.." 2>/dev/null && pwd)" || true
  if [[ -n "$repo_root" && "$repo_root" != /tmp && "$repo_root" != /tmp/* && -f "${repo_root}/compat.yaml" && -d "${repo_root}/packs" && -x "${repo_root}/.venv/bin/python3" ]]; then
    if "${repo_root}/.venv/bin/python3" -c "import yaml, jsonschema" >/dev/null 2>&1; then
      FDE_PYTHON="${repo_root}/.venv/bin/python3"
      return 0
    fi
  fi
  if command -v python3 >/dev/null 2>&1; then
    FDE_PYTHON="$(command -v python3)"
    return 0
  fi
  FDE_PYTHON="python3"
}
resolve_fde_python
export FDE_PYTHON
# shellcheck source=lib/hub_api.sh
source "${SCRIPT_DIR}/lib/hub_api.sh"
# shellcheck source=lib/customer_image.sh
source "${SCRIPT_DIR}/lib/customer_image.sh"
# shellcheck source=lib/hub_reconcile.sh
source "${SCRIPT_DIR}/lib/hub_reconcile.sh"
# shellcheck source=lib/hub_token_budgets.sh
source "${SCRIPT_DIR}/lib/hub_token_budgets.sh"
# shellcheck source=lib/hub_lifecycle.sh
source "${SCRIPT_DIR}/lib/hub_lifecycle.sh"

ACTION="${1:-}"
KIT_DIR=""
LANDING_ZONE_JSON=""
STAGE02_OUTPUTS_JSON="${STAGE02_OUTPUTS_JSON:-}"
HUB_URL=""
CANONICAL_HUB_URL=""
AUTH_MODE="token"
HUB_ADMIN_SA=""
IAP_PROXY_PID=""
IAP_JWT_CACHE_FILE=""
PROJECT_SLUG=""
TARGET_REPO=""
CONFIG_PATH=""
GCLOUD_CONFIG=""
BROKER_ID_OVERRIDE=""
SKIP_CUSTOMER_IMAGE_BUILD="false"
ALLOW_HUB_CUSTOMER_IMAGE_BUILD="false"
ALLOW_HUB_EXPERIMENT_ENABLE="false"
ALLOW_MISSING_PROJECT_LIMITS="false"
HARNESS_IMAGE_TESTER=""
BACKUP_DIR=""
HARNESS_IMAGE_ANTIGRAVITY=""
HARNESS_IMAGE_CLAUDE=""
START_COORDINATOR="auto"
ALLOW_UNPUSHED_FACTORY="false"
GITHUB_TOKEN_MISSING_WARNING="false"
RESOLVED_HUB_PROJECT_ID=""
SIBLING_ROOT_SETTINGS_IGNORED="false"
TMP_CLEANUP_DIRS=()
TMP_CLEANUP_FILES=()
PROJ_FLAGS=()

cleanup_tmp() {
  local d f
  if [[ -n "${IAP_PROXY_PID:-}" ]]; then
    kill "$IAP_PROXY_PID" >/dev/null 2>&1 || true
    wait "$IAP_PROXY_PID" >/dev/null 2>&1 || true
    IAP_PROXY_PID=""
  fi
  for f in "${TMP_CLEANUP_FILES[@]:-}"; do
    [[ -n "$f" && -f "$f" ]] && rm -f "$f"
  done
  for d in "${TMP_CLEANUP_DIRS[@]:-}"; do
    [[ -n "$d" && -d "$d" ]] && rm -rf "$d"
  done
  return 0
}
trap cleanup_tmp EXIT
trap 'cleanup_tmp; exit 130' INT
trap 'cleanup_tmp; exit 143' TERM

usage() {
  cat <<'EOF'
Usage: bootstrap-hub-project.sh <platform-init|preflight|plan|backup|apply|rollback|overlay-sync> \
  --kit <release-kit-dir> --hub <https-or-loopback-url> \
  [--auth-mode <token|iap-sa>] [--hub-admin-sa <sa-email>] \
  [--landing-zone <landing-zone-outputs.json>] [--stage02-outputs <stage02-outputs.json>] [--repo <target-repo-dir>] [--config <.factory/[<prefix>/]factory.yaml>] \
  [--project <slug>] [--broker <broker-id>] [--backup-dir <dir>] [--gcloud-config <name>] \
  [--skip-customer-image-build] [--allow-hub-customer-image-build] [--allow-hub-experiment-enable] [--allow-missing-project-limits] \
  [--harness-image-antigravity <digest-or-registry-ref>] [--harness-image-claude <digest-or-registry-ref>] \
  [--start-coordinator | --no-start-coordinator] [--allow-unpushed-factory]
EOF
  exit 2
}

require_flag_val() {
  [[ $# -ge 2 && -n "${2:-}" && "${2:-}" != --* ]] || { echo "Missing or invalid value for $1" >&2; usage; }
}

shift || usage
while [[ $# -gt 0 ]]; do
  case "$1" in
    --kit) require_flag_val "$@"; KIT_DIR="$2"; shift 2 ;;
    --hub) require_flag_val "$@"; HUB_URL="$2"; shift 2 ;;
    --auth-mode) require_flag_val "$@"; AUTH_MODE="$2"; shift 2 ;;
    --hub-admin-sa) require_flag_val "$@"; HUB_ADMIN_SA="$2"; shift 2 ;;
    --project) require_flag_val "$@"; PROJECT_SLUG="$2"; shift 2 ;;
    --landing-zone) require_flag_val "$@"; LANDING_ZONE_JSON="$2"; shift 2 ;;
    --stage02-outputs) require_flag_val "$@"; STAGE02_OUTPUTS_JSON="$2"; shift 2 ;;
    --repo) require_flag_val "$@"; TARGET_REPO="$2"; shift 2 ;;
    --config) require_flag_val "$@"; CONFIG_PATH="$2"; shift 2 ;;
    --gcloud-config) require_flag_val "$@"; GCLOUD_CONFIG="$2"; shift 2 ;;
    --broker) require_flag_val "$@"; BROKER_ID_OVERRIDE="$2"; shift 2 ;;
    --backup-dir) require_flag_val "$@"; BACKUP_DIR="$2"; shift 2 ;;
    --harness-image-antigravity) require_flag_val "$@"; HARNESS_IMAGE_ANTIGRAVITY="$2"; shift 2 ;;
    --harness-image-claude) require_flag_val "$@"; HARNESS_IMAGE_CLAUDE="$2"; shift 2 ;;
    --skip-customer-image-build) SKIP_CUSTOMER_IMAGE_BUILD="true"; shift ;;
    --allow-hub-customer-image-build) ALLOW_HUB_CUSTOMER_IMAGE_BUILD="true"; shift ;;
    --allow-hub-experiment-enable) ALLOW_HUB_EXPERIMENT_ENABLE="true"; shift ;;
    --allow-missing-project-limits) ALLOW_MISSING_PROJECT_LIMITS="true"; shift ;;
    --start-coordinator) START_COORDINATOR="true"; shift ;;
    --no-start-coordinator) START_COORDINATOR="false"; shift ;;
    --allow-unpushed-factory) ALLOW_UNPUSHED_FACTORY="true"; shift ;;
    *) echo "Unknown flag: $1" >&2; usage ;;
  esac
done

[[ -n "$KIT_DIR" && -n "$HUB_URL" ]] || usage
case "$ACTION" in
  platform-init|preflight|plan|backup|apply|overlay-sync|rollback) ;;
  *) usage ;;
esac
KIT_DIR="$(cd "$KIT_DIR" && pwd)"
if [[ -n "$LANDING_ZONE_JSON" && -f "$LANDING_ZONE_JSON" ]]; then
  LANDING_ZONE_JSON="$(cd "$(dirname "$LANDING_ZONE_JSON")" && pwd)/$(basename "$LANDING_ZONE_JSON")"
fi
if [[ -n "$STAGE02_OUTPUTS_JSON" && -f "$STAGE02_OUTPUTS_JSON" ]]; then
  STAGE02_OUTPUTS_JSON="$(cd "$(dirname "$STAGE02_OUTPUTS_JSON")" && pwd)/$(basename "$STAGE02_OUTPUTS_JSON")"
fi
if [[ -n "$BACKUP_DIR" ]]; then mkdir -p "$BACKUP_DIR"; BACKUP_DIR="$(cd "$BACKUP_DIR" && pwd)"; fi
if [[ -n "$CONFIG_PATH" && -z "$TARGET_REPO" ]]; then echo "ERROR: --config requires --repo <target-repo-dir>." >&2; exit 2; fi
if [[ -n "$TARGET_REPO" && ! -d "$TARGET_REPO" ]]; then echo "ERROR: --repo '${TARGET_REPO}' is not an existing directory." >&2; exit 2; fi
if [[ -n "$TARGET_REPO" && -d "$TARGET_REPO" ]]; then
  TARGET_REPO="$(cd "$TARGET_REPO" && pwd -P)"
  if [[ -n "$CONFIG_PATH" ]]; then
    CONFIG_PATH="$("${FDE_PYTHON}" - "$TARGET_REPO" "$CONFIG_PATH" <<'PYEOF'
import pathlib, sys
repo = pathlib.Path(sys.argv[1]).resolve()
raw = pathlib.Path(sys.argv[2])
target = raw.resolve() if raw.is_absolute() else (repo / raw).resolve()
try:
    rel = target.relative_to(repo).as_posix()
except ValueError:
    print(f"ERROR: --config '{sys.argv[2]}' escapes --repo '{repo}'.", file=sys.stderr)
    raise SystemExit(1)
print(rel)
PYEOF
)"
  fi
  cd "$TARGET_REPO"
fi
export CANONICAL_HUB_URL="$HUB_URL"
if [[ "$AUTH_MODE" != "token" && "$AUTH_MODE" != "iap-sa" ]]; then
  echo "ERROR: Invalid --auth-mode '${AUTH_MODE}'. Expected 'token' or 'iap-sa'." >&2
  exit 2
fi
if [[ "$AUTH_MODE" == "iap-sa" ]]; then
  init_iap_sa_auth_session
fi
# Export the canonical Hub URL (never the ephemeral loopback proxy URL or session token) to child processes (ADV-L7).
export SCION_HUB_ENDPOINT="$CANONICAL_HUB_URL"
[[ -n "$PROJECT_SLUG" ]] && PROJ_FLAGS=(--project "$PROJECT_SLUG")

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || { echo "Missing required CLI: $1" >&2; exit 1; }
}

parse_repo_cfg() {
  local pack_name="$1" cfg_args=()
  [[ -n "$CONFIG_PATH" ]] && cfg_args=(--config "$CONFIG_PATH")
  if [[ -n "$TARGET_REPO" && ( -n "$CONFIG_PATH" || -f "$TARGET_REPO/.factory/factory.yaml" || -f "$TARGET_REPO/.factory/hub-project.yaml" ) ]]; then
    require_cmd "${FDE_PYTHON}"
    if ! "${FDE_PYTHON}" -c "import yaml, jsonschema" >/dev/null 2>&1; then
      echo "ERROR: Python interpreter '${FDE_PYTHON}' lacks PyYAML or jsonschema. Export FDE_PYTHON=/abs/path/to/venv/bin/python3 or activate the factory virtualenv." >&2
      exit 1
    fi
    "${FDE_PYTHON}" "$SCRIPT_DIR/parse_hub_project.py" --repo "$TARGET_REPO" --expected-pack "$pack_name" "${cfg_args[@]}"
  else
    cat <<'JSON'
{"schema_version":"2","slug":"","config_rel_path":".factory/factory.yaml","coordinator_brief_rel":".factory/coordinator-bootstrap-brief.md","pack":"","mode":"sandbox-direct","deploy_target":"","existing_hub":false,"diversity_profile":"cross-model","limits":{"default_max_duration":"2h","default_max_turns":60,"default_max_model_calls":150,"auto_suspend_idle":true,"token_budgets":{"configured":false,"project_daily_tokens":0,"project_monthly_tokens":0,"action":"pause_new","unmeasured_harness_policy":"allow"}},"exclude_skills":[],"overlay_skills":[],"kaizen":{"enabled":true,"schedule_cron":"0 0 * * *","time_zone":"America/Sao_Paulo","coordinator_agent":"coordinator"},"harnesses":{"default":"antigravity-vertex","claude_model_garden_enabled":false,"vertex_gemini_location":"global","vertex_claude_region":"global"},"model_routing":{},"monorepo":{"enabled":false,"subdir":"","agent_prefix":""},"roster":{"preset":"lean","enabled_roles":[],"disabled_roles":[],"max_wip":3,"reviewer_replicas":1},"toolchain":{"dockerfile":"","tester_dockerfile":"","verify_binaries":[],"tester_verify_binaries":[],"pinned_image":""},"intake":{"enabled":false,"provider":"github","max_concurrent_issues":2,"scope_label":"","release_label":"factory:ready","hold_label":"factory:hold","cadence_cron":"*/5 * * * *","time_zone":"America/Sao_Paulo","paused":false}}
JSON
  fi
}

case "$ACTION" in
  platform-init) do_platform_init ;;
  preflight) do_preflight ;;
  plan) do_plan ;;
  backup) do_backup ;;
  apply) do_apply ;;
  overlay-sync) do_overlay_sync ;;
  rollback) do_rollback ;;
  *) usage ;;
esac
