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
