---
description: Update a pinned GitHub Action, CI tool or base image safely
---

# /update-ci-pins

Dependabot proposes actions, the base image, compose images and Python packages every Monday;
review those pull requests like code. By hand:

**A GitHub Action**
1. Read its release notes between the pinned and the new version (breaking changes, Node
   runtime, minimum runner version: self-hosted runners must be at least that version).
2. `git ls-remote --tags https://github.com/<owner>/<repo>`: take the commit of the tag (the
   `^{}` line for annotated tags).
3. Replace every use: `uses: <owner>/<repo>@<40-character sha> # vX.Y.Z` (workflows and
   `.github/actions/`).

**A tool in `scripts/ci/install-tool.sh`** (gitleaks, trivy, hadolint, actionlint)
1. New version and its SHA-256 from the release's checksums file (hadolint publishes none:
   download it and run `sha256sum`).
2. Change version and checksum together; never remove the check.

**The base image or a compose image**
1. Patch-pinned tags only (`python:3.12.N-slim-trixie`, `mysql:8.4.N`, `redis:7.4.N-alpine`);
   the official tags are in `github.com/docker-library/official-images`.
2. The same MySQL and Redis versions in `compose.yaml`, `deploy/compose.server.yaml` and
   `ci.yml`.

Then push to a branch and let CI run: `lint` checks the workflows, `image` builds, scans and
rehearses the deploy.
