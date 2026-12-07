#!/usr/bin/env bash
# Modular Scion Hub REST API, project resolution, Dockerless linking, experiment preflight, and limits helpers.
# Sourced by bootstrap-hub-project.sh so Hub HTTP auth, pagination, symlink checks, and fail-closed guards live in one place.

UUID_REGEX='^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'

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

hub_api_request() {
  # Executes an authenticated Hub REST call with timeout, zero argv token exposure (L1), and HTTP status capture (M8).
  # Optional 4th argument passes one extra HTTP header (for example If-Match for optimistic concurrency, ADR-026).
  # Sets HUB_HTTP_STATUS and HUB_HTTP_BODY in the caller scope.
  local method="$1" path="$2" body="${3:-}" extra_header="${4:-}"
  validate_hub_url_for_api "$HUB_URL" || return 1
  if [[ -z "${SCION_HUB_TOKEN:-}" ]]; then
    echo "ERROR: SCION_HUB_TOKEN is required for Hub REST request ${method} ${path}." >&2
    return 1
  fi
  local cfg_file resp_file body_file="" status rc=0
  cfg_file="$(mktemp)"
  resp_file="$(mktemp)"
  chmod 0600 "$cfg_file" "$resp_file"
  # Clean temporary auth/body files even on SIGINT/SIGTERM (ADV-L25).
  trap 'rm -f "${cfg_file:-}" "${resp_file:-}" "${body_file:-}"' RETURN
  printf 'header = "Authorization: Bearer %s"\n' "$SCION_HUB_TOKEN" > "$cfg_file"
  local curl_args=(
    -sS
    --max-time 30
    --connect-timeout 10
    -K "$cfg_file"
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
    printf '%s' "$body" > "$body_file"
    curl_args+=(-H "Content-Type: application/json" --data-binary "@${body_file}")
  fi
  status="$(curl "${curl_args[@]}" "${HUB_URL%/}${path}")" || rc=$?
  HUB_HTTP_STATUS="${status:-000}"
  HUB_HTTP_BODY="$(cat "$resp_file" 2>/dev/null || true)"
  rm -f "$cfg_file" "$resp_file" "${body_file:-}"
  if [[ "$rc" -ne 0 ]]; then
    echo "ERROR: Hub REST ${method} ${path} transport failed (curl rc=${rc}, status=${HUB_HTTP_STATUS})." >&2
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
        path="/api/v1/projects?pageToken=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$next_token")"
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

resolve_project_id() {
  # Resolves and UUID-validates the Hub project UUID with strict precedence, INV-17 symlink checks, and mismatch guards.
  # Reuses RESOLVED_HUB_PROJECT_ID set in-process without emitting false inherited-shell warnings (L5).
  local linked_pid="${RESOLVED_HUB_PROJECT_ID:-}" env_pid="${SCION_HUB_PROJECT_ID:-}" file_pid="" slug_pid=""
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
  if [[ -L "${base_dir}/.scion" || -L "${base_dir}/.scion/settings.yaml" || -L "${base_dir}/.scion/project-id" ]]; then
    echo "ERROR: refusing symlinked ${base_dir}/.scion metadata path (INV-17)." >&2
    return 1
  fi
  if [[ -f "${base_dir}/.scion/settings.yaml" ]]; then
    require_cmd python3
    file_pid="$(python3 "$SCRIPT_DIR/parse_hub_project.py" --read-scion-project-id "${base_dir}/.scion/settings.yaml")"
  elif [[ -f "${base_dir}/.scion/project-id" ]]; then
    file_pid="$(tr -d '[:space:]' < "${base_dir}/.scion/project-id")"
  fi
  if [[ -n "$file_pid" ]]; then
    validate_uuid_or_fail "$file_pid" "${base_dir}/.scion" || return 1
  fi

  if [[ -n "$PROJECT_SLUG" && -n "${SCION_HUB_TOKEN:-}" ]]; then
    local all_projs="" matches="" mcount=0
    if ! all_projs="$(fetch_all_hub_projects 2>/dev/null)"; then
      echo "ERROR: Failed to query Hub projects while resolving --project '${PROJECT_SLUG}' (refusing fallback to inherited SCION_HUB_PROJECT_ID)." >&2
      return 1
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
  fi

  if [[ -n "$slug_pid" && -n "$env_pid" && "$slug_pid" != "$env_pid" ]]; then
    echo "ERROR: --project '${PROJECT_SLUG}' (${slug_pid}) conflicts with inherited SCION_HUB_PROJECT_ID (${env_pid})." >&2
    return 1
  fi
  if [[ -n "$slug_pid" && -n "$file_pid" && "$slug_pid" != "$file_pid" ]]; then
    echo "ERROR: --project '${PROJECT_SLUG}' (${slug_pid}) conflicts with ${base_dir}/.scion (${file_pid})." >&2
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
  # Verifies lifecycle.never_suspend fail-closed across all known Hub JSON shapes (M2, M3, L3, L4).
  # Modes: 'check' (fail-closed if disabled or unreadable) or 'auto-enable' (explicit opt-in only).
  local mode="${1:-check}"
  if ! scion_supports_never_suspend; then
    return 0
  fi
  local exp_json="" exp_rc=0 state=""
  exp_json="$(scion hub experiments list --format json --hub "$HUB_URL" 2>/dev/null)" || exp_rc=$?
  if [[ "$exp_rc" -ne 0 || -z "$exp_json" ]] || ! jq -e 'type == "array" or type == "object"' <<< "$exp_json" >/dev/null 2>&1; then
    echo "PREFLIGHT FAILED: Could not verify Hub experiment 'lifecycle.never_suspend' via 'scion hub experiments list --format json' (rc=${exp_rc})." >&2
    echo "  Verify Hub admin auth or run Phase A 'bootstrap-hub-project.sh platform-init' before apply." >&2
    exit 1
  fi
  state="$(jq -r '
    def norm(v):
      if (v | type) == "boolean" then (if v then "true" else "false" end)
      elif (v | type) == "string" then
        (v | ascii_downcase | if . == "true" or . == "on" or . == "enabled" then "true"
         elif . == "false" or . == "off" or . == "disabled" then "false"
         else "unknown" end)
      elif (v | type) == "object" then
        if (v | has("enabled")) then norm(v.enabled)
        elif (v | has("state")) then norm(v.state)
        elif (v | has("status")) then norm(v.status)
        else "unknown" end
      else "unknown" end;
    def find_in_array(arr):
      ([arr[] | select((.name // .key // .id // "") == "lifecycle.never_suspend")] | if length == 0 then "missing" else norm(.[0]) end);
    if type == "array" then find_in_array(.)
    elif (.experiments | type) == "array" then find_in_array(.experiments)
    elif (.experiments | type) == "object" then
      if (.experiments | has("lifecycle.never_suspend")) then norm(.experiments["lifecycle.never_suspend"]) else "missing" end
    elif has("lifecycle.never_suspend") then norm(.["lifecycle.never_suspend"])
    else "missing" end
  ' <<< "$exp_json" 2>/dev/null | head -n 1 || echo "unknown")"

  if [[ "$state" == "true" ]]; then
    return 0
  fi
  if [[ "$mode" == "auto-enable" ]]; then
    echo "PREFLIGHT NOTE: lifecycle.never_suspend is '${state}' on ${HUB_URL}. Enabling because --allow-hub-experiment-enable was passed."
    if scion hub experiments enable lifecycle.never_suspend --hub "$HUB_URL" >/dev/null 2>&1; then
      echo "ENABLED HUB EXPERIMENT: lifecycle.never_suspend"
      return 0
    fi
  fi
  echo "PREFLIGHT FAILED: Hub experiment 'lifecycle.never_suspend' is '${state}' on ${HUB_URL}." >&2
  echo "  Run Phase A 'bootstrap-hub-project.sh platform-init' (or pass --allow-hub-experiment-enable as Hub admin) first." >&2
  exit 1
}

will_start_coordinator_for_cfg() {
  # Evaluates the exact Coordinator startup predicate shared by plan, preflight, and apply (M3).
  local pack_prefix="$1" repo_cfg="$2"
  local coord_tpl="${pack_prefix}-coordinator" disabled_json coord_disabled brief_rel has_brief="false"
  disabled_json="$(jq -c '.roster.disabled_roles // []' <<< "$repo_cfg")"
  coord_disabled="$(jq -r --arg full "$coord_tpl" 'index("coordinator") != null or index($full) != null' <<< "$disabled_json")"
  if [[ "$coord_disabled" == "true" ]]; then
    return 1
  fi
  brief_rel="$(jq -r '.coordinator_brief_rel // ".factory/coordinator-bootstrap-brief.md"' <<< "$repo_cfg")"
  if [[ -n "$TARGET_REPO" && -f "$TARGET_REPO/$brief_rel" ]]; then
    has_brief="true"
  fi
  if [[ "$START_COORDINATOR" == "false" || -z "$TARGET_REPO" || ( "$START_COORDINATOR" == "auto" && "$has_brief" != "true" ) ]]; then
    return 1
  fi
  return 0
}

ensure_remote_hub_project() {
  # Registers and links a Git-backed Scion project over the Hub REST API on Dockerless workstations.
  # Enforces INV-17 symlink guards (H1), exact slug matching (H2), unambiguous broker selection (M4),
  # fail-closed HTTP checks (M1, M8), and safe YAML generation (L2).
  local repo_cfg="$1"
  [[ -n "$TARGET_REPO" ]] || return 0

  # INV-17: Refuse any committed or dangling symlink at .scion before testing existence or writing (H1).
  if [[ -L "${TARGET_REPO}/.scion" || -L "${TARGET_REPO}/.scion/settings.yaml" || -L "${TARGET_REPO}/.scion/project-id" ]]; then
    echo "APPLY FAILED: refusing symlinked ${TARGET_REPO}/.scion metadata path (INV-17)." >&2
    exit 1
  fi
  if [[ -f "${TARGET_REPO}/.scion/settings.yaml" || -f "${TARGET_REPO}/.scion/project-id" ]]; then
    return 0
  fi
  [[ -n "${SCION_HUB_TOKEN:-}" ]] || return 0

  local slug="" mono_enabled="false" mono_prefix="" git_remote="" projects_json="" matches_json="" match_count=0 proj_id="" matched_remote=""
  slug="$(jq -r '.slug // empty' <<< "$repo_cfg")"
  mono_enabled="$(jq -r '(.monorepo.enabled // false) | tostring' <<< "$repo_cfg")"
  mono_prefix="$(jq -r 'if .monorepo.enabled then (.monorepo.agent_prefix // "") else "" end' <<< "$repo_cfg")"
  if [[ -n "$PROJECT_SLUG" ]]; then
    slug="$PROJECT_SLUG"
  elif [[ -z "$slug" ]]; then
    slug="$(basename "$TARGET_REPO")"
  elif [[ "$mono_enabled" == "true" && -n "$mono_prefix" && "$slug" != *"-${mono_prefix}" ]]; then
    slug="${slug}-${mono_prefix}"
  fi
  if command -v git >/dev/null 2>&1 && git -C "$TARGET_REPO" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    git_remote="$(git -C "$TARGET_REPO" remote get-url origin 2>/dev/null || true)"
  fi

  projects_json="$(fetch_all_hub_projects)" || exit 1
  # Match strictly on exact slug or exact UUID, preventing monorepo sibling or foreign-project hijacking (H2).
  matches_json="$(jq -c --arg s "$slug" '[.[] | select((.slug // "") == $s or (.id // "") == $s)]' <<< "$projects_json")"
  match_count="$(jq 'length' <<< "$matches_json")"

  if [[ "$match_count" -gt 1 ]]; then
    echo "APPLY FAILED: Hub returned ${match_count} ambiguous projects matching slug '${slug}'." >&2
    exit 1
  elif [[ "$match_count" -eq 1 ]]; then
    proj_id="$(jq -re '.[0].id' <<< "$matches_json")"
    matched_remote="$(jq -r '(.[0].gitRemote // .[0].git_remote // "")' <<< "$matches_json")"
    if [[ -n "$matched_remote" && -n "$git_remote" && "$matched_remote" != "$git_remote" ]]; then
      echo "APPLY FAILED: Existing Hub project '${slug}' (${proj_id}) tracks gitRemote '${matched_remote}', which conflicts with local origin '${git_remote}'." >&2
      exit 1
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
      default_ids="$(jq -c '[.[] | select(.colocated == true or .isDefault == true or .default == true or .is_default == true)]' <<< "$brokers_json")"
      d_count="$(jq 'length' <<< "$default_ids")"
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

  # Materialize .scion/settings.yaml safely with physical path check, yaml.safe_dump, and atomic rename (H1, L2).
  mkdir -p "${TARGET_REPO}/.scion"
  local real_scion
  real_scion="$(cd "${TARGET_REPO}/.scion" && pwd -P)"
  if [[ "$real_scion" != "${TARGET_REPO}/.scion" ]]; then
    echo "APPLY FAILED: ${TARGET_REPO}/.scion resolves outside target repo (${real_scion}) (INV-17)." >&2
    exit 1
  fi
  local tmp_cfg
  tmp_cfg="$(mktemp "${TARGET_REPO}/.scion/.settings.XXXXXX")"
  python3 - "$HUB_URL" "$proj_id" "$tmp_cfg" <<'PYEOF'
import pathlib, sys, yaml
payload = {"schema_version": "1", "hub": {"endpoint": sys.argv[1], "project_id": sys.argv[2]}}
pathlib.Path(sys.argv[3]).write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
PYEOF
  mv -f -T "$tmp_cfg" "${TARGET_REPO}/.scion/settings.yaml"
  RESOLVED_HUB_PROJECT_ID="$proj_id"
  PROJ_FLAGS=(--project "$proj_id")
}

apply_project_scoped_limits() {
  # Enforces factory-specific cost ceilings on shared Hubs (existing_hub=true) without mutating Hub globals (M1).
  # Fails closed unless operator explicitly passes --allow-missing-project-limits.
  local proj_target="$1" max_dur="$2" max_turns="$3" max_calls="$4" isolated_hc="${5:-}"
  if [[ -z "$proj_target" ]]; then
    if [[ "${ALLOW_MISSING_PROJECT_LIMITS:-false}" == "true" ]]; then
      echo "WARNING: Project ID unresolved; skipping per-project limits due to --allow-missing-project-limits." >&2
      return 0
    fi
    echo "APPLY FAILED: Cannot apply per-project limits on shared Hub (existing_hub=true) because Hub project ID is unresolved." >&2
    exit 1
  fi
  local kv k v err_out=""
  for kv in "default_max_duration=${max_dur}" "default_max_turns=${max_turns}" "default_max_model_calls=${max_calls}"; do
    k="${kv%%=*}"; v="${kv#*=}"
    if err_out="$(scion project settings set --project="$proj_target" "$k" "$v" --hub "$HUB_URL" 2>&1)"; then
      echo "SET PROJECT LIMIT: ${k}=${v} (project=${proj_target})"
    elif [[ "${ALLOW_MISSING_PROJECT_LIMITS:-false}" == "true" ]]; then
      echo "WARNING: Could not set project limit ${k}=${v} (--allow-missing-project-limits active): ${err_out}" >&2
    else
      echo "APPLY FAILED: Could not set project limit ${k}=${v} on shared Hub project '${proj_target}': ${err_out}" >&2
      echo "  Upgrade Hub CLI/server to Scion v0.4.0-preview.4+ or pass --allow-missing-project-limits to override." >&2
      exit 1
    fi
  done
  if [[ -n "$isolated_hc" ]]; then
    if scion project settings set --project="$proj_target" default_harness_config "$isolated_hc" --hub "$HUB_URL" >/dev/null 2>&1; then
      echo "SET PROJECT SETTING: default_harness_config=${isolated_hc} (project=${proj_target})"
    elif [[ "${ALLOW_MISSING_PROJECT_LIMITS:-false}" != "true" ]]; then
      echo "APPLY FAILED: Could not set isolated default_harness_config='${isolated_hc}' on project '${proj_target}'." >&2
      exit 1
    fi
  fi
}
