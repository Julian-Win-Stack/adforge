#!/usr/bin/env bash
# Puts new code on the cloud machine and starts it: deploy/deploy.sh [branch-or-commit]
# With no argument it builds what is checked out now, local changes included (a test's
# local-only patch, say). Run from anywhere on the machine.
#
# Restarting the worker marks every running step dead (agents/tasks.py,
# carry_on_after_the_worker_starts), so the order is: build the new images while the old
# ones keep running, wait until no ad is being made and nobody has touched the app for 5
# minutes (backend/activity/touches.py), save the database (minutes, on the live machine),
# check both again, then restart. Someone back during the save means waiting and saving again.
#   DEPLOY_WAIT_MINUTES  how long to wait for ads and people before giving up (default 60; it
#                        then exits 75 and restarts nothing)
#   FORCE=1              restart without waiting, killing whatever is running, whoever is there
# Exits 75 ("try again later", for deploy/follow.sh) when the app was still in use at the end of
# the wait or another deploy is running, and 76 when the backend couldn't say what runs
# or who is there.
# The door (Caddy) isn't restarted by a new page, website or deploy/Caddyfile: the page goes into
# a folder it serves (deploy/publish-page.sh), the rules are checked before the wait and reloaded.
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
waited=0 # seconds, over the whole deploy
file=""  # this deploy's save of the database

busy() {
  # Producers and steps seen in the last five minutes. A dead one stays marked running
  # forever, so only recent heartbeats count. --no-imports stops the shell printing its
  # auto-import count first, and only the last line is kept, so the count is what's read.
  "${compose[@]}" exec -T backend python manage.py shell --no-imports -c "
from datetime import timedelta
from django.utils import timezone
from activity import touches
from chat.models import Session
from jobs.models import SceneStep
# While this deploy waits, AdForge starts no ad by itself. The backend asked is the one from
# before the deploy, which may not know this yet.
getattr(touches, 'deploy_asks', lambda: None)()
alive = timezone.now() - timedelta(minutes=5)
producers = Session.objects.filter(producer_running=True, producer_seen_at__gt=alive).count()
steps = SceneStep.objects.filter(status=SceneStep.Status.RUNNING, seen_at__gt=alive).count()
people, who = touches.lately()
print(producers + steps + people, f'{producers} producers and {steps} steps are working; {who}')
" | tail -n 1
}

# Says what runs and who is there; true when nothing and nobody. Sets said and asked.
idle() {
  local count
  read -r count said < <(busy) || true
  asked=1
  if [[ ! "${count:-}" =~ ^[0-9]+$ ]]; then
    count=1 said="couldn't ask the backend what is running" asked=0
  fi
  echo "$said"
  [[ "$count" == 0 ]]
}

# One more check_every of waiting, or gives up once the wait is over.
wait_more() {
  if ((waited >= wait_minutes * 60)); then
    # A save made for a restart that never came is no use, and would push out a real one.
    [[ -z "$file" ]] || rm -f "$file"
    if [[ $asked == 0 ]]; then
      # Not "busy": waiting on a broken backend would hold back the fix for it.
      echo "Still couldn't ask the backend what is running after ${wait_minutes} minutes; nothing was restarted. FORCE=1 deploys anyway." >&2
      exit 76
    fi
    echo "Still in use after ${wait_minutes} minutes: ${said}; nothing was restarted. Try again later, or FORCE=1 to restart anyway." >&2
    exit 75
  fi
  sleep "$check_every"
  waited=$((waited + check_every))
}

wait_until_idle() {
  until idle; do wait_more; done
}

save_database() {
  mkdir -p "$backups"
  # A second save in one deploy takes the place of its first, so older deploys' saves stay.
  [[ -z "$file" ]] || rm -f "$file"
  file="$backups/before-deploy-$(date -u +%Y%m%d-%H%M%S).sql.gz"
  if ! "${compose[@]}" exec -T db pg_dump -U adforge --exclude-table-data=activity_screenpart adforge | gzip > "$file"; then
    rm -f "$file"
    echo "Couldn't save the database; nothing was restarted." >&2
    exit 1
  fi
  echo "Saved the database to $file"
}

check_migrations() {
  # On the new image, before anything stops: a model change with no migration, or two
  # same-numbered migrations from two branches, would break the restarted app.
  if ! "${compose[@]}" run --rm --no-deps -T backend python manage.py makemigrations --check --dry-run; then
    echo "The new code's database changes are missing or clash (makemigrations --check above); nothing was restarted." >&2
    exit 1
  fi
}

# Whether this code publishes its page into a folder. Going back to an older commit, or a branch
# off one, runs this script on a compose file without the page service.
has_page() { [[ -f deploy/publish-page.sh ]]; }

check_door_rules() {
  if ! "${compose[@]}" run --rm --no-deps -T page check; then
    echo "Caddy refuses the new rules in deploy/Caddyfile (its reason is above); nothing was restarted and the old rules stay." >&2
    exit 1
  fi
}

# Has the running door take the rules the page container just put in place. Always asked: the
# same rules again change nothing, and a deploy cut off before this is made good by the next.
reload_door() {
  local try lock="$backups/.doors-lock"
  # The lock is bound as a file, so a running door never sees one put in its place (sed -i, mv,
  # some editors), only one changed in place.
  mkdir -p "$backups"
  if "${compose[@]}" exec -T web cat /etc/caddy/gate.caddy > "$lock" \
    && [[ -r deploy/gate.caddy ]] && ! cmp -s deploy/gate.caddy "$lock"; then
    echo "deploy/gate.caddy was replaced and the door still has the old one: restarting the door"
    "${compose[@]}" restart web
  fi
  rm -f "$lock"
  for try in {1..10}; do
    # A door that `up` just started may need a moment to listen.
    ((try == 1)) || sleep 1
    if "${compose[@]}" exec -T web caddy reload --config /etc/caddy/Caddyfile; then return; fi
  done
  echo "The new version runs, but the door didn't take the new rules in deploy/Caddyfile and still serves by the old ones (Caddy's reason is above)." >&2
  exit 1
}

clean_up() {
  # After the restart, so a failure here never fails a deploy that already went live: the
  # next deploy tries again. Each build leaves the previous app copy nameless ("dangling");
  # images a container still uses are never removed. The same goes for the old saves.
  # shellcheck disable=SC2012 # our own file names, no odd characters
  if [[ -n "$file" ]] && ! ls -1t "$backups"/before-deploy-*.sql.gz | tail -n +6 | xargs -r rm --; then
    echo "Couldn't remove old database saves; the deploy itself went fine." >&2
  fi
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
if has_page; then check_door_rules; fi

# A failed ps stops here (set -e), rather than skipping the wait and the save.
running=$("${compose[@]}" ps --status running --services)
waits=0
if grep -qx backend <<< "$running" && [[ "${FORCE:-0}" != 1 ]]; then waits=1; fi
while true; do
  [[ $waits == 0 ]] || wait_until_idle
  if ! grep -qx db <<< "$running"; then break; fi
  save_database
  # A shop picked its ad during a two-minute save once, and the restart cut it off.
  if [[ $waits == 0 ]] || idle; then break; fi
  wait_more
done

# Also publishes the page, after the backend (the page service in deploy/compose.yml). The door
# itself keeps running unless its own definition changed.
"${compose[@]}" up -d --remove-orphans
if has_page; then reload_door; fi
"${compose[@]}" ps
clean_up
echo "Running $(git rev-parse --short HEAD) $(git status --short | grep -q . && echo '(with local changes)')"
