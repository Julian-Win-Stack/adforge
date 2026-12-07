# Azure: the cloud machine

How the app runs and is set up: `deploy/README.md`. This page is how to use it.

## What is there

- Resource group `adforge`, VM `adforge-vm` (always on). Code at `/srv/adforge`, secrets in `/srv/adforge/deploy/.env` (never committed).
- The app: `https://<SITE_ADDRESS>` (in `deploy/.env`), behind a password. Ask Julian for the link and password.
- On the VM itself the API is open without the password at `http://127.0.0.1:8000`.

## Getting on the VM

There is no SSH. Two ways in:

- A Claude Code / Codex session running on the VM (Julian starts it).
- `az vm run-command invoke -g adforge -n adforge-vm --command-id RunShellScript --scripts "<cmd>"`, signed in as the `adforge-deploy` service principal (Julian adds the certificate).

## Deploying

```
cd /srv/adforge && deploy/deploy.sh <branch-or-commit>
```

- It builds first, then waits while ads are being made (checking every 30 s, up to `DEPLOY_WAIT_MINUTES`, default 60; then it exits 75 and restarts nothing), saves the database to `~/deploy-backups/before-deploy-<UTC time>.sql.gz` (last 5 kept), and only then restarts. A run command that starts it must allow for the build plus the wait. An agent session on the VM (whose shell commands time out after about 10 min) starts it in the background (`nohup deploy/deploy.sh main > ~/deploy.log 2>&1 &`, or its tool's background mode) and reads the log; it never uses `FORCE=1` just because the wait is long.
- A machine can instead follow a branch and deploy each push by itself, about a minute later (`deploy/README.md`, "Deploying by itself").
- `FORCE=1` skips the wait. Check nothing is running first: a restart kills running steps.
- With no argument it builds what is checked out, local changes included (how a local-only test patch goes on).
- A deploy that changes keys in `deploy/.env` only takes effect after `deploy.sh` restarts the containers.
- Models the main Azure account's region can't deploy (`gpt-6.2-sol` in East US 2) run on a second Azure account in another region: set `AZURE_OPENAI_SECOND_KEY`, `AZURE_OPENAI_SECOND_BASE_URL` and `AZURE_OPENAI_SECOND_MODELS` in `deploy/.env`, then run `deploy.sh`. The startup log names the models that go there.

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

- Keep `QUALITY_CHECKS` on. Watch RAM; one worker runs up to `WORKER_CONCURRENCY` (48) tasks.
- Logs: `docker compose -f deploy/compose.yml logs -f worker`.

## Running tests on Azure

The test suite runs in GitHub Actions (`.github/workflows/ci.yml`) on every PR, and locally. The production containers don't hold the test dependencies or a test database, so don't run `pytest` on the VM.
