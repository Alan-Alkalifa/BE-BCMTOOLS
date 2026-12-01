#!/usr/bin/env bash
# Fails when requirements.txt or requirements-dev.txt no longer match requirements*.in (someone
# changed a .in file without compiling, or edited a lock file by hand). uv keeps every pin that
# still satisfies the .in files, so an unchanged .in file compiles to the same lock.
# Fix: run the two commands below and commit both lock files.
set -euo pipefail
cd "$(dirname "$0")/../.."
compile() { uv pip compile "$1" --universal --python-version 3.12 --generate-hashes -q -o "$2"; }
compile requirements.in requirements.txt
compile requirements-dev.in requirements-dev.txt
if ! git diff --exit-code -- requirements.txt requirements-dev.txt; then
  echo "::error::The lock files do not match requirements*.in. Run:"
  echo "  uv pip compile requirements.in --universal --python-version 3.12 --generate-hashes -o requirements.txt"
  echo "  uv pip compile requirements-dev.in --universal --python-version 3.12 --generate-hashes -o requirements-dev.txt"
  exit 1
fi
echo "Lock files match requirements*.in."
