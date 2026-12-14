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
from chat.models import Message

from . import plan_form
from .models import Job

logger = logging.getLogger(__name__)

TIMES = "paste-ready/{product}-times.json"
# Advisory lock number for the background test (prototype; clear of job_locks' own).
PASTE_READY_LOCK = 9101
# Photos split at once per product (API calls only: the vision model and SAM 3).
SPLIT_AT_ONCE = 4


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
    """Split every original shop photo of the job's product into its separate things
    (jobs.photo_pieces), a few at once, so the photo list can name each photo's pieces. Replaces
    the old paste test here (design thread, Dec 14): the cut-out itself is made when
    use_shop_photo is called."""
    job = Job.objects.select_related("product").filter(pk=job_id).first()
    if job is None:
        return
    from concurrent.futures import ThreadPoolExecutor

    from . import job_locks, photo_pieces

    with job_locks.try_one_at_a_time(PASTE_READY_LOCK, str(job.product_id)) as mine:
        if not mine:
            return
        left = [
            item
            for item in _photos(job, chosen_option=False)
            if photo_pieces.kept(item.file) is None
        ]
        with ThreadPoolExecutor(SPLIT_AT_ONCE) as pool:
            list(pool.map(lambda item: _split_one(job, item), left))


def _split_one(job: Job, item: Any) -> None:
    """Split one shop photo into its things (kept per photo); a failure is a developer notice."""
    from django.db import close_old_connections

    from . import notices, photo_pieces

    close_old_connections()
    try:
        photo_pieces.split(job, item.file, item.number)
    except Exception as error:
        logger.warning("Photo %s not split: %s", item.number, error)
        notices.post_notice(
            job,
            notices.PHOTO_SPLIT_FAILED,
            f"Library photo {item.number} wasn't split into its separate things: {error}",
            Message.Level.INFO,
        )
    finally:
        close_old_connections()


# Prototype (design thread, Dec 14): the list is built once, so the photos not split yet are
# split right there, this long at most, so its Pieces lines are there when the shots are written.
SPLIT_WAIT_SECONDS = 120


def _split_the_rest(job: Job, items: list[Any]) -> None:
    """Split, 4 at once, every photo of `items` with no kept split; stop waiting after
    SPLIT_WAIT_SECONDS (a split still running finishes and is kept for later)."""
    from concurrent.futures import ThreadPoolExecutor, wait

    from . import photo_pieces

    left = [item for item in items if photo_pieces.kept(item.file) is None]
    if not left:
        return
    pool = ThreadPoolExecutor(SPLIT_AT_ONCE)
    try:
        wait(
            [pool.submit(_split_one, job, item) for item in left],
            timeout=SPLIT_WAIT_SECONDS,
        )
    finally:
        pool.shutdown(wait=False)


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
    """Every original shop photo of the chosen option as usable, with what it shows, at once:
    the background test only makes the paste faster (Julian Dec 14, edge case 8); a photo whose
    product can't be cut is told when use_shop_photo is called."""
    from . import photo_pieces

    lines = []
    photos = _photos(job, chosen_option=True)
    try:
        _split_the_rest(job, photos)
    except Exception as error:
        logger.warning("Photos not split before the list: %s", error)
    for item in photos:
        line = f"Library photo {item.number}: usable; shows {item.label.rstrip('.')}."
        try:
            pieces = photo_pieces.kept(item.file)
        except Exception:
            pieces = None
        if pieces:
            line = f"{line} {photo_pieces.words(pieces)}".rstrip()
            line = f"{line} {photo_pieces.covered(pieces)}".rstrip()
        else:
            line = f"{line} Its pieces are not read yet: use_shop_photo's answer names them."
        lines.append(line)
    if not lines:
        return ""
    return (
        "Every shop photo below can hold the shop's real product in a shot "
        "(use_shop_photo with real_product_in_scene; code cuts the product out of it when the "
        "picture is made). Before writing the shots: a shot that shows the product holds the "
        "shop's real product when it sees the product the way one of these photos shows it. "
        + plan_form.SHOTS_FROM_PHOTOS
        + " A photo of several separate things of the product lists them as its pieces, by "
        "letter: use_shop_photo pastes every piece together as photographed, or only those "
        "named in photo_pieces; the photo's props never come along." + "\n" + "\n".join(lines)
    )
