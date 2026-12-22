#!/usr/bin/env bash
# Reconcile generated metadata only; never write the default branch.
set -euo pipefail
BOT_BRANCH=automation/context-snapshot
BOT_REF=refs/heads/$BOT_BRANCH
BASE_REF=refs/heads/${BASE_BRANCH:?Missing default branch}
SNAPSHOT=(docs/AUTO_CONTEXT.json docs/AUTO_CONTEXT.md)
block() { printf '%s\n' "$1" >&2; exit 1; }
git check-ref-format "$BASE_REF"
[ "$BASE_REF" != "$BOT_REF" ] || block BLOCKED_INVALID_DEFAULT_BRANCH
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git fetch origin "$BASE_REF" || block BLOCKED_BASE_FETCH
BASE_SHA=$(git rev-parse FETCH_HEAD)
REMOTE_BOT=$(git ls-remote --heads origin "$BOT_REF") || block BLOCKED_BOT_LOOKUP
BOT_SHA=${REMOTE_BOT%%$'\t'*}
check_refs() {
  local base_now bot_now
  base_now=$(git ls-remote --exit-code origin "$BASE_REF") || block BLOCKED_BASE_LOOKUP
  [ "${base_now%%$'\t'*}" = "$BASE_SHA" ] || block BLOCKED_BASE_CHANGED
  bot_now=$(git ls-remote --heads origin "$BOT_REF") || block BLOCKED_BOT_LOOKUP
  [ "${bot_now%%$'\t'*}" = "$1" ] || block BLOCKED_BOT_BRANCH_CHANGED
}
if [ -n "$BOT_SHA" ]; then
  git fetch origin "$BOT_REF" || block BLOCKED_BOT_FETCH
  [ "$(git rev-parse FETCH_HEAD)" = "$BOT_SHA" ] || block BLOCKED_BOT_BRANCH_CHANGED
  git switch --detach "$BOT_SHA"
  git merge --no-edit "$BASE_SHA" || block BLOCKED_BRANCH_CONFLICT
else
  git switch --detach "$BASE_SHA"
fi
assert_metadata_only() {
  git diff --quiet "$BASE_SHA" "$@" -- . \
    ':(exclude)docs/AUTO_CONTEXT.json' ':(exclude)docs/AUTO_CONTEXT.md' || block BLOCKED_NON_METADATA_CHANGE
}
assert_metadata_only HEAD
# Prevent even allowed output paths from redirecting writes into other files.
[ ! -L docs ] || block BLOCKED_SNAPSHOT_PATH
for path in "${SNAPSHOT[@]}"; do
  [ -f "$path" ] && [ ! -L "$path" ] || block BLOCKED_SNAPSHOT_PATH
  entry=$(git ls-files --stage -- "$path")
  [ "${entry%% *}" = 100644 ] || block BLOCKED_SNAPSHOT_PATH
done
python3 scripts/sync_context.py --write || block BLOCKED_SNAPSHOT_GENERATE
python3 scripts/sync_context.py --check || block BLOCKED_SNAPSHOT_CHECK
assert_metadata_only
git add -- "${SNAPSHOT[@]}"
assert_metadata_only --cached
REPOSITORY=${GITHUB_REPOSITORY:?Missing repository}
OWNER=${REPOSITORY%%/*}
lookup_pr() {
  OPEN_PRS=$(gh api --method GET "repos/${REPOSITORY}/pulls" \
    -f state=open -f "head=${OWNER}:${BOT_BRANCH}" -f "base=${BASE_BRANCH}" \
    --jq '.[].number') || block BLOCKED_PR_LOOKUP
  [[ "$OPEN_PRS" != *$'\n'* ]] || block BLOCKED_AMBIGUOUS_PR
}
if git diff --cached --quiet "$BASE_SHA" -- "${SNAPSHOT[@]}"; then
  check_refs "$BOT_SHA"
  if [ -n "$BOT_SHA" ]; then
    lookup_pr
    check_refs "$BOT_SHA"
    [ -z "$OPEN_PRS" ] || block BLOCKED_STALE_PR
  fi
  echo 'NO_OP: generated snapshot equals default branch; remote branch preserved'
  exit 0
fi
if ! git diff --cached --quiet; then
  git commit -m "chore(context): refresh observed upstream commits"
fi
HEAD_SHA=$(git rev-parse HEAD)
lookup_pr # fail before pushing on lookup denial
check_refs "$BOT_SHA"
if [ "$HEAD_SHA" != "$BOT_SHA" ]; then
  git push origin "HEAD:$BOT_REF" || block BLOCKED_BOT_PUSH
fi
# Plain push cannot make cross-ref comparisons atomic; verify actual refs afterward.
check_refs "$HEAD_SHA"
lookup_pr # PR may have opened/closed while syncing
check_refs "$HEAD_SHA"
if [ -n "$OPEN_PRS" ]; then
  echo 'PR_EXISTS: existing snapshot PR preserved'
  exit 0
fi
if CREATE_RESULT=$(gh pr create --repo "$REPOSITORY" --head "$BOT_BRANCH" --base "$BASE_BRANCH" \
  --title "chore(context): observed upstream changes" \
  --body "Automated GitHub metadata only. Review source deltas before updating narrative, product scope, Donor/Golden or code. Do not mistake SHA change for CI/device verification." 2>&1); then
  check_refs "$HEAD_SHA"
  printf '%s\n' "$CREATE_RESULT"
else
  # A concurrent creator or ambiguous network outcome may already have opened it.
  check_refs "$HEAD_SHA"
  lookup_pr
  check_refs "$HEAD_SHA"
  if [ -n "$OPEN_PRS" ]; then echo 'PR_EXISTS: observed after create error'; exit 0; fi
  case "$CREATE_RESULT" in
    *"GitHub Actions is not permitted to create or approve pull requests"*)
      block 'BLOCKED_PR_PERMISSION: bot branch preserved; no permission settings changed' ;;
    *) block 'BLOCKED_PR_CREATE: bot branch preserved' ;;
  esac
fi
