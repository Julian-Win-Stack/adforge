#!/usr/bin/env bash
# Keeps a cloud machine on one branch: each time the branch moves on GitHub, runs
# deploy/deploy.sh for it (deploy/README.md, "Deploying by itself"). Run every 20 s by
# adforge-follow.timer as the deploying user, so a push is live about a minute later.
#   follow.sh       deploy the followed branch if it moved
#   follow.sh now   deploy it now, killing whatever is running (FORCE=1), even a commit that
#                   failed before
# deploy.sh still builds first and waits until no ad is being made (unless the machine switches its
# worker side by side) and, on its quiet path, nobody has used the app for 5 minutes, here up to DEPLOY_WAIT_MINUTES (default 30); if it is in use then, the next check tries again.
# A commit whose deploy failed is left alone until the branch moves again.
# The followed branch is the first line of $FOLLOW_BRANCH_FILE; an empty file pauses it.
set -uo pipefail
repo=${FOLLOW_REPO:-/srv/adforge}
branch_file=${FOLLOW_BRANCH_FILE:-/etc/adforge-follow/branch}
state=${FOLLOW_STATE:-/var/lib/adforge-follow}
log=${FOLLOW_LOG:-/var/log/adforge-follow/follow.log}
busy_exit=75 # deploy.sh: the app was still in use, nothing was restarted
# After a restart the API must answer (401 without a key) within this long, and then, after
# the settle time, every service must still run with no restarts.
health_url=${FOLLOW_HEALTH_URL:-http://127.0.0.1:8000/api/auth/check/}
health_seconds=${FOLLOW_HEALTH_SECONDS:-90}
settle_seconds=${FOLLOW_SETTLE_SECONDS:-20}
compose=(docker compose -f "$repo/deploy/compose.yml")

mkdir -p "$state" "$(dirname "$log")"
say() { echo "$(date -u +%FT%TZ) $*" >> "$log"; }

# The door's container and how often Docker has started it again.
door() {
  # shellcheck disable=SC2046 # container ids, no spaces
  docker inspect -f '{{.Id}} {{.RestartCount}}' $("${compose[@]}" ps -q web) 2> /dev/null
}

# What is wrong with the app after a restart, or nothing. $1: the door before the deploy.
health_problem() {
  local waited=0 code running service restarted door_now
  while true; do
    code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "$health_url")
    [[ "$code" =~ ^(200|204|401)$ ]] && break
    if ((waited >= health_seconds)); then
      echo "the API doesn't answer after ${health_seconds} s (got ${code:-nothing})"
      return
    fi
    sleep 3
    waited=$((waited + 3))
  done
  sleep "$settle_seconds"
  running=$("${compose[@]}" ps --status running --services)
  for service in backend worker beat mail web; do
    grep -qx "$service" <<< "$running" || { echo "$service isn't running"; return; }
  done
  # shellcheck disable=SC2046 # container ids, no spaces
  # Not a backend the deploy told to stop ("no"), which may still be finishing its requests.
  restarted=$(docker inspect -f '{{.Name}} {{.RestartCount}} {{.HostConfig.RestartPolicy.Name}}' \
    $("${compose[@]}" ps -q backend worker beat mail) | awk '$2 > 0 && $3 != "no" { print $1 }' | xargs)
  # The door lives on through deploys, so a restart from before this one is still counted.
  door_now=$(door)
  if [[ "$door_now" != "$1" && "${door_now##* }" =~ ^[1-9] ]]; then
    restarted="${restarted:+$restarted }/adforge-web-1"
  fi
  [[ -z "$restarted" ]] || echo "restarted since the deploy: $restarted"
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
door_before=$(door)
FORCE=$force DEPLOY_WAIT_MINUTES=${DEPLOY_WAIT_MINUTES:-30} \
  "$repo/deploy/deploy.sh" "$branch" > "$out" 2>&1
code=$?
deploys_log="$(dirname "$log")/deploys.log"
cat "$out" >> "$deploys_log"
# deploy.sh's output for the last deploys only.
tail -n 5000 "$deploys_log" > "$deploys_log.new" && mv "$deploys_log.new" "$deploys_log"
if [[ $code == 0 ]]; then
  git -C "$repo" rev-parse HEAD > "$state/deployed"
  rm -f "$state/failed"
  problem=$(health_problem "$door_before")
  if [[ -z "$problem" ]]; then
    say "live: $branch $(cut -c1-7 "$state/deployed"), app answers"
  else
    say "live: $branch $(cut -c1-7 "$state/deployed"), but NOT HEALTHY: $problem (docker compose -f deploy/compose.yml logs)"
  fi
elif [[ $code == "$busy_exit" ]]; then
  say "$(tail -n 1 "$out") The next check tries again."
else
  echo "$want" > "$state/failed"
  say "FAILED $branch ${want:0:7} (exit $code); the next push tries again. Last lines:"
  tail -n 20 "$out" >> "$log"
fi
rm -f "$out"
