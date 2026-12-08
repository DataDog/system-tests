#!/usr/bin/env bash
# Delete stale branches of a GitHub repository.
#
# Usage: delete_stale_branches.sh <closed-pr|no-pr> [--dry-run]
#
#   closed-pr: branches whose PRs are all closed or merged, and whose head is still the head of
#              the last of those PRs (so the branch can be restored from the PR page).
#   no-pr:     branches not covered by a PR (no PR at all, or new commits pushed after the last
#              PR was closed), without any commit for more than a year.
#
# Branches with an open PR, and the default branch, are never deleted.
# Requires GH_TOKEN (contents: write, pull-requests: read) and GITHUB_REPOSITORY (owner/name).

set -euo pipefail

MODE="${1:?usage: $0 <closed-pr|no-pr> [--dry-run]}"
DRY_RUN="${2:-}"
MAX_AGE_DAYS=365

OWNER="${GITHUB_REPOSITORY%/*}"
NAME="${GITHUB_REPOSITORY#*/}"

# shellcheck disable=SC2016  # GraphQL variables, not shell ones
QUERY='
query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef { name }
    refs(refPrefix: "refs/heads/", first: 100, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        id
        name
        target { oid ... on Commit { committedDate } }
        open: associatedPullRequests(states: OPEN) { totalCount }
        closed: associatedPullRequests(states: [CLOSED, MERGED], first: 1, orderBy: {field: UPDATED_AT, direction: DESC}) {
          nodes { number headRefOid }
        }
      }
    }
  }
}'

case "$MODE" in
  closed-pr)
    FILTER='.closed.nodes[0].headRefOid == .target.oid'
    ;;
  no-pr)
    # shellcheck disable=SC2016  # jq variable, not a shell one
    FILTER='.closed.nodes[0].headRefOid != .target.oid
      and (.target.committedDate | fromdateiso8601) < (now - $max_age_days * 86400)'
    ;;
  *)
    echo "Unknown mode: $MODE" >&2
    exit 1
    ;;
esac

# One JSON line per branch to delete: {id, name, sha, date, pr}
candidates=$(
  gh api graphql --paginate -F owner="$OWNER" -F name="$NAME" -f query="$QUERY" \
    | jq -c --argjson max_age_days "$MAX_AGE_DAYS" "
      .data.repository.defaultBranchRef.name as \$default
      | .data.repository.refs.nodes[]
      | select(.name != \$default and .open.totalCount == 0)
      | select($FILTER)
      | {id, name, sha: .target.oid, date: .target.committedDate, pr: .closed.nodes[0].number}"
)

{
  echo "### Branches deleted (\`$MODE\`${DRY_RUN:+, dry run})"
  echo
  echo "| Branch | Head SHA | Last commit | Last PR |"
  echo "|---|---|---|---|"
} >> "${GITHUB_STEP_SUMMARY:-/dev/stdout}"

count=0
while IFS= read -r branch; do
  [[ -z "$branch" ]] && continue
  name=$(jq -r .name <<< "$branch")
  sha=$(jq -r .sha <<< "$branch")
  date=$(jq -r .date <<< "$branch")
  pr=$(jq -r '.pr // empty' <<< "$branch")

  echo "Deleting $name ($sha, last commit $date${pr:+, PR #$pr})"
  if [[ "$DRY_RUN" != "--dry-run" ]]; then
    # shellcheck disable=SC2016  # GraphQL variables, not shell ones
    gh api graphql -F id="$(jq -r .id <<< "$branch")" \
      -f query='mutation($id: ID!) { deleteRef(input: {refId: $id}) { clientMutationId } }' > /dev/null
  fi

  echo "| \`$name\` | \`$sha\` | $date | ${pr:+#$pr} |" >> "${GITHUB_STEP_SUMMARY:-/dev/stdout}"
  count=$((count + 1))
done <<< "$candidates"

echo "$count branch(es) deleted${DRY_RUN:+ (dry run)}"
