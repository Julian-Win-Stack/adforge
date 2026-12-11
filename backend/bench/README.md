# The test bench

A developer tool that redoes one step of a saved chat, so an idea is tested in minutes, not with
a new chat from a product link (spec #1590). Nothing in it is shown to shop owners. Every
command but `bench_sheet` runs only where `BENCH_ALLOWED=1` is set and never where
`AD_LIMIT_FROM` is set (`bench/safety.py`). No command changes a saved chat.

Every command writes a run folder (`bench/run_folder.py`); `bench_sheet` lays two or more runs
side by side.

## Redo a picture step with your code

```sh
uv run python manage.py bench_redo --session <id> --ad 1 --scene 2 --what picture \
    --label new --times 5 --out /tmp/bench
uv run python manage.py bench_sheet /tmp/bench/main /tmp/bench/new
```

Each try runs on its own copy of the chat, deleted when the run is written (`--keep-copies`
keeps them to open in the app). `same_as_saved` in `run.json` says whether your code sent the
saved prompt and reference pictures; `differences` lists the lines and pictures that changed.
Run it on `main` first for the "before". A deleted copy takes its model call records with it,
so what a run cost is kept only in its `run.json` (`cost_usd`).

## Film a clip again, or join an ad again

```sh
uv run python manage.py bench_redo --session <id> --ad 1 --scene 2 --what clip \
    --label new --out /tmp/bench
uv run python manage.py bench_redo --session <id> --ad 1 --what join --label joined --out /tmp/bench
```

`--what clip` films the scene again from the starting picture of its current clip, with that
clip's saved film arguments, and waits for the video model (2 tries by default, each a paid
clip). The clips go to `clips/NN.mp4`; `same_as_saved` compares what the video API was sent
(the clip's sent list and the video request) with the saved clip's, and `check` holds the clip
judge's ruling on the product when it ran. `--what join` joins the ad again from its saved
clips with your code: no paid call, one try, the video in `clips/01.mp4` and its length and
each scene's played seconds in `run.json`. `bench_sheet` shows a clip as its first, middle and
last frame, and prints a join's length and played seconds. A set saved with `--no-clips` can't
do either, and says so.

## Go on from a chat's Ideas card with your code

For a change to what the Producer is told: start from a saved chat that waits at its open
Ideas card. Each try copies it, answers the card (the Producer's own picks, or `--ideas`), and
lets the Producer plan and draw with your code in the command's own process, filming off
(`STOP_BEFORE_FILMING`), so no clip is paid for. Stop any Celery worker on the machine first:
the command refuses while one answers, as it would carry a copy on with filming on.

```sh
uv run python manage.py bench_continue --session <id> --label new --out /tmp/bench
uv run python manage.py bench_sheet /tmp/bench/main /tmp/bench/new
```

The run keeps every picture each try drew (an item each, with its `try_number`, `ad`, `scene`
and check verdict), `scenes.md` with the scenes and draw calls the Producer wrote, and
`cost_split` (Claude and the rest). A try that ended with a scene unpictured, as when the
Producer asks the shop owner something, ends with its last words as the `error`.

## Try a new step on a saved chat's pictures

`bench/new_steps.py` hands a saved chat's pictures to a function that did not exist when the
chat was saved, and keeps what it made as a run `bench_sheet` reads.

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


flagged = list(new_steps.saved_pictures("<session id>", flagged=True))
new_steps.record_run(
    [(saved, redraw(saved)) for saved in flagged], label="redraw", out=Path("/tmp/bench")
)
```

Each `SavedPicture` has its ad, scene, `what` (picture or end-picture), file, the reference
pictures its request sent, and the picture check's verdict.
