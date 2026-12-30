# Fast tests: the test bench

Read this before testing any idea about how ads are made: a prompt, a picture or video step, a check, what the Producer is told. The bench redoes one step of a saved chat with the checked-out code, so an idea is answered in minutes for cents instead of a new chat from a product link (30 to 40 minutes and $15 to $30 for three ads). It runs on any machine with the repo, a Postgres and the paid keys: a laptop or a cloud coding container. It needs no deployed machine.

The printed lines below (`#`) are real output from the bench's own tests, where every paid service is faked: real runs cost and take what the table says.

Code: `backend/bench/` (spec #1590). Every command but `bench_sheet` refuses unless `BENCH_ALLOWED=1` is set, and refuses where `AD_LIMIT_FROM` is set (a machine that serves shop owners). No command changes a saved chat; all work happens in copies.

## The rule: cheapest test first

Julian, Dec 11 2026. Use the cheapest level that answers the question; move up only when the level below cannot answer it.

| Level | Command | For | Time and cost |
|---|---|---|---|
| 1. One step on saved chats | `bench_resend` | other words or pictures for a picture, no code change | about a minute, cents, no Claude cost |
| | `bench_redo` | a starting picture, an end picture, a clip or the join, with the checked-out code | minutes; cents for pictures, a few dollars for clips, nothing for a join |
| 2. From the Ideas card, filming off | `bench_continue` | what the Producer is told | about 10 minutes, about $5 |
| 3. One full ad | `scripts/ad-runs/start_chat.py` | confirming motion, only at the end | about 15 minutes an ad |

Three rules of method, each from a failure on Dec 11 2026:

- **Compare against what the app does today**: a `bench_resend` with no edit, or a `bench_redo` on `main`. A hand-written "before" request misled a test that day: it lacked the real-size line the app adds.
- **At least 5 tries a side for pictures.** The picture model draws a different picture each time; 3 pictures a side showed a gain that 10 did not.
- **A new model call gets one real, cents-level try on saved pictures** (the helper for new steps below) before any paid chat. A faked run cannot show what a real model answers: a faked box hid a real one 5 times too big.

## Set up a machine

```sh
scripts/bench/setup.sh [set folder]
```

It installs what is missing (uv and the backend's Python, ffmpeg, Postgres 16), makes the `adforge_bench` database, migrates it, loads the set when one is given, and prints the lines to paste into every shell that runs the bench (`DATABASE_URL`, `MEDIA_ROOT`, `BENCH_ALLOWED=1`, `unset AD_LIMIT_FROM`). Safe to run again. Paid keys are read from the environment as the app reads them (`.env.example`). Run every command below from `backend/`.

## Get saved chats

A **set** is one folder holding chosen chats as a database dump plus their files. It keeps loading after later migrations. Sets live outside the repo: the repo is public and the files are shop photos, so the folder is always an argument.

From a test machine, over the app's own address (read its `ADFORGE_MACHINE_KEY` once; see `docs/azure.md`, "Reading a test machine from elsewhere"):

```sh
BENCH_ALLOWED=1 ADFORGE_MACHINE_KEY=<key> uv run python manage.py bench_fetch https://<SITE_ADDRESS> <chat id> <new folder> [--no-clips] [--while-working]
# Fetched 2,662,400 bytes in 0.7 s into <new folder>.
```

On the machine that holds the chats:

```sh
uv run python manage.py bench_save <new folder> --session <id> [--session <id> ...] [--no-clips]
# Saved 1 chat(s) to <new folder>: 192 rows, 179 file(s), without clips (4 video file(s) left out).
# c622a870-...  Make an ad for https://shop.example/products/mug
```

`--no-clips` leaves the videos out for a set used only for pictures. A chat waiting at its Ideas card is marked `waits at its Ideas card` in that list.

Load a set into a bench database that holds no chat yet (everything else in it is replaced):

```sh
uv run python manage.py bench_load <set folder>
# Loaded 1 chat(s):
# fa0ef282-...  Make an ad for https://shop.example/products/mug
```

## Find the step to test

```sh
uv run python manage.py bench_list <chat id> [--flagged]
# Ad 1 (223cffd9-...)
#   Scene 2: Hand-thrown, holds 350 ml, and dishwasher safe too. At home, every day.
#     358 clip v1: tool call 663 (film), current; check None
#     355 starting_picture v1: tool call 660 (draw_scene_picture), current; check failed, product same FAIL
```

Every ad, scene, starting picture, end picture and clip, with its id, the tool call that made it and the picture check's verdict. `--flagged` keeps only pictures the check failed on the product looking the same.

## Level 1: re-send a saved picture request

Sends the request the app saved for that picture again, as it was sent, with any edits, `--times` times at once (default 5), and checks each new picture the way the saved one was checked.

```sh
uv run python manage.py bench_resend 355 --label old --out /tmp/bench
uv run python manage.py bench_resend 355 --label new --append "The pendant is 2 cm tall." --out /tmp/bench
# (printed by a faked run with --times 2)
# /tmp/bench/new
# new, 2 tries, product same: 1 of 1, 1 failed, $0.01, 0 s, 2 of 2 differ from the saved request
```

Edits: `--replace OLD NEW` (OLD found exactly once; may be repeated), `--append TEXT`, `--prompt-file PATH` (the whole prompt), `--drop-picture N` (reference picture N, from 1), `--add-picture PATH LINE` (sent last, LINE added at the prompt's end). The `old` run with no edit is the true "before".

## Level 1: redo a step with your code

Each try copies the chat and runs that scene's step again with its saved arguments and the checked-out code. Run it on `main` first for the "before", then on your branch.

```sh
uv run python manage.py bench_redo --session <id> --ad 1 --scene 2 --what picture --label main --out /tmp/bench
# (printed by a faked run with --times 3)
# /tmp/bench/main
# main, 3 tries, product same: 0 of 3, $0.05, 3 s, 0 of 3 differ from the saved request
```

- `--what picture` or `end-picture`: default 5 tries, at most 8 at once. `same_as_saved` in `run.json` says whether your code sent the saved prompt and reference pictures; `differences` lists what changed.
- `--what clip`: films the scene again from its current clip's starting picture with its saved film arguments; default 2 tries, each a paid clip. `--what join` (no `--scene`): joins the ad again from its saved clips; one try, no paid call. Both need a set saved with clips. (Ticket #1596; check `bench_redo --help` on your checkout.)
- `--keep-copies` keeps each try's copy to open in the app, and prints `Copy kept: <id>`.
- A refusal or failure lands in the try's `error`; the other tries finish.

## Level 1: try a new step on saved pictures

For a step that did not exist when the chat was saved (for example "redraw the product when the check flags it"): `bench/new_steps.py` hands a saved chat's pictures to your function and records what it made as a run.

```python
# uv run python manage.py shell
from pathlib import Path

from adforge import file_store
from bench import new_steps


def redraw(saved: new_steps.SavedPicture) -> new_steps.Made:
    try:
        picture = my_redraw(file_store.read(saved.file), saved.references)  # your new step
    except Exception as error:
        return new_steps.Made(error=str(error))
    return new_steps.Made(data=picture)


flagged = list(new_steps.saved_pictures("<chat id>", flagged=True))
new_steps.record_run([(saved, redraw(saved)) for saved in flagged], label="redraw", out=Path("/tmp/bench"))
```

Each `SavedPicture` has its ad, scene, `what` (picture or end-picture), file, the reference pictures its request sent, and the picture check's verdict. Call the real model here: this is the cents-level try the third rule asks for.

## Level 2: go on from the Ideas card

For a change to what the Producer is told. Start from a saved chat waiting at its open Ideas card. Each try copies it, answers the card (the Producer's own picks, or `--ideas 0,2`), and lets the Producer plan and draw with your code in the command's own process, filming off (`STOP_BEFORE_FILMING`). Stop any Celery worker on the machine first: the command refuses while one answers.

```sh
uv run python manage.py bench_continue --session <id> --label new [--ideas 0,1,2] [--times 1] --out /tmp/bench
# /tmp/bench/new
# new, 1 tries, product same: 0 of 2, $0.06 (Claude $0.02), 1 s
```

The run keeps every picture each try drew with its check verdict, `scenes.md` (the scenes and draw calls the Producer wrote) and the cost split. A try where the Producer asked the shop owner something ends with its words as the `error`. For the clothes ad, use a card saved after Dec 30 2026 (#2171): an older idea keeps the older words, so a comparison on it shows no change.

## Report the result

```sh
uv run python manage.py bench_sheet /tmp/bench/old /tmp/bench/new [--out sheet.jpg]
# old, 2 tries, product same: 2 of 2, $0.03, 0 s, 0 of 2 differ from the saved request
# new, 2 tries, product same: 1 of 1, 1 failed, $0.01, 0 s, 2 of 2 differ from the saved request
# sheet.jpg
```

One JPEG, a row per run (first run on top); a failed try is an empty cell with its error's first words; a clip shows its first, middle and last frame. Runs from several chats give one sheet per chat. Post the sheet and the printed lines in the chat message; no page unless Julian asks for one.

Every run is one folder `<out>/<label>/`: `run.json` (label, command, chat, commit and whether the tree was dirty, times, cost, seconds, and per try its file, check, `same_as_saved`, `differences` and `error`) beside `pictures/` or `clips/`.

## Limits

- The picture check's count is a hint: it misses some bad pictures. Only Julian judges ads.
- Clips take the video model's minutes, so level 1 for a clip is slower than for a picture.
- A deleted copy takes its model call records with it; a run's cost lives only in its `run.json`.
- Picture pacing is counted per database (`docs/rate-limits.md`), so a bench paces itself apart from deployed machines but shares the same OpenAI account limit.
- Not covered: the page read, the Ideas card itself, voice, music and on-screen words; answering questions the Producer asks mid-run.
