"""Prototype paste-by-default, change 1: every shop photo is tested for the real product when the
page is read, in the background, and the Producer reads per photo whether it can hold the
shop's real product before it writes the shots.

The test is the one use_shop_photo runs (`new_place_photo.in_scene_entry` then
`in_scene_verdict`): the cut-out model on the photo, and for a photo that isn't the product
alone the finder first (a small paid call, paid once per photo). The verdict is kept per photo,
so the go's text reads the same every time the conversation is read (ADR 0026); a photo with no
verdict yet when the go is read is tested there and then.

Throwaway code: never merged as it is.
"""

import json
import logging
import time
from typing import Any

from django.db import transaction

from adforge import file_store

from . import plan_form
from .models import Job

logger = logging.getLogger(__name__)

TIMES = "paste-ready/{product}-times.json"
# Advisory lock number for the background test (prototype; clear of job_locks' own).
PASTE_READY_LOCK = 9101


def _key(job: Job, number: int) -> str:
    return f"paste-ready/v2-{job.product_id}-{number}.json"


def _photos(job: Job, *, chosen_option: bool) -> list[Any]:
    from . import library_items
    from .library import Version, library_of

    items = (
        library_items.originals(job)
        if chosen_option
        else [item for item in library_of(job) if not isinstance(item.source, Version)]
    )
    return [item for item in items if library_items.is_original_shop_photo(item)]


def verdict_for(job: Job, item: object) -> dict[str, object]:
    """The kept verdict of the photo, tested now when it has none: {"verdict", "seconds"}."""
    from agents.scene_agent import new_place_photo

    key = _key(job, item.number)  # type: ignore[attr-defined]
    if file_store.exists(key):
        try:
            return dict(json.loads(file_store.read(key)))
        except OSError, ValueError:
            pass
    started = time.monotonic()
    try:
        entry = new_place_photo.in_scene_entry(job, item)  # type: ignore[arg-type]
        verdict = new_place_photo.in_scene_verdict(entry, job)
    except Exception as error:  # Throwaway: a failed test reads as a "no".
        logger.exception("Paste test of photo %s failed", item.number)  # type: ignore[attr-defined]
        verdict = f"{new_place_photo.BLOCKS} the test failed ({type(error).__name__})"
    found = {"verdict": verdict, "seconds": round(time.monotonic() - started, 1)}
    if not file_store.exists(key):
        file_store.save(key, json.dumps(found).encode())
    return found


def test_all(job_id: str) -> None:
    """Test every original shop photo of the job's product that has no verdict yet, and keep
    when the run started and ended (for the wait report)."""
    job = Job.objects.select_related("product").filter(pk=job_id).first()
    if job is None:
        return
    from . import job_locks

    started = time.time()
    tested = []
    # One run per product (a run already going tests the photos added meanwhile), and one
    # photo at a time on the machine: 16 runs at once starved the picture steps (Dec 13).
    with job_locks.try_one_at_a_time(PASTE_READY_LOCK, str(job.product_id)) as mine:
        if not mine:
            return
        while True:
            left = [
                item
                for item in _photos(job, chosen_option=False)
                if not file_store.exists(_key(job, item.number))
            ]
            if not left:
                break
            with job_locks.one_at_a_time(PASTE_READY_LOCK, "machine"):
                tested.append((left[0].number, verdict_for(job, left[0])))
    if not tested:
        return
    times_key = TIMES.format(product=job.product_id)
    runs = []
    if file_store.exists(times_key):
        try:
            runs = list(json.loads(file_store.read(times_key)))
        except OSError, ValueError:
            runs = []
        file_store.delete(times_key)
    runs.append(
        {
            "started": started,
            "ended": time.time(),
            "photos": [{"number": n, **v} for n, v in tested],
        }
    )
    file_store.save(times_key, json.dumps(runs).encode())


def test_soon(job: Job) -> None:
    """Queue `test_all` once this commits."""
    from . import tasks

    def queue() -> None:
        try:
            tasks.paste_ready_test.apply_async(args=(str(job.pk),), retry=False)
        except Exception as error:
            logger.warning("Paste test not queued: %s", error)

    transaction.on_commit(queue, robust=True)


def table(job: Job) -> str:
    """Per original shop photo of the chosen option: whether it can hold the real product. Never
    waits for a test (on the Dec 13 test box one took 40 to 545 s and held the Producer back):
    the first read keeps its text, so later reads match (ADR 0026); a photo not tested by then
    says so."""
    key = f"paste-ready/v2-{job.pk}-table.txt"
    if file_store.exists(key):
        try:
            return file_store.read(key).decode()
        except OSError:
            pass
    text = _table(job)
    if not file_store.exists(key):
        file_store.save(key, text.encode())
    return text


def _kept(job: Job, number: int) -> dict[str, object] | None:
    key = _key(job, number)
    if not file_store.exists(key):
        return None
    try:
        return dict(json.loads(file_store.read(key)))
    except OSError, ValueError:
        return None


def _table(job: Job) -> str:
    from agents.scene_agent import new_place_photo

    lines = []
    for item in _photos(job, chosen_option=True):
        kept = _kept(job, item.number)
        if kept is None:
            lines.append(
                f"Library photo {item.number}: not tested yet; use_shop_photo with "
                "real_product_in_scene tests it when called."
            )
            continue
        verdict = str(kept["verdict"])
        if verdict.startswith(new_place_photo.BLOCKS) and not verdict.endswith(
            new_place_photo.NOTHING_CUT
        ):
            # Not judged (finder missed, cut-out failed, test crashed): still usable.
            lines.append(
                f"Library photo {item.number}: not judged yet; use_shop_photo with "
                "real_product_in_scene tests it again when called."
            )
            continue
        if verdict.startswith(new_place_photo.BLOCKS):
            said = f"can't hold the real product: {new_place_photo.verdict_words(verdict)}."
        elif verdict:
            said = f"can hold the real product: {new_place_photo.verdict_words(verdict)}."
        else:
            said = "can hold the real product, whole, in any shot that sees it from this side."
        lines.append(f"Library photo {item.number}: {said}")
    if not lines:
        return ""
    return (
        "Code cut the product out of every shop photo when the page was read and tested it "
        "for use_shop_photo with real_product_in_scene. Before writing the shots: a shot that "
        "shows the product holds the shop's real product when it sees the product from the "
        "side one of these photos shows. " + plan_form.SHOTS_FROM_PHOTOS + "\n" + "\n".join(lines)
    )
