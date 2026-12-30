#!/usr/bin/env bash
# Modular Scion Hub REST API, project resolution, Dockerless linking, experiment preflight, and limits helpers.
# Sourced by bootstrap-hub-project.sh so Hub HTTP auth, pagination, symlink checks, and fail-closed guards live in one place.

UUID_REGEX='^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
# Allow sourcing lib/hub_api.sh standalone in tests or subshells without requiring bootstrap-hub-project.sh to pre-set SCRIPT_DIR.
: "${SCRIPT_DIR:="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"}"

load_cfg_env() {
  # Flattens parsed factory config JSON into scoped CFG_* shell variables in one Python call instead of repeated jq forks (W2-4).
  local repo_cfg="$1" pack_prefix="${2:-}" keys="${3:-}"
  local extra=()
  [[ -n "$keys" ]] && extra=(--keys "$keys")
  "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --cfg-env --pack-prefix "$pack_prefix" "${extra[@]}" <<< "$repo_cfg"
}

load_lz_env() {
  # Flattens Stage 01 landing-zone outputs JSON into scoped LZ_* shell variables in one Python call (W2-4).
  local lz_file="$1" keys="${2:-}"
  local extra=()
  [[ -n "$keys" ]] && extra=(--keys "$keys")
  "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --lz-env "$lz_file" "${extra[@]}"
}

load_s02_env() {
  # Flattens Stage 02 outputs JSON into scoped S02_* shell variables in one Python call (W2-4, QW-3).
  local s02_file="$1" keys="${2:-}"
  local extra=()
  [[ -n "$keys" ]] && extra=(--keys "$keys")
  "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --stage02-env "$s02_file" "${extra[@]}"
}

load_manifest_env() {
  # Flattens Release Kit manifest.json into scoped KIT_* shell variables in one Python call (W2-4).
  local manifest_file="$1" keys="${2:-}"
  local extra=()
  [[ -n "$keys" ]] && extra=(--keys "$keys")
  "${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --manifest-env "$manifest_file" "${extra[@]}"
}

validate_uuid_or_fail() {
  # Rejects malformed Hub project UUIDs before interpolation into REST paths or skill URIs.
  local val="$1" src="$2"
  if [[ ! "$val" =~ $UUID_REGEX ]]; then
    echo "ERROR: Invalid Hub project UUID '${val}' from ${src}." >&2
    return 1
  fi
}

validate_hub_url_for_api() {
  # Enforces https:// or loopback http:// URLs before transmitting bearer credentials over REST (L1, M1).
  local url="$1"
  if [[ "$url" =~ ^https://[^[:space:]]+$ ]]; then
    return 0
  fi
  if [[ "$url" =~ ^http://(127\.0\.0\.1|localhost|\[::1\])(:[0-9]+)?(/.*)?$ ]]; then
    return 0
  fi
  echo "ERROR: Invalid or insecure Hub URL '${url}' for REST API calls. Use https:// or a loopback http:// URL." >&2
  return 1
}

validate_https_hub_url_for_iap() {
  # Fails closed on non-HTTPS Hub URLs (or control characters/whitespace) when using --auth-mode iap-sa (Issue #53).
  local url="$1"
  if [[ "$url" == *[[:cntrl:]]* ]]; then
    echo "ERROR: --auth-mode iap-sa requires an https:// Hub URL without control characters." >&2
    return 1
  fi
  if [[ "$url" =~ ^[Hh][Tt][Tt][Pp][Ss]://[^[:space:]]+$ ]]; then
    return 0
  fi
  echo "ERROR: --auth-mode iap-sa requires an https:// Hub URL (refusing '${url}')." >&2
  return 1
}

has_hub_api_auth() {
  # Returns 0 when Stage 03 can execute authenticated Hub REST API requests (SCION_HUB_TOKEN or --auth-mode iap-sa).
  [[ "${AUTH_MODE:-token}" == "iap-sa" || -n "${SCION_HUB_TOKEN:-}" ]]
}

resolve_iap_sa_auth_py() {
  # Resolves the single-source scripts/lib/iap_sa_auth.py helper inside a Release Kit or source checkout.
  local cand
  for cand in \
    "${SCRIPT_DIR}/../scripts/lib/iap_sa_auth.py" \
    "${SCRIPT_DIR}/../../scripts/lib/iap_sa_auth.py" \
    "${KIT_DIR:-}/scripts/lib/iap_sa_auth.py"; do
    if [[ -n "$cand" && -f "$cand" ]]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  echo "ERROR: Could not locate scripts/lib/iap_sa_auth.py for --auth-mode iap-sa." >&2
  return 1
}

resolve_iap_hub_admin_sa() {
  # Resolves --hub-admin-sa from explicit CLI flag, Stage 02 outputs JSON, or Stage 01 landing-zone JSON.
  if [[ -n "${HUB_ADMIN_SA:-}" ]]; then
    printf '%s\n' "$HUB_ADMIN_SA"
    return 0
  fi
  local candidate=""
  if [[ -n "${STAGE02_OUTPUTS_JSON:-}" && -f "$STAGE02_OUTPUTS_JSON" ]]; then
    local S02_HUB_ADMIN_SA_EMAIL=""
    eval "$(load_s02_env "$STAGE02_OUTPUTS_JSON" "S02_HUB_ADMIN_SA_EMAIL")" 2>/dev/null || true
    candidate="$S02_HUB_ADMIN_SA_EMAIL"
  fi
  if [[ -z "$candidate" && -n "${LANDING_ZONE_JSON:-}" && -f "$LANDING_ZONE_JSON" ]]; then
    local LZ_HUB_ADMIN_SA_EMAIL=""
    eval "$(load_lz_env "$LANDING_ZONE_JSON" "LZ_HUB_ADMIN_SA_EMAIL")" 2>/dev/null || true
    candidate="$LZ_HUB_ADMIN_SA_EMAIL"
  fi
  if [[ -z "$candidate" ]]; then
    echo "ERROR: --auth-mode iap-sa requires --hub-admin-sa or hub_admin_sa_email in --stage02-outputs / --landing-zone." >&2
    return 1
  fi
  HUB_ADMIN_SA="$candidate"
  printf '%s\n' "$HUB_ADMIN_SA"
}

IAP_JWT_TTL=600
IAP_JWT_REFRESH_MARGIN=120
# Keep IAP_JWT_TOKEN strictly unexported in the parent shell (never export to child subprocesses).
: "${IAP_JWT_TOKEN:=}"
: "${IAP_JWT_EXP:=0}"
: "${IAP_AUTH_SA:=}"
: "${IAP_AUTH_PY:=}"

_validate_token_cmd_part() {
  # Rejects single quotes and all control characters (including newlines) before embedding values in SCION_TRANSPORT_TOKEN_CMD.
  local val="$1" label="$2"
  if [[ -z "$val" ]]; then
    echo "ERROR: ${label} must not be empty for SCION_TRANSPORT_TOKEN_CMD." >&2
    return 1
  fi
  if [[ "$val" == *[[:cntrl:]]* || "$val" == *"'"* ]]; then
    echo "ERROR: ${label} contains a single quote or control character." >&2
    return 1
  fi
}

ensure_fresh_iap_jwt() {
  # Refreshes the unexported parent-shell IAP JWT when remaining lifetime drops to or below IAP_JWT_REFRESH_MARGIN.
  # Call this in the parent shell before $(...) subshells and before curl status captures so updates persist.
  [[ "${AUTH_MODE:-token}" == "iap-sa" ]] || return 0
  if [[ -z "${IAP_AUTH_SA:-}" || -z "${IAP_AUTH_PY:-}" ]]; then
    echo "ERROR: IAP SA auth session is not initialized. Call init_iap_sa_auth_session in the parent shell before hub_api_request." >&2
    return 1
  fi
  local now _had_xtrace=0 _had_allexport=0
  now="$(date +%s)"
  { if [[ $- == *x* ]]; then _had_xtrace=1; set +x; fi; } 2>/dev/null
  if [[ -n "${IAP_JWT_TOKEN:-}" && "${IAP_JWT_EXP:-0}" =~ ^[0-9]+$ && "${IAP_JWT_EXP}" -gt $((now + IAP_JWT_REFRESH_MARGIN)) ]]; then
    if [[ "$_had_xtrace" -eq 1 ]]; then set -x; fi
    return 0
  fi
  local err_file minted="" rc=0
  err_file="$(mktemp)"
  chmod 0600 "$err_file"
  local mint_args=("$IAP_AUTH_PY" mint --hub "$CANONICAL_HUB_URL" --sa "$IAP_AUTH_SA" --ttl "$IAP_JWT_TTL")
  if [[ -n "${GCLOUD_CONFIG:-}" ]]; then
    mint_args+=(--gcloud-config "$GCLOUD_CONFIG")
  fi
  if [[ $- == *a* ]]; then _had_allexport=1; set +a; fi
  minted="$("${FDE_PYTHON:-python3}" "${mint_args[@]}" 2>"$err_file")" || rc=$?
  if [[ "$rc" -ne 0 ]]; then
    echo "ERROR: Failed to mint IAP JWT: $(cat "$err_file" 2>/dev/null || true)" >&2
    rm -f "$err_file"
    if [[ "$_had_allexport" -eq 1 ]]; then set -a; fi
    if [[ "$_had_xtrace" -eq 1 ]]; then set -x; fi
    return 1
  fi
  rm -f "$err_file"
  if [[ ! "$minted" =~ ^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$ ]]; then
    echo "ERROR: iap_sa_auth.py mint returned a malformed IAP JWT." >&2
    if [[ "$_had_allexport" -eq 1 ]]; then set -a; fi
    if [[ "$_had_xtrace" -eq 1 ]]; then set -x; fi
    return 1
  fi
  unset IAP_JWT_TOKEN 2>/dev/null || true
  IAP_JWT_TOKEN="$minted"
  export -n IAP_JWT_TOKEN 2>/dev/null || true
  IAP_JWT_EXP=$((now + IAP_JWT_TTL))
  if [[ "$_had_allexport" -eq 1 ]]; then set -a; fi
  if [[ "$_had_xtrace" -eq 1 ]]; then set -x; fi
  return 0
}

init_iap_sa_auth_session() {
  # Configures stateless SCION_TRANSPORT_TOKEN_CMD for scion CLI and primes the parent-shell IAP JWT cache for REST (WK-009).
  validate_https_hub_url_for_iap "$CANONICAL_HUB_URL" || exit 1
  local sa_email auth_py py_bin norm_hub="" norm_err="" norm_rc=0
  sa_email="$(resolve_iap_hub_admin_sa)" || exit 1
  auth_py="$(resolve_iap_sa_auth_py)" || exit 1
  py_bin="${FDE_PYTHON:-python3}"

  # Validate all paths and inputs before invoking auth_py so unsafe single quotes or control chars never execute.
  _validate_token_cmd_part "$py_bin" "Python interpreter path" || exit 1
  _validate_token_cmd_part "$auth_py" "iap_sa_auth.py path" || exit 1
  _validate_token_cmd_part "$CANONICAL_HUB_URL" "Hub URL" || exit 1
  _validate_token_cmd_part "$sa_email" "Hub admin SA email" || exit 1
  if [[ -n "${GCLOUD_CONFIG:-}" ]]; then
    if [[ ! "$GCLOUD_CONFIG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]]; then
      echo "ERROR: Invalid gcloud configuration name '${GCLOUD_CONFIG}'." >&2
      exit 1
    fi
    _validate_token_cmd_part "$GCLOUD_CONFIG" "gcloud configuration" || exit 1
  fi

  # Normalize CANONICAL_HUB_URL via the single-source Python validator so CLI, REST, and .scion/settings.yaml match.
  norm_err="$(mktemp)"
  chmod 0600 "$norm_err"
  norm_hub="$("$py_bin" "$auth_py" normalize-url --hub "$CANONICAL_HUB_URL" 2>"$norm_err")" || norm_rc=$?
  if [[ "$norm_rc" -ne 0 || -z "$norm_hub" ]]; then
    echo "ERROR: Invalid Hub URL for --auth-mode iap-sa: $(cat "$norm_err" 2>/dev/null || true)" >&2
    rm -f "$norm_err"
    exit 1
  fi
  rm -f "$norm_err"
  _validate_token_cmd_part "$norm_hub" "Hub URL" || exit 1
  CANONICAL_HUB_URL="$norm_hub"

  # Clear inherited Scion auth variables strictly in iap-sa mode so stale tokens or SCION_TRANSPORT_SA cannot override cmdsource.
  unset SCION_HUB_TOKEN SCION_AUTH_TOKEN SCION_TRANSPORT_TOKEN SCION_TRANSPORT_TOKEN_FILE SCION_TRANSPORT_TOKEN_EXPIRY SCION_TRANSPORT_SA SCION_TRANSPORT_AUDIENCE SCION_TRANSPORT_IAP_METHOD

  local token_cmd="'${py_bin}' '${auth_py}' 'mint' '--hub' '${CANONICAL_HUB_URL}' '--sa' '${sa_email}' '--ttl' '${IAP_JWT_TTL}'"
  if [[ -n "${GCLOUD_CONFIG:-}" ]]; then
    token_cmd+=" '--gcloud-config' '${GCLOUD_CONFIG}'"
  fi
  export SCION_TRANSPORT_MODE="iap"
  export SCION_TRANSPORT_TOKEN_CMD="$token_cmd"

  local _had_allexport=0
  if [[ $- == *a* ]]; then _had_allexport=1; set +a; fi
  IAP_AUTH_SA="$sa_email"
  HUB_ADMIN_SA="$sa_email"
  IAP_AUTH_PY="$auth_py"
  unset IAP_JWT_TOKEN 2>/dev/null || true
  IAP_JWT_TOKEN=""
  export -n IAP_JWT_TOKEN 2>/dev/null || true
  IAP_JWT_EXP=0
  if [[ "$_had_allexport" -eq 1 ]]; then set -a; fi
  HUB_URL="$CANONICAL_HUB_URL"
  ensure_fresh_iap_jwt || exit 1

  # Fail closed if a stored login (~/.scion/credentials.json) or ~/.scion/scion-token overrides transport auth on scion CLI.
  if command -v scion >/dev/null 2>&1; then
    local doc_json="" auth_src=""
    doc_json="$(scion doctor --format json --hub "$CANONICAL_HUB_URL" 2>/dev/null || true)"
    if [[ -n "$doc_json" ]]; then
      # Pass doctor JSON on stdin via -c instead of a heredoc so stdin stays bound to the pipe and avoids argv E2BIG.
      auth_src="$(printf '%s' "$doc_json" | "$py_bin" -c '
import json, sys
try:
    payload = json.load(sys.stdin)
except Exception:
    raise SystemExit(0)
if isinstance(payload, dict):
    hub = payload.get("hub") if isinstance(payload.get("hub"), dict) else {}
    auth = hub.get("auth") if isinstance(hub.get("auth"), dict) else {}
    src = auth.get("source")
    if isinstance(src, str):
        print(src.strip())
')"
      if [[ -n "$auth_src" && "$auth_src" != "transport" ]]; then
        echo "ERROR: Scion CLI selected auth source '${auth_src}' instead of 'transport' for ${CANONICAL_HUB_URL}. A stored login or ~/.scion/scion-token overrides --auth-mode iap-sa. Run 'scion hub auth logout --hub \"${CANONICAL_HUB_URL}\"' (or remove ~/.scion/scion-token) and retry." >&2
        exit 1
      fi
    fi
  fi
  echo "HEADLESS IAP SA AUTH ACTIVE: ${sa_email} -> ${CANONICAL_HUB_URL} (SCION_TRANSPORT_TOKEN_CMD)"
}

print_hub_admin_promote_hint() {
  # Reuses the single-source Scion v0.5.0 promote hint from scripts/lib/iap_sa_auth.py (no duplicated marker text).
  local sa_email="${1:-}" role="${2:-}" auth_py=""
  auth_py="$(resolve_iap_sa_auth_py 2>/dev/null || true)"
  if [[ -n "$auth_py" ]]; then
    "${FDE_PYTHON:-python3}" "$auth_py" promote-hint --sa "$sa_email" --role "$role"
    return $?
  fi
  echo "Promote ${sa_email:-<HUB_ADMIN_SA>} on the Hub VM with scion admin promote and wait up to 60 s."
}

ensure_iap_sa_admin_role() {
  # Calls GET /api/v1/auth/me once before dispatching any Stage 03 action (including preflight and plan) so fresh v0.5.0 SAs register and get the promote command.
  if [[ "${AUTH_MODE:-token}" != "iap-sa" ]]; then
    return 0
  fi
  hub_api_request "GET" "/api/v1/auth/me" || exit 1
  local sa_hint="${HUB_ADMIN_SA:-${IAP_AUTH_SA:-}}"
  if [[ -z "$sa_hint" ]]; then
    sa_hint="$(resolve_iap_hub_admin_sa 2>/dev/null || true)"
  fi
  if [[ "$HUB_HTTP_STATUS" == "200" ]]; then
    local role=""
    role="$("${FDE_PYTHON:-python3}" - "$HUB_HTTP_BODY" <<'PYEOF'
import json, sys
try:
    body = json.loads(sys.argv[1])
except Exception:
    print("")
    raise SystemExit(0)
if isinstance(body, dict):
    user = body.get("user") if isinstance(body.get("user"), dict) else body
    print(str((user or {}).get("role") or "").strip().lower())
PYEOF
)"
    if [[ "$role" == "admin" ]]; then
      return 0
    fi
    if [[ -n "$role" ]]; then
      echo "ERROR: $(print_hub_admin_promote_hint "$sa_hint" "$role")" >&2
      exit 1
    fi
    echo "WARNING: GET /api/v1/auth/me returned HTTP 200 without a role field (ADV-R2)." >&2
    return 0
  elif [[ "$HUB_HTTP_STATUS" == "401" || "$HUB_HTTP_STATUS" == "403" ]]; then
    echo "ERROR: Hub rejected headless IAP SA on GET /api/v1/auth/me (HTTP ${HUB_HTTP_STATUS}). Verify roles/iap.httpsResourceAccessor and server.hub.admin_emails." >&2
    exit 1
  fi
  echo "WARNING: Could not confirm headless IAP SA admin role via GET /api/v1/auth/me (HTTP ${HUB_HTTP_STATUS}, ADV-R2)." >&2
  return 0
}

hub_api_request() {
  # Executes an authenticated Hub REST call with timeout, zero argv/disk JWT exposure, and HTTP 3xx rejection.
  # In --auth-mode iap-sa, pipes Proxy-Authorization via `curl -q -K -` (never -L, never here-string <<<).
  # Optional 4th argument passes one extra HTTP header (for example If-Match for optimistic concurrency, ADR-026).
  # Sets HUB_HTTP_STATUS and HUB_HTTP_BODY in the caller scope.
  local method="$1" path="$2" body="${3:-}" extra_header="${4:-}"
  local target_base="${CANONICAL_HUB_URL:-$HUB_URL}"
  local cfg_file="" resp_file body_file="" status rc=0
  resp_file="$(mktemp)"
  chmod 0600 "$resp_file"
  # Register temporary response files in the parent cleanup list so EXIT/SIGINT/SIGTERM removes them (D-6).
  TMP_CLEANUP_FILES+=("$resp_file")

  if [[ "${AUTH_MODE:-token}" == "iap-sa" ]]; then
    validate_https_hub_url_for_iap "$target_base" || return 1
    ensure_fresh_iap_jwt || return 1
    local _chk_xtrace=0 _jwt_ok=0
    { if [[ $- == *x* ]]; then _chk_xtrace=1; set +x; fi; } 2>/dev/null
    if [[ "${IAP_JWT_TOKEN:-}" =~ ^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$ ]]; then _jwt_ok=1; fi
    if [[ "$_chk_xtrace" -eq 1 ]]; then set -x; fi
    if [[ "$_jwt_ok" -ne 1 ]]; then
      echo "ERROR: Cached IAP JWT is missing or malformed." >&2
      return 1
    fi
  else
    validate_hub_url_for_api "$target_base" || return 1
    if [[ -z "${SCION_HUB_TOKEN:-}" ]]; then
      echo "ERROR: SCION_HUB_TOKEN is required for Hub REST request ${method} ${path}." >&2
      return 1
    fi
    if [[ "$SCION_HUB_TOKEN" == *$'\r'* || "$SCION_HUB_TOKEN" == *$'\n'* ]]; then
      echo "ERROR: SCION_HUB_TOKEN contains embedded CR/LF characters." >&2
      return 1
    fi
    cfg_file="$(mktemp)"
    chmod 0600 "$cfg_file"
    TMP_CLEANUP_FILES+=("$cfg_file")
    printf 'header = "Authorization: Bearer %s"\n' "$SCION_HUB_TOKEN" > "$cfg_file"
  fi
  local curl_args=(
    -sS
    --max-time 30
    --connect-timeout 10
    -X "$method"
    -o "$resp_file"
    -w '%{http_code}'
  )
  if [[ "$method" == "GET" ]]; then
    curl_args+=(--retry 2 --retry-delay 1)
  fi
  if [[ -n "$extra_header" ]]; then
    curl_args+=(-H "$extra_header")
  fi
  if [[ -n "$body" ]]; then
    body_file="$(mktemp)"
    chmod 0600 "$body_file"
    TMP_CLEANUP_FILES+=("$body_file")
    printf '%s' "$body" > "$body_file"
    curl_args+=(-H "Content-Type: application/json" --data-binary "@${body_file}")
  elif [[ "$method" == "POST" || "$method" == "PUT" || "$method" == "PATCH" ]]; then
    # Cloud Run GFE rejects empty mutating requests without an explicit Content-Length: 0 header (Q07-F5).
    curl_args+=(-H "Content-Length: 0")
  fi
  if [[ "${AUTH_MODE:-token}" == "iap-sa" ]]; then
    local _had_xtrace=0
    { if [[ $- == *x* ]]; then _had_xtrace=1; set +x; fi; } 2>/dev/null
    status="$(printf 'header = "Proxy-Authorization: Bearer %s"\n' "$IAP_JWT_TOKEN" | curl -q -K - "${curl_args[@]}" "${target_base%/}${path}")" || rc=$?
    if [[ "$_had_xtrace" -eq 1 ]]; then set -x; fi
  else
    status="$(curl -q -K "$cfg_file" "${curl_args[@]}" "${target_base%/}${path}")" || rc=$?
  fi
  HUB_HTTP_STATUS="${status:-000}"
  HUB_HTTP_BODY="$(cat "$resp_file" 2>/dev/null || true)"
  rm -f "${cfg_file:-}" "$resp_file" "${body_file:-}"
  if [[ "$rc" -ne 0 ]]; then
    echo "ERROR: Hub REST ${method} ${path} transport failed (curl rc=${rc}, status=${HUB_HTTP_STATUS})." >&2
    return 1
  fi
  if [[ "$HUB_HTTP_STATUS" =~ ^3[0-9][0-9]$ ]]; then
    echo "ERROR: Refused HTTP ${HUB_HTTP_STATUS} redirect on Hub REST ${method} ${path} (credential redirect blocked, ADV-L5)." >&2
    return 1
  fi
  return 0
}

fetch_all_hub_projects() {
  # Follows nextPageToken/next pagination up to 20 pages so large shared Hubs never duplicate projects (M8).
  local all_json="[]" page=0 next_token="" path="/api/v1/projects"
  while [[ "$page" -lt 20 ]]; do
    page=$((page + 1))
    if [[ -n "$next_token" ]]; then
      if [[ "$next_token" == /api/* ]]; then
        path="$next_token"
      else
        path="/api/v1/projects?pageToken=$("${FDE_PYTHON:-python3}" -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$next_token")"
      fi
    fi
    hub_api_request "GET" "$path" || return 1
    if [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      echo "ERROR: GET ${path} failed with HTTP ${HUB_HTTP_STATUS}: ${HUB_HTTP_BODY:0:200}" >&2
      return 1
    fi
    local page_items
    page_items="$(jq -c 'if type == "array" then . else (.projects // .items // []) end' <<< "$HUB_HTTP_BODY" 2>/dev/null || true)"
    if [[ -z "$page_items" || "$page_items" == "null" ]]; then
      echo "ERROR: GET ${path} returned non-JSON project payload." >&2
      return 1
    fi
    all_json="$(jq -cs '.[0] + .[1]' <(printf '%s\n' "$all_json") <(printf '%s\n' "$page_items"))"
    next_token="$(jq -r 'if type == "object" then (.nextPageToken // .next_page_token // .next // "") else "" end' <<< "$HUB_HTTP_BODY" 2>/dev/null || true)"
    [[ -n "$next_token" ]] || break
  done
  printf '%s\n' "$all_json"
}

is_valid_uuid() {
  # Returns 0 when candidate matches a canonical lowercase or uppercase UUID string.
  [[ "${1:-}" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]
}

count_repo_factory_configs() {
  # Counts v2 factory config files under <base_dir>/.factory plus any explicit CONFIG_PATH outside .factory (M-1, N-5).
  local base_dir="${1:-.}" extra_cfg="${2:-${CONFIG_PATH:-}}" count=0 f="" seen_extra="false"
  if [[ -f "${base_dir}/.factory/factory.yaml" ]]; then
    count=$((count + 1))
    [[ "$extra_cfg" == ".factory/factory.yaml" ]] && seen_extra="true"
  fi
  if [[ -d "${base_dir}/.factory" ]]; then
    for f in "${base_dir}/.factory"/*/factory.yaml; do
      if [[ -f "$f" ]]; then
        count=$((count + 1))
        [[ -n "$extra_cfg" && "$f" == "${base_dir}/${extra_cfg}" ]] && seen_extra="true"
      fi
    done
  fi
  if [[ -n "$extra_cfg" && "$seen_extra" != "true" && -f "${base_dir}/${extra_cfg}" ]]; then
    count=$((count + 1))
  fi
  printf '%s' "$count"
}

read_root_scion_owner() {
  # Reads the owning factory slug from <base_dir>/.scion/factory-owner while enforcing INV-17 symlink guards (M-1).
  local base_dir="${1:-.}"
  if [[ -L "${base_dir}/.scion" || -L "${base_dir}/.scion/factory-owner" ]]; then
    echo "ERROR: refusing symlinked ${base_dir}/.scion/factory-owner metadata path (INV-17)." >&2
    return 1
  fi
  if [[ -f "${base_dir}/.scion/factory-owner" ]]; then
    tr -d '[:space:]' < "${base_dir}/.scion/factory-owner" || return 1
  fi
}

is_monorepo_factory_cfg() {
  # Returns 0 when repo_cfg represents a monorepo factory (monorepo.enabled=true or non-root factory.yaml) (P0-2).
  local repo_cfg="${1:-}"
  [[ -n "$repo_cfg" ]] || return 1
  local CFG_MONO_ENABLED="false" CFG_CONFIG_REL_PATH=".factory/factory.yaml"
  eval "$(load_cfg_env "$repo_cfg" "" "CFG_MONO_ENABLED,CFG_CONFIG_REL_PATH")" 2>/dev/null || return 1
  [[ "$CFG_MONO_ENABLED" == "true" || ( -n "$CFG_CONFIG_REL_PATH" && "$CFG_CONFIG_REL_PATH" != ".factory/factory.yaml" ) ]]
}

compute_target_project_slug() {
  # Derives the canonical Hub project slug from --project, factory slug, and monorepo.agent_prefix (P0-2).
  local repo_cfg="$1"
  if [[ -n "$PROJECT_SLUG" ]]; then
    printf '%s' "$PROJECT_SLUG"
    return 0
  fi
  local CFG_SLUG="" CFG_MONO_ENABLED="false" CFG_MONO_PREFIX=""
  eval "$(load_cfg_env "$repo_cfg" "" "CFG_SLUG,CFG_MONO_ENABLED,CFG_MONO_PREFIX")"
  local slug="$CFG_SLUG"
  if [[ -z "$slug" ]]; then
    slug="$(basename "${TARGET_REPO:-.}")"
  elif [[ "$CFG_MONO_ENABLED" == "true" && -n "$CFG_MONO_PREFIX" && "$slug" != *"-${CFG_MONO_PREFIX}" ]]; then
    slug="${slug}-${CFG_MONO_PREFIX}"
  fi
  printf '%s' "$slug"
}

read_root_scion_project_id() {
  # Reads and UUID-validates the Hub project ID from <base_dir>/.scion while enforcing INV-17 symlink guards (M-2).
  local base_dir="${1:-.}" pid=""
  if [[ -L "${base_dir}/.scion" || -L "${base_dir}/.scion/settings.yaml" || -L "${base_dir}/.scion/project-id" || -L "${base_dir}/.scion/factory-owner" ]]; then
    echo "ERROR: refusing symlinked ${base_dir}/.scion metadata path (INV-17)." >&2
    return 1
  fi
  if [[ -f "${base_dir}/.scion/settings.yaml" ]]; then
    require_cmd "${FDE_PYTHON:-python3}"
    pid="$("${FDE_PYTHON:-python3}" "$SCRIPT_DIR/parse_hub_project.py" --read-scion-project-id "${base_dir}/.scion/settings.yaml")" || return 1
  elif [[ -f "${base_dir}/.scion/project-id" ]]; then
    pid="$(tr -d '[:space:]' < "${base_dir}/.scion/project-id")" || return 1
  fi
  if [[ -n "$pid" ]]; then
    validate_uuid_or_fail "$pid" "${base_dir}/.scion" || return 1
  fi
  printf '%s' "$pid"
}

resolve_project_id() {
  # Resolves and UUID-validates the Hub project UUID with strict precedence, INV-17 symlink checks, and mismatch guards.
  # Reuses RESOLVED_HUB_PROJECT_ID set in-process without emitting false inherited-shell warnings (L5), and
  # ignores sibling root .scion settings when resolving a different monorepo factory (P0-2, H-3, M-1).
  local repo_cfg="${1:-}"
  local linked_pid="${RESOLVED_HUB_PROJECT_ID:-}" env_pid="${SCION_HUB_PROJECT_ID:-}" file_pid="" slug_pid="" all_projs="" expected_slug=""
  local sibling_ignored="${SIBLING_ROOT_SETTINGS_IGNORED:-false}"
  if [[ -n "$linked_pid" ]]; then
    validate_uuid_or_fail "$linked_pid" "RESOLVED_HUB_PROJECT_ID" || return 1
  fi
  if [[ -n "$env_pid" && "$env_pid" != "$linked_pid" ]]; then
    echo "WARNING: Inherited SCION_HUB_PROJECT_ID='${env_pid}' from parent shell; validating before use." >&2
    validate_uuid_or_fail "$env_pid" "SCION_HUB_PROJECT_ID" || return 1
  fi

  local base_dir="."
  if [[ -n "$TARGET_REPO" ]]; then
    base_dir="$TARGET_REPO"
  fi
  if [[ "$sibling_ignored" != "true" ]]; then
    file_pid="$(read_root_scion_project_id "$base_dir")" || return 1
    if [[ -n "$file_pid" && -n "$repo_cfg" ]] && is_monorepo_factory_cfg "$repo_cfg"; then
      local file_slug=""
      expected_slug="$(compute_target_project_slug "$repo_cfg")"
      if has_hub_api_auth; then
        ensure_fresh_iap_jwt || return 1
        if ! all_projs="$(fetch_all_hub_projects 2>/dev/null)"; then
          echo "ERROR: Failed to query Hub projects while verifying monorepo ownership of ${base_dir}/.scion (${file_pid})." >&2
          return 1
        fi
        file_slug="$(jq -r --arg id "$file_pid" '(.[] | select((.id // "") == $id) | .slug) // empty' <<< "$all_projs" | head -n 1)"
        if [[ "$file_slug" != "$expected_slug" && "$expected_slug" != "$file_pid" ]]; then
          # Root .scion belongs to a sibling factory in this monorepo. Ignore it and resolve this factory by slug (P0-2).
          file_pid=""
          sibling_ignored="true"
          if [[ -z "$PROJECT_SLUG" ]]; then
            local mono_matches="" mono_count=0
            mono_matches="$(jq -c --arg s "$expected_slug" '[.[] | select((.slug // "") == $s or (.id // "") == $s)]' <<< "$all_projs")"
            mono_count="$(jq 'length' <<< "$mono_matches")"
            if [[ "$mono_count" -gt 1 ]]; then
              echo "ERROR: Hub returned ${mono_count} ambiguous projects matching monorepo slug '${expected_slug}'." >&2
              return 1
            elif [[ "$mono_count" -eq 0 ]]; then
              echo "ERROR: Monorepo factory project '${expected_slug}' was not found on Hub (root ${base_dir}/.scion belongs to sibling '${file_slug:-unknown}')." >&2
              return 1
            fi
            slug_pid="$(jq -r '.[0].id // empty' <<< "$mono_matches")"
            validate_uuid_or_fail "$slug_pid" "monorepo slug ${expected_slug}" || return 1
          fi
        fi
      else
        local owner_slug="" cfg_count=0
        owner_slug="$(read_root_scion_owner "$base_dir")" || return 1
        cfg_count="$(count_repo_factory_configs "$base_dir")"
        # Trust root .scion without a token only when owner marker matches, UUID matches --project, or no sibling exists (M-1).
        if [[ ( -n "$owner_slug" && "$owner_slug" == "$expected_slug" ) || ( -n "$PROJECT_SLUG" && "$PROJECT_SLUG" == "$file_pid" ) || ( -z "$owner_slug" && "$cfg_count" -le 1 ) ]]; then
          :
        elif [[ -n "$PROJECT_SLUG" ]] && is_valid_uuid "$PROJECT_SLUG"; then
          # Explicit --project <uuid> overrides sibling root .scion cleanly when SCION_HUB_TOKEN is unset (N-4).
          file_pid=""
          sibling_ignored="true"
          slug_pid="$PROJECT_SLUG"
        elif [[ -n "$PROJECT_SLUG" ]]; then
          # Without SCION_HUB_TOKEN, a slug cannot resolve the project UUID needed by HC-03 F2 overlays and token budgets (N-4).
          echo "ERROR: Monorepo factory '${expected_slug}' cannot resolve project UUID from slug --project '${PROJECT_SLUG}' while SCION_HUB_TOKEN is unset. Export SCION_HUB_TOKEN or pass --project <hub-project-uuid>." >&2
          return 1
        else
          echo "ERROR: Monorepo factory '${expected_slug}' detected root ${base_dir}/.scion (${file_pid}), but SCION_HUB_TOKEN is unset so ownership cannot be verified. Export SCION_HUB_TOKEN or pass --project <hub-project-uuid>." >&2
          return 1
        fi
      fi
    fi
  fi

  if [[ -n "$PROJECT_SLUG" ]] && has_hub_api_auth; then
    local matches="" mcount=0
    if [[ -z "$all_projs" ]]; then
      ensure_fresh_iap_jwt || return 1
      if ! all_projs="$(fetch_all_hub_projects 2>/dev/null)"; then
        echo "ERROR: Failed to query Hub projects while resolving --project '${PROJECT_SLUG}' (refusing fallback to inherited SCION_HUB_PROJECT_ID)." >&2
        return 1
      fi
    fi
    # Match either exact project slug or exact Hub project UUID so operators can pass either to --project.
    matches="$(jq -c --arg s "$PROJECT_SLUG" '[.[] | select((.slug // "") == $s or (.id // "") == $s)]' <<< "$all_projs")"
    mcount="$(jq 'length' <<< "$matches")"
    if [[ "$mcount" -gt 1 ]]; then
      echo "ERROR: Hub returned ${mcount} ambiguous projects matching '${PROJECT_SLUG}'." >&2
      return 1
    elif [[ "$mcount" -eq 0 ]]; then
      echo "ERROR: Project '${PROJECT_SLUG}' was not found on Hub (refusing fallback to inherited SCION_HUB_PROJECT_ID)." >&2
      return 1
    fi
    slug_pid="$(jq -r '.[0].id // empty' <<< "$matches")"
    if [[ -n "$slug_pid" ]]; then
      validate_uuid_or_fail "$slug_pid" "--project ${PROJECT_SLUG}" || return 1
    fi
  elif [[ -z "$slug_pid" && "$sibling_ignored" == "true" && -n "$PROJECT_SLUG" ]] && is_valid_uuid "$PROJECT_SLUG"; then
    slug_pid="$PROJECT_SLUG"
  fi

  # Refuse unverified inherited SCION_HUB_PROJECT_ID on tokenless monorepo siblings so Stage 03 cannot mutate Factory 1 (H-3).
  if [[ "$sibling_ignored" == "true" && -z "$slug_pid" && -z "$linked_pid" && -n "$env_pid" ]]; then
    echo "ERROR: Refusing inherited SCION_HUB_PROJECT_ID (${env_pid}) for monorepo factory '${PROJECT_SLUG:-${expected_slug:-factory}}' while SCION_HUB_TOKEN is unset. Export SCION_HUB_TOKEN, unset SCION_HUB_PROJECT_ID, or pass --project <uuid>." >&2
    return 1
  fi

  if [[ -n "$slug_pid" && -n "$env_pid" && "$slug_pid" != "$env_pid" ]]; then
    echo "ERROR: project '${PROJECT_SLUG:-${expected_slug:-factory}}' (${slug_pid}) conflicts with inherited SCION_HUB_PROJECT_ID (${env_pid})." >&2
    return 1
  fi
  if [[ -n "$slug_pid" && -n "$file_pid" && "$slug_pid" != "$file_pid" ]]; then
    echo "ERROR: project '${PROJECT_SLUG:-${expected_slug:-factory}}' (${slug_pid}) conflicts with ${base_dir}/.scion (${file_pid})." >&2
    return 1
  fi
  if [[ -n "$linked_pid" && -n "$env_pid" && "$linked_pid" != "$env_pid" ]]; then
    echo "ERROR: Linked project (${linked_pid}) conflicts with inherited SCION_HUB_PROJECT_ID (${env_pid})." >&2
    return 1
  fi

  local chosen="${slug_pid:-${linked_pid:-${file_pid:-$env_pid}}}"
  if [[ -n "$chosen" ]]; then
    echo "$chosen"
    return 0
  fi
  echo ""
}

scion_supports_never_suspend() {
  # Avoids pipefail SIGPIPE races by capturing help output before running grep (L3).
  local help_txt
  help_txt="$(scion help start 2>&1 || true)"
  grep -q -- '--never-suspend' <<< "$help_txt"
}

check_never_suspend_experiment() {
  # Verifies required Hub experiments from compat.yaml/manifest.json fail-closed (defaulting to lifecycle.never_suspend, M2, M3).
  # Modes: 'check' (fail-closed if disabled or unreadable) or 'auto-enable' (explicit opt-in only).
  local mode="${1:-check}"
  if ! scion_supports_never_suspend; then
    return 0
  fi
  local req_list="lifecycle.never_suspend"
  if [[ -n "${KIT_DIR:-}" && -f "$KIT_DIR/manifest.json" ]]; then
    local KIT_REQUIRED_EXPERIMENTS_NL=""
    eval "$(load_manifest_env "$KIT_DIR/manifest.json" "KIT_REQUIRED_EXPERIMENTS_NL")"
    if [[ -n "$KIT_REQUIRED_EXPERIMENTS_NL" ]]; then
      req_list="$KIT_REQUIRED_EXPERIMENTS_NL"
    fi
  fi
  local exp_json="" exp_rc=0 exp_name="" state=""
  exp_json="$(scion hub experiments list --format json --hub "$HUB_URL" 2>/dev/null)" || exp_rc=$?
  if [[ "$exp_rc" -ne 0 || -z "$exp_json" ]] || ! jq -e 'type == "array" or type == "object"' <<< "$exp_json" >/dev/null 2>&1; then
    echo "PREFLIGHT FAILED: Could not verify Hub experiment 'lifecycle.never_suspend' via 'scion hub experiments list --format json' (rc=${exp_rc})." >&2
    echo "  Verify Hub admin auth or run Phase A 'bootstrap-hub-project.sh platform-init' before apply." >&2
    exit 1
  fi
  while IFS= read -r exp_name; do
    [[ -n "$exp_name" ]] || continue
    state="$(jq -r --arg name "$exp_name" '
      def val: if type == "object" then (if has("enabled") then .enabled elif has("state") then .state elif has("status") then .status else "unknown" end) else . end;
      def pick(arr): ([arr[] | select((.name // .key // .id) == $name)] | if length == 0 then "missing" else (.[0] | val) end);
      (if type == "array" then pick(.)
       elif (.experiments | type) == "array" then pick(.experiments)
       elif (.experiments | type) == "object" then (if (.experiments | has($name)) then (.experiments[$name] | val) else "missing" end)
       elif has($name) then (.[$name] | val)
       else "missing" end)
      | tostring | ascii_downcase
      | if . == "true" or . == "on" or . == "enabled" then "true"
        elif . == "false" or . == "off" or . == "disabled" then "false"
        elif . == "missing" then "missing" else "unknown" end
    ' <<< "$exp_json" 2>/dev/null | head -n 1 || echo "unknown")"

    if [[ "$state" == "true" ]]; then
      continue
    fi
    if [[ "$mode" == "auto-enable" ]]; then
      echo "PREFLIGHT NOTE: ${exp_name} is '${state}' on ${CANONICAL_HUB_URL:-$HUB_URL}. Enabling because --allow-hub-experiment-enable was passed."
      if scion hub experiments enable "$exp_name" --hub "$HUB_URL" >/dev/null 2>&1; then
        echo "ENABLED HUB EXPERIMENT: ${exp_name}"
        continue
      fi
    fi
    echo "PREFLIGHT FAILED: Hub experiment '${exp_name}' is '${state}' on ${CANONICAL_HUB_URL:-$HUB_URL}." >&2
    echo "  Run Phase A 'bootstrap-hub-project.sh platform-init' (or pass --allow-hub-experiment-enable as Hub admin) first." >&2
    exit 1
  done <<< "$req_list"
}

will_start_coordinator_for_cfg() {
  # Evaluates the exact Coordinator startup predicate shared by plan, preflight, and apply (M3).
  local pack_prefix="$1" repo_cfg="$2"
  local coord_tpl="${pack_prefix}-coordinator" has_brief="false"
  local CFG_DISABLED_ROLES_JSON="[]" CFG_BRIEF_REL=".factory/coordinator-bootstrap-brief.md"
  eval "$(load_cfg_env "$repo_cfg" "$pack_prefix" "CFG_DISABLED_ROLES_JSON,CFG_BRIEF_REL")"
  if [[ "$(jq -r --arg full "$coord_tpl" 'index("coordinator") != null or index($full) != null' <<< "$CFG_DISABLED_ROLES_JSON")" == "true" ]]; then
    return 1
  fi
  if [[ -n "$TARGET_REPO" && -f "$TARGET_REPO/$CFG_BRIEF_REL" ]]; then
    has_brief="true"
  fi
  if [[ "$START_COORDINATOR" == "false" || -z "$TARGET_REPO" || ( "$START_COORDINATOR" == "auto" && "$has_brief" != "true" ) ]]; then
    return 1
  fi
  return 0
}

read_raw_git_origin_url() {
  # Reads the raw [remote "origin"] url without applying url.*.insteadOf so Python and Bash hash identically (P1-1).
  local repo_dir="$1"
  [[ -n "$repo_dir" ]] || return 0
  command -v git >/dev/null 2>&1 || return 0
  git -C "$repo_dir" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
  git -C "$repo_dir" config --get remote.origin.url 2>/dev/null || true
}

normalize_git_remote_identity() {
  # Ports upstream Scion util.NormalizeGitRemote so scheme-less Hub values match HTTPS, SSH, SCP, and custom ports (P1-2, H1).
  local raw="$1"
  "${FDE_PYTHON:-python3}" - "$raw" <<'PYEOF'
import re, sys
from urllib.parse import urlparse

raw = (sys.argv[1] or "").strip()
if not raw:
    sys.exit(0)

if raw.lower().startswith("file://"):
    local_path = (urlparse(raw).path or "").rstrip("/")
    if local_path.lower().endswith(".git"):
        local_path = local_path[:-4]
    print(f"local:{local_path}" if local_path else "")
    sys.exit(0)

if raw.startswith(("/", "./", "../")):
    local_path = raw.rstrip("/")
    if local_path.lower().endswith(".git"):
        local_path = local_path[:-4]
    print(f"local:{local_path}" if local_path else "")
    sys.exit(0)

s = raw
scheme = ""
for pfx in ("https://", "http://", "ssh://", "git://"):
    if s.lower().startswith(pfx):
        scheme = pfx[:-3]
        s = s[len(pfx):]
        break

if not scheme:
    # Treat user@host:path (including numeric first path segments like git@github.com:1234/repo) as SCP, keeping host:port/path distinct (R4).
    if "@" in s.split("/", 1)[0]:
        scp_m = re.match(r"^[^@/\s]+@([A-Za-z0-9._-]+):/*(.+)$", s)
        if scp_m:
            s = f"{scp_m.group(1)}/{scp_m.group(2)}"
    else:
        port_m = re.match(r"^([A-Za-z0-9._-]+):(\d+)(/.*)$", s)
        if port_m:
            s = f"{port_m.group(1)}:{port_m.group(2)}{port_m.group(3)}"
        else:
            scp_m = re.match(r"^([A-Za-z0-9._-]+):/*(.+)$", s)
            if scp_m:
                s = f"{scp_m.group(1)}/{scp_m.group(2)}"

# Strip URL query strings and fragments to match upstream normalizeRequestGitRemote (R4).
s = re.split(r"[?#]", s, maxsplit=1)[0]
slash_idx = s.find("/")
if slash_idx == -1:
    sys.exit(0)
authority = s[:slash_idx]
path = s[slash_idx + 1:]
if "@" in authority:
    authority = authority.rsplit("@", 1)[1]
authority = authority.lower()
default_ports = {"ssh": ":22", "https": ":443", "http": ":80"}
if scheme in default_ports and authority.endswith(default_ports[scheme]):
    authority = authority[:-len(default_ports[scheme])]

path = path.strip("/")
if path.lower().endswith(".git"):
    path = path[:-4]
path = path.strip("/").lower()
print(f"{authority}/{path}" if authority and path else "")
PYEOF
}

root_scion_tokenless_owned() {
  # Returns 0 when a tokenless monorepo run may safely trust root .scion without SCION_HUB_TOKEN (M-1, M1).
  local repo_dir="$1" slug="$2" root_pid="$3"
  local owner_slug="" cfg_count=0
  owner_slug="$(read_root_scion_owner "$repo_dir")" || return 1
  cfg_count="$(count_repo_factory_configs "$repo_dir")"
  if [[ -n "$root_pid" && ( ( -n "$owner_slug" && "$owner_slug" == "$slug" ) || ( -n "$PROJECT_SLUG" && "$PROJECT_SLUG" == "$root_pid" ) || ( -z "$owner_slug" && "$cfg_count" -le 1 ) ) ]]; then
    return 0
  fi
  return 1
}

ensure_remote_hub_project() {
  # Registers and links a Git-backed Scion project over the Hub REST API on Dockerless workstations.
  # Enforces INV-17 symlink guards (H1), monorepo sibling isolation (P0-2), exact slug matching (H2),
  # unambiguous broker selection (M4), fail-closed HTTP checks (M1, M8), and safe YAML generation (L2).
  local repo_cfg="$1"
  [[ -n "$TARGET_REPO" ]] || return 0

  # INV-17: Refuse any committed or dangling symlink at .scion before testing existence or writing (H1).
  if [[ -L "${TARGET_REPO}/.scion" || -L "${TARGET_REPO}/.scion/settings.yaml" || -L "${TARGET_REPO}/.scion/project-id" || -L "${TARGET_REPO}/.scion/factory-owner" ]]; then
    echo "APPLY FAILED: refusing symlinked ${TARGET_REPO}/.scion metadata path (INV-17)." >&2
    exit 1
  fi

  local is_mono="false" has_root_scion="false" skip_root_settings_write="false"
  local slug="" git_remote="" projects_json="" matches_json="" match_count=0 proj_id="" matched_remote=""
  if is_monorepo_factory_cfg "$repo_cfg"; then
    is_mono="true"
  fi
  slug="$(compute_target_project_slug "$repo_cfg")"
  if [[ -f "${TARGET_REPO}/.scion/settings.yaml" || -f "${TARGET_REPO}/.scion/project-id" ]]; then
    has_root_scion="true"
  fi

  if [[ "$has_root_scion" == "true" ]]; then
    if [[ "$is_mono" != "true" ]]; then
      return 0
    fi
    # In monorepos, verify whether root .scion belongs to this factory or a sibling before trusting it (P0-2).
    local root_pid="" root_slug=""
    root_pid="$(read_root_scion_project_id "$TARGET_REPO")" || exit 1
    if ! has_hub_api_auth; then
      # Preserve tokenless apply for the factory that owns root .scion or single-factory monorepo-flagged repos (M-1, M1).
      if root_scion_tokenless_owned "$TARGET_REPO" "$slug" "$root_pid"; then
        if [[ -n "${SCION_HUB_PROJECT_ID:-}" && "${SCION_HUB_PROJECT_ID}" != "$root_pid" ]]; then
          echo "APPLY FAILED: Root project '${slug}' (${root_pid}) conflicts with inherited SCION_HUB_PROJECT_ID (${SCION_HUB_PROJECT_ID})." >&2
          exit 1
        fi
        RESOLVED_HUB_PROJECT_ID="$root_pid"
        export SCION_HUB_PROJECT_ID="$root_pid"
        PROJ_FLAGS=(--project "$root_pid")
        return 0
      fi
      if [[ -n "$PROJECT_SLUG" ]]; then
        if is_valid_uuid "$PROJECT_SLUG"; then
          if [[ -n "${SCION_HUB_PROJECT_ID:-}" && "${SCION_HUB_PROJECT_ID}" != "$PROJECT_SLUG" ]]; then
            echo "APPLY FAILED: --project '${PROJECT_SLUG}' conflicts with inherited SCION_HUB_PROJECT_ID (${SCION_HUB_PROJECT_ID})." >&2
            exit 1
          fi
          SIBLING_ROOT_SETTINGS_IGNORED="true"
          RESOLVED_HUB_PROJECT_ID="$PROJECT_SLUG"
          export SCION_HUB_PROJECT_ID="$PROJECT_SLUG"
          PROJ_FLAGS=(--project "$PROJECT_SLUG")
          return 0
        fi
        # Without SCION_HUB_TOKEN, a slug cannot resolve the Hub project UUID or verify inherited env vars (H-3, N-4).
        echo "APPLY FAILED: Monorepo factory '${slug}' cannot resolve project UUID from --project '${PROJECT_SLUG}' while SCION_HUB_TOKEN is unset." >&2
        echo "  Export SCION_HUB_TOKEN or pass --project <hub-project-uuid> explicitly." >&2
        exit 1
      fi
      echo "APPLY FAILED: Monorepo factory '${slug}' detected root ${TARGET_REPO}/.scion (${root_pid}), but SCION_HUB_TOKEN is unset so ownership cannot be verified." >&2
      echo "  Export SCION_HUB_TOKEN or pass --project <hub-project-uuid> explicitly so Stage 03 does not mutate a sibling factory." >&2
      exit 1
    fi
    ensure_fresh_iap_jwt || exit 1
    projects_json="$(fetch_all_hub_projects)" || exit 1
    root_slug="$(jq -r --arg id "$root_pid" '(.[] | select((.id // "") == $id) | .slug) // empty' <<< "$projects_json" | head -n 1)"
    if [[ -n "$root_pid" && ( "$root_slug" == "$slug" || "$slug" == "$root_pid" ) ]]; then
      if [[ -n "${SCION_HUB_PROJECT_ID:-}" && "${SCION_HUB_PROJECT_ID}" != "$root_pid" ]]; then
        echo "APPLY FAILED: Root project '${slug}' (${root_pid}) conflicts with inherited SCION_HUB_PROJECT_ID (${SCION_HUB_PROJECT_ID})." >&2
        exit 1
      fi
      # Self-heal legacy roots by stamping .scion/factory-owner on the first token-verified apply (N-4).
      if [[ -d "${TARGET_REPO}/.scion" && ! -f "${TARGET_REPO}/.scion/factory-owner" && ! -L "${TARGET_REPO}/.scion/factory-owner" ]]; then
        local heal_owner
        heal_owner="$(mktemp "${TARGET_REPO}/.scion/.factory-owner.XXXXXX")"
        printf '%s\n' "${root_slug:-$slug}" > "$heal_owner"
        mv -f -T "$heal_owner" "${TARGET_REPO}/.scion/factory-owner"
      fi
      RESOLVED_HUB_PROJECT_ID="$root_pid"
      export SCION_HUB_PROJECT_ID="$root_pid"
      PROJ_FLAGS=(--project "$root_pid")
      return 0
    fi
    # Root .scion tracks a sibling factory. Resolve or register this factory without overwriting sibling .scion/settings.yaml.
    SIBLING_ROOT_SETTINGS_IGNORED="true"
    skip_root_settings_write="true"
    echo "MONOREPO ISOLATION: Root ${TARGET_REPO}/.scion points to sibling project '${root_slug:-unknown}' (${root_pid}). Resolving '${slug}' without modifying root .scion/settings.yaml."
  else
    has_hub_api_auth || return 0
    ensure_fresh_iap_jwt || exit 1
    projects_json="$(fetch_all_hub_projects)" || exit 1
  fi

  git_remote="$(read_raw_git_origin_url "$TARGET_REPO")"

  # Match strictly on exact slug or exact UUID, preventing monorepo sibling or foreign-project hijacking (H2).
  matches_json="$(jq -c --arg s "$slug" '[.[] | select((.slug // "") == $s or (.id // "") == $s)]' <<< "$projects_json")"
  match_count="$(jq 'length' <<< "$matches_json")"

  if [[ "$match_count" -gt 1 ]]; then
    echo "APPLY FAILED: Hub returned ${match_count} ambiguous projects matching slug '${slug}'." >&2
    exit 1
  elif [[ "$match_count" -eq 1 ]]; then
    proj_id="$(jq -re '.[0].id' <<< "$matches_json")"
    matched_remote="$(jq -r '(.[0].gitRemote // .[0].git_remote // "")' <<< "$matches_json")"
    if [[ -n "$matched_remote" && -n "$git_remote" ]]; then
      local norm_matched="" norm_local=""
      norm_matched="$(normalize_git_remote_identity "$matched_remote" || true)"
      norm_local="$(normalize_git_remote_identity "$git_remote" || true)"
      if [[ -n "$norm_matched" && -n "$norm_local" ]]; then
        if [[ "$norm_matched" != "$norm_local" ]]; then
          echo "APPLY FAILED: Existing Hub project '${slug}' (${proj_id}) tracks gitRemote '${matched_remote}', which conflicts with local origin '${git_remote}'." >&2
          exit 1
        fi
      elif [[ "$matched_remote" != "$git_remote" ]]; then
        echo "APPLY FAILED: Existing Hub project '${slug}' (${proj_id}) tracks gitRemote '${matched_remote}', which conflicts with local origin '${git_remote}'." >&2
        exit 1
      fi
    fi
    if [[ -z "$PROJECT_SLUG" ]]; then
      echo "APPLY FAILED: Hub project slug '${slug}' (${proj_id}) already exists. Pass --project '${slug}' explicitly to confirm linking to the existing Hub project." >&2
      exit 1
    fi
    echo "LINKED EXISTING REMOTE HUB PROJECT (Dockerless): ${slug} (${proj_id})"
  else
    local payload
    payload="$(jq -n --arg name "$slug" --arg remote "$git_remote" \
      'if $remote != "" then {name: $name, gitRemote: $remote} else {name: $name} end')"
    hub_api_request "POST" "/api/v1/projects" "$payload" || exit 1
    if [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      echo "APPLY FAILED: POST /api/v1/projects for '${slug}' returned HTTP ${HUB_HTTP_STATUS}: ${HUB_HTTP_BODY:0:240}" >&2
      exit 1
    fi
    proj_id="$(jq -re '.id // .project.id' <<< "$HUB_HTTP_BODY")"
    echo "REGISTERED REMOTE HUB PROJECT (Dockerless): ${slug} (${proj_id})"
  fi

  validate_uuid_or_fail "$proj_id" "ensure_remote_hub_project" || exit 1

  # Fail closed if an inherited parent-shell SCION_HUB_PROJECT_ID conflicts with the resolved project UUID (L5).
  if [[ -n "${SCION_HUB_PROJECT_ID:-}" && "${SCION_HUB_PROJECT_ID}" != "$proj_id" ]]; then
    echo "APPLY FAILED: Remote project '${slug}' (${proj_id}) conflicts with inherited SCION_HUB_PROJECT_ID (${SCION_HUB_PROJECT_ID})." >&2
    exit 1
  fi

  # Attach broker safely: explicit --broker/SCION_BROKER_ID, single broker, or single colocated/default broker (M4).
  local broker_id="${BROKER_ID_OVERRIDE:-${SCION_BROKER_ID:-}}"
  if [[ -z "$broker_id" ]]; then
    hub_api_request "GET" "/api/v1/runtime-brokers" || exit 1
    if [[ ! "$HUB_HTTP_STATUS" =~ ^2[0-9][0-9]$ ]]; then
      echo "APPLY FAILED: GET /api/v1/runtime-brokers returned HTTP ${HUB_HTTP_STATUS}: ${HUB_HTTP_BODY:0:200}" >&2
      exit 1
    fi
    local brokers_json b_count default_ids d_count
    brokers_json="$(jq -c 'if type == "array" then . else (.brokers // .runtimeBrokers // .items // []) end' <<< "$HUB_HTTP_BODY")"
    b_count="$(jq 'length' <<< "$brokers_json")"
    if [[ "$b_count" -eq 1 ]]; then
      broker_id="$(jq -r '.[0].id // empty' <<< "$brokers_json")"
    elif [[ "$b_count" -gt 1 ]]; then
      # Scion v0.5.0 flat Runtime Broker instances expose hostedByThisServer=true instead of legacy colocated/default keys.
      default_ids="$(jq -c '[.[] | select(.hostedByThisServer == true or .colocated == true or .isDefault == true or .default == true or .is_default == true)]' <<< "$brokers_json")"
      d_count="$(jq 'length' <<< "$default_ids")"
      if [[ "$d_count" -gt 1 ]]; then
        local online_ids o_count
        online_ids="$(jq -c '[.[] | select((.status // "" | ascii_downcase) == "online")]' <<< "$default_ids")"
        o_count="$(jq 'length' <<< "$online_ids")"
        if [[ "$o_count" -eq 1 ]]; then
          default_ids="$online_ids"
          d_count=1
        fi
      fi
      if [[ "$d_count" -eq 1 ]]; then
        broker_id="$(jq -r '.[0].id // empty' <<< "$default_ids")"
      else
        echo "APPLY FAILED: Hub has ${b_count} runtime brokers and no unique default/colocated broker. Pass --broker <broker-id> explicitly." >&2
        jq -r '.[] | "  - \(.id) (\(.name // "unnamed"))"' <<< "$brokers_json" >&2
        exit 1
      fi
    fi
  fi
  if [[ -n "$broker_id" ]]; then
    hub_api_request "POST" "/api/v1/projects/${proj_id}/providers" "$(jq -n --arg b "$broker_id" '{brokerId: $b}')" || exit 1
    if [[ ! "$HUB_HTTP_STATUS" =~ ^(2[0-9][0-9]|409)$ ]]; then
      echo "APPLY FAILED: Attaching broker '${broker_id}' to project '${proj_id}' returned HTTP ${HUB_HTTP_STATUS}: ${HUB_HTTP_BODY:0:200}" >&2
      exit 1
    fi
    echo "ATTACHED RUNTIME BROKER: ${broker_id} -> project ${proj_id} (HTTP ${HUB_HTTP_STATUS})"
  fi

  # Materialize .scion/settings.yaml only when not preserving an existing sibling monorepo link (H1, L2, P0-2).
  if [[ "$skip_root_settings_write" != "true" ]]; then
    mkdir -p "${TARGET_REPO}/.scion"
    local real_scion
    real_scion="$(cd "${TARGET_REPO}/.scion" && pwd -P)"
    if [[ "$real_scion" != "${TARGET_REPO}/.scion" ]]; then
      echo "APPLY FAILED: ${TARGET_REPO}/.scion resolves outside target repo (${real_scion}) (INV-17)." >&2
      exit 1
    fi
    local tmp_cfg
    tmp_cfg="$(mktemp "${TARGET_REPO}/.scion/.settings.XXXXXX")"
    "${FDE_PYTHON:-python3}" - "${CANONICAL_HUB_URL:-$HUB_URL}" "$proj_id" "$tmp_cfg" <<'PYEOF'
import pathlib, sys, yaml
payload = {"schema_version": "1", "hub": {"linked": True, "endpoint": sys.argv[1], "project_id": sys.argv[2]}}
pathlib.Path(sys.argv[3]).write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
PYEOF
    mv -f -T "$tmp_cfg" "${TARGET_REPO}/.scion/settings.yaml"
    # Record owning factory slug alongside .scion/settings.yaml so tokenless monorepo runs recognize Factory 1 (M-1).
    local tmp_owner
    tmp_owner="$(mktemp "${TARGET_REPO}/.scion/.factory-owner.XXXXXX")"
    printf '%s\n' "$slug" > "$tmp_owner"
    mv -f -T "$tmp_owner" "${TARGET_REPO}/.scion/factory-owner"
  fi
  RESOLVED_HUB_PROJECT_ID="$proj_id"
  export SCION_HUB_PROJECT_ID="$proj_id"
  PROJ_FLAGS=(--project "$proj_id")
}

redact_cli_err() {
  # Strips bearer tokens, OAuth tokens, and legacy loopback session paths from CLI error text (Q05-F2, B-12).
  local raw="${1:-}" cleaned=""
  cleaned="$(sed -E 's/(Bearer[[:space:]]+|token[=: ]+)[^[:space:]"]+/\1[REDACTED]/gi; s/("access_token"[[:space:]]*:[[:space:]]*")[^"]*"/\1[REDACTED]"/gi; s/[y]a29\.[A-Za-z0-9._-]+/[REDACTED]/g; s/(gh[pousr]|github_pat)_[A-Za-z0-9_]+/[REDACTED]/g; s#(http://(127\.0\.0\.1|localhost):[0-9]+)/[0-9a-fA-F]{16,}#\1/[REDACTED]#g' <<< "${raw:0:4000}")"
  printf '%s' "${cleaned:0:240}"
}

set_project_default_harness_config() {
  # Sets project-scoped default_harness_config so manual UI/CLI starts use isolated custom images on both shared and dedicated Hubs (TB-F4, M4).
  # Never runs without an explicit --project target, and degrades to an actionable warning on dedicated Hubs so partial applies do not abort.
  local proj_target="$1" isolated_hc="$2" failure_mode="${3:-fail}"
  [[ -n "$isolated_hc" ]] || return 0
  local target_flags=()
  if [[ -n "$proj_target" ]]; then
    target_flags=(--project="$proj_target")
  elif [[ ${#PROJ_FLAGS[@]} -gt 0 ]]; then
    target_flags=("${PROJ_FLAGS[@]}")
  else
    if [[ "$failure_mode" == "warn" || "${ALLOW_MISSING_PROJECT_LIMITS:-false}" == "true" ]]; then
      echo "WARNING: Project ID unresolved on dedicated Hub. Set default_harness_config manually via: scion project settings set --project=<PROJECT_ID> default_harness_config ${isolated_hc} --hub \"${CANONICAL_HUB_URL:-$HUB_URL}\"" >&2
      return 0
    fi
    echo "APPLY FAILED: Cannot set isolated default_harness_config='${isolated_hc}' because Hub project ID is unresolved." >&2
    exit 1
  fi
  local err_out="" safe_err=""
  if err_out="$(scion project settings set "${target_flags[@]}" default_harness_config "$isolated_hc" --hub "$HUB_URL" 2>&1)"; then
    echo "SET PROJECT SETTING: default_harness_config=${isolated_hc} (project=${proj_target:-explicit-flag})"
    return 0
  fi
  # Avoid piping sed into head under pipefail+inherit_errexit to prevent rc 141 SIGPIPE on >4 KB stderr (P2-M2, P2-L5).
  safe_err="$(redact_cli_err "$err_out")"
  if [[ "$failure_mode" == "warn" ]]; then
    echo "WARNING: Dedicated Hub could not set project default_harness_config='${isolated_hc}' (agents still pass --harness-config explicitly): ${safe_err}" >&2
    echo "  Run manually if needed: scion project settings set ${target_flags[*]} default_harness_config ${isolated_hc} --hub \"${CANONICAL_HUB_URL:-$HUB_URL}\"" >&2
  elif [[ "${ALLOW_MISSING_PROJECT_LIMITS:-false}" == "true" ]]; then
    echo "WARNING: Could not set isolated default_harness_config='${isolated_hc}' (--allow-missing-project-limits active): ${safe_err}" >&2
  else
    echo "APPLY FAILED: Could not set isolated default_harness_config='${isolated_hc}' on shared Hub project '${proj_target:-explicit-flag}': ${safe_err}" >&2
    exit 1
  fi
}

clear_legacy_project_limit_clamps() {
  # Inspects project settings and unsets all present defaultMax* clamps on both existing_hub=true and
  # existing_hub=false branches (ADR-019, M-F2-a, M-F2-b, R2-H1). Preserves clamps only when
  # --preserve-project-limit-clamps is passed explicitly (which then blocks Coordinator startup).
  local proj_target="$1" max_dur="$2" max_turns="$3" max_calls="$4" existing_hub="${5:-false}"
  PROJECT_LIMIT_CLAMPS_PRESERVED="false"
  PROJECT_LIMIT_CLAMPS_CLEARED="false"
  if [[ -z "$proj_target" ]]; then
    if [[ "$existing_hub" == "true" ]]; then
      echo "APPLY FAILED: Cannot verify or clear legacy project defaultMax* clamps on shared Hub (existing_hub=true) because Hub project ID is unresolved." >&2
      exit 1
    fi
    return 0
  fi

  local get_out="" get_rc=0 safe_err=""
  get_out="$(scion project settings get --project="$proj_target" --format json --hub "$HUB_URL" 2>&1)" || get_rc=$?
  if [[ "$get_rc" -ne 0 ]]; then
    safe_err="$(redact_cli_err "$get_out")"
    if [[ "$existing_hub" == "true" ]]; then
      echo "APPLY FAILED: Could not inspect project settings on shared Hub project '${proj_target}' to verify or clear legacy defaultMax* clamps: ${safe_err}" >&2
      exit 1
    fi
    echo "WARNING: Could not inspect project settings on dedicated Hub project '${proj_target}' for legacy defaultMax* clamps: ${safe_err}" >&2
    return 0
  fi

  local plan_args=(
    "$SCRIPT_DIR/parse_hub_project.py"
    --plan-limit-unset
    --max-duration "$max_dur"
    --max-turns "$max_turns"
    --max-model-calls "$max_calls"
  )
  if [[ "${PRESERVE_PROJECT_LIMIT_CLAMPS:-false}" == "true" ]]; then
    plan_args+=(--preserve-project-limit-clamps)
  fi
  local plan_json="" plan_rc=0
  plan_json="$("${FDE_PYTHON:-python3}" "${plan_args[@]}" <<< "$get_out" 2>&1)" || plan_rc=$?
  if [[ "$plan_rc" -ne 0 ]]; then
    safe_err="$(redact_cli_err "$plan_json")"
    if [[ "$existing_hub" == "true" ]]; then
      echo "APPLY FAILED: Unreadable project settings JSON on shared Hub project '${proj_target}': ${safe_err}" >&2
      exit 1
    fi
    echo "WARNING: Unreadable project settings JSON on dedicated Hub project '${proj_target}': ${safe_err}" >&2
    return 0
  fi

  local note_key note_cur note_fac
  while IFS=$'\t' read -r note_key note_cur note_fac; do
    [[ -n "$note_key" ]] || continue
    echo "NOTE: Clearing legacy project clamp ${note_key}=${note_cur} on '${proj_target}' (factory.yaml=${note_fac}). Worker limits are now stamped on project templates so orchestrators are not clamped (ADR-019)."
  done < <(jq -r '(.cleared_mismatch_notes // [])[] | [.key, (.current | tostring), (.factory | tostring)] | @tsv' <<< "$plan_json")

  local pres_key pres_cur pres_fac
  while IFS=$'\t' read -r pres_key pres_cur pres_fac; do
    [[ -n "$pres_key" ]] || continue
    PROJECT_LIMIT_CLAMPS_PRESERVED="true"
    echo "WARNING: Preserved project clamp ${pres_key}=${pres_cur} on '${proj_target}' (--preserve-project-limit-clamps; factory.yaml=${pres_fac}). Scion v0.4.0 project defaults override coordinator and eng-manager template limits. Run: scion project settings unset --project=${proj_target} ${pres_key} --hub \"${CANONICAL_HUB_URL:-$HUB_URL}\"" >&2
  done < <(jq -r '(.preserved_clamps // [])[] | [.key, (.current | tostring), (.factory | tostring)] | @tsv' <<< "$plan_json")

  local unset_keys=()
  while IFS= read -r k; do
    [[ -n "$k" ]] && unset_keys+=("$k")
  done < <(jq -r '(.keys_to_unset // [])[]' <<< "$plan_json")

  if [[ "${#unset_keys[@]}" -eq 0 ]]; then
    return 0
  fi

  local unset_out="" unset_rc=0
  unset_out="$(scion project settings unset --project="$proj_target" "${unset_keys[@]}" --hub "$HUB_URL" 2>&1)" || unset_rc=$?
  if [[ "$unset_rc" -ne 0 ]]; then
    safe_err="$(redact_cli_err "$unset_out")"
    echo "APPLY FAILED: Failed to unset legacy project limit clamp(s) (${unset_keys[*]}) on project '${proj_target}': ${safe_err}" >&2
    echo "  Refusing to start Coordinator while project defaultMax* clamps remain active (ADR-019)." >&2
    exit 1
  fi
  PROJECT_LIMIT_CLAMPS_CLEARED="true"
  echo "UNSET LEGACY PROJECT LIMIT CLAMP(S): ${unset_keys[*]} (project=${proj_target}; worker limits enforced per project template)"
  echo "  NOTE: Any pre-existing agents created under the cleared clamps keep their creation-time InlineConfig until migrated with 'scion reincarnate <agent> --dry-run --hub \"${CANONICAL_HUB_URL:-$HUB_URL}\"'."
}

apply_project_scoped_limits() {
  # Reconciles shared-Hub project settings: clears legacy defaultMax* clamps (worker limits live on
  # project-scoped templates per ADR-019) and sets isolated default_harness_config when needed.
  local proj_target="$1" max_dur="$2" max_turns="$3" max_calls="$4" isolated_hc="${5:-}"
  clear_legacy_project_limit_clamps "$proj_target" "$max_dur" "$max_turns" "$max_calls" "true"
  if [[ -n "$isolated_hc" ]]; then
    set_project_default_harness_config "$proj_target" "$isolated_hc" "fail"
  fi
}
