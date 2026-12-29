AdForge: a chat agent that turns a product page into a short video ad. Django + Celery backend (`backend/`), React + Vite frontend (`frontend/`). For the Producer workflow and background scene steps, read [How it works](docs/how-it-works.md). Domain words are in [CONTEXT.md](CONTEXT.md). Decisions are in [docs/adr/](docs/adr/).

## Working with Julian (the owner)

- **Advice first.** When he states an opinion or plan, say plainly whether he's right and why, with evidence, then wait for his go.
- **Design is his call.** What the app or a model checks, decides or tells the shop owner (rules, prompts, thresholds, flows) needs his yes on a plain-words proposal before any build or run. Give one proposal with a marked pick. Prompt wording, code structure, names and tests are yours.
- A run Julian asks for is already approved: state the estimate and start; ask again only if spending will pass 1.5 times the estimate.
- **Proven B-roll rules** are playbook tips. Change their wording only with Julian's explicit OK. See `docs/agents/proven-broll-rules.md` for the grades behind them.
- H3 (video model) limits and our workarounds: `docs/h3-limits.md`. Update it when a fix lands.
- **Replies:** short and plain, problems named in words, one question at a time. Apologize first when wrong.
- Pushing, opening PRs and merging don't need his yes.

## What the Producer is told or refused

Julian, Dec 5 2026: no absolute rule and no refusal in code unless it is necessary. 

## The offer is unlimited

Julian, Dec 25 2026: shops are offered **unlimited** video ads, before launch and after, so write "unlimited" in anything a shop reads. The 30 ads a month in the code (`ads_a_month`) is an internal safety stop, not the offer: keep it, and he raises it by hand for a shop that reaches it. The two are meant to differ.

## Coding standards

- Keep the text, thinking and pictures already sent to the Producer in place until Claude summarizes them. Put new facts at the end. See [ADR 0026](docs/adr/0026-keep-the-producer-conversation-append-only.md) and `backend/tests/test_producer_append_only_chat.py`. Two exceptions ([ADR 0039](docs/adr/0039-old-pictures-leave-the-producers-chat-on-bedrock.md)): on Bedrock, old pictures leave in rare big steps to fit its request size; and a picture whose file was deleted (old clip snapshots, nightly) leaves the same way.
- Prompt rules must be general, never hardcoded to a tested product: `CODING_STANDARDS.md`. Find the root cause first.
- Follow the shared sizes, colours and control styles in [App style](docs/app-style.md).
- PRs are squash-merged, so the PR title and body become the commit: title an imperative outcome under 70 chars; body only **Why** (evidence, `Closes #N`), **What changed** (behaviour bullets), **How I tested** (commands, before/after numbers).
- Known limitations (don't build without his go): `docs/limitations.md`.

## Testing

- Commands are in `.github/workflows/ci.yml` (backend: `uv run ruff format --check . && uv run ruff check . && uv run mypy . && uv run pytest -q -n auto --dist worksteal`; frontend: `npm run format:check && npm run lint && npm test && npm run build`). Backend needs Python 3.14, Postgres 16, ffmpeg.
- **Before a push, run the fast suite, not the whole one:** `uv run pytest -q -n auto --dist worksteal -m "not slow"` (about 30 s), plus the test files of what you changed (`uv run pytest -q -n auto --dist worksteal tests/test_x.py ...`). `slow` is every test that commits to the database (nearly every chat test), marked in `backend/tests/conftest.py`. CI runs the whole suite on every PR, split into 24 shards (9 on main, which nobody waits on) evened out by measured seconds (`backend/tests/shards.py`; each green main run saves fresh seconds that later runs split by, so the committed `test_seconds.json` is only the fallback); run it all here only when asked.
- **One chat test per main flow**, outside services faked. Before writing a new one, find the chat test that already walks that flow and add your check there.
- **Every other case** (a variation, an edge, a refusal) gets the smallest test that can fail for that reason: call the function directly, no chat around it, the database only if the code needs it. A chat test costs about 6 s on every PR from then on; a direct test a fraction of a second (Julian, Dec 14 2026: 4,121 tests, +46% in a week, 97% of the time in tests that commit to the database). Applies to new tests; old ones stay.
- ffmpeg runs are replayed (`backend/tests/ffmpeg_replay.py`); mark a test `real_ffmpeg` only when it must render.
- Two pytest runs at once need different `DATABASE_URL` database names.
- Tests read developer notices with `recorded()` in `backend/tests/conftest.py`.
- A real test run starts from a first chat message (just the product link) with `QUALITY_CHECKS` on, and fakes only the paid step not under test, never in pushed code.
- **Testing an idea about how ads are made: cheapest test first** (Julian, Dec 11 2026): one step on saved chats (`bench_resend`, `bench_redo`), then from the Ideas card with filming off (`bench_continue`), and one full ad only at the end. Commands and rules of method: [Fast tests](docs/fast-tests.md).
- **No new evals or eval cases unless Julian asks**,

## Running and deploying

- Local: `docker compose up` (Postgres, Redis, Django, one Celery worker, beat, Vite). Use `.env.example` for settings. Never commit `.env` or any key. Sentry's DSN (`SENTRY_DSN`) lives only in `.env`.
- Azure (production and paid test runs): setup in `deploy/README.md`; getting on the VM, deploying and running ads there in `docs/azure.md`; run scripts in `scripts/ad-runs/`; API rate limits in `docs/rate-limits.md`.
- Database changes and Celery tasks must keep the code already running working through a deploy: `CODING_STANDARDS.md`, "Database changes and tasks". What `manage.py check_database_changes` can't see (rewritten data, a changed or removed task) adds a line to `deploy/quiet-deploys.txt`.
- **Reading a machine's data (chats, pictures, clips, status): over the app's HTTPS API, never through Azure run-command output** (Julian, Dec 11 2026: 4 KB a call, slow, and polling by run command jammed the test machine). Read the machine's key once with one run command, keep it out of chat and the repo, then use `bench_fetch` and `scripts/ad-runs/`: `docs/azure.md`, "Reading a test machine from elsewhere".

## Agent skills

- Issues and specs are GitHub Issues on `Julian-Win-Stack/adforge` (`docs/agents/issue-tracker.md`); triage labels in `docs/agents/triage-labels.md`; domain docs in `docs/agents/domain.md`.
- When a spec changes, edit the spec issue and every ticket it affects.
- Handing work to a new thread: follow the `handoff` skill. One page that stands alone and replaces any earlier handoff; the new thread reads only that page.
- When writing specs and tickets (`to-spec`, `to-ticket`), size each ticket to fit in 150k context for the implementing agent, and make as many tickets as possible buildable in parallel.
