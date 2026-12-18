"""Redo one scene's starting picture, end picture or clip step, or the join of an ad, with the
checked-out code on copies of a saved chat (`bench_redo`), and say whether the code sent the
saved request.

Each try gets its own copy of the chat (bench/copies.py), so tries never feed each other.
In the copy, the tool call that made the scene's current picture is made again with its saved
arguments, run as the Producer loop runs a tool (agents/loop.py:_run), and the scene step it
starts is worked here, in this process, by its own work function (agents/tasks.py:STEP_WORK),
never by a worker, beating as a worker's step does so it isn't taken for dead. The work
function draws, checks and keeps the picture, so everything the code does after a draw runs
too. The step's finish (agents/tasks.py:_finish) isn't run: it posts to the chat and wakes
the copy's Producer, a paid turn the test doesn't need; the step is marked finished.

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
- A scene already holding a clip, or a finished ad, refuses no picture on its own: the redo
  is made like any new picture of a finished scene.
- Once its ad was shown, filming a scene that has a clip is refused until an owner's change
  is filed (one_agent_changes.run_for_work): for a clip, the copy's ad is unshown (its
  finished ads' videos are taken off the copy's messages), as it was when the clip was first
  filmed.

A clip is filmed again the same way, from the film tool call that made the scene's current
clip: the call is run as after a restart (a call saved before a box existed still films), and
the row ids its arguments name (`picture`, `end_picture`, `close_frame`) are pointed at the
copy's rows, as the copy names its own. The step waits for the video model as a worker's does.
`same_as_saved` compares what the video API was sent (bench/clip_request.py).

A join runs the ad's join (agents/producer_versions.py:assemble_the_ad) in the copy. The join
keeps an earlier render when nothing changed; the copy's finished ads are first marked so none
matches, so the ad is always joined again with this code. It calls no paid model.

A set saved without clips (`bench_save --no-clips`) has no clip files: a clip or a join is
refused, saying so.

A refusal that remains is the try's `error`, in the app's own words."""

import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

from django.conf import settings
from django.db import connection
from django.db.models import F
from django.db.models.functions import Greatest
from django.utils import timezone

from adforge import file_store
from agents import loop, one_agent_scenes, producer_versions, product_shots, tasks
from agents.models import ToolCall
from agents.producer import PRODUCER
from agents.scene_agent import make_end_picture
from agents.scene_agent.draw_starting_picture import DRAW_PURPOSE
from chat import session_copy
from chat.models import Attachment, Session
from gateway import gateway
from jobs import stale
from jobs.models import Job, ProducedItem, Scene, SceneAgentRun, SceneStep

from . import clip_request, copies, run_folder
from .clip_request import ClipRequest
from .listing import check_of
from .resend import WHAT, Refused, Request, differences, request_of, said, saved_call
from .run_folder import Check, Item

What = Literal["picture", "end-picture", "clip", "join"]
WHATS: Final = (*WHAT.values(), "clip", "join")
# How many tries a step gets when --times isn't given.
DEFAULT_TIMES: Final = {"picture": 5, "end-picture": 5, "clip": 2, "join": 1}
# Tries run at once, each on its own database connection.
MOST_TRIES: Final = 8

STEP_OF: Final[dict[str, SceneStep.Kind]] = {
    "picture": SceneStep.Kind.DRAW_SCENE_PICTURE,
    "end-picture": SceneStep.Kind.END_SCENE_PICTURE,
    "clip": SceneStep.Kind.FILM_SCENE,
}
FILM_TOOL: Final = "film"
# The film tool's arguments that name a row of the chat, and the table it is in.
ROWS_IN_FILM_ARGUMENTS: Final = {
    "picture": ProducedItem,
    "end_picture": ProducedItem,
    "close_frame": ToolCall,
}
NO_CLIPS: Final = (
    "This chat's clips aren't in the file store: its set was saved without clips "
    "(bench_save --no-clips). Save the set again with its clips to redo a clip or a join."
)
JOINED: Final = "Joined again by the test bench."


@dataclass
class _Try:
    number: int
    copy: str | None = None
    made: ProducedItem | None = None
    sent: Request | ClipRequest | None = None
    error: str | None = None
    check: Check = field(default_factory=Check)


def _job(session: Session, ad: int) -> Job:
    job = Job.with_dropped.filter(session=session, number=ad).first()
    if job is None:
        raise Refused(f"The chat has no ad {ad}.")
    return job


def _scene(session: Session, ad: int, scene: int) -> Scene:
    found = _job(session, ad).scenes.filter(number=scene).first()
    if found is None:
        raise Refused(f"Ad {ad} has no scene {scene}.")
    return found


def _require_clips(job: Job) -> None:
    """Refuse when the ad's current clips aren't in the file store: a set saved without them
    (bench_save --no-clips leaves out every video file)."""
    clips = [clip for scene in job.scenes.all() if (clip := stale.current_clip(scene))]
    if any(not file_store.exists(clip.file) for clip in clips if clip.file):
        raise Refused(NO_CLIPS)


def _named_picture(session: Session, *, ad: int, scene: int, item: int) -> ProducedItem:
    """Prototype (round 2 of spec #1806): an older picture of the scene, named by its id, so
    the step that first drew it is redone even when a later edit is the current picture."""
    picture = ProducedItem.objects.filter(
        pk=item, job__session=session, job__number=ad, scene__number=scene
    ).first()
    if picture is None or picture.step is None:
        raise Refused(f"Ad {ad}, scene {scene} has no picture {item} made by a step.")
    return picture


def saved_picture(session: Session, *, ad: int, scene: int, what: What) -> ProducedItem:
    """The scene's current starting picture, or the newest end picture made from it."""
    picture = _scene(session, ad, scene).current_picture()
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


def saved_clip(session: Session, *, ad: int, scene: int) -> ProducedItem:
    """The scene's current clip, filmed by the film tool."""
    found = _scene(session, ad, scene)
    _require_clips(found.job)
    clip = stale.current_clip(found)
    if clip is None:
        raise Refused(f"Ad {ad}, scene {scene} has no clip.")
    if clip.step is None or clip.step.tool_call.tool != FILM_TOOL:
        raise Refused(
            f"Ad {ad}, scene {scene}'s clip (item {clip.pk}) wasn't filmed by the film tool, so "
            "there is no step to redo."
        )
    return clip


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


def _hidden_from_workers(copy: Session) -> None:
    """Mark the copy deleted while the bench works in it: a worker or beat on the same
    database skips deleted chats, so a copy left behind by a run killed partway (its film step
    still running) is never resumed, nor its Producer woken for a paid turn. A kept copy is
    shown again once the run is written."""
    Session.objects.filter(pk=copy.pk).update(deleted_at=timezone.now())


def _unshown(copy: Session, job: Job) -> None:
    """Take the ad's finished videos off the copy's messages: the copy's ad was never shown."""
    Attachment.objects.filter(
        message__session=copy,
        kind=Attachment.Kind.VIDEO,
        file__in=job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).values("file"),
    ).delete()


SAVED_BEFORE_THE_BOX = "Saved before the box existed."


def _call_again(saved: ToolCall, arguments: dict[str, object] | None = None) -> ToolCall:
    """A new tool call row in the copy, as the Producer would have asked for the same tool with
    the same arguments (or `arguments`): nothing run, no step started."""
    again = ToolCall.objects.get(pk=saved.pk)
    again.pk = None
    if arguments is not None:
        again.arguments = arguments
    if again.tool == DRAW_PURPOSE and "one_step_because" not in again.arguments:
        # A call saved before the box existed (spec #1688 part 18) is drawn again as it was;
        # the box's words are read by no code.
        again.arguments = {**again.arguments, "one_step_because": SAVED_BEFORE_THE_BOX}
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


def _item_in_the_copy(saved: ProducedItem, copy: Session) -> ProducedItem | None:
    """The copy's row of the saved chat's item: the same file, kind and version, in the same
    ad and scene."""
    found = ProducedItem.objects.filter(
        job__session=copy,
        job__number=saved.job.number,
        kind=saved.kind,
        version=saved.version,
        file=saved.file,
    )
    if saved.scene is None:
        return found.filter(scene__isnull=True).first()
    return found.filter(scene__number=saved.scene.number).first()


def _film_arguments_in_the_copy(saved: ToolCall, copy: Session) -> dict[str, object]:
    """The film call's saved arguments with each row they name pointed at the copy's row."""
    arguments = dict(saved.arguments)
    for name, model in ROWS_IN_FILM_ARGUMENTS.items():
        number = arguments.get(name)
        if not isinstance(number, int):
            continue
        found: int | None = None
        if model is ProducedItem:
            item = ProducedItem.objects.filter(pk=number, job__session=saved.session).first()
            in_copy = _item_in_the_copy(item, copy) if item is not None else None
            found = in_copy.pk if in_copy is not None else None
        elif call := ToolCall.objects.filter(pk=number, session=saved.session).first():
            found = _in_the_copy(call, copy).pk
        if found is None:
            raise Refused(
                f"The film call's {name} {number} isn't in the copy of the chat, so the clip "
                "can't be filmed again as it was."
            )
        arguments[name] = found
    return arguments


def _redo_once(copy: Session, saved: ProducedItem, what: What) -> ProducedItem:
    """Redo the step that made `saved` in `copy`: the tool call again, then its step's work."""
    assert saved.step is not None and saved.scene is not None
    template = _in_the_copy(saved.step.tool_call, copy)
    scene = Scene.objects.get(
        job__session=copy, job__number=saved.job.number, number=saved.scene.number
    )
    _ready(copy, scene)
    filming = what == "clip"
    if filming:
        _unshown(copy, scene.job)
    call = _call_again(
        template, _film_arguments_in_the_copy(saved.step.tool_call, copy) if filming else None
    )
    tool = next((tool for tool in PRODUCER.tools if tool.name == call.tool), None)
    if tool is None and call.tool == product_shots.SHOT_TOOL:
        tool = product_shots.ShotPicture
    answer = loop._run(PRODUCER, call, tool, restarted=filming)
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
            tasks._beating(
                settings.STEP_HEARTBEAT_SECONDS,
                lambda: SceneStep.objects.filter(pk=step.pk).update(seen_at=timezone.now()),
                f"Bench step {step.pk}",
            ),
            gateway.charged_to(
                call, save_picture_intent=step.kind in one_agent_scenes.MAKING_STEPS
            ),
            gateway.asking_again(False),
        ):
            made = work.make(step)
    # Never left running, even when the run is stopped, so nothing picks it up later.
    except BaseException:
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


def _join_once(copy: Session, ad: int) -> ProducedItem:
    """Join ad `ad` of `copy` again with this code, from its saved clips."""
    Session.objects.filter(pk=copy.pk).update(on_hold_since=None, paused_at=None)
    job = _job(copy, ad)
    # The join keeps an earlier render made from the same cuts; none of the copy's may match.
    job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).update(audio_mastering_attempted=False)
    joined, _, _ = producer_versions.assemble_the_ad(Session.objects.get(pk=copy.pk), job, JOINED)
    return joined


def redo(
    session_id: str,
    *,
    ad: int,
    scene: int | None,
    what: What,
    label: str,
    times: int | None,
    out: Path,
    keep_copies: bool = False,
    item: int | None = None,
) -> tuple[Path, run_folder.Run, list[str]]:
    """Redo ad `ad`, scene `scene`'s `what` step (or the ad's join, which needs no scene)
    `times` times at once (by default DEFAULT_TIMES), each on its own copy of the chat; keep
    the run in `out`/`label`. Returns the folder, the run and the copies kept (none unless
    `keep_copies`)."""
    if what not in WHATS:
        raise Refused(f"--what must be one of {', '.join(WHATS)}.")
    times = DEFAULT_TIMES[what] if times is None else times
    if not 1 <= times <= MOST_TRIES:
        raise Refused(f"--times must be from 1 to {MOST_TRIES}.")
    if what == "join" and times != 1:
        raise Refused("A join gives the same ad every time: leave --times out.")
    if what != "join" and scene is None:
        raise Refused(f"--what {what} needs --scene.")
    session = Session.objects.filter(pk=session_id).first() if _is_uuid(session_id) else None
    if session is None:
        raise Refused(f"No chat {session_id}.")
    if why := session_copy.still_working(session):
        raise Refused(why)
    saved: ProducedItem | None = None
    saved_request: Request | ClipRequest | None = None
    if what == "join":
        _require_clips(_job(session, ad))
        scene = None
    elif what == "clip":
        assert scene is not None
        saved = saved_clip(session, ad=ad, scene=scene)
        saved_request = clip_request.request_of(saved)
    else:
        assert scene is not None
        saved = (
            saved_picture(session, ad=ad, scene=scene, what=what)
            if item is None
            else _named_picture(session, ad=ad, scene=scene, item=item)
        )
        try:
            saved_request = request_of(saved_call(saved))
        except Refused:
            saved_request = None
    try:
        folder = run_folder.new_folder(out, label)
    except ValueError as refused:
        raise Refused(str(refused)) from refused
    calls = run_folder.CallsMade()
    started = time.monotonic()
    made_copies: list[str] = []

    def one_try(number: int) -> _Try:
        made = _Try(number)
        try:
            with calls.watching():
                copy = session_copy.copy(session)
                made.copy = str(copy.pk)
                made_copies.append(made.copy)
                _hidden_from_workers(copy)
                if saved is None:
                    made.made = _join_once(copy, ad)
                elif what == "clip":
                    made.made = _redo_once(copy, saved, what)
                    made.check = clip_request.check_of(made.made.ruling)
                    made.sent = clip_request.request_of(made.made)
                else:
                    made.made = _redo_once(copy, saved, what)
                    made.check = check_of(made.made.ruling)
                    try:
                        made.sent = request_of(saved_call(made.made))
                    except Refused:
                        made.sent = None
        except Exception as error:
            made.error = said(error)
        finally:
            connection.close()
        return made

    # A run stopped partway deletes its copies too, so none is left with work in it.
    try:
        with _steps_worked_here(), ThreadPoolExecutor(max_workers=times) as pool:
            tries = list(pool.map(one_try, range(1, times + 1)))
        run = _written(folder, label, session, ad, scene, what, times, tries, saved_request)
        run.cost_usd = calls.cost_usd()
        run.seconds = round(time.monotonic() - started, 1)
        run_folder.write(folder, run)
    finally:
        if keep_copies:
            Session.objects.filter(pk__in=made_copies).update(deleted_at=None)
        else:
            for copy_id in made_copies:
                copies.delete(Session.objects.get(pk=copy_id))
    return folder, run, made_copies if keep_copies else []


def _written(
    folder: Path,
    label: str,
    session: Session,
    ad: int,
    scene: int | None,
    what: What,
    times: int,
    tries: list[_Try],
    saved_request: Request | ClipRequest | None,
) -> run_folder.Run:
    """The run of `tries`, its pictures kept in `folder`; cost and seconds are set after."""
    return run_folder.Run(
        label=label,
        command="redo",
        session=str(session.pk),
        ad=ad,
        scene=scene,
        what=what,
        commit=run_folder.commit(),
        times=times,
        cost_usd=0.0,
        seconds=0.0,
        items=[_item(folder, made, what, saved_request) for made in tries],
    )


def _compared(
    saved: Request | ClipRequest | None, sent: Request | ClipRequest | None
) -> tuple[bool | Literal["not compared"], list[str]]:
    if isinstance(saved, Request) and isinstance(sent, Request):
        changed = differences(saved, sent)
    elif isinstance(saved, ClipRequest) and isinstance(sent, ClipRequest):
        changed = clip_request.differences(saved, sent)
    else:
        return run_folder.NOT_COMPARED, []
    return not changed, changed


def _item(folder: Path, made: _Try, what: What, saved: Request | ClipRequest | None) -> Item:
    kind: run_folder.Kind = "clip" if what in ("clip", "join") else "picture"
    if made.made is None:
        return Item(file=None, kind=kind, error=made.error)
    data = file_store.read(made.made.file)
    if what == "join":
        return Item(
            file=run_folder.keep_clip(folder, made.number, data),
            kind=kind,
            seconds=made.made.seconds,
            played=[
                {"scene": cut["scene"], "start": cut["start"], "end": cut["end"]}
                for cut in made.made.cuts or []
            ],
        )
    same, changed = _compared(saved, made.sent)
    keep = run_folder.keep_clip if kind == "clip" else run_folder.keep_picture
    return Item(
        file=keep(folder, made.number, data),
        kind=kind,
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
