# Ad-run scripts

Run a batch of real ads on the Azure VM, from the VM (they call `http://127.0.0.1:8000/api`). How to get on the VM and deploy: `docs/azure.md`. Pace runs by `docs/rate-limits.md`.

**From another machine** (a laptop or a cloud coding container), `watch.py`, `status.py`, `answer.py` and `ad_warnings.py` work over the app's own address: set `ADFORGE_API=https://<SITE_ADDRESS>/api` and `ADFORGE_MACHINE_KEY` to that machine's key (only a test machine's key; `docs/azure.md`, "Reading a test machine from elsewhere"). `run.py`, `start_chat.py` and `answerer.py` stay on the machine: their money watch and answerer need a shell there, and `run.py` says so in one line when `ADFORGE_API` names another machine.

**One test chat (a prototype's test, under Julian's account): start it only with `python3 start_chat.py <run-dir> --name <name> --owner <his email> --message <first message>`.** It starts the answerer (`answerer.py`, a systemd unit) before the first message, so every plan card and typed question is answered: cards from `<run-dir>/answers.json` (default all 3 ideas), questions with "Go with your own pick." after 30 s. Log: `<run-dir>/answerer.log`; questions and answers: `<run-dir>/owner-answers-live.log`. Never start a test chat by hand. A batch of ads goes through `run.py` below.

1. State the cost; Julian’s run request is his OK.
2. Several ads at once need the one-busy-session check off: set `ONE_AD_AT_A_TIME=0` in the VM's `deploy/.env`, then `deploy/deploy.sh` with no argument so the containers read it. Set it back to `1` (or remove it) after the run.
3. Make a run folder outside the repo with `links.json`: `[{"key": "n01-some-product", "url": "https://..."}]`.
4. Run, each in its own terminal:

| Script | What it does |
|---|---|
| `python3 run.py <run-dir> --name R8 --pause-at 235` | Starts every ad 20 s apart, names sessions "R8 <key>", pauses all ads at the budget and one ad past `--ad-hold` ($25). Refuses to start on a down API, unset key or busy app; a setup refusal mid-run prints `STOP:`, appends to `<run-dir>/STOP` and starts no new ad |
| (in `run.py`) | Answers each ad's plan card, and every newer card, with the agent's picks (`--plan N` picks plan N), printing `CARD <key>: ...`; past 4 cards it prints `STOP: <key>: plan card shown 5 times`. `--style person_talking` or `--style product_shots` pins the style in the first message. An ad with no card `--card-wait` minutes (15) after its link prints `STOP: <key>: no plan card`, records a `no_plan_card` notice and starts no new ad |
| `python3 watch.py <run-dir>` | Prints RED on a red notice and QUIET when an ad waits on the owner or stalls |
| `python3 status.py <run-dir> [full]` | Last message of each ad |
| `python3 answer.py <run-dir> <key> "<text>"` | Answers as the shop owner; logs to `owner-answers-live.log` |
| `python3 ad_warnings.py <run-dir>/ads.json warnings.md` | Every red and grey warning; exits 1 on any red. Run it at the end of every run and report the reds to Julian before he grades |

## Comparing first messages with the one agent

Use `message` for the full first message, including the product link. The command sends
it as written, so the same text can be used in the comparison tool. With `message`
omitted, the first message is the `url`, with the style appended if `--style` is set.
A first message for our own batch runs gives the link and the idea and does not spell out
on-screen lines unless the shop gave them, because the Producer keeps given lines word for word
(the Dec 20 2026 batch's thin words came from first messages that did).

```json
[
  {"key": "n01-folding-mug", "url": "https://example.com/mug", "message": "https://example.com/mug\nShow how it folds."},
  {"key": "n02-desk-lamp", "url": "https://example.com/lamp"}
]
```

From the VM, run the comparison with the agreed budget and quality checks enabled.

```sh
python3 scripts/ad-runs/run.py /path/to/run-dir --name Comparison --pause-at 100
```

`ads.json` maps each key to its session ID. `run.json` records the Producer path in
`agent_paths` and preserves earlier entries. If a pre-cutover session has no recorded path,
the entry is `unknown`. Resuming skips ads already started. For a no-cost check from
`backend/`, run `uv run pytest -q tests/test_ad_run_script.py` with the VM API and backend
shell faked.
