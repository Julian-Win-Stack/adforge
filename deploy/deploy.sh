#!/usr/bin/env bash
# Puts new code on the cloud machine and starts it: deploy/deploy.sh [branch-or-commit]
# With no argument it builds what is checked out now, local changes included (a test's
# local-only patch, say). Run from anywhere on the machine.
#
# It takes one of two paths, and prints which and why:
#   quiet         stop the old version, then start the new one. Always, unless the machine's
#                 deploy/.env says DEPLOY_SIDE_BY_SIDE=app and nothing in why_quiet() below holds
#   side by side  start the new backend beside the old one and move the visitors over. With
#                 DEPLOY_SIDE_BY_SIDE=app,worker the worker too
#
# A worker that starts alone takes every running step for dead (agents/tasks.py,
# carry_on_after_the_worker_starts), so a deploy that restarts it waits until no ad is being
# made. Every deploy builds the new images while the old ones keep running, waits, saves the
# database (minutes, on the live machine) and checks again before it switches. What it waits for:
#   quiet             ads, and until nobody has touched the app for 5 minutes
#                     (backend/activity/touches.py)
#   app               ads
#   app,worker        neither
#   all               a backend or worker still finishing since the last deploy
# On the quiet path the backend is away only between two steps, and a request waits at the door
# meanwhile (up to 90 s, deploy/Caddyfile):
#   1. stop the worker, beat and mail, while the old backend still answers. Tasks it queues wait
#   2. have the door hold every request, stop the backend, apply the database changes, start the
#      new backend, and let the requests through once it answers
#   3. publish the page and start the worker, beat and mail
# A database change that fails starts the old containers again, the backend first.
# Side by side:
#   1. apply the database changes, while the old backend serves
#   2. start the new backend. One that doesn't answer within 120 s is removed: the old one keeps
#      serving, nothing else was touched, and the deploy fails
#   3. restart the worker, beat and mail, so no old worker ever takes a task the new code queued.
#      With app,worker a new worker starts beside the old one, taking no tasks (starting takes it
#      a minute). Once it answers, the old one stops taking tasks and the new one is told to take
#      them, so a task waits a few seconds at most. Only then is the old one told to stop: it
#      finishes its tasks, for up to 30 minutes. A new one that doesn't answer within 5 minutes
#      is removed, and the old one never stopped taking tasks. One that answers but doesn't take
#      them is removed too, and the old one takes them again. Either way the deploy fails, with
#      the visitors and ads on the old version
#   4. point the door at the new backend, then tell the old one to stop: it finishes the requests
#      it has, for up to 30 minutes. The deploy doesn't wait for it; the next one does
#   5. publish the page, which so never talks to an old backend
#   DEPLOY_WAIT_MINUTES  how long to wait for all that before giving up (default 60; it
#                        then exits 75 and restarts nothing)
#   FORCE=1              restart without waiting, killing whatever is running, whoever is there.
#                        It doesn't change the path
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
path=quiet
current=""   # the backend container that serves now
current_worker="" # the worker container that takes the tasks now
workers=0         # 1: the worker switches side by side too
# How far a side-by-side switch is: backend (the new backend, then the new worker, start beside
# the old ones), tasks (the old worker may have stopped taking them), worker (the new one takes
# them), door; empty once it is over.
switching=""
# The old containers the quiet path stopped, while they can still be started again.
stopped_backend=""
stopped_others=""
door_shut=""    # 1 while the quiet path has the door send requests nowhere, so they wait there
starting_new="" # 1 while the quiet path starts the new version, until all of it runs
unanswered=""   # 1 when the quiet path's new backend didn't answer in time
new_backend_seconds=${NEW_BACKEND_SECONDS:-120}
# Nobody waits meanwhile: the old worker goes on. A worker of 80 processes took 61 s to answer
# (Dec 25 2026).
new_worker_seconds=${NEW_WORKER_SECONDS:-300}
old_worker_seconds=${OLD_WORKER_SECONDS:-1800}

busy() {
  # Producers and steps seen in the last five minutes. A dead one stays marked running
  # forever, so only recent heartbeats count. --no-imports stops the shell printing its
  # auto-import count first, and only the last line is kept, so the count is what's read.
  local people="people, who = touches.lately()"
  [[ $path == quiet ]] || people="people, who = 0, 'nobody using the app is waited for'"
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
$people
print(producers + steps + people, f'{producers} producers and {steps} steps are working; {who}')
" | tail -n 1
}

# Says what runs and who is there; true when nothing and nobody. Sets said and asked.
idle() {
  local count service copy
  if [[ $workers == 1 ]]; then
    count=0 said="neither ads nor people are waited for"
  else
    read -r count said < <(busy) || true
  fi
  asked=1
  if [[ ! "${count:-}" =~ ^[0-9]+$ ]]; then
    count=1 said="couldn't ask the backend what is running" asked=0
  fi
  for service in backend worker; do
    for copy in $(copies_of "$service" | awk '$2 == "true" && $3 == "no" { print $1 }'); do
      # Told again, in case it never heard (a deploy cut off there, a restart by hand). A second
      # TERM cuts nothing.
      docker kill --signal TERM "$copy" > /dev/null 2>&1 || true
      count=$((count > 0 ? count : 1))
      said="the $service from before the last deploy is still finishing its $([[ $service == backend ]] && echo requests || echo tasks)"
    done
  done
  echo "$said"
  [[ "$count" == 0 ]]
}

# The containers of service $1 (backend or worker), one a line: id, running or not, restart policy, name. The policy is
# "no" only on one a deploy told to stop (retire).
copies_of() {
  local ids
  ids=$(docker ps -aq --no-trunc --filter label=com.docker.compose.project=adforge \
    --filter label=com.docker.compose.service="$1" \
    --filter label=com.docker.compose.oneoff=False)
  # One that is removed in between makes inspect fail, and prints the others.
  # shellcheck disable=SC2086 # container ids, no spaces
  [[ -z "$ids" ]] || docker inspect \
    -f '{{.Id}} {{.State.Running}} {{.HostConfig.RestartPolicy.Name}} {{.Name}}' $ids 2> /dev/null || true
}
name_of() { docker inspect -f '{{.Name}}' "$1" | tr -d /; }
# The one container of service $1 not told to stop. Two (a deploy cut off halfway) is as unclear
# as none: nothing.
serving_copy() {
  local id
  id=$(copies_of "$1" | awk '$2 == "true" && $3 != "no" { print $1 }')
  [[ "$id" == *$'\n'* ]] || echo "$id"
}
# The container a side-by-side deploy started for service $1 beside $2: id and name.
new_copy() { copies_of "$1" | awk -v old="$2" '$1 != old && $3 != "no" { print $1, substr($4, 2) }'; }

# Stopped copies would be started again by compose, and with FORCE=1 one still finishing goes too.
remove_old_copies() {
  local id
  for id in $({ copies_of backend; copies_of worker; } \
    | awk -v all="${FORCE:-0}" '$2 != "true" || ($3 == "no" && all == 1) { print $1 }'); do
    docker rm -f "$id" > /dev/null
  done
}

# Whether deploy/.env has the named word in DEPLOY_SIDE_BY_SIDE (words split by commas).
side_by_side_has() {
  local value
  value=$(sed -n 's/^DEPLOY_SIDE_BY_SIDE=//p' deploy/.env 2> /dev/null | tail -n 1 | sed 's/#.*//' | tr -d "\"' \t\r") || true
  [[ ",$value," == *",$1,"* ]]
}

# The services a side-by-side deploy leaves alone (the door, Postgres, Redis) whose definition or
# image is not what their container runs. Only the quiet path's `up` applies those.
changed_services() {
  local wanted service want id have image name
  if ! wanted=$("${compose[@]}" config --hash '*'); then
    echo "deploy/compose.yml can't be read"
    return
  fi
  for service in $({ awk '{ print $1 }' <<< "$wanted"
    docker ps --filter label=com.docker.compose.project=adforge \
      --filter label=com.docker.compose.oneoff=False \
      --format '{{.Label "com.docker.compose.service"}}'; } | sort -u); do
    case $service in backend | worker | beat | mail | migrate | page) continue ;; esac
    want=$(awk -v service="$service" '$1 == service { print $2 }' <<< "$wanted")
    id=$("${compose[@]}" ps -q "$service" 2> /dev/null) || id=""
    if [[ -z "$want" || -z "$id" ]]; then
      echo "$service is new, gone or not running"
      continue
    fi
    read -r have image name < <(docker inspect \
      -f '{{index .Config.Labels "com.docker.compose.config-hash"}} {{.Image}} {{.Config.Image}}' "$id")
    if [[ "$have" != "$want" ]]; then
      echo "$service has another definition in deploy/compose.yml or deploy/.env"
    elif [[ "$image" != "$(docker image inspect -f '{{.Id}}' "$name" 2> /dev/null)" ]]; then
      echo "$service has another image"
    fi
  done
}

# Every reason this deploy can't be side by side, one a line; nothing when it can.
why_quiet() {
  local copy running_commit lines code=0
  if ! side_by_side_has app; then
    echo "DEPLOY_SIDE_BY_SIDE in deploy/.env doesn't include app"
    return
  fi
  if [[ -z "$current" ]]; then
    echo "can't tell which backend serves now"
    return
  fi
  if side_by_side_has worker && [[ -z "$current_worker" ]]; then
    echo "can't tell which worker takes the tasks now"
    return
  fi
  # A jammed one can't be told to stop taking tasks, and the quiet path replaces it.
  if side_by_side_has worker && ! worker_answers "$current_worker" && ! worker_answers "$current_worker"; then
    echo "the worker doesn't answer"
  fi
  # The worker is newer than the backend after a deploy that failed between the two.
  for copy in "$current" $(! side_by_side_has worker || echo "$current_worker"); do
    running_commit=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$copy" | sed -n 's/^GIT_COMMIT=//p')
    if [[ -z "$running_commit" ]]; then
      echo "can't tell which commit runs now"
    elif ! lines=$(deploy/quiet-lines.sh "$running_commit" "$GIT_COMMIT" 2> /dev/null); then
      echo "can't tell what deploy/quiet-deploys.txt says about the commits since ${running_commit:0:7}"
    elif [[ -n "$lines" ]]; then
      awk '{ print "deploy/quiet-deploys.txt: " $0 }' <<< "$lines"
    fi
  done | sort -u
  # Its stderr holds only what every manage.py command prints as it starts.
  lines=$("${compose[@]}" run --rm --no-deps -T backend python manage.py check_database_changes 2> /dev/null) || code=$?
  if ((code != 0)); then echo "${lines:-the database changes could not be checked}"; fi
  changed_services
  if door_has_an_old_lock; then
    echo "deploy/gate.caddy was replaced, which restarts the door"
  fi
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

# The lock is bound as a file, so a running door never sees one put in its place (sed -i, mv,
# some editors), only one changed in place.
door_has_an_old_lock() {
  local lock="$backups/.doors-lock" old=1
  mkdir -p "$backups"
  if "${compose[@]}" exec -T web cat /etc/caddy/gate.caddy > "$lock" \
    && [[ -r deploy/gate.caddy ]] && ! cmp -s deploy/gate.caddy "$lock"; then old=0; fi
  rm -f "$lock"
  return $old
}

# Has the running door take the rules the page container just put in place. Always asked: the
# same rules again change nothing, and a deploy cut off before this is made good by the next.
reload_door() {
  local try
  if door_has_an_old_lock; then
    echo "deploy/gate.caddy was replaced and the door still has the old one: restarting the door"
    "${compose[@]}" restart web
  fi
  for try in {1..10}; do
    # A door that `up` just started may need a moment to listen.
    ((try == 1)) || sleep 1
    if "${compose[@]}" exec -T web caddy reload --config /etc/caddy/Caddyfile; then return; fi
  done
  echo "The new version runs, but the door didn't take the new rules in deploy/Caddyfile and still serves by the old ones (Caddy's reason is above)." >&2
  exit 1
}

# A change waits at most 3 s for a table someone is using: waiting longer would hold up every
# request behind it. Then it lets go and tries again.
apply_database_changes() {
  local try out
  for try in {1..10}; do
    if out=$("${compose[@]}" run --rm --no-deps -T -e PGOPTIONS="-c lock_timeout=3s" migrate 2>&1); then
      grep -E '^  (Applying|No migrations)' <<< "$out" || true
      return
    fi
    if ! grep -q "lock timeout" <<< "$out"; then break; fi
    if ((try == 10)); then
      rm -f "$file"
      echo "A table a database change needs stays in use; nothing was restarted. Try again later." >&2
      exit 75
    fi
    echo "A table the database change needs is in use; trying again ($try)"
    sleep 5
  done
  tail -n 20 <<< "$out" >&2
  echo "A database change failed (above); the new version was not started. The database may hold part of the changes; it was saved before them${file:+ to $file}." >&2
  exit 1
}

# Asks the backend named $1 the way the door will, for something it reads from the database.
answers() {
  "${compose[@]}" exec -T web wget -q -T 5 -O /dev/null --header "Host: 127.0.0.1" \
    "http://$1:8000/api/auth/terms/" 2> /dev/null
}

# Which backend the door asks from now on (deploy/Caddyfile). Written beside and moved, so no
# request reads half a name.
point_the_door_at() {
  # shellcheck disable=SC2016 # expands in the container
  "${compose[@]}" exec -T web sh -c \
    'echo "$1" > /etc/caddy/backend.new && mv /etc/caddy/backend.new /etc/caddy/backend' _ "$1"
}

# Every request waits at the door from here. A backend told to stop cuts off some of those that
# still reach it, and Caddy can't send a write again: that was a 502 (Dec 25 2026).
shut_the_door() {
  door_shut=1
  # Nothing listens there, so Caddy keeps trying. A door that is off holds nobody.
  point_the_door_at 127.0.0.1 || true
  # A request that read the old name just before still has to get there.
  sleep 2
}
# By the service's name: there is one backend, and the new copy need not get the old one's name.
open_the_door() {
  point_the_door_at backend || true
  door_shut=""
}

# Has the worker in container $1 do a Celery command. True once it says it did.
tell_worker() {
  local id=$1 said
  shift
  said=$(docker exec "$id" celery -A adforge control -t 10 -d "celery@${id:0:12}" "$@" 2>&1) || true
  if ! grep -q ": OK" <<< "$said"; then
    tail -n 5 <<< "$said" >&2
    return 1
  fi
}

# Asks the worker in container $1 for something.
ask_worker() { docker exec "$1" celery -A adforge inspect -t 5 -d "celery@${1:0:12}" "$2" 2> /dev/null; }
# Whether it is past its start: only then does it reply.
worker_answers() { ask_worker "$1" ping > /dev/null; }
# Whether it also reads the queue the tasks are in.
takes_tasks() {
  local queues
  queues=$(ask_worker "$1" active_queues) || true
  grep -q "'name': 'celery'" <<< "$queues"
}

# On the way out: what was switched so far is finished or undone, so one version serves.
drop_the_new_version() {
  [[ -n "$switching" ]] || return 0
  # A second Ctrl-C here would leave no worker taking tasks.
  trap '' HUP INT TERM
  local id try
  # Cut off while pointing the door, it may have moved already.
  if [[ $switching == door ]]; then
    point_the_door_at "$(name_of "$current")" || {
      echo "Couldn't tell the door which backend to ask, so both the old and the new one still run. Deploy again." >&2
      return 0
    }
  fi
  if [[ $workers == 1 && ( $switching == backend || $switching == tasks ) ]]; then
    read -r id _ < <(new_copy worker "$current_worker") || true
    if [[ $switching == tasks && -n "$id" ]] && takes_tasks "$id"; then
      # Cut off right after it was told to: it may have an ad's work in hand by now, so it stays.
      switching=worker
    else
      if [[ -n "$id" ]] && grep -q " ready\.$" <<< "$(docker logs "$id" 2>&1)"; then
        # Past its start. One that crashed and started again took tasks by itself, and may finish
        # them; one that took none ends at once.
        retire "$id" "$old_worker_seconds" || true
      elif [[ -n "$id" ]]; then
        docker rm -f "$id" > /dev/null || true
      fi
      # Told also when this deploy never paused it: an earlier one may have failed to undo its
      # pause. Not when only the new backend had started.
      for try in $([[ $switching == backend && -z "$id" ]] || echo 1 2 3 4 5 6); do
        if ((try == 6)); then
          echo "THE OLD WORKER TAKES NO TASKS, so no ad is made. Deploy again." >&2
        elif tell_worker "$current_worker" take_tasks_again; then
          break
        else
          sleep 2
        fi
      done
    fi
  fi
  # Cut off before it was told to stop, the old worker would stay, taking no tasks. Telling it
  # again changes nothing.
  if [[ $workers == 1 && ( $switching == worker || $switching == door ) ]]; then
    retire "$current_worker" "$old_worker_seconds" 2> /dev/null || true
  fi
  for id in $(new_copy backend "$current" | awk '{ print $1 }'); do
    docker rm -f "$id" > /dev/null || true
  done
  if [[ $switching == backend || $switching == tasks ]]; then
    echo "The new version was not switched on; the old one keeps serving." >&2
    return 0
  fi
  echo "The visitors stay on the old version. The worker, beat and mail already changed to the new one, which runs what the old one queues. Deploy again." >&2
  # All of it again: an old worker on its way out still counts as running. Side by side the new
  # worker is known to run, and naming it would have compose remove one of the two.
  local again=(worker beat mail)
  [[ $workers == 0 ]] || again=(beat mail)
  "${compose[@]}" up -d --no-deps "${again[@]}" || true
  make_sure_they_run "${again[@]}"
}

# After an `up` that was cut off, the next one can leave containers made but not started, and
# still say it went fine (seen with Compose 5.8.1); the one after that starts them.
make_sure_they_run() {
  local try service off up
  for try in 1 2 3; do
    off=""
    up=$("${compose[@]}" ps --status running --services)
    for service in "$@"; do
      grep -qx "$service" <<< "$up" || off+=" $service"
    done
    # On the way out a bare `return` gives the status the script is ending with.
    if [[ -z "$off" ]]; then return 0; fi
    if ((try < 3)); then
      echo "Not running yet:$off; starting again"
      # shellcheck disable=SC2086 # service names, no spaces
      "${compose[@]}" up -d --no-deps $off || true
    fi
  done
  echo "NOT RUNNING:$off. No ad is made without the worker. Deploy again, or see docker compose -f deploy/compose.yml logs." >&2
  exit 1
}

# Tells container $1 to stop: it takes nothing new, finishes what it has and exits, at the latest
# after $2 seconds. The restart policy goes first: with it, Docker would start this copy again when
# it exits or the machine reboots.
retire() {
  docker update --restart=no "$1" > /dev/null
  docker kill --signal TERM "$1" > /dev/null
  # Docker itself ends it when the time is up, also when this is cut off (systemd ends what a
  # deploy leaves behind); then the next deploy removes it. Without holding this deploy, its
  # output or its lock (9).
  # shellcheck disable=SC2016 # expands in the inner shell
  setsid bash -c 'docker stop -t "$2" "$1"; docker rm "$1"' _ "$1" "$2" < /dev/null > /dev/null 2>&1 9<&- &
}

# Moves the tasks to a new worker while the old one finishes those it runs. The new one starts
# first, taking none, because its start takes long. The old one must have stopped taking tasks
# before the new one takes its first: an old worker throws away a task it doesn't know.
switch_worker() {
  local id="" deadline try mark="$backups/.new-worker-waits"
  "${compose[@]}" up --no-start --no-deps --no-recreate --scale worker=2 worker
  read -r id _ < <(new_copy worker "$current_worker") || true
  if [[ -z "$id" ]]; then
    echo "The new worker's container could not be made." >&2
    exit 1
  fi
  # For this one start (TAKE_NO_TASKS_YET in backend/adforge/celery.py): the worker removes it as
  # it reads it. It names this boot, so a reboot before that doesn't leave the worker waiting.
  mkdir -p "$backups"
  cat /proc/sys/kernel/random/boot_id > "$mark"
  docker cp "$mark" "$id:/tmp/take-no-tasks-yet"
  rm -f "$mark"
  docker start "$id" > /dev/null
  deadline=$((SECONDS + new_worker_seconds))
  until worker_answers "$id"; do
    if ((SECONDS >= deadline)); then
      docker logs --tail 80 "$id" >&2 || true
      echo "The new worker didn't answer within $new_worker_seconds s (its last lines are above)." >&2
      exit 1
    fi
    sleep 2
  done
  # From here to the new worker's take_tasks_again, tasks wait in the queue.
  switching=tasks
  if ! tell_worker "$current_worker" cancel_consumer celery; then
    echo "The old worker didn't say it stopped taking tasks (its answer is above)." >&2
    exit 1
  fi
  for try in 1 2 3; do
    # What counts is whether it takes them, not whether its answer arrived.
    tell_worker "$id" take_tasks_again || true
    if takes_tasks "$id"; then break; fi
    if ((try == 3)); then
      docker logs --tail 80 "$id" >&2 || true
      echo "The new worker doesn't take tasks (its last lines are above)." >&2
      exit 1
    fi
    sleep 1
  done
  switching=worker
  retire "$current_worker" "$old_worker_seconds"
  echo "The new worker takes the tasks; the old one finishes those it runs"
  "${compose[@]}" up -d --no-deps beat mail || true
  make_sure_they_run beat mail
}

switch_side_by_side() {
  local id name="" deadline save
  apply_database_changes
  switching=backend
  # After the quiet path the door asks for "backend", a name the new copy will share.
  point_the_door_at "$(name_of "$current")"
  "${compose[@]}" up -d --no-deps --no-recreate --scale backend=2 backend
  read -r id name < <(new_copy backend "$current") || true
  deadline=$((SECONDS + new_backend_seconds))
  until [[ -n "$name" ]] && answers "$name"; do
    if ((SECONDS >= deadline)); then
      [[ -z "$name" ]] || docker logs --tail 80 "$id" >&2 || true
      echo "The new backend didn't answer within $new_backend_seconds s (its last lines are above)." >&2
      exit 1
    fi
    sleep 2
  done
  if [[ $workers == 1 ]]; then
    switch_worker
  else
    # Minutes can have passed since the last look. The save stays: the database has changed since.
    if [[ $waits == 1 ]]; then
      save=$file file=""
      wait_until_idle
      file=$save
    fi
    switching=worker
    "${compose[@]}" up -d --no-deps worker beat mail || true
    make_sure_they_run worker beat mail
  fi
  switching=door
  point_the_door_at "$name"
  switching=""
  echo "The new backend ($name) has the visitors; the old one finishes its requests"
  # A request that read the old name just before still has to get there.
  sleep 2
  # gunicorn gives its requests 30 minutes (--graceful-timeout in deploy/compose.yml).
  retire "$current" 1900
  if ! "${compose[@]}" run --rm --no-deps -T page beside; then
    echo "The new app runs, but its page could not be published and the old page is still served (the reason is above)." >&2
    exit 1
  fi
}

# On the way out of a quiet switch that stopped halfway: one version runs, whole.
finish_the_quiet_switch() {
  if [[ -n "$starting_new" ]]; then
    # Not the old containers: the database has changed.
    echo "Cut off while the new version was starting; starting all of it." >&2
    "${compose[@]}" up -d --no-deps backend worker beat mail || true
    [[ -z "$door_shut" ]] || open_the_door
    make_sure_they_run backend worker beat mail
    echo "The new version runs, but its page may be the old one. Deploy again." >&2
    return
  fi
  [[ -n "$stopped_backend$stopped_others" ]] || return 0
  local ids id
  # The backend first: the worker may still take minutes to stop.
  for ids in "$stopped_backend" "$stopped_others"; do
    for id in $ids; do
      # Stopped to the end first: a deploy cut off while they stop would start one still on its
      # way out, which does nothing.
      { docker stop "$id" && docker start "$id"; } > /dev/null &
    done
    wait
    [[ -z "$door_shut" ]] || open_the_door
  done
  echo "The old version was started again." >&2
}

switch_quietly() {
  local deadline
  # Not on a machine's first start (`up` does it), nor going back to a commit from before the
  # migrate service.
  if grep -qx db <<< "$running" && "${compose[@]}" config --services | grep -x migrate > /dev/null; then
    echo "Stopping the worker, beat and mail"
    stopped_others=$("${compose[@]}" ps -q worker beat mail)
    # Each gets its own time to stop, all at once.
    # shellcheck disable=SC2086 # container ids, no spaces
    [[ -z "$stopped_others" ]] || docker stop $stopped_others > /dev/null
    echo "Stopping the backend; requests wait at the door from here"
    stopped_backend=$("${compose[@]}" ps -q backend)
    shut_the_door
    # shellcheck disable=SC2086 # container ids, no spaces
    [[ -z "$stopped_backend" ]] || docker stop $stopped_backend > /dev/null
    # A changed Postgres or Redis is replaced here, not under the new backend by the last `up`.
    "${compose[@]}" up -d --no-deps --wait db redis
    echo "Applying the database changes"
    apply_database_changes
    starting_new=1 stopped_backend="" stopped_others=""
    export MIGRATED=1
    echo "Starting the new backend"
    # By itself, because in the `up` below it waits for the page to be published. That `up` also
    # tries again if this fails.
    # The others load the same code, so started now they would slow it down. One that never
    # answers doesn't keep them off. It is asked through the door, so not when that is off.
    if "${compose[@]}" up -d --no-deps backend && grep -qx web <<< "$running"; then
      deadline=$((SECONDS + new_backend_seconds))
      until answers backend; do
        if ((SECONDS >= deadline)); then
          unanswered=1
          break
        fi
        sleep 1
      done
    fi
    open_the_door
    echo "Starting the rest"
  fi
  # Publishes the page and starts the rest, and applies the database changes if that isn't done
  # yet. The door itself keeps running unless its own definition changed.
  "${compose[@]}" up -d --remove-orphans
  if [[ -n "${MIGRATED:-}" ]]; then make_sure_they_run backend worker beat mail; fi
  starting_new=""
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

# One service for each image. Five share the backend's, and a plain `build` unpacks it once for each
# at the same moment: after a dependency change that filled the 19 GB a machine had free (Dec 25 2026).
page_service=page
has_page || page_service=web
"${compose[@]}" build backend "$page_service"
check_migrations
if has_page; then check_door_rules; fi

# A failed ps stops here (set -e), rather than skipping the wait and the save.
running=$("${compose[@]}" ps --status running --services)
current=$(serving_copy backend)
current_worker=$(serving_copy worker)
reasons=$(why_quiet)
if [[ -z "$reasons" ]]; then
  path=beside
  echo "Side by side: the old version serves until the new one answers"
  if side_by_side_has worker; then
    workers=1
    echo "The worker too: ads being made go on, and nothing waits for them"
  fi
else
  echo "Quiet path, because:"
  awk '{ print "  " $0 }' <<< "$reasons"
fi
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

remove_old_copies
trap 'exit 1' HUP INT TERM
if [[ $path == quiet ]]; then
  trap finish_the_quiet_switch EXIT
  switch_quietly
else
  trap drop_the_new_version EXIT
  switch_side_by_side
fi
if has_page; then reload_door; fi
if [[ -n "$unanswered" ]] && ! answers backend; then
  "${compose[@]}" logs --tail 80 backend >&2 || true
  echo "The new version was started, but its backend doesn't answer (its last lines are above)." >&2
  exit 1
fi
"${compose[@]}" ps
clean_up
echo "Running $(git rev-parse --short HEAD) $(git status --short | grep -q . && echo '(with local changes)')"
