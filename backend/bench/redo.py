"""Redo one scene's starting or end picture step with the checked-out code on copies of a saved
chat (`bench_redo`), and say whether the code sent the saved request.

Each try gets its own copy of the chat (bench/copies.py), so tries never feed each other.
In the copy, the tool call that made the scene's current picture is made again with its saved
arguments, run as the Producer loop runs a tool (agents/loop.py:_run), and the scene step it
starts is worked here, in this process, by its own work function (agents/tasks.py:STEP_WORK),
never by a worker. The work function draws, checks and keeps the picture, so everything the
code does after a draw runs too.

Before the repeat, the copy is made ready, so the repeat isn't refused for a reason that has
nothing to do with the test (see `_ready`):

- The saved tool call already has its step, and a repeat of it would hand back the old
  picture (DrawScenePicture.run, draw_starting_picture): a new tool call row with the same
  arguments is made.
- The scene's picture tries may be used up (draw_starting_picture, starting_picture_limit,
  make_end's end_picture_limit): each of the scene's runs in the copy is given one more.
- A finished scene may have used its four clip tries, which refuses any new run of work on
  it (one_agent_scenes.run_for_making, ClipTriesUsed): the copy's runs count no clips.
- The copy is idle and not paused (session_copy.copy); a hold the saved chat was in is lifted.
- A scene already holding a clip, or a finished ad, refuses nothing on its own: the redo is
  made like any new picture of a finished scene.

A refusal that remains is the try's `error`, in the app's own words."""

import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

from django.db import connection
from django.db.models import F
from django.db.models.functions import Greatest
from django.utils import timezone

from adforge import file_store
from agents import loop, one_agent_scenes, tasks
from agents.models import ToolCall
from agents.producer import PRODUCER
from agents.scene_agent import make_end_picture
from chat import session_copy
from chat.models import Session
from gateway import gateway
from gateway.models import ModelCall
from jobs.models import Job, ProducedItem, Scene, SceneAgentRun, SceneStep

from . import copies, run_folder
from .listing import check_of
from .resend import Refused, Request, differences, request_of, saved_call
from .run_folder import Check, Item

What = Literal["picture", "end-picture"]
WHATS: Final = ("picture", "end-picture")

STEP_OF: Final[dict[str, SceneStep.Kind]] = {
    "picture": SceneStep.Kind.DRAW_SCENE_PICTURE,
    "end-picture": SceneStep.Kind.END_SCENE_PICTURE,
}


@dataclass
class _Try:
    number: int
    copy: str | None = None
    made: ProducedItem | None = None
    sent: Request | None = None
    error: str | None = None
    check: Check = field(default_factory=Check)


def saved_picture(session: Session, *, ad: int, scene: int, what: What) -> ProducedItem:
    """The scene's current starting picture, or the newest end picture made from it."""
    job = Job.with_dropped.filter(session=session, number=ad).first()
    if job is None:
        raise Refused(f"The chat has no ad {ad}.")
    found = job.scenes.filter(number=scene).first()
    if found is None:
        raise Refused(f"Ad {ad} has no scene {scene}.")
    picture = found.current_picture()
    if picture is not None and what == "end-picture":
        picture = make_end_picture.newest_for(picture)
    if picture is None:
        name = "starting picture" if what == "picture" else "end picture"
        raise Refused(f"Ad {ad}, scene {scene} has no {name}.")
    if picture.step is None or picture.step.kind != STEP_OF[what]:
        raise Refused(
            f"Ad {ad}, scene {scene}'s {what} (item {picture.pk}) wasn't made by a "
            f"{STEP_OF[what].label} step, so there is no step to redo."
        )
    return picture


@contextmanager
def _steps_worked_here() -> Iterator[None]:
    """While inside, a scene step a tool starts isn't sent to a worker: the bench works it in
    this process."""
    queued = tasks.run_scene_step.delay
    setattr(tasks.run_scene_step, "delay", lambda *args, **kwargs: None)  # noqa: B010
    try:
        yield
    finally:
        setattr(tasks.run_scene_step, "delay", queued)  # noqa: B010


def _ready(copy: Session, scene: Scene) -> None:
    """Make the copy ready for the repeat: see the module's notes."""
    Session.objects.filter(pk=copy.pk).update(on_hold_since=None, paused_at=None)
    SceneAgentRun.objects.filter(agent_fix__step__scene=scene).update(
        starting_picture_limit=Greatest(F("starting_picture_limit"), F("starting_pictures") + 1),
        end_picture_limit=Greatest(F("end_picture_limit"), F("end_pictures") + 1),
        clips=0,
    )


def _call_again(saved: ToolCall) -> ToolCall:
    """A new tool call row in the copy, as the Producer would have asked for the same tool with
    the same arguments: nothing run, no step started."""
    again = ToolCall.objects.get(pk=saved.pk)
    again.pk = None
    again.call_id = f"bench-{uuid.uuid4()}"
    for blank in ("result", "answer", "why", "left_for_later"):
        setattr(again, blank, "")
    again.pictures = []
    again.started_at = timezone.now()
    again.finished_at = None
    again.scene_run = None
    again.agent_fix = None
    again.save()
    ToolCall.objects.filter(pk=again.pk).update(created_at=timezone.now())
    return again


def _in_the_copy(saved_call_row: ToolCall, copy: Session) -> ToolCall:
    """The copy's row of the saved chat's tool call: rows keep their times and order."""
    return ToolCall.objects.get(
        session=copy,
        tool=saved_call_row.tool,
        call_id=saved_call_row.call_id,
        created_at=saved_call_row.created_at,
    )


def _redo_once(copy: Session, saved: ProducedItem, what: What) -> ProducedItem:
    """Redo the step that made `saved` in `copy`: the tool call again, then its step's work."""
    assert saved.step is not None and saved.scene is not None
    template = _in_the_copy(saved.step.tool_call, copy)
    scene = Scene.objects.get(
        job__session=copy, job__number=saved.job.number, number=saved.scene.number
    )
    _ready(copy, scene)
    call = _call_again(template)
    tool = next(tool for tool in PRODUCER.tools if tool.name == call.tool)
    answer = loop._run(PRODUCER, call, tool, restarted=False)
    ToolCall.objects.filter(pk=call.pk).update(
        result=answer.text, answer=answer.kind, finished_at=timezone.now()
    )
    step = call.scene_steps.filter(kind=STEP_OF[what]).first()
    if answer.kind != "made" or step is None:
        raise Refused(answer.text)
    work = tasks.STEP_WORK[step.kind]
    step.taken_at = step.seen_at = timezone.now()
    step.save(update_fields=["taken_at", "seen_at"])
    try:
        with (
            gateway.charged_to(
                call, save_picture_intent=step.kind in one_agent_scenes.MAKING_STEPS
            ),
            gateway.asking_again(False),
        ):
            made = work.make(step)
    except Exception:
        SceneStep.objects.filter(pk=step.pk).update(
            status=SceneStep.Status.FAILED, finished_at=timezone.now()
        )
        raise
    if made is None:
        raise Refused(f"The {step.kind} step made nothing.")
    SceneStep.objects.filter(pk=step.pk).update(
        status=SceneStep.Status.FINISHED,
        result="Redone by the test bench.",
        finished_at=timezone.now(),
    )
    return made


def _said(error: Exception) -> str:
    return str(error) or type(error).__name__


def redo(
    session_id: str,
    *,
    ad: int,
    scene: int,
    what: What,
    label: str,
    times: int,
    out: Path,
    keep_copies: bool = False,
) -> tuple[Path, run_folder.Run, list[str]]:
    """Redo ad `ad`, scene `scene`'s `what` step `times` times at once, each on its own copy of
    the chat; keep the run in `out`/`label`. Returns the folder, the run and the copies kept
    (none unless `keep_copies`)."""
    if times < 1:
        raise Refused("--times must be at least 1.")
    if what not in WHATS:
        raise Refused(f"--what must be one of {', '.join(WHATS)}.")
    session = Session.objects.filter(pk=session_id).first() if _is_uuid(session_id) else None
    if session is None:
        raise Refused(f"No chat {session_id}.")
    if why := session_copy.still_working(session):
        raise Refused(why)
    saved = saved_picture(session, ad=ad, scene=scene, what=what)
    try:
        saved_request: Request | None = request_of(saved_call(saved))
    except Refused:
        saved_request = None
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
                copy = copies.make(session)
                made.copy = str(copy.pk)
                made.made = _redo_once(copy, saved, what)
                made.check = check_of(made.made.ruling)
                new_call = (
                    ModelCall.objects.filter(
                        session=copy,
                        outcome=ModelCall.Outcome.SUCCEEDED,
                        output__file=made.made.file,
                    )
                    .order_by("-pk")
                    .first()
                )
                if new_call is not None:
                    made.sent = request_of(new_call)
        except Exception as error:
            made.error = _said(error)
        finally:
            connection.close()
        return made

    with _steps_worked_here(), ThreadPoolExecutor(max_workers=times) as pool:
        tries = list(pool.map(one_try, range(1, times + 1)))

    items = [_item(folder, made, saved_request) for made in tries]
    run = run_folder.Run(
        label=label,
        command="redo",
        session=str(session.pk),
        ad=ad,
        scene=scene,
        what=what,
        commit=run_folder.commit(),
        times=times,
        cost_usd=calls.cost_usd(),
        seconds=round(time.monotonic() - started, 1),
        items=items,
    )
    run_folder.write(folder, run)
    kept = [made.copy for made in tries if made.copy is not None]
    if not keep_copies:
        for copy_id in kept:
            copies.delete(Session.objects.get(pk=copy_id))
        kept = []
    return folder, run, kept


def _item(folder: Path, made: _Try, saved: Request | None) -> Item:
    if made.made is None:
        return Item(file=None, kind="picture", error=made.error)
    if saved is None or made.sent is None:
        same: bool | Literal["not compared"] = run_folder.NOT_COMPARED
        changed: list[str] = []
    else:
        changed = differences(saved, made.sent)
        same = not changed
    return Item(
        file=run_folder.keep_picture(folder, made.number, file_store.read(made.made.file)),
        kind="picture",
        check=made.check,
        same_as_saved=same,
        differences=changed,
        error=made.error,
    )


def _is_uuid(text: str) -> bool:
    try:
        uuid.UUID(text)
    except ValueError:
        return False
    return True
