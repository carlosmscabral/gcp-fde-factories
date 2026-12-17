#!/usr/bin/env bash
# Thin composition root for gcp-fde-factories validation, unit testing, and Release Kit packaging.
# Delegates all logic to modular Python libraries under scripts/lib/.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="python3"
fi

usage() {
  cat <<'EOF'
Usage:
  ./build.sh --check <pack-dir>
  ./build.sh --release-kit <pack-dir> --out <output-dir>
  ./build.sh --test [--cov]
EOF
  exit 2
}

ACTION="${1:-}"
case "$ACTION" in
  --check)
    [[ $# -eq 2 ]] || usage
    exec "$PYTHON_BIN" "$REPO_ROOT/scripts/build.py" check --pack "$2"
    ;;
  --release-kit)
    [[ $# -eq 4 && "$3" == "--out" ]] || usage
    exec "$PYTHON_BIN" "$REPO_ROOT/scripts/build.py" release-kit --pack "$2" --out "$4"
    ;;
  --test)
    COV_ARGS=()
    if [[ "${2:-}" == "--cov" ]] || { [[ "${CI:-false}" == "true" ]] && "$PYTHON_BIN" -c "import pytest_cov" >/dev/null 2>&1; }; then
      if "$PYTHON_BIN" -c "import pytest_cov" >/dev/null 2>&1; then
        # Note: tests execute core-gcp-fde/scripts/{factory_onboard,kaizen_collect,pr_unit_economics}.py
        # in subprocesses, so their in-process coverage rows report 0% until subprocess tracking runs.
        COV_ARGS=(
          --cov=scripts/lib
          --cov=scripts/delta-watcher
          --cov=deploy/03-hub-bootstrap/lib
          --cov=core-gcp-fde/scripts
          --cov=packs/adk/scripts
          --cov=packs/generic/scripts
          --cov=packs/gecx/scripts
          --cov-report=term-missing:skip-covered
        )
      elif [[ "${CI:-false}" == "true" ]]; then
        echo "pytest-cov is mandatory in CI when running --cov." >&2
        exit 2
      elif [[ "${2:-}" == "--cov" ]]; then
        echo "WARN: pytest-cov not installed in ${PYTHON_BIN} (running without --cov)." >&2
      fi
    fi
    XDIST_ARGS=()
    if [[ "${PYTEST_XDIST_WORKERS:-auto}" != "0" ]] && "$PYTHON_BIN" -c "import xdist" >/dev/null 2>&1; then
      XDIST_ARGS=(-n "${PYTEST_XDIST_WORKERS:-auto}")
    fi
    "$PYTHON_BIN" -m pytest -v ${XDIST_ARGS[@]+"${XDIST_ARGS[@]}"} ${COV_ARGS[@]+"${COV_ARGS[@]}"} "$REPO_ROOT/tests"
    exec "$PYTHON_BIN" -m pytest -v "$REPO_ROOT/packs/adk/repo-scaffold/tests"
    ;;
  *)
    usage
    ;;
esac
