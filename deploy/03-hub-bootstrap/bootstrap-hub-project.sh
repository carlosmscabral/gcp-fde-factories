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
DRY_RUN="false"
PROJECT_SLUG=""
TARGET_REPO=""
CONFIG_PATH=""
GCLOUD_CONFIG=""
BROKER_ID_OVERRIDE=""
SKIP_CUSTOMER_IMAGE_BUILD="false"
ALLOW_HUB_CUSTOMER_IMAGE_BUILD="false"
ALLOW_HUB_EXPERIMENT_ENABLE="false"
ALLOW_MISSING_PROJECT_LIMITS="false"
PRESERVE_PROJECT_LIMIT_CLAMPS="false"
PROJECT_LIMIT_CLAMPS_PRESERVED="false"
PROJECT_LIMIT_CLAMPS_CLEARED="false"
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
  [--kit <release-kit-dir>] [--hub <https-or-loopback-url>] [--dry-run] \
  [--auth-mode <token|iap-sa>] [--hub-admin-sa <sa-email>] \
  [--landing-zone <landing-zone-outputs.json>] [--stage02-outputs <stage02-outputs.json>] [--repo <target-repo-dir>] [--config <.factory/[<prefix>/]factory.yaml>] \
  [--project <slug>] [--broker <broker-id>] [--backup-dir <dir>] [--gcloud-config <name>] \
  [--skip-customer-image-build] [--allow-hub-customer-image-build] [--allow-hub-experiment-enable] [--allow-missing-project-limits] [--preserve-project-limit-clamps] \
  [--harness-image-antigravity <digest-or-registry-ref>] [--harness-image-claude <digest-or-registry-ref>] \
  [--start-coordinator | --no-start-coordinator] [--allow-unpushed-factory]
  Note: --dry-run is supported only for 'apply' and 'overlay-sync'. Other actions exit 2.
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
    --dry-run) DRY_RUN="true"; shift ;;
    --skip-customer-image-build) SKIP_CUSTOMER_IMAGE_BUILD="true"; shift ;;
    --allow-hub-customer-image-build) ALLOW_HUB_CUSTOMER_IMAGE_BUILD="true"; shift ;;
    --allow-hub-experiment-enable) ALLOW_HUB_EXPERIMENT_ENABLE="true"; shift ;;
    --allow-missing-project-limits) ALLOW_MISSING_PROJECT_LIMITS="true"; shift ;;
    --preserve-project-limit-clamps) PRESERVE_PROJECT_LIMIT_CLAMPS="true"; shift ;;
    --start-coordinator) START_COORDINATOR="true"; shift ;;
    --no-start-coordinator) START_COORDINATOR="false"; shift ;;
    --allow-unpushed-factory) ALLOW_UNPUSHED_FACTORY="true"; shift ;;
    *) echo "Unknown flag: $1" >&2; usage ;;
  esac
done

# Auto-detect enclosing Release Kit when invoked from <kit>/bootstrap/bootstrap-hub-project.sh (QW-3).
if [[ -z "$KIT_DIR" && -f "${SCRIPT_DIR}/../manifest.json" ]]; then
  KIT_DIR="${SCRIPT_DIR}/.."
fi
if [[ -n "$STAGE02_OUTPUTS_JSON" && -f "$STAGE02_OUTPUTS_JSON" ]]; then
  STAGE02_OUTPUTS_JSON="$(cd "$(dirname "$STAGE02_OUTPUTS_JSON")" && pwd)/$(basename "$STAGE02_OUTPUTS_JSON")"
  if [[ -z "$HUB_URL" ]]; then
    eval "$(load_s02_env "$STAGE02_OUTPUTS_JSON" "S02_IAP_PROXY_SERVICE_URI,S02_HUB_PUBLIC_URL,S02_HUB_URL,S02_HUB_ENDPOINT")"
    if [[ "$AUTH_MODE" == "iap-sa" ]]; then
      if [[ -n "${S02_IAP_PROXY_SERVICE_URI:-}" ]]; then
        HUB_URL="${S02_HUB_PUBLIC_URL:-${S02_IAP_PROXY_SERVICE_URI}}"
      else
        HUB_URL=""
      fi
    else
      HUB_URL="${S02_HUB_PUBLIC_URL:-${S02_HUB_URL:-${S02_HUB_ENDPOINT:-${S02_IAP_PROXY_SERVICE_URI:-}}}}"
    fi
  fi
fi
[[ -n "$KIT_DIR" && -n "$HUB_URL" ]] || usage
case "$ACTION" in
  platform-init|preflight|plan|backup|apply|overlay-sync|rollback) ;;
  *) usage ;;
esac
# Reject unsupported --dry-run actions before creating backup directories or IAP auth sessions (ISSUE-110).
if [[ "$DRY_RUN" == "true" ]]; then
  case "$ACTION" in
    apply|overlay-sync) ;;
    *)
      echo "ERROR: --dry-run is supported only for 'apply' and 'overlay-sync' (not '${ACTION}')." >&2
      exit 2
      ;;
  esac
fi
KIT_DIR="$(cd "$KIT_DIR" && pwd)"
if [[ -n "$LANDING_ZONE_JSON" && -f "$LANDING_ZONE_JSON" ]]; then
  LANDING_ZONE_JSON="$(cd "$(dirname "$LANDING_ZONE_JSON")" && pwd)/$(basename "$LANDING_ZONE_JSON")"
fi
if [[ -n "$BACKUP_DIR" ]]; then
  if [[ "$DRY_RUN" != "true" ]]; then
    mkdir -p "$BACKUP_DIR"
  fi
  if [[ -d "$BACKUP_DIR" ]]; then
    BACKUP_DIR="$(cd "$BACKUP_DIR" && pwd)"
  fi
fi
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
  ensure_iap_sa_admin_role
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
    require_cmd "${FDE_PYTHON}"
    "${FDE_PYTHON}" "$SCRIPT_DIR/parse_hub_project.py" --defaults
  fi
}

case "$ACTION" in
  platform-init) do_platform_init ;;
  preflight) do_preflight ;;
  plan) do_plan ;;
  backup) do_backup ;;
  apply)
    if [[ "$DRY_RUN" == "true" ]]; then
      ACTION="plan"
      do_plan
    else
      do_apply
    fi
    ;;
  overlay-sync) do_overlay_sync ;;
  rollback) do_rollback ;;
  *) usage ;;
esac
