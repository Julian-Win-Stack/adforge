# Azure: the cloud machine

How the app runs and is set up: `deploy/README.md`. This page is how to use it.

## What is there

- Resource group `adforge`, VM `adforge-vm` (always on). Code at `/srv/adforge`, secrets in `/srv/adforge/deploy/.env` (never committed).
- The app: `https://<SITE_ADDRESS>` (in `deploy/.env`), behind a password. Ask Julian for the link and password.
- On the VM itself the API is open without the password at `http://127.0.0.1:8000`.

## Uptime checker for the health page

When the app is down nothing in it can email anyone, so a free outside checker watches `GET /api/health/` (spec #1830 A9, `backend/activity/health.py`). Set it up once:

1. Make a free account at uptimerobot.com with the staff email.
2. Add an **HTTP(s)** monitor for `https://<app address>/api/health/`, interval **5 minutes**, alert contact the staff email. It emails when the page stops answering 200 and again when it is back.

What a 503 line means, and the first thing to check:

- `database: doesn't answer`: Postgres is down; `docker compose ps` and its logs.
- `worker: last check-in N minutes ago` (or `no check-in yet`): the Celery worker or beat stopped or is jammed; check both containers and the worker's log. Don't restart the worker by hand while ads are being made: it takes the steps it was running for dead. To replace a jammed worker, deploy: with `DEPLOY_SIDE_BY_SIDE=app,worker` too, a worker that doesn't answer sends the deploy to the quiet path, which waits for ads and people (`FORCE=1` doesn't).
- `disk: N% free`: the media disk is nearly full; clear old media.
- `email: the last send failed N minutes ago`: Resend refused or couldn't be reached; check `RESEND_API_KEY` and Resend's dashboard.

No answer at all means the box, Caddy or the backend is down.

## Getting on the VM

There is no SSH. Two ways in:

- A Claude Code / Codex session running on the VM (Julian starts it).
- `az vm run-command invoke -g adforge -n adforge-vm --command-id RunShellScript --scripts "<cmd>"`, signed in as the `adforge-deploy` service principal (Julian adds the certificate). With a client secret instead, as in a Codex Cloud environment (which refuses names starting with `AZURE_`): `az login --service-principal -u "$ADFORGE_AZURE_CLIENT_ID" -p "$ADFORGE_AZURE_CLIENT_SECRET" --tenant "$ADFORGE_AZURE_TENANT_ID"`.

## Reading a test machine from elsewhere

From a laptop or a cloud coding container, read a test machine over the app's own address with its machine key: `/api` and `/media` accept `Authorization: Bearer <ADFORGE_MACHINE_KEY>` as the staff account `machine` (`backend/accounts/auth.py`, `deploy/Caddyfile`). It answers in under a second; a run command returns at most 4 KB per call, about 2 KB a second, and blocks while another runs.

- **A whole chat:** `BENCH_ALLOWED=1 uv run python manage.py bench_fetch https://<SITE_ADDRESS> <chat id> <new folder> [--no-clips] [--while-working]` downloads it as a set (`GET /api/sessions/<id>/bench-set/`, staff only; a machine with `AD_LIMIT_FROM` set, one serving shop owners, answers 404) that `bench_load` loads. A chat still working is refused with the reason unless `--while-working`.
- **Pictures and clips:** `https://<SITE_ADDRESS>/media/<key>` with the same header.
- **Staff notes:** `GET /api/notes/` with the machine key lists every chat with a staff note or a status (chat id, name, owner email, text, `statuses`: a list of names in the menu's order, as `["Fixing", "Ready to send"]`, empty when there are none, time), newest first. A chat with only statuses is listed too.
- **Dev notes** (spec #1974): staff's one private note per chat, about its ads, never shown to the shop owner or the Producer. With the machine key, `GET /api/dev-notes/` lists every chat's note with text, newest first, and `GET /api/dev-notes/<id>/` gives one, by its chat's id (its page link `/dev-notes/<id>` opens it; a number there is a link from when notes were per version, and answers with that chat's note) and `DELETE` removes it for good, with the old notes it was made from (the Dev notes list's Delete button; threads holding the machine key must never call it, because deleting is Julian's call). Each has `id`, `machine`, `chat` (id, name, owner email), `text`, times, and the video on screen when the words were last typed, which is the one they are most likely about: `ad` and `version` (null before the ad had a video; both null when not known), `stamp` (machine, branch, commit and time the video was made; null before stamps were kept) and absolute `links`: `page`, `chat` (`/chats/<id>?ad=&version=` opens the chat at that ad and version), `video`, `clip` and `picture` (its first scene's filmed clip and starting picture; blank where none). Text that starts with a line like `Ad 1 · Version 2:` was joined from older notes, each part under the video it was written on. Fetch the links with the same key. `GET/PUT /api/sessions/<id>/dev-note/` reads or saves one chat's note, answering `{"note": …}` (PUT takes `{"text", "ad", "version"}`; blank text drops it from the list).
- **What shops did:** with the machine key, `GET /api/activity/` lists every account that is not staff with its twelve steps (signed up to paid), where it stopped, and whether it is on the app now; `GET /api/activity/<user id>/?before=<time>&limit=<n>` is one person's timeline, oldest first, every row with a plain-word `label`, its `sitting`, `group`, whether it is a problem (`warn`) and the rows it joins (`folded`), and over it `videos` (what they did with each), `sittings` and `notes`; `&raw=1` gives every stored row by itself, and `?as=text` the whole story as plain text to paste to an agent; `GET /api/activity/links/` lists sign-up links and shared videos with their opens, plays and downloads (spec #1766, `backend/activity/timeline.py`); `GET /api/activity/in-the-app/` lists each account that isn't staff's own by when it last really came, with what it did that day in words (`backend/activity/in_the_app.py`); `GET /api/activity/shops/` lists every shop with how far it got with the videos it was sent (`groups`) and how many shops got to each step (`counts`), `GET /api/activity/shops/days/` lists each Pacific day videos were sent, with which shops got one and what each did with that day's (`backend/activity/sent_days.py`), and `GET /api/activity/shops/one/?key=<a row's key>` (or `?key=account:<user id>`) gives everything about one: its videos with each person who opened them, their answers, its emails, chats and steps (`backend/activity/shops.py`).
- **Test chats:** `watch.py`, `status.py`, `answer.py` and `ad_warnings.py` in `scripts/ad-runs/` with `ADFORGE_API=https://<SITE_ADDRESS>/api` and `ADFORGE_MACHINE_KEY` set. `run.py` and `start_chat.py` run on the machine.
- **Run commands** only for what the API can't do: deploys, logs, the branch a machine follows, and reading the machine key once. Never pull data through their output, and never poll with them: one every minute or so jammed the test machine on Dec 11 2026 until it was restarted.

**The rule** (Julian, Dec 11 2026): read a machine's key once with one run command, then read its data over HTTPS. The key of a machine that serves shop owners is used only to read, and is never written to chat, the repo or a saved secret. Only a test machine's key may be saved (for example as a cloud environment's secret). One exception to "only to read" (spec #2062): the robot user, run around a live deploy on Julian's word, writes to an empty staff chat it makes itself and to nothing of a shop's (`scripts/deploy-check/README.md`).

## Deploying

```
cd /srv/adforge && deploy/deploy.sh <branch-or-commit>
```

- It builds first and prints which of two paths it takes and why (both in full: `deploy/README.md`, "Deploying"):
  - **Quiet path**, on every machine unless its `deploy/.env` says otherwise: waits while ads are being made or anyone has clicked, scrolled or typed in the app in the last 5 minutes (checking every 30 s, up to `DEPLOY_WAIT_MINUTES`, default 60; then it exits 75 and restarts nothing), saves the database to `~/deploy-backups/before-deploy-<UTC time>.sql.gz` (last 5 kept), checks both again (back to waiting if either is so), and only then restarts. `/api` calls wait the seconds the backend takes to start, and an upload in progress is cut.
  - **Side by side**, with `DEPLOY_SIDE_BY_SIDE=app` in `deploy/.env`: waits only while an ad is being made, saves the database, starts the new app beside the old one and moves the visitors over once it answers. Uploads finish on the old one, for up to 30 minutes. A new app that doesn't answer is removed and the old one keeps serving. A database change the running code can't live with, a line added to `deploy/quiet-deploys.txt` or a changed door, Postgres or Redis still takes the quiet path. The first deploy that brings this to a machine must take the quiet path too: add the line after it.
  - **The worker side by side too**, with `DEPLOY_SIDE_BY_SIDE=app,worker`: waits for neither ads nor people. A new worker starts beside the old one and, once it answers, takes every new task; the old one finishes the tasks it runs, for up to 30 minutes. Tasks wait a few seconds at most. A new worker that doesn't answer is removed and the old version goes on as before. Two workers then share the machine's memory and database connections.
- Caddy, the door, keeps running on both: a new page, website or `deploy/Caddyfile` cuts no page load or video. A `Caddyfile` that Caddy refuses stops the deploy before the wait.
- A run command that starts it must allow for the build plus the wait. An agent session on the VM (whose shell commands time out after about 10 min) starts it in the background (`nohup deploy/deploy.sh main > ~/deploy.log 2>&1 &`, or its tool's background mode) and reads the log; it never uses `FORCE=1` just because the wait is long.
- To count what a person on the app would notice of a deploy, run the robot user around it: `scripts/deploy-check/README.md`.
- A machine can instead follow a branch and deploy each push by itself, about a minute later (`deploy/README.md`, "Deploying by itself").
- `FORCE=1` skips the wait, on either path. Check nothing is running and nobody is using the app first: a restart kills running steps, and with `app,worker` it ends a worker still finishing since the last deploy.
- With no argument it builds what is checked out, local changes included (how a local-only test patch goes on).
- A deploy that changes keys in `deploy/.env` only takes effect after `deploy.sh` restarts the containers.
- Outreach emails in Instantly are read and answered with `INSTANTLY_API_KEY` in `deploy/.env` (never typed in the app); staff's Connections page (`/connections`) says whether it works. The machine registers its own webhook with Instantly on `PUBLIC_APP_URL` within 10 minutes, and looks for new emails every 30 seconds as the backup. The first check takes in the old replies, 6 threads at a time, so about 160 threads take about 15 minutes. Two machines with the same key each keep their own webhook and share Instantly's limit of 20 email lists a minute. Have the automatic reply, the automatic follow-up and "Make the ad by itself" on ("How I write to shops", `/writing`) on one of them only: each keeps its own record of who was written to and whose ad was made. The automatic follow-up starts on, so turn it off on the other one: with it on, each would also take the inbox limit the other one lowered for the usual one, and the real one would be lost. On a day with follow-ups to send, an Instantly inbox's daily limit is lowered so that it stays at 35 emails in all, and put back the next day (`backend/outreach/inbox_limits.py`). The key needs the scope `accounts:update` for that; without it an inbox sends only the few follow-ups its limit leaves room for. Going back to a version from before Dec 30, 2026: turn the switch off first and wait 5 minutes, or a lowered limit stays. A `gate.caddy` password also stops Instantly's calls; the 30-second check still works.
- Outreach emails in Gmail need no key on the machine: staff connect each account on `/connections` with an app password, kept encrypted with a key made from `DJANGO_SECRET_KEY` (change that and every account must be connected again). The `mail` container keeps one IMAP connection open per account, hears of a new email at once, and looks for itself every 30 seconds; its log says why an account stopped. The first read of an account opens every thread it began with a "video ad" email, a few a second, and goes on where it stopped after a restart. Two machines can follow the same account.
- Models the main Azure account's region can't deploy (`gpt-6.2-sol` in East US 2) run on a second Azure account in another region: set `ADFORGE_AZURE_SECOND_KEY`, `ADFORGE_AZURE_SECOND_BASE_URL` and `ADFORGE_AZURE_SECOND_MODELS` in `deploy/.env`, then run `deploy.sh`. The startup log names the models that go there.
- `PRODUCER_MODEL` defaults to `claude-opus-5-5`. Set `PRODUCER_MODEL=gpt-6.3-astra` on a box approved to start new chats on Azure Astra. If the deployment is in the second Azure account, add `gpt-6.3-astra` to the comma-separated `ADFORGE_AZURE_SECOND_MODELS`. Chats already started on Opus still need the Claude credentials.
- A GPT Producer tries OpenAI's own API when three Azure attempts fail with a connection error, a server error, or a retryable rate limit. Set `OPENAI_API_KEY` to enable this backup. Set `OPENAI_FALLBACK_TO_DIRECT=0` to disable outage moves. When the backup answers, active staff get one email for the move. The chat tries Azure again when its work ends.
- When Azure's filter refuses a picture, a staff chat retries on Azure with the refused picture left out. A shop's chat moves to OpenAI's own API for the rest of the chat once that API answers. Picture refusals send no email.

## Running ads on Azure

Use the scripts in `scripts/ad-runs/` (README there). They drive the API on the VM, so the ads show in the Azure app. Every call needs the machine key, so export it first (the scripts send it as `Authorization: Bearer`; without it the API answers 401):

```sh
export ADFORGE_MACHINE_KEY=$(grep '^ADFORGE_MACHINE_KEY=' /srv/adforge/deploy/.env | cut -d= -f2-)
```

| Call | What it does |
|---|---|
| `POST /api/sessions/` | New ad session |
| `POST /api/sessions/<id>/messages/` `{"text": "<product link>"}` | Start it, or answer the producer |
| `GET /api/sessions/<id>/` | State, chat and scenes |
| `POST /api/sessions/<id>/pause/` | Pause an ad (stops new spending) |
| `POST /api/sessions/<id>/copy/` | Copy a finished session, to try notes on the copy (refused while it works) |
| `GET /api/sessions/<id>/warnings/` | Every warning recorded, owner-facing or not |

- Keep `QUALITY_CHECKS` on. Watch RAM; one worker runs up to `WORKER_CONCURRENCY` tasks (default 48; set per machine in `deploy/.env`, sized to RAM as `deploy/README.md` says). Each scene step holds one task slot for its whole run; a 3-ad chat peaks at 16-24 at once, so slots decide how many chats run without queueing.
- Logs: `docker compose -f deploy/compose.yml logs -f worker`.
- A video that paused: read Caddy's `/media` requests for that minute with `docker compose -f deploy/compose.yml exec web tail -n 200 /data/logs/media.log`.

## Videos that won't play on iPhones

Ads made before #1406 say they need H.264 level 6.2, which iPhones refuse (a crossed-out play button; laptops play them). Relabel them once, in place and without encoding again, so links already sent play:

```bash
docker compose -f deploy/compose.yml exec -T backend python manage.py label_videos_for_phones
```

It prints each file it relabelled and a count; a video a phone already plays is left as it is, so running it again changes nothing.

## Preview copies of finished ads

Every finished ad keeps a copy with "AdForge preview" across its picture (`jobs/preview_copy.py`), made in the background when the ad is joined. Make the missing ones, newest ad first:

```bash
docker compose -f deploy/compose.yml exec -T backend python manage.py make_preview_copies
```

It takes about 10 to 15 seconds an ad, prints each file and a count, and can be stopped and run again: a copy already made is kept.

Run it before turning on the preview mark on the Offer page: until an older ad has its copy, whoever the mark is for waits for it to be made.

## Offer words saved on a machine

The offer box, the line once a card is saved and the Terms are texts saved on each machine, so a deploy doesn't change them. Three commands put a newer wording there. Each prints what would change and saves it only with `--apply`; on live, only on the owner's word:

```bash
docker compose -f deploy/compose.yml exec -T backend python manage.py say_charged_once   # charged once, no renewal, downloading needs a card
docker compose -f deploy/compose.yml exec -T backend python manage.py say_unlimited      # "unlimited" instead of the monthly number
docker compose -f deploy/compose.yml exec -T backend python manage.py say_fourteen_days   # nothing charged for at least 14 days, Remove my card; also in "How I write to shops"
```

`say_charged_once` is older than `say_fourteen_days` and refuses once its words are there. `say_unlimited` and `say_fourteen_days` leave a text staff reworded as it is and name it under "Left alone": change those by hand on the Offer page. `say_fourteen_days` also has the waiting emails of a changed box written again, but for those Julian edited.

## Moving chats between deployments

Two commands move chats (sessions) with every row and file they hold from one deployment to another, as from the prototype box to the live app. Only on the owner's word. The rows keep their session ids; a chat already on the receiving side is skipped, so a retry adds nothing.

- Use `export_sessions` / `import_sessions` to **move chats between machines** that run the same `main`: the import refuses when the two databases' migrations differ.
- Use `bench_save` / `bench_load` to **keep test chats** for the test bench: a saved set still loads into a bench database weeks later, after new migrations (`scripts/bench/setup.sh` prepares one). Both refuse unless `BENCH_ALLOWED=1` is set, and refuse where `AD_LIMIT_FROM` is set.

1. **Export** on the sending box, into a new folder inside the backend container. A chat still making something is refused with the reason; the rest are exported.

   ```bash
   docker compose -f deploy/compose.yml exec -T backend \
     python manage.py export_sessions /tmp/moved-chats --email <owner email>   # or --session <id> (repeat)
   ```

   On code without the command (older than this section), pipe the module from `main` into the shell instead:

   ```bash
   git fetch origin main
   git show origin/main:backend/chat/session_export.py | docker compose -f deploy/compose.yml exec -T \
     -e ADFORGE_EXPORT_TO=/tmp/moved-chats -e ADFORGE_EXPORT_EMAIL=<owner email> \
     backend python manage.py shell
   ```

   (`ADFORGE_EXPORT_SESSIONS=<id>,<id>` in place of the email exports chats by id.) Then copy it out: `docker compose -f deploy/compose.yml cp backend:/tmp/moved-chats ./moved-chats`.

2. Carry `moved-chats/` to the receiving box and copy it in: `docker compose -f deploy/compose.yml cp ./moved-chats backend:/tmp/moved-chats`.

3. **Take a database backup first**: `deploy/backup.sh`.

4. **Dry run**, which writes nothing: it lists the chats, their owners and folders, the rows per table, the files and their bytes, and anything it refuses.

   ```bash
   docker compose -f deploy/compose.yml exec -T backend \
     python manage.py import_sessions /tmp/moved-chats --dry-run
   ```

5. **Import**: the same without `--dry-run`. It is all or nothing.

   ```bash
   docker compose -f deploy/compose.yml exec -T backend python manage.py import_sessions /tmp/moved-chats
   ```

What the import refuses, writing nothing:

- **Tables of another shape**: the two deployments' applied migrations differ for the exported apps. Deploy the same `main` on both sides (merge `main` into a prototype branch first), export again.
- **No account with the owner's email**: invite it first, or give every chat to one account with `--owner <email>`.

Each chat goes to its owner's account with the same email and into that owner's folder of the same name (made when missing). Its files are saved under `moved/<session id>/` on the receiving side, and every row naming them is changed to match; a file the export lacks is named under `moved/<session id>/missing/`, so it never opens another chat's file.

## Running tests on Azure

The test suite runs in GitHub Actions (`.github/workflows/ci.yml`) on every PR, and locally. The production containers don't hold the test dependencies or a test database, so don't run `pytest` on the VM.
