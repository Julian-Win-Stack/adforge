"""Try a step that didn't exist when a chat was saved on that chat's real pictures.

`saved_pictures` yields a saved chat's starting and end pictures (all, or only those the
picture check failed on the product looking the same), each with its scene, its file, the
reference pictures its request sent and the check's verdict. `record_run` keeps whatever a
caller made from each as a run (`command: custom`) that `bench_sheet` reads. See the bench's
README for an example."""

import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from jobs.models import Job, ProducedItem

from . import run_folder
from .listing import check_of, scene_items
from .resend import WHAT, Refused, request_of, saved_call
from .run_folder import Check, Item

PICTURES = (ProducedItem.Kind.STARTING_PICTURE, ProducedItem.Kind.END_PICTURE)


@dataclass(frozen=True)
class SavedPicture:
    """One picture of a saved chat."""

    session: str
    ad: int
    scene: int
    # "picture" for a starting picture, "end-picture" for an end picture.
    what: str
    item_id: int
    # Its key in the file store: adforge.file_store.read(file) gives its bytes.
    file: str
    # The file-store keys of the reference pictures its request sent, in the order sent;
    # empty when no saved request made it (such as a fitted shop photo).
    references: tuple[str, ...]
    check: Check


@dataclass(frozen=True)
class Made:
    """What a caller's step made from one saved picture: the picture's bytes, or the error
    that stopped it; and, if the caller checked it, the verdict."""

    data: bytes | None = None
    check: Check | None = None
    error: str | None = None


def saved_pictures(session_id: str, *, flagged: bool = False) -> Iterator[SavedPicture]:
    """Every starting and end picture of the chat, ad by ad and scene by scene; with
    `flagged`, only those the picture check failed on the product looking the same."""
    for job in Job.with_dropped.filter(session_id=session_id).order_by("number", "created_at"):
        for scene in job.scenes.order_by("number"):
            for listed in scene_items(scene):
                item = listed.item
                if item.kind not in PICTURES or (flagged and not listed.flagged()):
                    continue
                try:
                    references = request_of(saved_call(item)).pictures
                except Refused:
                    references = ()
                yield SavedPicture(
                    session=str(session_id),
                    ad=job.number,
                    scene=scene.number,
                    what=WHAT[ProducedItem.Kind(item.kind)],
                    item_id=item.pk,
                    file=item.file,
                    references=references,
                    check=check_of(item.ruling),
                )


def record_run(
    made: Iterable[tuple[SavedPicture, Made]],
    *,
    label: str,
    out: Path,
    cost_usd: float = 0.0,
    seconds: float | None = None,
) -> Path:
    """Keep what a step made from each saved picture as the run `out`/`label`, in the bench's
    run folder format with `command: custom`. Returns the folder. The run's ad, scene and
    what are those of the first picture when every picture shares them, else blank."""
    started = time.monotonic()
    tries = list(made)
    if not tries:
        raise ValueError("Nothing was made, so there is no run to keep.")
    folder = run_folder.new_folder(out, label)
    items = [
        Item(
            file=run_folder.keep_picture(folder, number, one.data)
            if one.data is not None
            else None,
            kind="picture",
            check=one.check or Check(),
            error=one.error if one.data is None else None,
        )
        for number, (_, one) in enumerate(tries, start=1)
    ]

    def shared[T](values: list[T]) -> T | None:
        return values[0] if len(set(values)) == 1 else None

    saved = [picture for picture, _ in tries]
    sessions = {picture.session for picture in saved}
    if len(sessions) != 1:
        raise ValueError("A run holds the pictures of one chat; record one run per chat.")
    run = run_folder.Run(
        label=label,
        command="custom",
        session=sessions.pop(),
        ad=shared([picture.ad for picture in saved]),
        scene=shared([picture.scene for picture in saved]),
        what=shared([picture.what for picture in saved]) or "",
        commit=run_folder.commit(),
        times=len(items),
        cost_usd=cost_usd,
        seconds=round(time.monotonic() - started if seconds is None else seconds, 1),
        items=items,
    )
    run_folder.write(folder, run)
    return folder
