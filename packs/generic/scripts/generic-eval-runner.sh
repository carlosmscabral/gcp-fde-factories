#!/usr/bin/env bash
# Lock-guarded Level 2 sandbox verification entrypoint for packs/generic (sw-*).
# Acquires a per-PR flock and delegates all arguments to generic_sandbox_gate.py.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_LOCK_DIR="/tmp/generic-sandbox-locks"
if [[ -d "/scion-volumes/scratchpad" && -w "/scion-volumes/scratchpad" ]]; then
  DEFAULT_LOCK_DIR="/scion-volumes/scratchpad/locks"
fi
LOCK_DIR="${GENERIC_LOCK_DIR:-$DEFAULT_LOCK_DIR}"
mkdir -p "$LOCK_DIR"

PR_NUM=""
HAS_REPO_FLAG="false"
HAS_LEVEL_FLAG="false"
for ((i=1; i<=$#; i++)); do
  arg="${!i}"
  if [[ "$arg" == "--pr-number" ]]; then
    next=$((i + 1))
    PR_NUM="${!next:-}"
  elif [[ "$arg" == --pr-number=* ]]; then
    PR_NUM="${arg#--pr-number=}"
  elif [[ "$arg" == "--repo" || "$arg" == --repo=* ]]; then
    HAS_REPO_FLAG="true"
  elif [[ "$arg" == "--level" || "$arg" == --level=* ]]; then
    HAS_LEVEL_FLAG="true"
  fi
done

if [[ -n "$PR_NUM" && ! "$PR_NUM" =~ ^[0-9]+$ ]]; then
  echo "Invalid --pr-number '${PR_NUM}': must contain digits only." >&2
  exit 2
fi
LOCK_KEY="${PR_NUM:-default}"

exec 9>"${LOCK_DIR}/generic-pr-${LOCK_KEY}.lock"
if ! flock -w 300 9; then
  echo "Failed to acquire Generic Sandbox lock for PR '${LOCK_KEY}' within 300s." >&2
  exit 1
fi

# Preserve legacy positional single-argument invocation (`generic-eval-runner.sh /path/to/repo`).
if [[ $# -eq 1 && "$1" != --* ]]; then
  exec python3 "${SCRIPT_DIR}/generic_sandbox_gate.py" --repo "$1" --level 2
fi

EXTRA_ARGS=()
if [[ "$HAS_REPO_FLAG" != "true" ]]; then
  EXTRA_ARGS+=(--repo ".")
fi
if [[ "$HAS_LEVEL_FLAG" != "true" ]]; then
  EXTRA_ARGS+=(--level 2)
fi
exec python3 "${SCRIPT_DIR}/generic_sandbox_gate.py" "${EXTRA_ARGS[@]}" "$@"
