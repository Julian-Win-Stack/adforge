# The cloud machine

The whole app runs on one Azure machine with Docker Compose, the same services as on a Mac:
Postgres, Redis, Django (gunicorn), one Celery worker (two while a deploy switches it side by side), Celery beat, `mail` (reads the connected Gmail accounts), and Caddy in front.

- Caddy is the only thing reachable from outside (ports 80 and 443). It gets the https
  certificate by itself, asks for the password (the lock), passes `/api` to Django, and
  serves `/media` and the built page. At the website's own domain it serves the website
  (`website/`), whose Log in buttons go to the app at that domain's `app.` name.
- The API is also open on the machine itself at `http://127.0.0.1:8000`, without the lock,
  for scripts run there. It goes through Caddy too, so it works through a deploy. Every call still needs an account (see Accounts): scripts send the
  machine key.
- Media, the database and Redis live in Docker volumes on the machine's disk.
- Every night (11:17 UTC) beat deletes clip snapshots older than 7 days: the `clip_frame*.jpg` / `clip_frames*.jpg` stills cut from filmed clips for the clip judge and the Producer (`jobs.tasks.delete_old_clip_snapshots`, #1751). Whoever needs one again cuts it anew from its clip. No other ad file (drawn pictures, clips, finished ads, shop photos and pages) is ever deleted.

## Files

| File | What it is |
|---|---|
| `compose.yml` | The services. Run from the repo root: `docker compose -f deploy/compose.yml ...` |
| `backend.Dockerfile` | `backend/Dockerfile` plus gunicorn and `cloud_settings.py` |
| `cloud_settings.py` | The usual settings, with Django's errors printed to the logs |
| `web.Dockerfile`, `publish-page.sh` | The built page and the website, and the script that puts them where Caddy serves them (the `page` service, which runs once in each deploy) |
| `Caddyfile` | Caddy's rules. `web`, the door, is Caddy's own image and keeps running through a deploy |
| `deploy.sh` | Puts new code on the machine, side by side with the old version or on the quiet path (see Deploying) |
| `quiet-deploys.txt`, `quiet-lines.sh` | Changes that can't run beside the previous version, one line each, and the command that prints the lines two commits don't share |
| `backup.sh` | Nightly database backup, run by cron |
| `cloud-init.yaml` | What a new machine runs on its first start |

## On the machine only, never committed

`deploy/.env`: every key from `.env.example`, plus

```
SITE_ADDRESS=<the machine's name>.<region>.cloudapp.azure.com
# With a domain: SITE_ADDRESS="app.<domain>, <the machine's name>.<region>.cloudapp.azure.com"
# WEBSITE_ADDRESS=<domain>        the website; leave it out of SITE_ADDRESS, or Caddy refuses both
DJANGO_SECRET_KEY=<long random>   changing it signs everyone out and makes the saved Gmail app passwords unreadable: connect each Gmail account again
DJANGO_DEBUG=0
DJANGO_ALLOWED_HOSTS=<SITE_ADDRESS names>,localhost,127.0.0.1,backend   commas only, no spaces; the first makes manage.py invite links and share links
# PUBLIC_APP_URL=https://app.<domain>   share links name it; default https:// + DJANGO_ALLOWED_HOSTS' first entry
ADFORGE_MACHINE_KEY=<long random>   scripts on the machine send it (python3 -c "import secrets; print(secrets.token_urlsafe(48))")
RESEND_API_KEY=<Resend API key>   sends the confirm and reset emails, and a shop's ask for more ads to staff (see Email below); unset, they are only printed to the log
# INSTANTLY_API_KEY=<Instantly API v2 key>   reads shops' replies to the outreach emails and answers them (docs/azure.md); unset, nothing is read or sent there
# APIFY_TOKEN=<Apify API token>   YouTube download fallback for product-page videos; empty is off
# REPLICATE_API_TOKEN=<Replicate API token>   masked customer-head edits; unset, the picture model redraws the face instead
# DEFAULT_FROM_EMAIL="AdForge <hello@adforge.media>"   its domain must be verified in Resend
# AD_LIMIT_FROM=2026-12-12T00:00:00Z   turns the free ad limit on from that time (UTC); empty is off. Never on the prototype box
# STOP_BEFORE_FILMING=1   pictures-only tests: the agent's film tool films nothing and pays nothing. Never on the live machine
# OPENAI_PICTURES_PER_MINUTE=220   pictures this machine asks OpenAI for a minute; set 30 on the prototype box, which shares the live machine's 250 (docs/rate-limits.md)
# ADFORGE_AZURE_PICTURES_PER_MINUTE=8   pictures this machine asks each Azure picture model for a minute; set 2 on the prototype box, which shares the live machine's 10 (docs/rate-limits.md)
# STAFF_ALERTS_TO=<email>   the one address every email to staff goes to; unset, each goes to every active staff account, one Resend email apiece
# STUCK_ALERTS=1   emails staff when a shop gets stuck (spec #1830; docs/how-it-works.md "Stuck alerts"); 0 sends none
# DEPLOY_SIDE_BY_SIDE=app   deploys start the new app beside the old one, so people using the app never hold one back (see Deploying); unset, every deploy waits for a quiet app
#                           app,worker: the worker too, so ads being made never hold one back either. Two workers then run for up to 30 minutes: check the memory first
# MACHINE_NAME=live   names this machine on each finished video's stamp and on dev notes (spec #1974); default LANGFUSE_ENVIRONMENT. deploy.sh adds the commit and branch it built (GIT_COMMIT, GIT_BRANCH), so staff see "Made on <machine> · <branch> · <commit> · <time>" under each ad
# READY_EMAILS=1   emails a shop owner when the ads they picked are ready (spec #1787); 0 sends none. Needs PUBLIC_APP_URL for the link, else off
# SCREEN_RECORDINGS=0   records no shop owner's screen (see Screen recordings below); on by default
# WORKER_CONCURRENCY=48          how many tasks the one worker runs at once. Each scene step
#                                holds one for its whole run, and a 3-ad chat peaks at 16-24.
#                                An idle slot uses ~0.23 GB, a busy one up to the line below,
#                                so size it to RAM: 128 on 64 GB (~5 chats), 80 on 32 GB (~3)
# WORKER_MAX_MEMORY_KB=1500000   a worker process past this is replaced after its task
```

`deploy/gate.caddy`: the lock. Make the hash with
`docker run --rm -it caddy:2 caddy hash-password`, then:

```
basic_auth {
	julian <hash>
}
```

An empty file means no password (only if the firewall locks the machine instead).

## Accounts

Every `/api` call needs an account, and `/media` is served only to someone signed in (Caddy
asks `GET /api/auth/check/` first). Staff share one sign-up link (the app's **Invite
someone**); whoever opens it types their own email and password, and gets into the app only
after clicking the confirm link we email them. Staff can also make a one-use link for an
email (the same dialog, or `manage.py invite`): opened within 14 days, it makes that account
or sets a new password. Anyone can get a reset link by email from the sign-in page. A shop owner
sees only their own chats and folders; staff see every chat, and chats from before accounts
are staff's alone. Scripts on the machine send `Authorization: Bearer $ADFORGE_MACHINE_KEY`
and act as the staff account `machine`; with the key unset, no script gets in.

Two paths are open to anyone, on purpose: a shared video's page, `/watch/<code>`, and its
file, `/shared/<code>/video.mp4`. An owner shares a video from the ads panel, and the link's
random code opens that one file and nothing else. Django checks the code and names the file
in an `X-Shared-File` header; Caddy sends the file itself, so phones get the byte ranges they
need to play it as it loads (`SHARED_FILES_SENT_BY_CADDY` in `cloud_settings.py`). Both
answer with `X-Robots-Tag: noindex`. With a password in `gate.caddy`, they ask for it too.

The Terms page, `/terms`, and the call it reads, `GET /api/auth/terms/`, are open to anyone
too: the founding offer links to them (spec #1544). Staff change the text on the app's
**Offer** page. With a password in `gate.caddy`, it asks for it too.

### Email

The app sends two emails, confirm-your-email and reset-your-password, through Resend's free
plan (100 a day, 3,000 a month) over SMTP. To turn it on:

1. Make a Resend account at resend.com.
2. Add the domain the emails come from (`adforge.media`) under **Domains**.
3. Add the DNS records Resend shows (SPF, DKIM, and the MX for bounces) at the domain's
   registrar, and wait until Resend shows the domain as verified.
4. Make an API key with sending access and put it in `deploy/.env` as `RESEND_API_KEY`,
   then deploy. Without it nobody who signs up through the shared link can confirm.

A failed send is logged (and reaches Sentry), and the page asks the person to try again in
a minute.

### Payments

The founding offer (spec #1544) takes cards through Stripe. It is off unless `deploy/.env`
has `STRIPE_SECRET_KEY` and the free ad limit is on (`AD_LIMIT_FROM`); off, shops see "Ask
for more ads" as before. Keep it off on the prototype box.

1. Try it on a test box first with Stripe's test-mode keys (`sk_test_...`).
2. In Stripe's dashboard, under **Developers > Webhooks**, add an endpoint at
   `https://<the app's address>/api/auth/stripe-webhook/` for the event
   `checkout.session.completed`. Put its signing secret (`whsec_...`) in `deploy/.env` as
   `STRIPE_WEBHOOK_SECRET`, and the secret key as `STRIPE_SECRET_KEY`, then deploy.
3. The webhook is open to anyone with no sign-in: Stripe's signature is what lets it in.
   With a password in `gate.caddy`, Stripe can't reach it; cards are still kept when the
   shop lands back in its chat.

Live keys (`sk_live_...` and the live endpoint's secret) go in only on the live box.

On launch day, staff press **Charge the cards** on People. The worker charges each card on
file once, without the shop on the page, and emails staff what came of it. A press while
the worker is stopped waits in the queue; a card Stripe didn't answer for stays on file, so
press again. Pressing twice never charges a card twice.

### Screen recordings

Staff watch a shop's screen from opening the app to leaving it, from the visit's "Watch
recording" link on the Activity page. The page sends it to the app's own server a few seconds
at a time (`frontend/src/screenKeeper.ts`, `backend/activity/screens.py`), so it holds the
videos the shop played and works with an ad blocker on. Quiet waits play in full; time with
the tab hidden is cut. Staff and a shared video's page are never recorded, and every text box
is masked in the browser. Recordings are kept in the database for 30 days, at most 300 MB a
day from one account, and database backups leave them out, so none outlives that.
`SCREEN_RECORDINGS=0` turns it off.

The Terms text on the Offer page (`/offer`, staff) is the live one: section 10.2 there must
say what `backend/accounts/starting_terms.md` says.

### Turning it on

1. Set `ADFORGE_MACHINE_KEY` in `deploy/.env` (long random) before deploying.
2. Deploy, then make the first staff account:
   `docker compose -f deploy/compose.yml exec backend python manage.py invite <owner email> --staff`.
   It prints the link (the site from `DJANGO_ALLOWED_HOSTS`' first entry, or `--site`).
3. Once the owner has signed in, empty `deploy/gate.caddy` and reload Caddy
   (`docker compose -f deploy/compose.yml exec web caddy reload --config /etc/caddy/Caddyfile`),
   so the shared password is gone and accounts are the only lock.

## Running it

- Start or update: `deploy/deploy.sh [branch-or-commit]`. With no argument it builds what
  is checked out, local changes included.
- The backend image downloads the sharpening model's weights (`RealESRGAN_x2plus.pth`, 67 MB)
  from Real-ESRGAN's GitHub release and fails the build if its SHA-256 differs; it also holds
  CPU PyTorch (about 0.8 GB). `SHARPEN_THREADS` (default 2) bounds the CPU threads it uses.
- The backend image downloads the cut-out model's weights (BiRefNet general lite,
  `birefnet-general-lite.onnx`, 224 MB) from rembg's GitHub release and fails the build if its
  SHA-256 differs; `CUT_OUT_WEIGHTS` names the file. **Memory:** one cut-out run peaks near
  7 GB and is slow on a small machine (a whole paste step, with its several runs, took 3 to 4
  minutes of CPU in a small test container). Runs take turns on the machine (a file lock across
  worker processes) and give their memory back after. Before the first live deploy of a build
  that uses it, check the live machine's memory against this with ads running.
- Logs: `docker compose -f deploy/compose.yml logs -f worker` (or `backend`, `web`, ...).
- What `deploy.sh` does is under Deploying, below.
- Caddy writes one line per `/media` request (status, bytes, time, protocol, byte range;
  cookies redacted) to `/data/logs/media.log` in the `caddydata` volume, rolled at 20 MiB, 3 kept.
- A changed `deploy/.env` (a new `SITE_ADDRESS` or `WEBSITE_ADDRESS`, say) takes effect only
  when `deploy.sh` restarts the services; `caddy reload` keeps the old values.
- Never restart the worker by hand while ads are being made (`docker compose restart worker`, or
  `up` on a changed one): a worker that starts alone takes every running step for dead (`agents/tasks.py`, `carry_on_after_the_worker_starts`). A machine
  reboot restarts the worker too. A second worker started beside a live one leaves its work
  alone (`agents/live_workers.py`), which is how a deploy with `app,worker` switches it.
- Restore a backup (nightly ones in `/srv/adforge-backups`, pre-deploy ones in the
  deploying user's `~/deploy-backups`): into an empty database,
  `gunzip -c <file> | docker compose -f deploy/compose.yml exec -T db psql -U adforge adforge`.

## Deploying

`deploy.sh` leaves at once (exit 75) if another deploy is running. Then it fetches and checks out
the branch, builds the new images while the old ones keep running, and stops if the new code's
migrations are missing or clash (`makemigrations --check`) or Caddy refuses the new `Caddyfile`.
Then it takes one of two paths and prints which and why.

**Quiet path** (stop the old version, start the new one):

1. While ads are being made or anyone has used the app in the last 5 minutes, check every 30 s
   (printing how many) until neither, for up to `DEPLOY_WAIT_MINUTES` (default 60; then it exits
   75, says what or who it waited for and restarts nothing, or exits 76 if the backend couldn't
   say).
2. Save the database to `~/deploy-backups/before-deploy-<UTC time>.sql.gz` (the last 5 are kept;
   a failed save stops the deploy). Check both again, and go back to waiting if someone or an ad
   started during the save.
3. Stop the worker, beat and mail while the old backend still answers (tasks it queues wait).
   An idle worker stops in seconds. Someone who comes back meanwhile is not waited for.
4. Have the door hold every new request, stop the backend, apply the database changes (the
   `migrate` service), start the new backend and wait until it answers (for up to 120 s; then the
   rest starts anyway and the deploy fails). This is the only time the app is away, about 25 s:
   Caddy holds `/api`, `/shared` and the sign-in check in front of `/media` for up to 90 s
   meanwhile, instead of failing them with 502. An upload in progress is cut. If a database change
   fails, the old containers are started again, the backend first, and the deploy fails; the
   database may hold part of the changes, and the message names the save from step 2.
5. Publish the page, start the new worker, beat and mail, and have Caddy reload its rules.

**Side by side** (nobody on the app notices), on a machine whose `deploy/.env` says
`DEPLOY_SIDE_BY_SIDE=app`:

1. Wait while an ad is being made, and while a backend from the last deploy is still finishing.
   People are not waited for. Same limit and exit codes. Save the database, check again.
2. Apply the database changes, while the old backend serves. A table that is in use is waited for
   3 s at a time.
3. Start the new backend beside the old one. If it doesn't answer a request that reads the
   database within 120 s, it is removed, nothing else is touched, the old one keeps serving and
   the deploy fails. The database changes stay: the old code runs with them.
4. If an ad has started meanwhile, wait for it. Restart the worker, beat and mail. Before the
   visitors move, because a worker throws away a task it doesn't know, and only new code queues
   new tasks.
5. Point the door at the new backend: its name goes into `/etc/caddy/backend` (the `caddyrules`
   volume), which Caddy reads for every request. The old one is told to stop: it finishes the
   requests it has, for up to 30 minutes, and is removed. The deploy doesn't wait for that. A
   reboot doesn't bring it back.
6. Publish the page and have Caddy reload its rules.

**The worker side by side too** (ads go on through the deploy), with
`DEPLOY_SIDE_BY_SIDE=app,worker`. Two steps differ:

- Step 1 waits for no ad, only for a backend or worker still finishing since the last deploy.
- Step 4 doesn't stop the worker first. A new one starts beside it, taking no tasks: with 80
  processes a start takes about a minute, and nobody waits for it. Once the new one answers, the
  old one stops taking tasks and the new one is told to take them, so a task waits in the queue
  for a few seconds at most. Then the old one is told to stop: it finishes the tasks it runs, for
  up to 30 minutes, and any Product card or size it is reading, and Docker ends it. The deploy
  doesn't wait for that, and a reboot doesn't bring it back. What a killed worker leaves
  unfinished, the every-minute check picks up on the new one (`agents/tasks.py`,
  `fail_dead_steps`). The next piece of each ad runs on the new worker. Then beat and mail restart.
- A new worker that doesn't answer within 5 minutes is removed, and the old one never stopped taking
  tasks. If the new one answers but doesn't take tasks, it is removed and the old one takes them
  again. Either way the new backend is removed too, and the deploy fails with visitors and ads on
  the old version.
- Only that one start takes no tasks. A worker that starts again by itself (a crash, a reboot, also
  in the middle of a switch) takes them without being told (`TAKE_NO_TASKS_YET` in
  `backend/adforge/celery.py`).
- A task sent with a delay that the old worker already holds (`countdown`: today the staff email about a shared
  video's answer and the summary of an idle chat) runs once the old worker is done.
- Two workers need twice a worker's idle memory (about 0.23 GB for each of `WORKER_CONCURRENCY`)
  and database connections (at most 300 in all, `compose.yml`).

A machine that says `app` or `app,worker` still takes the quiet path when:

- a waiting database change is not safe beside the running code (`manage.py check_database_changes`);
- the commits between the running version and the new one add or remove a line in
  `quiet-deploys.txt`;
- the door, Postgres or Redis changed (definition, image, their values in `.env`, a replaced
  `gate.caddy`), or a service was added or removed;
- it can't tell which backend, worker or commit runs now, as after a deploy that was cut off halfway;
- with `app,worker`, the worker is jammed and doesn't answer.

`FORCE=1` skips the waits on either path, and doesn't change the path. Either path ends by
checking that the worker, beat and mail run, and fails if they don't: deploy again.

The first deploy that brings this layout to a machine takes the quiet path and restarts the door,
so add the `DEPLOY_SIDE_BY_SIDE` line after it. Start that deploy with the new `deploy.sh`, not
the one checked out, so a database change that fails brings the old version back:

```
git fetch origin main && git checkout --detach FETCH_HEAD && deploy/deploy.sh "$(git rev-parse HEAD)"
```

Started by the old `deploy.sh`, a change that fails leaves the page and the website up but the API
and the worker off, until a deploy that works (this one again, or the commit from before).

To switch back, remove the line (or the `,worker`): the next deploy
takes the quiet path (or waits for ads again). So does going back to a commit from before this layout.

While an old backend is still finishing, two containers run for the `backend` service, and
`docker compose exec backend` picks the old one. Use the name in
`docker compose -f deploy/compose.yml exec web cat /etc/caddy/backend` when it matters which. The
same goes for `worker`: the old one is the one `docker inspect -f '{{.HostConfig.RestartPolicy.Name}}'`
says `no` for.

- **The door (`web`) keeps running through a deploy**, so page loads, videos and downloads go on.
  The page and the website go into a folder on the `page` volume and take over in one step
  (`publish-page.sh`). The `/assets/` files of earlier pages stay 7 days after their page is
  replaced, for tabs opened before. The rules Caddy runs are the last `Caddyfile` that passed
  its check, in the `caddyrules` volume. Compose restarts the door only when its own definition
  in `compose.yml` changes: a new Caddy version there, say, or a changed address in `.env`.
  It also restarts, for a few seconds, in the first deploy that brings this layout to a machine
  and when going back to a commit from before it.
- Only `deploy.sh` has Caddy reload. By hand, a changed `Caddyfile` takes
  `docker compose -f deploy/compose.yml up -d --build` (it is built into the `page` image), then
  `docker compose -f deploy/compose.yml exec web caddy reload --config /etc/caddy/Caddyfile`.
- Change `gate.caddy` in place. A running door doesn't see a file put in its place (`sed -i`,
  `mv`, some editors); the next deploy notices and restarts the door for it.
- "Used the app" is a click, tap, scroll, key or mouse move on any page, by anyone: staff, shops
  and visitors on public pages; not the website at the shops' own domain (`frontend/src/lastTouch.ts`, `backend/activity/touches.py`). A
  tab open and untouched doesn't count. A tab still on a build from before this rule tells
  nothing until it reloads.
- Coming from a commit from before this rule (its first deploy, or after a rollback),
  `deploy.sh <branch>` runs the old script to its end: it waits for ads but looks at no people,
  so check by hand that nobody is there. If that deploy gives up (exit 75), the next try runs
  the new script against the old backend, which can't say who is there, and exits 76: check
  by hand that no ad is being made and nobody is there, then use `FORCE=1`.
- `FORCE=1` can't pass a deploy that is already waiting: stop that one first.

## Deploying by itself

A machine can follow one branch: every 20 s `deploy/follow.sh` asks GitHub where the branch
is, and when it has moved, runs `deploy.sh <branch>`. A push is live about a minute later,
with no one asked. Then it checks the app: the API answers, and 20 s later every service still
runs with no restarts; the result is one line in its log ("app answers" or "NOT HEALTHY: ..."). deploy.sh still builds first and waits for running ads (unless the machine switches its worker side by side) and, on the quiet path, people using the app (here up to 30 min;
if it is still in use then, the next check tries again). A commit whose deploy failed is left
alone until the branch moves again.

Open tabs pick up a deploy by themselves. Each frontend build stamps its own version into the
page and into `/version.json`; an open tab reads that file every 5 minutes and when it is shown
again. On a new version it reloads, same address and chat, as soon as nothing is being sent or
uploaded, no video is playing and no box holds unsent words, photos or marks; until then it shows an "A new version
is ready." bar with a Reload button. It reloads only once for a version, so a half-done deploy
can't loop it. Caddy serves everything outside `/assets/` with `Cache-Control: no-cache`, so a
reload always gets the newest page. Code: `frontend/src/newVersion.ts`.

Turn it on (as root, from `/srv/adforge`, once):

```
install -m 755 deploy/follow.sh /usr/local/bin/adforge-follow
install -m 644 deploy/adforge-follow.service deploy/adforge-follow.timer /etc/systemd/system/
mkdir -p /etc/adforge-follow /var/lib/adforge-follow
echo main > /etc/adforge-follow/branch
git rev-parse HEAD > /var/lib/adforge-follow/deployed   # what runs now, so it isn't redeployed
chown -R adforge: /var/lib/adforge-follow
systemctl daemon-reload && systemctl enable --now adforge-follow.timer
```

A newer `follow.sh` goes in place the same way (`install` again). The copy in
`/usr/local/bin` is what runs, so a branch that doesn't have the file can still be followed.

| To | Do |
|---|---|
| Follow another branch | `echo <branch> > /etc/adforge-follow/branch` (picked up within 20 s) |
| Pause it | `: > /etc/adforge-follow/branch` |
| Deploy now, killing running ads, whoever is using the app | `sudo -u adforge -H adforge-follow now` (`FORCE=1`; also retries a failed commit) |
| See what happened | `/var/log/adforge-follow/follow.log` (one line per deploy), `deploys.log` (deploy.sh's output) |
| See what runs | `/var/lib/adforge-follow/deployed` |
