#!/usr/bin/env bash
# Runs one shard of the test suite; CI runs the shards side by side (.github/workflows/ci.yml).
#   scripts/ci/run-tests.sh core|bianca|ra|scca|all [pytest arguments]
#   scripts/ci/run-tests.sh --check     fails when a test file belongs to no shard
# Each shard runs on every CPU (pytest-xdist), writes coverage to .coverage.<shard> and JUnit
# results to test-results/junit-<shard>.xml.
set -euo pipefail
cd "$(dirname "$0")/../.."
SHARDS="core bianca ra scca"

paths() {
  case "$1" in
    core) echo tests/admin tests/auth tests/test_*.py ;;
    bianca) echo tests/bianca tests/bcp ;;
    ra) echo tests/ra ;;
    scca) echo tests/scca ;;
    all) echo tests ;;
    *) echo "Unknown shard $1 (use ${SHARDS// /, } or all)." >&2; return 1 ;;
  esac
}

if [ "${1:-}" = "--check" ]; then
  missing=0
  while IFS= read -r file; do
    found=0
    for shard in ${SHARDS}; do
      for path in $(paths "${shard}"); do
        case "${file}" in "${path}" | "${path}"/*) found=1 ;; esac
      done
    done
    if [ "${found}" = 0 ]; then
      echo "::error file=${file}::${file} is in no test shard: add it in scripts/ci/run-tests.sh."
      missing=1
    fi
  done < <(find tests -name 'test_*.py' -not -path '*/__pycache__/*' | sort)
  [ "${missing}" = 1 ] || echo "Every test file is in a shard (${SHARDS})."
  exit "${missing}"
fi

shard="${1:?Give a shard: ${SHARDS} or all}"
shift
targets="$(paths "${shard}")"
mkdir -p test-results
# shellcheck disable=SC2086 # several paths
COVERAGE_FILE=".coverage.${shard}" python -m pytest ${targets} -n auto -p no:cacheprovider \
  --cov --cov-report= --junitxml="test-results/junit-${shard}.xml" -o junit_family=xunit2 "$@"
