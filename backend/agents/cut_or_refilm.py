"""PROTOTYPE (proto/cut-not-refilm): hand the Producer a filmed shot's frames and timing
when it files an owner's change, so it can cut a flaw at the shot's start or end instead of
filming the shot again."""

from gateway.types import Image
from jobs import assembly, card_versions, work
from jobs.models import ProducedItem, Scene

from . import picture_budget
from .see import clip_frames, fitted

# Julian, Dec 21 2026: "if the flaw is only in the first start or the end of the scene, they
# can just cut it if the overall ad is still around 14 seconds".
AD_AROUND_SECONDS = 14

CUT_OR_REFILM_ADVICE = (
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


def kept_shot(scene: Scene) -> ProducedItem | None:
    """The scene's current filmed clip, the one the owner saw, if it has one."""
    clip = card_versions.last_selected_clip(scene)
    if clip is None or clip.kind != ProducedItem.Kind.CLIP or not clip.file:
        return None
    return clip


def hand_over(scene: Scene) -> tuple[str, list[Image]]:
    """The shot's frames, the facts a cut depends on and the advice, or nothing for a scene
    with no filmed clip."""
    clip = kept_shot(scene)
    if clip is None:
        return "", []
    named = f"Scene {scene.number}'s current clip"
    pictures = fitted(clip_frames(clip, named), picture_budget.MOST_SEE_PICTURES)
    first = scene.job.scenes.order_by("number").first()
    floor = assembly.minimum_film_seconds(opening=first is not None and first.pk == scene.pk)
    facts = [
        f"{named} is {clip.seconds:g} seconds long. Its frames are attached, 5 a second, "
        "each labelled with its time in the clip.",
        *_now_playing(scene, clip),
        f"A filmed shot plays at least {floor:g} seconds.",
    ]
    return "\n".join([*facts, CUT_OR_REFILM_ADVICE.format(around=AD_AROUND_SECONDS)]), pictures


def _now_playing(scene: Scene, clip: ProducedItem) -> list[str]:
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
        window = work.clip_window(scene, clip.pk) or work.clip_time_range(
            scene.clean_seconds, clip.pk
        )
        if window is None:
            return ["The latest joined ad does not play this clip yet."]
        return [f"Its window plays clip seconds {window[0]:g} to {window[1]:g}."]
    lines = [
        f"In the latest joined ad it plays clip seconds {cut['clip_start']:g} to "
        f"{cut['clip_end']:g}, at ad seconds {cut['start']:g} to {cut['end']:g}."
    ]
    if ad.seconds:
        lines.append(f"That ad is {ad.seconds:g} seconds long, end card included.")
    return lines
