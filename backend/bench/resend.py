"""Send the saved request that drew a picture again, unchanged or with a small edit, several
times at once, and check each new picture as the saved one was checked (`bench_resend`).

The saved request (gateway.models.ModelCall.handoff, written by gateway.gateway.edit_picture
or draw_picture) is what the app really sent, so a re-send with no edit is the true "before".
New calls go through the gateway, so they are paced, recorded and priced as in the app; they
are recorded with no session, ad or tool call, so the saved chat never changes."""

import difflib
import io
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import PIL.Image
from django.db import connection

from adforge import file_store
from agents.scene_agent.picture_check import (
    PictureCheckAnswers,
    PictureCheckHandoff,
    StartingPictureAnswers,
    StartingSceneHandoff,
)
from gateway import catalog, gateway
from gateway.models import ModelCall
from gateway.types import Image
from jobs.models import ProducedItem

from . import run_folder
from .run_folder import Check, Item

CHECK_PURPOSE = "check_scene_picture"

# What each kind of picture is called in a run's `what`.
WHAT = {
    ProducedItem.Kind.STARTING_PICTURE: "picture",
    ProducedItem.Kind.END_PICTURE: "end-picture",
}


class Refused(Exception):
    """The re-send can't be made as asked; nothing was sent."""


@dataclass(frozen=True)
class Request:
    """A picture request as the gateway takes it."""

    purpose: str
    prompt: str
    pictures: tuple[str, ...]
    quality: str | None
    size: str | None
    # Drawn at the first picture's shape: the saved request was, as it left no size and
    # the picture made isn't drawn at the usual size (gateway.edit_picture's keep_shape).
    keep_shape: bool = False


@dataclass(frozen=True)
class Edits:
    """What to change in the saved request, applied in this order: the whole prompt from a
    file, each text replaced, text appended, pictures dropped (by their number in the saved
    request, from 1), pictures added at the end, each with a line appended to the prompt."""

    prompt_file: Path | None = None
    replace: tuple[tuple[str, str], ...] = ()
    append: str | None = None
    drop: tuple[int, ...] = ()
    add: tuple[tuple[Path, str], ...] = ()

    def any(self) -> bool:
        return bool(self.prompt_file or self.replace or self.append or self.drop or self.add)


@dataclass
class _Try:
    number: int
    key: str | None = None
    error: str | None = None
    check: Check = field(default_factory=Check)


def saved_call(picture: ProducedItem) -> ModelCall:
    """The succeeded model call whose output is `picture`'s file: for a picture whose product
    code redrew (agents/scene_agent/product_redraw.py), the drawing before the redraw."""
    redraw = (picture.sent or {}).get("product_redraw") or {}
    file = redraw["first_file"] if redraw.get("file") == picture.file else picture.file
    call = (
        ModelCall.objects.filter(outcome=ModelCall.Outcome.SUCCEEDED, output__file=file)
        .order_by("-pk")
        .first()
    )
    if not picture.file or call is None:
        raise Refused(f"No saved picture request made item {picture.pk}'s file.")
    return call


def _ratio(size: str) -> float:
    width, height = (int(side) for side in size.split("x"))
    return width / height


def _kept_shape(call: ModelCall, pictures: tuple[str, ...]) -> bool:
    """Whether `call` drew at its first picture's shape (gateway.edit_picture's keep_shape),
    which its handoff doesn't say: so when the picture it made is nearer that shape than the
    usual tall one. The picture model draws at the size asked, so the two never tie unless
    they are the same shape, and then either is sent the same."""
    with PIL.Image.open(io.BytesIO(file_store.read(pictures[0]))) as first:
        shaped = catalog.edit_size(*first.size)
    if shaped == gateway.EDIT_SIZE:
        return False
    with PIL.Image.open(io.BytesIO(file_store.read((call.output or {})["file"]))) as made:
        drawn = made.width / made.height

    def off(size: str) -> float:
        return abs(math.log(drawn / _ratio(size)))

    return off(shaped) < off(gateway.EDIT_SIZE)


def request_of(call: ModelCall) -> Request:
    """The request `call` saved, as it was sent."""
    handoff: dict[str, Any] = call.handoff
    pictures = tuple(handoff.get("pictures") or ())
    size = handoff.get("size")
    return Request(
        purpose=call.purpose,
        prompt=handoff["prompt"],
        pictures=pictures,
        quality=handoff.get("quality"),
        size=size,
        keep_shape=bool(pictures) and size is None and _kept_shape(call, pictures),
    )


def edited(request: Request, edits: Edits, *, label: str) -> Request:
    """`request` with `edits` made. A text to replace must be found exactly once."""
    prompt = request.prompt
    if edits.prompt_file is not None:
        prompt = edits.prompt_file.read_text()
    for old, new in edits.replace:
        found = prompt.count(old)
        if found != 1:
            raise Refused(
                f"--replace text is found {found} times in the prompt, not once: {old!r}\n"
                f"The prompt:\n{prompt}"
            )
        prompt = prompt.replace(old, new)
    if edits.append:
        prompt = f"{prompt.rstrip()}\n{edits.append}"
    for number in edits.drop:
        if not 1 <= number <= len(request.pictures):
            raise Refused(
                f"--drop-picture {number}: the saved request has {len(request.pictures)} pictures."
            )
    pictures = [
        key for number, key in enumerate(request.pictures, start=1) if number not in edits.drop
    ]
    for path, line in edits.add:
        pictures.append(file_store.save(f"bench/{label}/{path.name}", path.read_bytes()))
        prompt = f"{prompt.rstrip()}\n{line}"
    if request.pictures and not pictures:
        raise Refused("The saved request was made from pictures; keep at least one.")
    return replace(request, prompt=prompt, pictures=tuple(pictures))


def differences(saved: Request, sent: Request) -> list[str]:
    """Each prompt line and picture of `sent` not in `saved` ("+ ...") and of `saved` not in
    `sent` ("- ..."), in prompt order, then any other setting that differs."""
    changed = [
        line
        for line in difflib.ndiff(saved.prompt.splitlines(), sent.prompt.splitlines())
        if line.startswith(("- ", "+ "))
    ]
    changed += [
        f"{line[:2]}picture: {line[2:]}"
        for line in difflib.ndiff(list(saved.pictures), list(sent.pictures))
        if line.startswith(("- ", "+ "))
    ]
    for setting in ("purpose", "quality", "size", "keep_shape"):
        before, after = getattr(saved, setting), getattr(sent, setting)
        if before != after:
            changed.append(f"{setting}: {before} -> {after}")
    return changed


def saved_check(picture_file: str) -> ModelCall | None:
    """The newest picture check of `picture_file`, if it was checked: the check shows the
    picture it checks first, and an end picture's check shows its starting picture after it,
    so only the first picture shown counts."""
    return (
        ModelCall.objects.filter(
            purpose=CHECK_PURPOSE,
            outcome=ModelCall.Outcome.SUCCEEDED,
            images__0__key=picture_file,
        )
        .select_related("system_prompt")
        .order_by("-pk")
        .first()
    )


def check_again(saved: ModelCall, saved_file: str, new_file: str) -> Check:
    """Ask the picture check about `new_file` as `saved` asked it about `saved_file`: the same
    instructions, handoff and pictures, with the new picture in the saved one's place."""
    starting = "scene_kind" in saved.handoff
    handoff = (StartingSceneHandoff if starting else PictureCheckHandoff).model_validate(
        saved.handoff
    )
    output: type[PictureCheckAnswers] = StartingPictureAnswers if starting else PictureCheckAnswers
    answer = gateway.call_model(
        job=None,
        purpose=saved.purpose,
        instructions=saved.system_prompt.instructions if saved.system_prompt else "",
        handoff=handoff,
        output=output,
        images=[
            Image(
                label=shown["label"], key=new_file if shown["key"] == saved_file else shown["key"]
            )
            for shown in saved.images
        ],
    )
    return Check(
        product_same="pass" if answer.product_same.passes else "fail",
        reason=answer.product_same.says,
    )


def _send(request: Request) -> str:
    if not request.pictures:
        return gateway.draw_picture(
            job=None,
            purpose=request.purpose,
            prompt=request.prompt,
            quality=request.quality,  # type: ignore[arg-type]
        )
    return gateway.edit_picture(
        job=None,
        purpose=request.purpose,
        prompt=request.prompt,
        pictures=request.pictures,
        keep_shape=request.keep_shape,
        quality=request.quality,  # type: ignore[arg-type]
        size=request.size,
    )


def said(error: Exception) -> str:
    """An error in its own words, or its kind when it has none."""
    return str(error) or type(error).__name__


def resend(
    picture_id: int, *, label: str, times: int, edits: Edits, out: Path
) -> tuple[Path, run_folder.Run]:
    """Send the saved request for picture `picture_id`, with `edits`, `times` times at once;
    check each new picture; keep the run in `out`/`label`. Returns the folder and the run."""
    if times < 1:
        raise Refused("--times must be at least 1.")
    picture = ProducedItem.objects.select_related("job", "scene").filter(pk=picture_id).first()
    if picture is None:
        raise Refused(f"No picture {picture_id}.")
    call = saved_call(picture)
    saved = request_of(call)
    sent = edited(saved, edits, label=label)
    check = saved_check(picture.file)
    try:
        folder = run_folder.new_folder(out, label)
    except ValueError as refused:
        raise Refused(str(refused)) from refused
    calls = run_folder.CallsMade()
    started = time.monotonic()

    def one_try(number: int) -> _Try:
        made = _Try(number)
        try:
            with calls.watching():
                try:
                    made.key = _send(sent)
                except Exception as error:
                    made.error = said(error)
                    return made
                if check is None:
                    made.check = Check(reason="The saved picture was never checked.")
                    return made
                try:
                    made.check = check_again(check, picture.file, made.key)
                except Exception as error:
                    made.check = Check(reason=f"The check failed: {said(error)}")
            return made
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=times) as pool:
        tries = list(pool.map(one_try, range(1, times + 1)))

    changed = differences(saved, sent)
    # An edit that changes nothing sent, such as replacing words with themselves, is still
    # an edited run, never the saved "before".
    same = not edits.any() and not changed
    items = [
        Item(
            file=run_folder.keep_picture(folder, made.number, file_store.read(made.key))
            if made.key
            else None,
            kind="picture",
            check=made.check,
            same_as_saved=same,
            differences=changed,
            error=made.error,
        )
        for made in tries
    ]
    run = run_folder.Run(
        label=label,
        command="resend",
        session=str(picture.job.session_id),
        ad=picture.job.number,
        scene=picture.scene.number if picture.scene else None,
        what=WHAT.get(ProducedItem.Kind(picture.kind), picture.kind),
        commit=run_folder.commit(),
        times=times,
        cost_usd=calls.cost_usd(),
        seconds=round(time.monotonic() - started, 1),
        items=items,
    )
    run_folder.write(folder, run)
    return folder, run
