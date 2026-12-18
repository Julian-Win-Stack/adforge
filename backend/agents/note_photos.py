"""Photos and videos sent with scene notes must reach their scenes or be explained.

Photos reach a scene through its drawing references or starting picture. Videos reach the
scene as a watched moment. An explicit reason why a file cannot be
used also settles it, so no attachment is quietly dropped at the end of a producer turn.
"""

from django.db import transaction
from django.db.models import F, QuerySet
from django.utils import timezone
from pydantic import TypeAdapter, ValidationError

from chat import messages, waiting_messages
from chat.models import Attachment, Message, Session
from jobs import notices
from jobs.library import LibraryEntry, OwnerPhoto, library_of, watch_of
from jobs.models import Job, Scene, SceneAgentRun, SceneStep
from jobs.notices import post_notice

from .loop import on_hold, paused
from .models import SystemNote, ToolCall

# How many times code holds the producer's turn open for the same attachments before it
# lets the turn end and tells the shop owner they weren't used.
MOST_REMINDERS = 2
_PHOTO_NUMBER = TypeAdapter(int)


def hold_the_turn(session: Session) -> bool:
    """Hold the turn while a scene-note attachment still needs to reach its scene.

    After MOST_REMINDERS, end the turn and tell the owner which files weren't used.
    Pausing, and the hold it puts on the work, bypass the check because adding files to the
    library costs money.
    """
    if paused(session) or on_hold(session):
        return False
    waiting = _waiting(session)
    if not waiting:
        return False
    reminded = SystemNote.objects.filter(
        session=session,
        kind=SystemNote.Kind.NOTE_PHOTO,
        # Counted since the newest file came, so each file gets every reminder.
        created_at__gte=waiting[-1].message.created_at,
    ).count()
    if reminded >= MOST_REMINDERS:
        _say_unused(session, waiting)
        return False
    SystemNote.objects.create(
        session=session,
        kind=SystemNote.Kind.NOTE_PHOTO,
        text=_reminder(waiting, numbered_ads=session.jobs.count() > 1),
    )
    return True


def _waiting(session: Session) -> list[Attachment]:
    """Note attachments still owed something; settle those that no longer are."""
    attachments: QuerySet[Attachment] = (
        Attachment.objects.filter(
            message__session=session,
            message__role=Message.Role.USER,
            message__seq__lte=F("message__session__producer_read_up_to"),
            message__pasted_page=False,
            kind__in=[Attachment.Kind.PICTURE, Attachment.Kind.VIDEO],
            note_scene__isnull=False,
            settled_at__isnull=True,
        )
        .select_related("message", "note_for__job")
        .order_by("message__seq", "position")
    )
    waiting = []
    for attachment in attachments:
        if _settled(attachment):
            attachment.settled_at = timezone.now()
            attachment.save(update_fields=["settled_at"])
        elif not _waiting_for_earlier_work(attachment):
            waiting.append(attachment)
    return waiting


def _waiting_for_earlier_work(attachment: Attachment) -> bool:
    """Let the Producer reply while the scene finishes work it started before the note."""
    from .one_agent_scenes import MAKING_STEPS

    scene = attachment.note_for
    return (
        scene is not None
        and scene.steps.filter(
            kind__in=MAKING_STEPS,
            status=SceneStep.Status.RUNNING,
            started_at__lt=attachment.message.created_at,
        ).exists()
    )


def _settled(attachment: Attachment) -> bool:
    """An explicit refusal, a removed scene or a completed scene handoff settles a file.

    A video handoff is its scene's selected watched moment. A rejected video already has
    an owner notice, so the producer owes no further explanation for that file.
    """
    is_photo = attachment.kind == Attachment.Kind.PICTURE
    scene = attachment.note_for
    if scene is None or scene.removed_at is not None:
        return True
    job = scene.job
    if is_photo:
        return _picked_for_draw(scene, attachment) or (
            _first_handoff(job, attachment, finished=True) is not None
        )
    video = job.product.videos.filter(file=attachment.file).first()
    if video is None:
        return False
    if video.thrown_out:
        return True
    watch = watch_of(video)
    piece = scene.piece
    return (
        watch is not None
        and piece is not None
        and piece.get("video") == video.position
        and any(moment.number == piece.get("moment") for moment in watch.moments)
    )


def _library_photos(job: Job, photo: Attachment) -> list[LibraryEntry]:
    return [
        item
        for item in library_of(job)
        if isinstance(item.source, OwnerPhoto) and item.source.original == photo.file
    ]


def _picked_for_draw(scene: Scene, photo: Attachment) -> bool:
    """An accepted picture call uses the note photo as a starting picture or reference."""
    from .one_agent_scenes import PRODUCT_SHOT_TOOL

    numbers = {item.number for item in _library_photos(scene.job, photo)}
    if not numbers:
        return False
    draws = scene.steps.filter(
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        tool_call__tool__in=("draw_scene_picture", "use_shop_photo", PRODUCT_SHOT_TOOL),
        tool_call__created_at__gte=photo.message.created_at,
        tool_call__answer="made",
        tool_call__finished_at__isnull=False,
    ).exclude(status=SceneStep.Status.CANCELLED)
    for tool, arguments in draws.values_list("tool_call__tool", "tool_call__arguments"):
        if tool == "draw_scene_picture":
            if any(pick.get("library_item") in numbers for pick in arguments.get("picks", [])):
                return True
        elif tool == "use_shop_photo":
            try:
                number = _PHOTO_NUMBER.validate_python(arguments.get("library_item"))
            except ValidationError:
                continue
            if number in numbers:
                return True
        elif tool == PRODUCT_SHOT_TOOL and arguments.get("photo_this_way") in numbers:
            return True
    return False


def _first_handoff(
    job: Job, photo: Attachment, *, finished: bool
) -> tuple[SceneAgentRun, LibraryEntry] | None:
    """The first real scene handoff made after this photo entered its library.

    Run time matters: every checkpoint in a producer turn is written before any tool
    runs, so an add_to_library followed by pass_note has a newer asset than call time.
    """
    if photo.note_for_id is None:
        return None
    originals = _library_photos(job, photo)
    if not originals:
        return None
    added_at = dict(
        job.product.library.filter(number__in=[item.number for item in originals]).values_list(
            "number", "created_at"
        )
    )
    windows = (
        SceneAgentRun.objects.filter(
            agent_fix__is_scene_agent=True,
            agent_fix__step__scene_id=photo.note_for_id,
            created_at__gte=photo.message.created_at,
        )
        .exclude(reason=SceneAgentRun.PENDING_DELIVERED)
        .select_related("agent_fix__step__tool_call")
        .order_by("created_at", "pk")
    )
    for window in windows:
        checkpoints = {
            quote["handed_by"] for quote in window.quotes if isinstance(quote.get("handed_by"), int)
        }
        if window.number == 1:
            checkpoints.add(window.agent_fix.step.tool_call_id)
        calls = ToolCall.objects.filter(
            pk__in=checkpoints,
            job=job,
            session=job.session,
            agent="producer",
            tool__in=["start_scene_agent", "pass_note"],
            created_at__gte=photo.message.created_at,
        ).exclude(answer="cant")
        if finished:
            calls = calls.filter(answer="made", finished_at__isnull=False)
        if not calls.exists():
            continue
        for item in originals:
            if added_at[item.number] <= window.created_at:
                return window, item
    return None


def photos_handed_with(window: SceneAgentRun) -> list[tuple[int, LibraryEntry]]:
    """Code's attachment metadata for a run, separate from checked owner words.

    A worker can read its real run before the producer's checkpoint answer is committed.
    End-of-turn settlement separately requires a successful finished checkpoint.
    """
    step = window.agent_fix.step
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=step.tool_call.session_id)
        return _taken_photos(window, locked)


def _taken_photos(window: SceneAgentRun, locked: Session) -> list[tuple[int, LibraryEntry]]:
    scene = window.agent_fix.step.scene
    photos = (
        Attachment.objects.filter(
            note_for=scene,
            kind=Attachment.Kind.PICTURE,
            message__role=Message.Role.USER,
            message__created_at__lte=window.created_at,
        )
        .select_related("message")
        .order_by("message__seq", "position")
    )
    handed = []
    taken = []
    for photo in photos:
        receipt = _first_handoff(scene.job, photo, finished=False)
        if receipt is not None and receipt[0].pk == window.pk:
            handed.append((messages.owner_photo_number(photo), receipt[1]))
            taken.append(photo.message)
    waiting_messages.mark_taken(locked, taken)
    return handed


def _reminder(waiting: list[Attachment], *, numbered_ads: bool) -> str:
    """The system note holding the producer's turn open for the attachments `waiting`."""
    unused = " ".join(
        f"{_owner_file_name(file)}, sent with the "
        f"{_target(file.note_scene, file.ad, numbered_ads=numbered_ads)} note, "
        f"isn't in {_scene_now(file, numbered_ads=numbered_ads)}"
        for file in waiting
    )
    about = "it" if len(waiting) == 1 else "them"
    uses = []
    if any(file.kind == Attachment.Kind.PICTURE for file in waiting):
        uses.append("name each photo's library item in draw_scene_picture picks for its scene")
    if any(file.kind == Attachment.Kind.VIDEO for file in waiting):
        uses.append("attach a moment from each video to its scene with set_references")
    handoff = f"then {' and '.join(uses)}."
    return (
        f"{unused} Put {about} in the library with add_to_library, {handoff} "
        "If a file can't be used, call cant_use_owner_files naming it "
        "with a plain reason for the shop owner. If you need clarification, ask the shop owner."
    )


def _owner_file_name(file: Attachment) -> str:
    if file.kind == Attachment.Kind.PICTURE:
        return f"Owner photo {messages.owner_photo_number(file)}"
    return f"Owner video {messages.owner_video_number(file)}"


def _target(scene: int | None, ad: int | None, *, numbered_ads: bool) -> str:
    return f"Ad {ad or 1}, scene {scene}" if numbered_ads else f"Scene {scene}"


def _scene_now(file: Attachment, *, numbered_ads: bool) -> str:
    """The note's target by its number now, retaining its number as sent after a reorder."""
    assert file.note_for is not None
    now, then = file.note_for.number, file.note_scene
    moved = "" if now == then else f" (scene {then} is scene {now} now)"
    where = "drawing references" if file.kind == Attachment.Kind.PICTURE else "video moment"
    return f"{_target(now, file.ad, numbered_ads=numbered_ads).lower()}'s {where} yet{moved}."


def _say_unused(session: Session, waiting: list[Attachment]) -> None:
    """Tell the owner which note files were left out after the reminders, and settle them."""
    scenes: dict[tuple[Job, int, str], int] = {}
    for file in waiting:
        assert file.note_for is not None and file.note_scene is not None
        kind = "photo" if file.kind == Attachment.Kind.PICTURE else "video"
        key = (file.note_for.job, file.note_scene, kind)
        scenes[key] = scenes.get(key, 0) + 1
    multi = session.jobs.count() > 1
    for (job, scene, kind), count in scenes.items():
        named = f"The {kind} you sent" if count == 1 else f"The {count} {kind}s you sent"
        were = "wasn't" if count == 1 else "weren't"
        it = "it" if count == 1 else "them"
        target = _target(scene, job.number, numbered_ads=multi)
        post_notice(
            job,
            notices.REPLY,
            f"{named} with your {target} note {were} used in {target.lower()}. "
            f"I'm carrying on without {it}.",
            Message.Level.INFO,
            scene=scene,
        )
    Attachment.objects.filter(pk__in=[file.pk for file in waiting]).update(
        settled_at=timezone.now()
    )
