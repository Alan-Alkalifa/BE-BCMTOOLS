#!/usr/bin/env bash
# Installs one pinned CI tool into $RUNNER_TEMP/bin (on PATH for the following steps), after
# checking the download against the SHA-256 below. To update a tool, change its version and
# checksum together (each project publishes the checksums with its release; hadolint does not,
# so its checksum was taken from the download itself).
#   scripts/ci/install-tool.sh gitleaks|trivy|hadolint|actionlint
# The tool is on PATH from the workflow's NEXT step (GITHUB_PATH), so install it in a step of
# its own; within the same step call "$RUNNER_TEMP/bin/<tool>".
set -euo pipefail

tool="${1:?gitleaks, trivy, hadolint or actionlint}"
case "${tool}" in
  gitleaks)
    version=8.30.1
    url="https://github.com/gitleaks/gitleaks/releases/download/v${version}/gitleaks_${version}_linux_x64.tar.gz"
    sha256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb ;;
  trivy)
    version=0.76.2
    url="https://github.com/aquasecurity/trivy/releases/download/v${version}/trivy_${version}_Linux-64bit.tar.gz"
    sha256=bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf ;;
  hadolint)
    version=2.15.1
    url="https://github.com/hadolint/hadolint/releases/download/v${version}/hadolint-linux-x86_64"
    sha256=c7187db94eeeeca956519a6af171adc31453941a1e777961f6e680f697c8c507 ;;
  actionlint)
    version=1.7.12
    url="https://github.com/rhysd/actionlint/releases/download/v${version}/actionlint_${version}_linux_amd64.tar.gz"
    sha256=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8 ;;
  *) echo "::error::Unknown tool ${tool}"; exit 1 ;;
esac

bin="${RUNNER_TEMP:-/tmp}/bin"
mkdir -p "${bin}"
file="${bin}/${tool}.download"
curl -fsSL --retry 3 -o "${file}" "${url}"
echo "${sha256}  ${file}" | sha256sum -c --quiet - || { echo "::error::${tool} ${version}: checksum mismatch"; exit 1; }
case "${url}" in
  *.tar.gz) tar -xzf "${file}" -C "${bin}" "${tool}"; rm -f "${file}" ;;
  *) mv "${file}" "${bin}/${tool}" ;;
esac
chmod +x "${bin}/${tool}"
[ -z "${GITHUB_PATH:-}" ] || echo "${bin}" >> "${GITHUB_PATH}"
echo "${tool} ${version} installed in ${bin}"
