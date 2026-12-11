"""Continue a copy of a chat that waits at its Ideas card with the checked-out code, stopping
before any clip is paid for (`bench_continue`, spec #1590).

For each try the saved chat is copied, the copy's card is answered as the API answers it
(agents.plan_card.answer, then the pause cleared and the Producer woken, as
chat.api.answer_plan_card does), and the Producer and its scene steps run in this process
until the Producer has stopped and nothing runs: no worker, beat or web server is needed.
STOP_BEFORE_FILMING is on throughout, so the film tool pays for no clip. Old and new code
start from the same Ideas, so a difference between their runs comes from the change.

The run keeps every starting and end picture each copy made, with its scene and the picture
check's verdict, `scenes.md` with each ad's scenes as the Producer wrote them, the cost split
into Claude and the rest, and the seconds. A try where the Producer stopped before every
scene had its picture (as when it asks the shop owner something) ends with its last words as
the error. The copies are deleted once the run is written, unless kept."""

import json
import logging
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest import mock

from django.apps import apps
from django.db import connection, transaction
from django.db.models import Model, Q
from django.test import override_settings
from django.utils import timezone

from adforge import file_store
from adforge.celery import app as celery_app
from agents import pause, plan_card, tasks
from agents.models import ToolCall
from chat import session_copy
from chat.models import Message, Session
from gateway.models import ModelCall
from jobs.models import Job, ProducedItem, Scene

from . import run_folder
from .listing import product_same
from .run_folder import Check, Item

logger = logging.getLogger(__name__)

PICTURES = (ProducedItem.Kind.STARTING_PICTURE, ProducedItem.Kind.END_PICTURE)
DRAW_TOOLS = ("draw_scene_picture", "make_end_picture")
SCENES_FILE = "scenes.md"
# Scene steps and Producers of every try run side by side, as several workers would.
MOST_AT_ONCE = 8


class Refused(Exception):
    """The run can't be made as asked; nothing was copied or sent."""


@dataclass
class _Try:
    number: int
    copy: Session
    started_at: datetime
    error: str | None = None
    pictures: list[ProducedItem] = field(default_factory=list)


def continue_from_ideas(
    session_id: str,
    *,
    label: str,
    out: Path,
    ideas: list[int] | None = None,
    times: int = 1,
    keep_copies: bool = False,
) -> tuple[Path, run_folder.Run]:
    """Copy chat `session_id` `times` times, answer each copy's open Ideas card (with the
    Producer's own picks, or with `ideas` by index), and let the Producer plan and draw with
    filming off; keep the run in `out`/`label`. Returns the folder and the run."""
    if times < 1:
        raise Refused("--times must be at least 1.")
    saved = Session.objects.filter(pk=session_id).first()
    if saved is None:
        raise Refused(f"No chat {session_id}.")
    if plan_card.open_card(saved) is None:
        raise Refused(
            "The chat has no open Ideas card to answer: bench_continue starts from a chat that "
            "waits at its Ideas card."
        )
    # Checked here, not by the copy, which would note its refusal on the saved chat.
    if (busy := session_copy.still_working(saved)) is not None:
        raise Refused(busy)
    try:
        folder = run_folder.new_folder(out, label)
    except ValueError as refused:
        raise Refused(str(refused)) from refused
    started = time.monotonic()
    worker = _Worker()
    tries: list[_Try] = []
    try:
        with override_settings(STOP_BEFORE_FILMING=True), worker.taking_the_work():
            for number in range(1, times + 1):
                tries.append(_start(number, saved, ideas))
            worker.run_until_quiet()
        for each in tries:
            each.error = each.error or _why_it_stopped_short(each.copy, each.started_at)
            each.pictures = _pictures_made(each.copy, each.started_at)
        run = _run(folder, saved, label, ideas, tries, seconds=time.monotonic() - started)
        run_folder.write(folder, run)
    finally:
        if not keep_copies:
            for each in tries:
                delete_copy(each.copy)
    return folder, run


def _start(number: int, saved: Session, ideas: list[int] | None) -> _Try:
    """Copy the saved chat and answer the copy's card as the API does, which wakes its
    Producer: its work is queued for the worker."""
    started_at = timezone.now()
    copy = session_copy.copy(saved)
    made = _Try(number, copy, started_at)
    card = plan_card.open_card(copy)
    assert card is not None, "A copy of a chat at its Ideas card has the card open"
    try:
        with transaction.atomic():
            message = (
                plan_card.answer(card, None)
                if ideas is None
                else plan_card.answer(card, {}, ideas=ideas)
            )
            pause.clear(copy, message)
            tasks.wake_producer(str(copy.pk))
    except (plan_card.NotOpen, plan_card.NotAChoice) as refused:
        made.error = f"The Ideas card refused the answer: {refused}"
    return made


class _Worker:
    """Runs, in this process, the Producer runs and scene steps the app hands to its Celery
    worker, side by side, until no work is left. Any other background task runs at once in
    the thread that asks for it."""

    def __init__(self) -> None:
        self._queued: list[Callable[[], None]] = []

    @contextmanager
    def taking_the_work(self) -> Iterator[None]:
        eager = celery_app.conf.task_always_eager
        celery_app.conf.task_always_eager = True
        try:
            with (
                mock.patch.object(tasks.run_producer, "delay", self._producer),
                mock.patch.object(tasks.run_scene_step, "delay", self._step),
            ):
                yield
        finally:
            celery_app.conf.task_always_eager = eager

    def _producer(self, session_id: str) -> None:
        self._queued.append(lambda: tasks.run_producer(session_id))

    def _step(self, step_id: int, **options: Any) -> None:
        self._queued.append(lambda: tasks.run_scene_step(step_id, **options))

    def run_until_quiet(self) -> None:
        running: set[Future[None]] = set()
        with ThreadPoolExecutor(max_workers=MOST_AT_ONCE) as pool:
            while True:
                while self._queued:
                    running.add(pool.submit(_on_its_own_connection, self._queued.pop(0)))
                if not running:
                    return
                finished, running = wait(running, return_when=FIRST_COMPLETED)
                for done in finished:
                    if (error := done.exception()) is not None:
                        logger.error("Bench work failed", exc_info=error)


def _on_its_own_connection(work: Callable[[], None]) -> None:
    try:
        work()
    finally:
        connection.close()


def _why_it_stopped_short(copy: Session, since: datetime) -> str | None:
    """None when the Producer stopped with every scene of every ad pictured; otherwise its
    last words to the shop owner since the try started (a question, or why it stopped)."""
    copy.refresh_from_db()
    if copy.producer_running or session_copy.running_steps(copy).exists():
        return "The work stopped while the chat was still marked as working."
    jobs = list(Job.objects.filter(session=copy))
    scenes = list(Scene.objects.filter(job__in=jobs).exclude(kind=Scene.Kind.TEXT))
    if jobs and all(job.scenes.exists() for job in jobs):
        if all(scene.current_picture() is not None for scene in scenes):
            return None
    said = (
        copy.messages.filter(role=Message.Role.AGENT, created_at__gte=since)
        .exclude(text="")
        .order_by("-seq")
        .values_list("text", flat=True)
        .first()
    )
    return said or "The Producer stopped before every scene had its picture."


def _pictures_made(copy: Session, since: datetime) -> list[ProducedItem]:
    return list(
        ProducedItem.objects.filter(job__session=copy, kind__in=PICTURES, created_at__gte=since)
        .select_related("job", "scene")
        .order_by("job__number", "scene__number", "kind", "created_at", "pk")
    )


def _check(picture: ProducedItem) -> Check:
    same = product_same(picture.ruling)
    if same is None:
        return Check()
    ruling: dict[str, Any] = picture.ruling or {}
    reason = ruling["answers"]["product_same"].get("says") or ""
    return Check(product_same="pass" if same else "fail", reason=str(reason))


def _items(folder: Path, tries: list[_Try]) -> list[Item]:
    items: list[Item] = []
    number = 0
    for each in tries:
        for picture in each.pictures:
            number += 1
            items.append(
                Item(
                    file=run_folder.keep_picture(folder, number, file_store.read(picture.file)),
                    kind="picture",
                    check=_check(picture),
                    try_number=each.number,
                    ad=picture.job.number,
                    scene=picture.scene.number if picture.scene else None,
                    what="end-picture"
                    if picture.kind == ProducedItem.Kind.END_PICTURE
                    else "picture",
                )
            )
        if each.error is not None:
            items.append(Item(file=None, kind="picture", try_number=each.number, error=each.error))
    return items


def _costs(tries: list[_Try]) -> dict[str, float]:
    """What the tries' model calls cost: Claude's turns, and every other paid call."""
    copies = [each.copy.pk for each in tries]
    calls = ModelCall.objects.filter(Q(session__in=copies) | Q(job__session__in=copies)).distinct()
    claude = other = Decimal(0)
    for call in calls:
        cost = call.cost_usd or Decimal(0)
        if call.provider == "anthropic" or call.model.startswith("claude"):
            claude += cost
        else:
            other += cost
    return {"claude": float(claude), "other": float(other)}


def _run(
    folder: Path,
    saved: Session,
    label: str,
    ideas: list[int] | None,
    tries: list[_Try],
    *,
    seconds: float,
) -> run_folder.Run:
    (folder / SCENES_FILE).write_text(scenes_text(tries))
    costs = _costs(tries)
    return run_folder.Run(
        label=label,
        command="continue",
        session=str(saved.pk),
        ad=None,
        scene=None,
        what="the Producer's picks" if ideas is None else f"ideas {','.join(map(str, ideas))}",
        commit=run_folder.commit(),
        times=len(tries),
        cost_usd=round(costs["claude"] + costs["other"], 6),
        seconds=round(seconds, 1),
        items=_items(folder, tries),
        cost_split=costs,
    )


def scenes_text(tries: list[_Try]) -> str:
    """Each try's ads and their scenes as the Producer wrote them, with the arguments of
    every draw call it made for each scene."""
    lines: list[str] = []
    for each in tries:
        lines.append(f"# Try {each.number}")
        if each.error:
            lines += ["", f"Stopped short: {each.error}"]
        draws = list(ToolCall.objects.filter(session=each.copy, tool__in=DRAW_TOOLS).order_by("pk"))
        for job in Job.objects.filter(session=each.copy).order_by("number"):
            lines += ["", f"## Ad {job.number}: {job.idea}".rstrip()]
            for scene in job.scenes.order_by("number"):
                lines += ["", f"### Scene {scene.number}", f"- Line: {scene.line or '(none)'}"]
                lines.append(f"- Shows: {scene.shows}")
                for call in draws:
                    if _for_scene(call, job, scene):
                        arguments = json.dumps(call.arguments, indent=2, ensure_ascii=False)
                        lines += [f"- {call.tool}:", "```json", arguments, "```"]
        lines.append("")
    return "\n".join(lines)


def _for_scene(call: ToolCall, job: Job, scene: Scene) -> bool:
    arguments = call.arguments or {}
    in_ad = call.job_id == job.pk if call.job_id else arguments.get("ad", 1) == job.number
    return in_ad and arguments.get("scene") == scene.number


def delete_copy(copy: Session) -> None:
    """Delete every row of `copy`: each row of any table that links to it, and so on. Its
    files stay, as the copy shares the saved chat's files. The links between its rows are
    checked when the transaction ends, by which time every row is gone, so the order of the
    deletes doesn't matter."""
    with transaction.atomic():
        for model, pks in _every_row_of(copy).items():
            model._base_manager.filter(pk__in=pks)._raw_delete(using="default")


def _every_row_of(session: Session) -> dict[type[Model], set[Any]]:
    """Like chat.session_copy.rows_of, over every table: rows the copy doesn't carry over,
    such as a picture's progress line, link to the session's rows too."""
    tables = apps.get_models(include_auto_created=True)
    found: dict[type[Model], set[Any]] = defaultdict(set)
    found[Session].add(session.pk)
    grew = True
    while grew:
        grew = False
        for model in tables:
            for link in model._meta.concrete_fields:
                targets = found.get(link.related_model) if link.is_relation else None  # type: ignore[arg-type]
                if not targets:
                    continue
                more = set(
                    model._base_manager.filter(**{f"{link.attname}__in": targets})
                    .exclude(pk__in=found[model])
                    .values_list("pk", flat=True)
                )
                if more:
                    found[model] |= more
                    grew = True
    return {model: pks for model, pks in found.items() if pks}
