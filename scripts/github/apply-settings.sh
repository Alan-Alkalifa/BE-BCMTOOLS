#!/usr/bin/env bash
# Applies the CI/CD settings of docs/ci-cd.md to FE-BCMTOOLS and BE-BCMTOOLS with the GitHub CLI.
# Run it once from any computer where `gh auth login` is done with an account that admins both
# repos; running it again updates the same rules. Secrets are never in this file: `gh secret set`
# asks for each value and you paste it (or press Enter to skip one you set before).
#
#   OWNER=Alan-Alkalifa PROD_APPROVERS=Alan-Alkalifa bash scripts/github/apply-settings.sh
#
# Optional:
#   DEV_DOMAIN=<the DEV frontend's Vercel domain> PROD_URL=https://<the PROD frontend URL>
#       sets the frontend's DEV_DOMAIN, DEV_URL and PROD_URL variables; left out, the values
#       already in FE-BCMTOOLS are kept (never guess them: DEV_DOMAIN is the alias Deploy DEV
#       points at).
#   SKIP_SECRETS=1   don't ask for the Vercel secrets (keeps the ones already set).
#
# Both repos are public, so rulesets work on the free plan. A PRIVATE repo needs GitHub Pro,
# Team or Enterprise for them; there the ruleset calls fail with HTTP 403 and the script says so
# (variables still apply).
set -euo pipefail

OWNER="${OWNER:-Alan-Alkalifa}"
FE="${FE_REPO:-FE-BCMTOOLS}"
BE="${BE_REPO:-BE-BCMTOOLS}"
PROD_APPROVERS="${PROD_APPROVERS:?PROD_APPROVERS: comma-separated GitHub logins who may release to PROD}"
DEV_DOMAIN="${DEV_DOMAIN:-}"
PROD_URL="${PROD_URL:-}"
DEV_URL="${DEV_URL:-${DEV_DOMAIN:+https://${DEV_DOMAIN}}}"
# Approvals a pull request needs. With two developers, 1 is the most GitHub allows
# (nobody approves their own pull request); raise PROD_APPROVALS to 2 when a third reviewer joins.
DEV_APPROVALS="${DEV_APPROVALS:-1}"
PROD_APPROVALS="${PROD_APPROVALS:-1}"

FE_CHECKS='["lint","typecheck","build","e2e","security","secrets"]'
BE_CHECKS='["lint","typecheck","test","migrations","image","security","secrets"]'

say() { printf '\n== %s\n' "$*"; }

ruleset() { # repo name branch approvals checks_json code_owners(true|false) merge_methods_json
  local repo="$1" name="$2" branch="$3" approvals="$4" checks="$5" owners="$6" methods="$7" id body
  local contexts
  contexts=$(printf '%s' "$checks" | tr -d '[]"' | tr ',' '\n' | sed 's/.*/{"context":"&"}/' | paste -sd, -)
  body=$(cat <<JSON
{
  "name": "${name}",
  "target": "branch",
  "enforcement": "active",
  "bypass_actors": [],
  "conditions": {"ref_name": {"include": ["refs/heads/${branch}"], "exclude": []}},
  "rules": [
    {"type": "deletion"},
    {"type": "non_fast_forward"},
    {"type": "pull_request", "parameters": {
      "required_approving_review_count": ${approvals},
      "dismiss_stale_reviews_on_push": true,
      "require_code_owner_review": ${owners},
      "require_last_push_approval": true,
      "required_review_thread_resolution": true,
      "allowed_merge_methods": ${methods}
    }},
    {"type": "required_status_checks", "parameters": {
      "strict_required_status_checks_policy": true,
      "required_status_checks": [${contexts}]
    }}
  ]
}
JSON
)
  id=$(gh api "repos/${OWNER}/${repo}/rulesets" --jq ".[] | select(.name == \"${name}\") | .id" 2>/dev/null || true)
  if [ -n "${id}" ]; then
    printf '%s' "${body}" | gh api -X PUT "repos/${OWNER}/${repo}/rulesets/${id}" --input - >/dev/null
  else
    printf '%s' "${body}" | gh api -X POST "repos/${OWNER}/${repo}/rulesets" --input - >/dev/null
  fi
  echo "  ruleset ${name}: ${branch}, ${approvals} approval(s), checks ${checks}"
}

lock_main() {
  local repo="$1" id body
  body='{"name":"main is retired","target":"branch","enforcement":"active","bypass_actors":[],
    "conditions":{"ref_name":{"include":["refs/heads/main"],"exclude":[]}},
    "rules":[{"type":"deletion"},{"type":"non_fast_forward"},{"type":"update"}]}'
  id=$(gh api "repos/${OWNER}/${repo}/rulesets" --jq '.[] | select(.name == "main is retired") | .id' 2>/dev/null || true)
  if [ -n "${id}" ]; then
    printf '%s' "${body}" | gh api -X PUT "repos/${OWNER}/${repo}/rulesets/${id}" --input - >/dev/null
  else
    printf '%s' "${body}" | gh api -X POST "repos/${OWNER}/${repo}/rulesets" --input - >/dev/null
  fi
  echo "  main: read-only"
}

# Rulesets this script does not manage (an old one can require checks that no longer exist).
other_rulesets() {
  local repo="$1" others
  others=$(gh api "repos/${OWNER}/${repo}/rulesets" --jq \
    '.[] | select(.name != "DEV-BCMTOOLS" and .name != "PROD-BCMTOOLS" and .name != "main is retired") | "\(.id) \(.name) [\(.enforcement)]"' \
    2>/dev/null || true)
  if [ -n "${others}" ]; then
    echo "  !! Other rulesets in ${repo} (check them in Settings > Rules > Rulesets; delete what is obsolete):"
    printf '     %s\n' "${others}"
  fi
}

repo_settings() {
  local repo="$1" checks="$2"
  say "${OWNER}/${repo}"
  gh api -X PATCH "repos/${OWNER}/${repo}" -f default_branch=DEV-BCMTOOLS \
    -F delete_branch_on_merge=false -F allow_squash_merge=true -F allow_merge_commit=true >/dev/null
  echo "  default branch: DEV-BCMTOOLS"
  gh variable set PROD_APPROVERS --repo "${OWNER}/${repo}" --body "${PROD_APPROVERS}"
  echo "  variable PROD_APPROVERS=${PROD_APPROVERS}"
  if ruleset "${repo}" "DEV-BCMTOOLS" DEV-BCMTOOLS "${DEV_APPROVALS}" "${checks}" false '["squash"]' &&
    ruleset "${repo}" "PROD-BCMTOOLS" PROD-BCMTOOLS "${PROD_APPROVALS}" \
      "$(printf '%s' "${checks}" | sed 's/]$/,"deploy-dev"]/')" true '["merge"]' &&
    lock_main "${repo}"; then
    other_rulesets "${repo}"
  else
    echo "  !! Branch rules were refused: the account needs admin on ${repo}, and a PRIVATE repo"
    echo "     needs GitHub Pro (docs/ci-cd.md, GitHub plan). Fix that and run this again."
  fi
}

secret() { # repo name hint
  local repo="$1" name="$2" hint="$3"
  printf '\n%s for %s (%s)\nPaste the value and press Enter (empty = keep the current one): ' "${name}" "${repo}" "${hint}"
  local value
  IFS= read -rs value
  echo
  if [ -n "${value}" ]; then
    printf '%s' "${value}" | gh secret set "${name}" --repo "${OWNER}/${repo}"
  else
    echo "  ${name}: kept"
  fi
}

repo_settings "${FE}" "${FE_CHECKS}"
if [ -n "${DEV_DOMAIN}" ] && [ -n "${PROD_URL}" ]; then
  gh variable set DEV_URL --repo "${OWNER}/${FE}" --body "${DEV_URL}"
  gh variable set DEV_DOMAIN --repo "${OWNER}/${FE}" --body "${DEV_DOMAIN}"
  gh variable set PROD_URL --repo "${OWNER}/${FE}" --body "${PROD_URL}"
  echo "  variables DEV_URL, DEV_DOMAIN, PROD_URL"
else
  echo "  variables DEV_URL, DEV_DOMAIN, PROD_URL: kept (give DEV_DOMAIN and PROD_URL to change them)"
fi
repo_settings "${BE}" "${BE_CHECKS}"

if [ "${SKIP_SECRETS:-}" = 1 ]; then
  say "Secrets: skipped (SKIP_SECRETS=1), the ones already set are kept"
else
  say "Secrets (typed here, stored encrypted by GitHub, never printed)"
  secret "${FE}" VERCEL_TOKEN "vercel.com > Account Settings > Tokens, scoped to the project's team"
  secret "${FE}" VERCEL_ORG_ID "orgId in .vercel/project.json after 'vercel link'"
  secret "${FE}" VERCEL_PROJECT_ID "projectId in .vercel/project.json"
  secret "${FE}" VERCEL_AUTOMATION_BYPASS_SECRET "Vercel project > Settings > Deployment Protection > Protection Bypass for Automation"
fi

say "Left for you in the GitHub web UI"
echo "  - Delete the old Azure variables (AZURE_*, ACR_NAME, *_APP_NAME, APP_URL, BACKEND_URL, DEPLOY_RUNNER) in both repos."
echo "  - Register the self-hosted runners on the servers (docs/ci-cd.md, Server setup)."
echo "Done."
