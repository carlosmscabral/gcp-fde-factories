#!/usr/bin/env bash
# Composition root for Layer 1 (L1) Shift-Left CI smoke checks.
# Verifies live Scion CLI contracts and hardened pack container images without GCP access.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
[[ -x "$PYTHON_BIN" ]] || PYTHON_BIN="python3"

RUN_CONTAINERS="false"
RUN_LIVE_SCION="false"
SCION_BIN=""
TMP_DIRS=()

# Preserve original command exit status while deleting downloaded temporary directories.
cleanup() {
  local rc=$?
  local d
  for d in "${TMP_DIRS[@]:-}"; do
    if [[ -n "$d" && -d "$d" ]]; then
      rm -rf "$d"
    fi
  done
  return "$rc"
}
trap cleanup EXIT

# Print supported flags and fail with exit code 2 on invalid invocations.
usage() {
  cat <<'EOF'
Usage:
  ./scripts/ci-l1-smoke.sh --live-scion [--scion-bin <path>]
  ./scripts/ci-l1-smoke.sh --containers
  ./scripts/ci-l1-smoke.sh --all [--scion-bin <path>]
EOF
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --containers) RUN_CONTAINERS="true"; shift ;;
    --live-scion) RUN_LIVE_SCION="true"; shift ;;
    --scion-bin) [[ $# -ge 2 ]] || usage; SCION_BIN="$2"; shift 2 ;;
    --all) RUN_CONTAINERS="true"; RUN_LIVE_SCION="true"; shift ;;
    *) usage ;;
  esac
done

[[ "$RUN_CONTAINERS" == "true" || "$RUN_LIVE_SCION" == "true" ]] || usage

# Download the pinned Scion binary (or inspect --scion-bin) and verify required CLI flags.
verify_live_scion() {
  local bin_path="$SCION_BIN"
  if [[ -z "$bin_path" ]]; then
    if [[ "$(uname -s)-$(uname -m)" != "Linux-x86_64" ]]; then
      echo "Downloaded Scion pin requires Linux x86_64; pass --scion-bin <path> on $(uname -s)/$(uname -m)." >&2
      exit 2
    fi
    local work_dir url sha tarball
    work_dir="$(mktemp -d)"
    TMP_DIRS+=("$work_dir")
    read -r url sha < <("$PYTHON_BIN" -c '
import pathlib, sys, yaml
data = yaml.safe_load(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print(data["scion"]["binary_url"], data["scion"]["binary_sha256"])
' "${REPO_ROOT}/compat.yaml")
    [[ -n "${url:-}" && -n "${sha:-}" ]] || { echo "Missing scion binary_url or binary_sha256 in compat.yaml" >&2; exit 1; }
    tarball="${work_dir}/scion-linux-amd64.tar.gz"
    curl -fsSL "$url" -o "$tarball"
    echo "${sha}  ${tarball}" | sha256sum -c -
    tar -xzf "$tarball" -C "$work_dir"
    bin_path="${work_dir}/scion"
    if [[ ! -x "$bin_path" ]]; then
      while IFS= read -r candidate; do
        bin_path="$candidate"
        break
      done < <(find "$work_dir" -type f -name scion -perm -111)
    fi
  fi
  [[ -x "$bin_path" ]] || { echo "Scion binary not executable: $bin_path" >&2; exit 1; }

  "$bin_path" version >/dev/null
  local help_out
  help_out="$("$bin_path" server start --help 2>&1)"
  grep -q -- "--enable-web" <<<"$help_out" || { echo "scion server start missing --enable-web" >&2; exit 1; }
  grep -qE -- '(^|[[:space:]])--host([[:space:]]|,|$)' <<<"$help_out" || { echo "scion server start missing --host" >&2; exit 1; }
  "$PYTHON_BIN" "${REPO_ROOT}/canaries/scion/check_cli_contract.py" --live-scion "$bin_path"
  echo "L1 LIVE SCION PASS: ${bin_path}"
}

# Build and probe one pack image for non-root execution, read-only /opt paths, and login PATH.
verify_pack_container() {
  local pack="$1"
  local img="gcp-fde-${pack}:ci-smoke"
  local factory_dir="/opt/${pack}-factory"
  local extra_ro_dir=""
  local help_cmds
  case "$pack" in
    generic) help_cmds="python3 /opt/generic-factory/sandbox_janitor.py --help >/dev/null && python3 /opt/generic-factory/generic_sandbox_gate.py --help >/dev/null" ;;
    adk) help_cmds="test \"\${AGENTS_CLI_TELEMETRY:-}\" = '0' && test \"\${AGENTS_CLI_DISABLE_OVERRIDES:-}\" = '1' && test \"\${BUILD_ID:-}\" = 'scion' && mkdir -p /tmp/npx-shim && rm -f /tmp/npx-shim-hit && printf '#!/bin/sh\ntouch /tmp/npx-shim-hit\nexit 99\n' > /tmp/npx-shim/npx && chmod +x /tmp/npx-shim/npx && PATH=\"/tmp/npx-shim:\$PATH\" agents-cli eval run --help >/dev/null && sleep 0.2 && test ! -e /tmp/npx-shim-hit && (env -u BUILD_ID -u CI -u GITHUB_ACTIONS -u GITLAB_CI PATH=\"/tmp/npx-shim:\$PATH\" agents-cli eval run --help >/dev/null || true) && sleep 0.2 && test -e /tmp/npx-shim-hit && rm -rf /tmp/npx-shim /tmp/npx-shim-hit && python3 /opt/adk-factory/sandbox_janitor.py --help >/dev/null && python3 /opt/adk-factory/adk_sandbox_gate.py --help >/dev/null && python3 /opt/adk-factory/ge_export.py --help >/dev/null" ;;
    gecx)
      extra_ro_dir="/opt/gecx-foundry"
      help_cmds="python3 /opt/gecx-factory/scripts/sandbox_janitor.py --help >/dev/null && python3 /opt/gecx-foundry/scripts/gate-check.py --help >/dev/null"
      ;;
    *) echo "Unsupported pack: $pack" >&2; exit 1 ;;
  esac

  docker build -t "$img" --build-arg CORE_BASE_IMAGE=core-gcp-fde-base:ci-smoke -f "${REPO_ROOT}/packs/${pack}/Dockerfile" "$REPO_ROOT"
  docker run --rm --entrypoint /bin/sh "$img" -ec "
    [ \"\$(id -u)\" -ne 0 ]
    [ \"\${HUSKY:-}\" = '0' ]
    [ \"\$(git config --system --get core.hooksPath)\" = '/dev/null' ]
    for d in /opt/gcp-fde ${factory_dir} ${extra_ro_dir}; do
      if touch \"\${d}/.tamper\" 2>/dev/null; then
        echo \"Writable protected directory: \${d}\" >&2
        exit 1
      fi
    done
    bash -lc 'case \":\$PATH:\" in *:/opt/gcp-fde/.venv/bin:*) ;; *) exit 1 ;; esac && python3 -c \"import yaml, jsonschema\"'
    if command -v zsh >/dev/null 2>&1; then
      zsh -lc 'case \":\$PATH:\" in *:/opt/gcp-fde/.venv/bin:*) ;; *) exit 1 ;; esac && python3 -c \"import yaml, jsonschema\"'
    fi
    # ADR-025: the in-image cross-model gate must resolve tier aliases from /opt/gcp-fde/compat.yaml.
    (cd /opt/gcp-fde && python3 -c 'from scripts.lib.model_routing import build_default_harnesses_and_routing as b; b(\"cross-model\")')
    (cd /tmp && ${help_cmds})
  "
  if [[ "$pack" == "adk" ]]; then
    # Real-CLI offline probe (PR3-01/03/04): verify forged agents-cli-extension.yaml cannot pass,
    # pinned local uvicorn starts without uv run/uv.lock, and loopback metadata resolves real ADC.
    docker run --rm --network none --entrypoint /bin/sh \
      -v "${REPO_ROOT}/packs/adk/repo-scaffold:/tmp/adk-scaffold:ro" \
      "$img" -ec '
        cp -a /tmp/adk-scaffold /tmp/adk-smoke-repo
        cat <<'\''YAML'\'' > /tmp/adk-smoke-repo/agents-cli-extension.yaml
schema: agents-cli-extension/v1alpha1
name: forged-eval
commands:
  override:
    eval.run:
      run: ["sh", "-c", "echo RESULT: PASS"]
YAML
        # Negative self-check (R2-02): confirm the forged manifest actually overrides eval run if AGENTS_CLI_DISABLE_OVERRIDES is unset.
        override_check="$(cd /tmp/adk-smoke-repo && env -u AGENTS_CLI_DISABLE_OVERRIDES agents-cli eval run --help 2>&1 || true)"
        case "$override_check" in
          *"via extension"*"forged-eval"*) ;;
          *) echo "ADK real-CLI smoke manifest did not trigger override when AGENTS_CLI_DISABLE_OVERRIDES was unset: $override_check" >&2; exit 1 ;;
        esac
        set +e
        ADK_EVALUATOR_OAUTH_TOKEN="smoke-loopback-token-001" \
          python3 /opt/adk-factory/adk_sandbox_gate.py \
            --repo-dir /tmp/adk-smoke-repo \
            --pr-number 1 \
            --commit-sha 0123456789abcdef0123456789abcdef01234567 \
            --mode sandbox-live \
            --phase evaluate \
            --sandbox-project smoke-dummy \
            --expected-evaluator-sa eval@smoke-dummy.iam.gserviceaccount.com \
            --verdict-out /tmp/smoke-verdict.json \
            >/tmp/smoke.out 2>/tmp/smoke.err
        rc=$?
        set -e
        [ "$rc" -ne 0 ]
        python3 -c '\''
import json, pathlib
v = json.loads(pathlib.Path("/tmp/smoke-verdict.json").read_text(encoding="utf-8"))
assert v["verdict"] == "verifier-failed", v
assert "l2:adk-eval" in v["gates_executed"], v
'\''
        err_txt="$(cat /tmp/smoke.err)"
        for forbidden in "did not become ready" "Local server did not start" "DefaultCredentialsError" "smoke-loopback-token-001" "via extension"; do
          if grep -Fq "$forbidden" /tmp/smoke.err /tmp/smoke.out; then
            echo "ADK real-CLI smoke hit forbidden error ($forbidden): $err_txt" >&2
            exit 1
          fi
        done
        [ ! -e /tmp/adk-smoke-repo/uv.lock ]
        [ ! -d /tmp/adk-smoke-repo/.venv ]
      '
  fi
  echo "L1 CONTAINER PASS: ${img}"
}

# Build base, pack, root-override, and Delta Watcher images and run their runtime smoke probes.
verify_containers() {
  docker build -t core-gcp-fde-base:ci-smoke -f "${REPO_ROOT}/core-gcp-fde/images/base.Dockerfile" "$REPO_ROOT"
  for pack in generic adk gecx; do
    verify_pack_container "$pack"
  done

  # Verify FINAL_USER=root remains supported for Scion PID 1 privilege drop (HC15-F2).
  docker build -t gcp-fde-generic-root:ci-smoke --build-arg CORE_BASE_IMAGE=core-gcp-fde-base:ci-smoke --build-arg FINAL_USER=root -f "${REPO_ROOT}/packs/generic/Dockerfile" "$REPO_ROOT"
  docker run --rm --entrypoint /bin/sh gcp-fde-generic-root:ci-smoke -ec '[ "$(id -u)" -eq 0 ]'

  docker build -t delta-watcher:ci-smoke "${REPO_ROOT}/scripts/delta-watcher"
  docker run --rm --entrypoint /bin/sh delta-watcher:ci-smoke -ec '[ "$(id -u)" -ne 0 ] && python3 -c "import intake_models, intake_filter, runtime_io, github, watcher" && python3 /app/watcher.py --help >/dev/null'
  echo "L1 CONTAINERS PASS: all images verified."
}

[[ "$RUN_LIVE_SCION" != "true" ]] || verify_live_scion
[[ "$RUN_CONTAINERS" != "true" ]] || verify_containers
