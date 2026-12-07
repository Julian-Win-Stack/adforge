#!/usr/bin/env bash
# Keeps a cloud machine on one branch: each time the branch moves on GitHub, runs
# deploy/deploy.sh for it (deploy/README.md, "Deploying by itself"). Run every 20 s by
# adforge-follow.timer as the deploying user, so a push is live about a minute later.
#   follow.sh       deploy the followed branch if it moved
#   follow.sh now   deploy it now, killing whatever is running (FORCE=1), even a commit that
#                   failed before
# deploy.sh still builds first and waits until no ad is being made, here up to
# DEPLOY_WAIT_MINUTES (default 30); if ads are still running then, the next check tries again.
# A commit whose deploy failed is left alone until the branch moves again.
# The followed branch is the first line of $FOLLOW_BRANCH_FILE; an empty file pauses it.
set -uo pipefail
repo=${FOLLOW_REPO:-/srv/adforge}
branch_file=${FOLLOW_BRANCH_FILE:-/etc/adforge-follow/branch}
state=${FOLLOW_STATE:-/var/lib/adforge-follow}
log=${FOLLOW_LOG:-/var/log/adforge-follow/follow.log}
busy_exit=75 # deploy.sh: ads were still running, nothing was restarted
# After a restart the API must answer (401 without a key) within this long.
health_url=${FOLLOW_HEALTH_URL:-http://127.0.0.1:8000/api/auth/check/}
health_seconds=${FOLLOW_HEALTH_SECONDS:-90}

mkdir -p "$state" "$(dirname "$log")"
say() { echo "$(date -u +%FT%TZ) $*" >> "$log"; }

app_answers() {
  local waited=0 code
  while true; do
    code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "$health_url")
    [[ "$code" =~ ^[234] ]] && return 0
    ((waited >= health_seconds)) && return 1
    sleep 3
    waited=$((waited + 3))
  done
}

# One deploy at a time: a check while a deploy runs leaves; "now" waits for it.
exec 9> "$state/lock"
if [[ "${1:-}" == now ]]; then flock 9; else flock -n 9 || exit 0; fi

branch=$(head -n 1 "$branch_file" 2> /dev/null | tr -d '[:space:]')
[[ -n "$branch" ]] || exit 0

want=$(git -C "$repo" ls-remote origin "refs/heads/$branch" | cut -f1)
if [[ -z "$want" ]]; then
  # Said once per branch name, not every 20 s.
  [[ "$(cat "$state/missing" 2> /dev/null)" == "$branch" ]] || say "branch $branch not found"
  echo "$branch" > "$state/missing"
  exit 0
fi
rm -f "$state/missing"

force=0
if [[ "${1:-}" == now ]]; then
  force=1
elif [[ "$want" == "$(cat "$state/deployed" 2> /dev/null)" ]] \
  || [[ "$want" == "$(cat "$state/failed" 2> /dev/null)" ]]; then
  exit 0
fi

say "deploying $branch ${want:0:7}$([[ $force == 1 ]] && echo ' now')"
out=$(mktemp)
FORCE=$force DEPLOY_WAIT_MINUTES=${DEPLOY_WAIT_MINUTES:-30} \
  "$repo/deploy/deploy.sh" "$branch" > "$out" 2>&1
code=$?
cat "$out" >> "$(dirname "$log")/deploys.log"
if [[ $code == 0 ]]; then
  git -C "$repo" rev-parse HEAD > "$state/deployed"
  rm -f "$state/failed"
  if app_answers; then
    say "live: $branch $(cut -c1-7 "$state/deployed"), app answers"
  else
    say "live: $branch $(cut -c1-7 "$state/deployed"), but THE APP DOESN'T ANSWER after ${health_seconds} s (docker compose -f deploy/compose.yml logs backend)"
  fi
elif [[ $code == "$busy_exit" ]]; then
  say "ads still working, nothing restarted; the next check tries again"
else
  echo "$want" > "$state/failed"
  say "FAILED $branch ${want:0:7} (exit $code); the next push tries again. Last lines:"
  tail -n 20 "$out" >> "$log"
fi
rm -f "$out"
