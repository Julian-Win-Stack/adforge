"""Spec #1776 Part 4 and 6 (PROTOTYPE): the picture-fix facts after an owner's fix, the
same-picture question on film, and the count of redraws made without a filing.

Trigger 1: an owner message from one of the right panel's boxes (a scene's note box, the
Whole ad box, marked fixes on a video) is followed by a note with the facts. Trigger 2: the
answer of a file_scene_change for a message that wasn't such a box message ends with them."""

import re

from django.utils import timezone

from chat.models import MarkedVideo, Message, Session
from jobs import notices
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep
from jobs.picture_rules import PICTURE_FIX_FACTS

from .models import AskedChangeFiling, SystemNote, ToolCall

WHOLE_AD_LINE = re.compile(r"^(?:Ad [1-9]\d*, )?whole ad:", re.MULTILINE | re.IGNORECASE)

SAME_PICTURE_REASON_HELP = (
    "Only when you film for an owner's change from a starting picture this scene was already "
    "filmed from: why will the same picture give a different result? Any reason is taken as "
    "written. Blank otherwise."
)
FILM_ASK = (
    "Scene {scene} was already filmed from this same starting picture. "
    + PICTURE_FIX_FACTS
    + " To film from this same picture anyway, fill same_picture_reason: why will the same "
    "picture give a different result? Nothing was filmed and no try was used."
)


def _scene_note_lines(message: Message) -> list[tuple[int, int]]:
    from .one_agent_changes import SCENE_NOTE

    return [
        (int(ad or message.step_ad or 1), int(number))
        for ad, number in SCENE_NOTE.findall(message.text or "")
    ]


def is_box_message(message: Message) -> bool:
    """Whether an owner message came from one of the right panel's boxes."""
    if MarkedVideo.objects.filter(message=message).exists():
        return True
    if message.attachments.filter(note_for__isnull=False).exists():
        return True
    return bool(_scene_note_lines(message)) or bool(WHOLE_AD_LINE.search(message.text or ""))


def scenes_named(message: Message) -> list[Scene]:
    """The scenes a box message names: a marked fix's scene, a scene note's scene."""
    found: dict[int, Scene] = {}
    marked = MarkedVideo.objects.filter(message=message).first()
    if marked is not None:
        for fix in marked.fixes.select_related("scene_ref"):
            scene = fix.scene_ref
            if scene is None and fix.scene is not None and marked.job_id is not None:
                scene = Scene.objects.filter(job_id=marked.job_id, number=fix.scene).first()
            if scene is not None:
                found[scene.pk] = scene
    for attachment in message.attachments.filter(note_for__isnull=False).select_related("note_for"):
        if (noted := attachment.note_for) is not None:
            found[noted.pk] = noted
    for ad, number in _scene_note_lines(message):
        named = Scene.objects.filter(
            job__session=message.session, job__number=ad, number=number
        ).first()
        if named is not None:
            found[named.pk] = named
    return sorted(found.values(), key=lambda each: (each.job.number, each.number))


def _finished(scene: Scene, kind: ProducedItem.Kind) -> ProducedItem | None:
    return (
        scene.produced.filter(kind=kind, step__status=SceneStep.Status.FINISHED)
        .exclude(file="")
        .order_by("-created_at", "-pk")
        .first()
    )


def _drawn_from(picture: ProducedItem) -> str:
    start = ((picture.sent or {}).get("form") or {}).get("start_from")
    return f", which was drawn starting from library photo {start}" if start is not None else ""


def scene_line(scene: Scene) -> str:
    """What the scene's current clip or starting picture was made from, or "" without one."""
    clip = _finished(scene, ProducedItem.Kind.CLIP)
    if clip is not None and clip.picture is not None:
        return (
            f"Scene {scene.number}'s current clip was filmed from starting picture "
            f"{clip.picture.pk}{_drawn_from(clip.picture)}."
        )
    picture = _finished(scene, ProducedItem.Kind.STARTING_PICTURE)
    if picture is None:
        return ""
    return f"Scene {scene.number}'s current starting picture is {picture.pk}{_drawn_from(picture)}."


def note_after_box_messages(locked: Session) -> None:
    """Trigger 1: when the Producer is about to read owner messages it hasn't read and one
    came from a right-panel box, a note with the picture-fix facts follows them. One unread
    note of this kind at most: a waiting one is refreshed."""
    unread = locked.messages.filter(
        role=Message.Role.USER, seq__gt=locked.producer_read_up_to
    ).order_by("seq")
    boxed = [message for message in unread if is_box_message(message)]
    if not boxed:
        return
    if not ProducedItem.objects.filter(
        job__session=locked, kind=ProducedItem.Kind.STARTING_PICTURE
    ).exists():
        return
    lines: list[str] = []
    seen: set[int] = set()
    for message in boxed:
        for scene in scenes_named(message):
            if scene.pk in seen:
                continue
            seen.add(scene.pk)
            if line := scene_line(scene):
                lines.append(line)
    text = " ".join([*lines, PICTURE_FIX_FACTS])
    waiting = locked.system_notes.filter(kind=SystemNote.Kind.PICTURE_FIX, read_at__isnull=True)
    if not waiting.update(text=text, created_at=timezone.now()):
        SystemNote.objects.create(session=locked, kind=SystemNote.Kind.PICTURE_FIX, text=text)


def filing_tail(filing: AskedChangeFiling, scene: Scene) -> str:
    """Trigger 2: the end of a successful file_scene_change answer, unless the filing's owner
    message is a box message (trigger 1 told it) or the scene has no starting picture."""
    message = filing.owner_message
    if message is not None and is_box_message(message):
        return ""
    line = scene_line(scene)
    if not line:
        return ""
    return f"\n\n{line} {PICTURE_FIX_FACTS}"


def for_owner_change(
    session: Session, scene: Scene, run: SceneAgentRun | None, filing: AskedChangeFiling | None
) -> bool:
    """Whether a try is for an owner's change: the scene's making run carries a filed change,
    or the ad was already shown to the owner. Never while an ad is first being made."""
    from .producer_versions import _last_shown_file

    if filing is not None or (run is not None and run.asked_filing_id is not None):
        return True
    return _last_shown_file(session, scene.job) is not None


UNFILED_REDRAW = (
    "Ad {ad}, scene {scene}: a new starting picture was asked with {tool} after the ad was "
    "shown to the owner, with no filed owner's change on the scene's work."
)
PICTURE_KINDS = {SceneStep.Kind.STARTING_PICTURE, SceneStep.Kind.DRAW_SCENE_PICTURE}


def count_unfiled_redraw(
    call: ToolCall,
    scene: Scene,
    kind: SceneStep.Kind,
    run: SceneAgentRun | None,
    filing: AskedChangeFiling | None,
) -> None:
    """Part 6: a developer notice per new starting picture asked for a scene whose ad was
    already shown to the owner while its work carries no filed change. Changes nothing the
    Producer or the owner sees."""
    from .producer_versions import _last_shown_file

    if kind not in PICTURE_KINDS or filing is not None:
        return
    if run is not None and run.asked_filing_id is not None:
        return
    if _last_shown_file(call.session, scene.job) is None:
        return
    notices.record(
        call.session,
        notices.UNFILED_REDRAW,
        UNFILED_REDRAW.format(ad=scene.job.number, scene=scene.number, tool=call.tool),
        Message.Level.INFO,
        scene=scene.number,
        job=scene.job,
    )
