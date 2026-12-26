"""Keep the media already made in this chat available to its one-agent Producer."""

from collections.abc import Iterable
from uuid import UUID

from django.db.models import Q, QuerySet
from django.utils import timezone

from chat.models import Session
from jobs import cast, cut_and_send, scene_pictures, scene_references, stale, work
from jobs.library import library_of
from jobs.models import ProducedItem, Scene, SceneStep
from jobs.plan_form import EARLIER_PRESENTER

from . import cut, hard_list, loop
from .models import ToolCall
from .producer_pictures import library_ancestry
from .scene_agent.photos import SelectedPhoto

PICTURE_NAMES = {
    ProducedItem.Kind.PORTRAIT: "portrait",
    ProducedItem.Kind.STARTING_PICTURE: "starting picture",
    ProducedItem.Kind.END_PICTURE: "end picture",
    ProducedItem.Kind.BEFORE_PICTURE: "before picture",
    ProducedItem.Kind.ROOM_ALONE: "room picture",
    ProducedItem.Kind.PERSON_IN_ROOM: "person in room picture",
    ProducedItem.Kind.SCENE_ROOM: "scene room picture",
    ProducedItem.Kind.SCENE_PERSON_IN_ROOM: "person in scene picture",
}


def pictures(session_id: UUID) -> QuerySet[ProducedItem]:
    """The pictures that exist here, including a shot drawn before its legacy agent ended."""
    return (
        ProducedItem.objects.filter(job__session_id=session_id, kind__in=PICTURE_NAMES)
        .filter(Q(scene__isnull=True) | Q(scene__job__session_id=session_id))
        .filter(Q(step__isnull=True) | scene_pictures.SAVED_PICTURE_STEP)
        .exclude(file="")
    )


def label(picture: ProducedItem) -> str:
    return f"{PICTURE_NAMES[ProducedItem.Kind(picture.kind)]} {picture.pk}"


def failed_picture_notes(sources: Iterable[ProducedItem]) -> str:
    notes = []
    for source in sources:
        ruling = source.ruling or {}
        if ruling.get("status") == "failed":
            findings = [
                check["says"]
                for check in ruling.get("answers", {}).values()
                if not check["passes"] and check["says"]
            ]
            notes.append(f"Earlier {label(source)} failed its check. {' '.join(findings)}")
    return " ".join(notes)


def check_ancestry(scene: Scene, files: Iterable[str], *, filming: bool = False) -> None:
    """Refuse a picture made from one the owner excluded, a part this scene doesn't hold, or a
    how-to photo. `filming` lets through a how-to that is shown as it is."""
    keys = set(files)
    if not keys:
        return
    library = {item.number: item for item in library_of(scene.job)}
    ancestry = library_ancestry(scene.job, library, keys, include_page_views=True)
    if scene_references.excluded_among(scene, ancestry):
        raise loop.Refused("The owner excluded a photo used to make that picture. Use another.")
    hard_list.refuse_part_picture_elsewhere(scene, ancestry)
    hard_list.refuse_how_to_photo(scene.job, ancestry, filming=filming)


def starting_picture(scene: Scene, number: int) -> ProducedItem:
    session_id = scene.job.session_id
    assert session_id is not None
    picture = (
        pictures(session_id).filter(pk=number, kind=ProducedItem.Kind.STARTING_PICTURE).first()
    )
    if picture is None:
        raise loop.Refused(f"No finished starting picture {number} in this chat.")
    return picture


def kept_clip(scene: Scene) -> ProducedItem | None:
    if scene.status != Scene.Status.FINISHED:
        return None
    return stale.current_clip(scene)


def named_clip(call: ToolCall, number: int) -> ProducedItem:
    clip = (
        ProducedItem.objects.filter(
            pk=number,
            job__session_id=call.session_id,
            scene__job__session_id=call.session_id,
            kind=ProducedItem.Kind.CLIP,
            step__status=SceneStep.Status.FINISHED,
        )
        .exclude(file="")
        .select_related("scene", "step", "picture")
        .first()
    )
    if clip is None or clip.scene is None or kept_clip(clip.scene) != clip:
        raise loop.Refused(f"No kept clip {number} in this chat. Name a clip kept for a scene.")
    return clip


def _original_clip(clip: ProducedItem) -> ProducedItem:
    """Find the filmed clip behind any scene copies."""
    while clip.step is not None:
        source = clip.step.made_from
        if source is None or source.kind != ProducedItem.Kind.CLIP or source.pk >= clip.pk:
            break
        clip = source
    return clip


def _original_picture(picture: ProducedItem) -> ProducedItem:
    """Find the drawn picture behind any scene copies."""
    while picture.step is not None and (picture.sent or {}).get("reused_from"):
        original = picture.step.made_from
        if original is None or original.pk >= picture.pk:
            break
        picture = original
    return picture


def _pictured_person(picture: ProducedItem) -> ProducedItem | None:
    """Use the legacy portrait recorded with the original draw."""
    original = _original_picture(picture)
    return original.person or (original.step.portrait if original.step is not None else None)


def _required_presenter(scene: Scene) -> ProducedItem | None:
    portrait = scene.portrait_shown()
    if portrait is None and scene.saved_person_in_shot:
        raise loop.Refused(f"Make scene {scene.number}'s saved presenter first.")
    return portrait


def _required_cast(scene: Scene) -> dict[str, str]:
    portraits = cast.portrait_keys(scene)
    if missing := set(cast.visible(scene)) - portraits.keys():
        names = ", ".join(sorted(missing))
        raise loop.Refused(f"Make portraits for scene {scene.number}'s cast first: {names}.")
    return portraits


def _saved_cast(original: ProducedItem) -> dict[str, str] | None:
    """Use the portraits frozen with the original picture or film, before any adoption."""
    if original.kind == ProducedItem.Kind.STARTING_PICTURE and (original.sent or {}).get(
        "reused_from"
    ):
        return None  # The original picture is unavailable. Its copy cannot prove who is shown.
    if original.step is not None and "cast_portraits" in original.step.plan_choices:
        portraits = original.step.plan_choices["cast_portraits"]
        return portraits if isinstance(portraits, dict) else None
    presenter = (
        _clip_presenter(original)
        if original.kind == ProducedItem.Kind.CLIP
        else _pictured_person(original)
    )
    return {EARLIER_PRESENTER: presenter.file} if presenter is not None else {}


def _shows_saved_cast(scene: Scene, original: ProducedItem, expected: dict[str, str]) -> bool:
    """Whether `original` (a picture or film, before any adoption) shows the scene's cast with
    the portraits `expected`; a person's first portrait saved after it still fits."""
    saved = _saved_cast(original)
    if (
        saved is not None
        and original.step is not None
        and "cast_portraits" in original.step.plan_choices
    ):
        return cast.recorded_portraits_fit(original.step.plan_choices, scene)
    return saved == expected


def check_picture_presenter(scene: Scene, picture: ProducedItem) -> None:
    if scene.people is not None:
        if not _shows_saved_cast(scene, _original_picture(picture), _required_cast(scene)):
            raise loop.Refused(
                f"Starting picture {picture.pk} doesn't show scene {scene.number}'s saved cast. "
                "Choose a picture of those people."
            )
        return
    if (portrait := _required_presenter(scene)) is not None:
        shown = _pictured_person(picture)
        if shown is None or shown.file != portrait.file:
            raise loop.Refused(
                f"Starting picture {picture.pk} doesn't show this scene's saved presenter. "
                "Choose a picture of that person."
            )


def _clip_presenter(clip: ProducedItem) -> ProducedItem | None:
    if clip.step is not None and clip.step.portrait is not None:
        return clip.step.portrait
    if clip.picture is not None and (portrait := _pictured_person(clip.picture)) is not None:
        return portrait
    if (
        clip.scene is not None
        and clip.scene.kind == Scene.Kind.TALKING
        and work.clip_presenter_is_current(clip.scene, clip)
    ):
        return work.latest(clip.job, ProducedItem.Kind.PORTRAIT)
    return None


def _matches_voice(scene: Scene, original: ProducedItem) -> bool:
    if not scene.line or scene.sound == "music":
        return True
    if scene.people is not None and (
        cast.speaker(scene) is None
        or original.step is None
        or original.step.plan_choices.get("speaker") != scene.speaker
    ):
        return False
    if not work.clip_voice_is_current(scene, original):
        return False
    if original.made_from is not None and original.made_from.made_from is not None:
        spoken_by = original.made_from.made_from
        chosen = work.latest(scene.job, ProducedItem.Kind.VOICE)
        return chosen is not None and (
            spoken_by == chosen
            or (bool(spoken_by.voice_id) and spoken_by.voice_id == chosen.voice_id)
        )
    return (original.sent or {}).get("voice_words") is not None or original.job_id == scene.job_id


def _check_clip_people(scene: Scene, clip: ProducedItem) -> None:
    original = _original_clip(clip)
    if scene.people is not None:
        expected = _required_cast(scene)
        if not _shows_saved_cast(scene, original, expected) or (
            original.picture is not None
            and not _shows_saved_cast(scene, _original_picture(original.picture), expected)
        ):
            raise loop.Refused(
                f"Clip {clip.pk} doesn't show scene {scene.number}'s saved cast. "
                "Choose footage of those people."
            )
    elif (portrait := _required_presenter(scene)) is not None:
        shown = _clip_presenter(original)
        if shown is None or shown.file != portrait.file:
            raise loop.Refused(
                f"Clip {clip.pk} doesn't show scene {scene.number}'s saved presenter. "
                "Choose footage of that person."
            )
    if not _matches_voice(scene, original):
        raise loop.Refused(
            f"Clip {clip.pk} doesn't have scene {scene.number}'s voice. Choose a matching clip."
        )


def _finished_step(
    call: ToolCall,
    scene: Scene,
    kind: SceneStep.Kind,
    source: ProducedItem,
    *,
    picture: ProducedItem | None = None,
) -> SceneStep:
    return SceneStep.objects.create(
        scene=scene,
        tool_call=call,
        kind=kind,
        status=SceneStep.Status.FINISHED,
        finished_at=timezone.now(),
        made_from=source,
        picture=picture,
        **SceneStep.snapshot(scene),
    )


def use_picture(call: ToolCall, scene: Scene, source: ProducedItem) -> ProducedItem:
    """Adopt the same pixels and ruling as this scene's starting picture, at its live inputs."""
    step = _finished_step(call, scene, SceneStep.Kind.DRAW_SCENE_PICTURE, source)
    reference = SelectedPhoto(file=source.file, line=label(source), scene_picture=source.pk)
    return ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        step=step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        version=work._next_version(scene, ProducedItem.Kind.STARTING_PICTURE),
        file=source.file,
        text=source.text,
        ruling=source.ruling,
        change=f"Reused {label(source)}",
        sent={
            "reused_from": source.pk,
            "photos": [reference.model_dump(exclude_none=True)],
            "planned_colour": cut_and_send.planned_colour(scene),
            "scene": {
                field: getattr(scene, field)
                for field in ("line", "shows", "person_shown", "place_id", "saved_person_in_shot")
            },
        },
    )


def use_clip(call: ToolCall, scene: Scene, source: ProducedItem) -> ProducedItem:
    """Keep a new scene's own clip and transcript records, pointing at the very same footage."""
    if Session.objects.select_for_update().get(pk=call.session_id).paused_at:
        raise loop.Refused(loop.PAUSED)
    if cut.call_is_cut(call):
        raise loop.Refused(cut.not_started(call.session_id))
    _check_clip_people(scene, source)
    source_picture = source.picture
    sent = source.sent or {}
    files = [photo["file"] for photo in sent.get("pictures", [])]
    for frame in ("starting_picture", "end_picture"):
        if pinned := sent.get(frame):
            files.append(pinned["file"])
    if source_picture is not None:
        files.append(source_picture.file)
    check_ancestry(scene, files, filming=True)
    picture = use_picture(call, scene, source_picture) if source_picture is not None else None
    step = _finished_step(call, scene, SceneStep.Kind.CLIP, source, picture=picture)
    clip = ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        step=step,
        kind=ProducedItem.Kind.CLIP,
        version=work._next_version(scene, ProducedItem.Kind.CLIP),
        file=source.file,
        seconds=source.seconds,
        picture=picture,
        ruling=source.ruling,
        motion_prompt=source.motion_prompt,
        change=f"Reused clip {source.pk}",
        sent=source.sent,
    )
    if (transcript := work.clip_transcript(source)) is not None and scene.line:
        ProducedItem.objects.create(
            job=scene.job,
            scene=scene,
            step=step,
            kind=ProducedItem.Kind.TRANSCRIPT,
            version=work._next_version(scene, ProducedItem.Kind.TRANSCRIPT),
            text=transcript.text,
            words=transcript.words,
            made_from=clip,
        )
    return clip
