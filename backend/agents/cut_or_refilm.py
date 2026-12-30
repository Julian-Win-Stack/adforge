"""Cut or film again at an owner's fix (#1995).

When the Producer files an owner's change to a scene that is already filmed, it is handed
the shot the owner saw: every frame with its time, how the shot plays in the latest joined
ad, and advice to cut a flaw that touches only the shot's start or end instead of filming
it again. A new take for that change says where the flaw shows and why a cut can't fix it.

Julian, Dec 21 2026: the Producer finds where the flagged thing starts and ends from the
frames, never from the owner's marked second; it decides between a cut and a new take, and
code never judges the choice."""

import logging
from dataclasses import dataclass

from gateway.models import ModelCall
from gateway.types import Image
from jobs import assembly, card_versions, work
from jobs.models import ProducedItem, Scene, SceneAgentRun

from . import picture_budget, try_on
from .loop import Refused
from .models import AskedChangeFiling, ToolCall
from .see import clip_frames, fitted

logger = logging.getLogger(__name__)

# Julian, Dec 21 2026: "if the flaw is only in the first start or the end of the scene, they
# can just cut it if the overall ad is still around 14 seconds the whole ad still look good."
AD_AROUND_SECONDS = 14
# The shortest shot a clothes ad is told to cut. Its window floor stays lower
# (`assembly.minimum_film_seconds`): a cut on a beat is often a few hundredths under this, and
# the app widens a window under its floor, which would move that cut off its beat.
CLOTHES_AD_SHOT_SECONDS = 1.5

ADVICE = (
    "Before you change anything, find in these frames where the thing the owner flagged "
    "starts and where it ends. The owner's marked second only says which shot it is; the "
    "thing can start well before or after it. "
    "When it touches only the start or the end of the shot, what is left still shows what "
    "the shot is for, and the ad stays around {around} seconds, a cut fixes it: give the "
    "shot a window that leaves those seconds out with set_cut_windows (its answer gives the "
    "new timeline), then assemble_ad. A cut is free, takes seconds and keeps the shot the "
    "owner already saw; a new take costs a film run, takes minutes and can bring new flaws. "
    "Film again when the thing is in the middle of the shot, covers the whole shot, or the "
    "owner asked for something new to happen in it. "
    "Then tell the owner in one line whether you cut or filmed again."
)

REASON_HELP = (
    "When filming again for an owner's change to a shot that is already filmed: the seconds "
    "of the current clip where the thing the owner flagged shows, and why a cut can't fix "
    "it, as 'the flaw shows from second X to Y; a cut can't fix it because ...'. Leave empty "
    "for any other filming."
)
REASON_BLANK = (
    "cut_cant_fix is empty. Scene {scene} already has a filmed clip and this film is for the "
    "owner's change. Say from which second to which second of the current clip the flagged "
    "thing shows and why a cut can't fix it. When a cut can fix it, use set_cut_windows and "
    "then assemble_ad instead of filming."
)


def filmed_clip(scene: Scene) -> ProducedItem | None:
    """The scene's current filmed clip, the one the owner saw, if it has one."""
    clip = card_versions.last_selected_clip(scene)
    if clip is None or clip.kind != ProducedItem.Kind.CLIP or not clip.file:
        return None
    return clip


@dataclass(frozen=True)
class Shot:
    """A filmed clip and its frames, cut before the ad's lock is taken: a clip with no kept
    frames is cut again with ffmpeg. `frames` is empty when they could not be cut."""

    clip: ProducedItem
    frames: list[Image]


def shot(scene: Scene) -> Shot | None:
    """The scene's filmed clip and its frames, out of the ad's lock; None with no clip."""
    clip = filmed_clip(scene)
    if clip is None:
        return None
    try:
        frames = clip_frames(clip, f"Scene {scene.number}'s current clip")
    except Exception as error:
        # The frames are an extra: the owner's change is filed without them.
        logger.warning("Scene %s: the clip's frames weren't cut: %s", scene.pk, error)
        frames = []
    return Shot(clip, frames)


def hand_over(scene: Scene, cut: Shot | None, *, room: int) -> tuple[str, list[Image]]:
    """For a filed change, in the ad's lock: the filmed shot's frames, fitted into `room`
    pictures, the facts a cut depends on and the advice. Nothing for a scene with no
    filmed clip. Frames cut for a clip that is no longer current are not handed over."""
    clip = filmed_clip(scene)
    if clip is None:
        return "", []
    frames = cut.frames if cut is not None and cut.clip.pk == clip.pk and room > 0 else []
    pictures = fitted(frames, room) if frames else []
    shown = (
        "Its frames are attached, 5 a second, each labelled with its time in the clip."
        if pictures
        else f'Call see with what "clip" and scene {scene.number} to see its frames.'
    )
    first = scene.job.scenes.values_list("pk", flat=True).first()
    minimum = (
        CLOTHES_AD_SHOT_SECONDS
        if try_on.makes_try_on(scene.job)
        else assembly.minimum_film_seconds(opening=first == scene.pk)
    )
    lines = [
        f"Scene {scene.number}'s current clip is {clip.seconds or 0:g} seconds long. {shown}",
        *_playing(scene, clip),
        f"A filmed shot plays at least {minimum:g} seconds.",
        ADVICE.format(around=AD_AROUND_SECONDS),
    ]
    return "\n".join(lines), pictures


def room_left(call: ToolCall) -> int:
    """The pictures a filing may still hand over: the `see` budget less the pictures earlier
    calls of the same Producer turn hand over, so a turn of several filings stays within the
    model's picture limit."""
    asked = (
        ModelCall.objects.filter(
            session=call.session,
            purpose="produce",
            outcome=ModelCall.Outcome.SUCCEEDED,
            created_at__lte=call.created_at,
        )
        .order_by("created_at", "pk")
        .values_list("created_at", flat=True)
        .last()
    )
    earlier = call.session.tool_calls.filter(pk__lt=call.pk, agent=call.agent)
    if asked is not None:
        earlier = earlier.filter(created_at__gte=asked)
    handed = sum(len(pictures or []) for pictures in earlier.values_list("pictures", flat=True))
    return picture_budget.MOST_SEE_PICTURES - handed


def _playing(scene: Scene, clip: ProducedItem) -> list[str]:
    """Which clip seconds play in the latest joined ad, where, and how long that ad is."""
    ad = work.latest(scene.job, ProducedItem.Kind.FINISHED_AD)
    cut = next(
        (
            each
            for each in (ad.cuts or [] if ad is not None else [])
            if each.get("scene") == scene.number and each.get("clip") == clip.pk
        ),
        None,
    )
    if ad is None or cut is None:
        window = work.clip_window(scene, clip.pk)
        if window is None:
            return ["The latest joined ad does not play this clip yet."]
        return [
            "The latest joined ad does not play this clip yet. "
            f"Its window plays clip seconds {window[0]:g} to {window[1]:g}."
        ]
    lines = [
        f"In the latest joined ad it plays clip seconds {cut['clip_start']:g} to "
        f"{cut['clip_end']:g}, at ad seconds {cut['start']:g} to {cut['end']:g}."
    ]
    if ad.seconds:
        lines.append(f"That ad is {ad.seconds:g} seconds long, end card included.")
    return lines


def require_reason(
    scene: Scene,
    run: SceneAgentRun | None,
    filing: AskedChangeFiling | None,
    reason: str,
) -> None:
    """A new take for an owner's filed change (or a run one opened) to a filmed shot says
    where the flaw shows and why a cut can't fix it. A blank is refused; what is written
    is never judged."""
    if reason.strip():
        return
    if filing is None and (run is None or run.asked_filing_id is None):
        return
    if filmed_clip(scene) is None:
        return
    raise Refused(REASON_BLANK.format(scene=scene.number))
