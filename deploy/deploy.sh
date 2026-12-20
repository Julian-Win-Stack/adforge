#!/usr/bin/env bash
# Puts new code on the cloud machine and starts it: deploy/deploy.sh [branch-or-commit]
# With no argument it builds what is checked out now, local changes included (a test's
# local-only patch, say). Run from anywhere on the machine.
#
# Restarting the worker marks every running step dead (agents/tasks.py,
# carry_on_after_the_worker_starts), so the order is: build the new images while the old
# ones keep running, wait until no ad is being made, save the database, then restart. The
# gap between the last check and the restart is only the save, never a build.
#   DEPLOY_WAIT_MINUTES  how long to wait for running ads before giving up (default 60; it
#                        then exits 75 and restarts nothing)
#   FORCE=1              restart without waiting, killing whatever is running
# Exits 75 ("try again later", for deploy/follow.sh) when ads were still running at the end of
# the wait or another deploy is running, and 76 when the backend couldn't say what runs.
# Each deploy saves the database to ~/deploy-backups/before-deploy-<UTC time>.sql.gz and
# keeps the last 5 (the deploying user can't write /srv; nightly saves are in backup.sh).
# Once the new app runs, it removes the old app copies and trims Docker's build files to
# 10 GB, so deploys don't fill the disk (Dec 15 2026: 22 GB of them broke a deploy).
set -euo pipefail
cd "$(dirname "$0")/.."
compose=(docker compose -f deploy/compose.yml)
check_every=30
wait_minutes=${DEPLOY_WAIT_MINUTES:-60}
backups="$HOME/deploy-backups"

busy() {
  # Producers and steps seen in the last five minutes. A dead one stays marked running
  # forever, so only recent heartbeats count. --no-imports stops the shell printing its
  # auto-import count first, and only the last line is kept, so the count is what's read.
  "${compose[@]}" exec -T backend python manage.py shell --no-imports -c "
from datetime import timedelta
from django.utils import timezone
from chat.models import Session
from jobs.models import SceneStep
alive = timezone.now() - timedelta(minutes=5)
producers = Session.objects.filter(producer_running=True, producer_seen_at__gt=alive).count()
steps = SceneStep.objects.filter(status=SceneStep.Status.RUNNING, seen_at__gt=alive).count()
print(producers + steps, f'{producers} producers and {steps} steps are working')
" | tail -n 1
}

wait_until_idle() {
  local waited=0 count said asked
  while true; do
    read -r count said < <(busy) || true
    asked=1
    if [[ ! "${count:-}" =~ ^[0-9]+$ ]]; then
      count=1 said="couldn't ask the backend what is running" asked=0
    fi
    echo "$said"
    [[ "$count" == 0 ]] && return 0
    if ((waited >= wait_minutes * 60)); then
      if [[ $asked == 0 ]]; then
        # Not "busy": waiting on a broken backend would hold back the fix for it.
        echo "Still couldn't ask the backend what is running after ${wait_minutes} minutes; nothing was restarted. FORCE=1 deploys anyway." >&2
        exit 76
      fi
      echo "Still busy after ${wait_minutes} minutes; nothing was restarted. Try again later, or FORCE=1 to kill them." >&2
      exit 75
    fi
    sleep "$check_every"
    waited=$((waited + check_every))
  done
}

save_database() {
  mkdir -p "$backups"
  local file
  file="$backups/before-deploy-$(date -u +%Y%m%d-%H%M%S).sql.gz"
  if ! "${compose[@]}" exec -T db pg_dump -U adforge adforge | gzip > "$file"; then
    rm -f "$file"
    echo "Couldn't save the database; nothing was restarted." >&2
    exit 1
  fi
  echo "Saved the database to $file"
  # shellcheck disable=SC2012 # our own file names, no odd characters
  ls -1t "$backups"/before-deploy-*.sql.gz | tail -n +6 | xargs -r rm --
}

check_migrations() {
  # On the new image, before anything stops: a model change with no migration, or two
  # same-numbered migrations from two branches, would break the restarted app.
  if ! "${compose[@]}" run --rm --no-deps -T backend python manage.py makemigrations --check --dry-run; then
    echo "The new code's database changes are missing or clash (makemigrations --check above); nothing was restarted." >&2
    exit 1
  fi
}

clean_up() {
  # After the restart, so a failure here never fails a deploy that already went live: the
  # next deploy tries again. Each build leaves the previous app copy nameless ("dangling");
  # images a container still uses are never removed.
  if ! docker image prune -f; then
    echo "Couldn't remove old app copies; the deploy itself went fine." >&2
  fi
  # A size cap, not an age filter: one evening of deploys made 21 GB, all under 48 hours old.
  # Oldest build files go first. Docker before 28 calls the cap --keep-storage.
  if ! docker builder prune -f --max-used-space 10GB \
    && ! docker builder prune -f --keep-storage 10GB; then
    echo "Couldn't trim the build files; the deploy itself went fine." >&2
  fi
}

# One deploy at a time, whoever starts it (deploy/follow.sh or a person, as any user): the
# lock is on the repo's .git folder, which every deploying user can open.
exec 9< "$(git rev-parse --git-dir)"
if ! flock -n 9; then
  echo "another deploy is running; nothing was done. Try again when it ends." >&2
  exit 75
fi

if [[ $# -gt 0 ]]; then
  git fetch origin "$1"
  git checkout --detach FETCH_HEAD
fi

# Which code the containers run, kept on each finished video (spec #1974; deploy/compose.yml
# passes both on): the full commit, and the branch it came from. A commit given by its sha
# counts as main when origin's main holds it, else no branch is named; with no argument, the
# branch checked out, or none when detached.
GIT_COMMIT=$(git rev-parse HEAD)
GIT_BRANCH=""
if [[ $# -gt 0 ]]; then
  if [[ ! "$1" =~ ^[0-9a-fA-F]{7,40}$ ]]; then
    GIT_BRANCH=$1
  elif git fetch -q origin main 2>/dev/null && git merge-base --is-ancestor HEAD FETCH_HEAD; then
    GIT_BRANCH=main
  fi
else
  GIT_BRANCH=$(git symbolic-ref -q --short HEAD || true)
fi
export GIT_COMMIT GIT_BRANCH
echo "Building $GIT_COMMIT${GIT_BRANCH:+ from $GIT_BRANCH}"

"${compose[@]}" build
check_migrations

# A failed ps stops here (set -e), rather than skipping the wait and the save.
running=$("${compose[@]}" ps --status running --services)
if grep -qx backend <<< "$running" && [[ "${FORCE:-0}" != 1 ]]; then
  wait_until_idle
fi
if grep -qx db <<< "$running"; then
  save_database
fi

"${compose[@]}" up -d --remove-orphans
"${compose[@]}" ps
clean_up
echo "Running $(git rev-parse --short HEAD) $(git status --short | grep -q . && echo '(with local changes)')"
