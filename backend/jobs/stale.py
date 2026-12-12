"""Stale steps (spec #247 point 9): a scene step whose inputs changed since it ran. Nothing is
flagged: a step's snapshot of its scene (SceneStep.snapshot) no longer matching the scene as
it stands is what stale means. A new line makes the audio, its transcript and the clip stale;
what the scene shows, or its B-roll labels, the starting picture and the clip; a new
reference list the clip. Code only says so: the producer makes again what it decides to,
with the scene tools, and nothing is made again on its own."""

from django.db.models import Q

from . import scene_pictures
from .models import HISTORICAL_SCENE_WORK, ProducedItem, Scene, SceneStep

# Names used for stale results and for work that blocks a scene edit.
STEP_NAMES: dict[str, str] = {
    SceneStep.Kind.STARTING_PICTURE: "starting picture",
    SceneStep.Kind.DRAW_SCENE_PICTURE: "starting picture",
    SceneStep.Kind.END_SCENE_PICTURE: "end picture",
    SceneStep.Kind.LINE_AUDIO: "audio",
    SceneStep.Kind.TRANSCRIPT: "transcript",
    SceneStep.Kind.CLIP: "clip",
    SceneStep.Kind.FILM_SCENE: "clip",
}


def _finished(scene: Scene, kind: SceneStep.Kind) -> bool:
    """Whether the scene has anything of `kind` a step finished making."""
    if kind == SceneStep.Kind.CLIP:
        return scene.produced.filter(kind=kind, step__status=SceneStep.Status.FINISHED).exists()
    if kind == SceneStep.Kind.STARTING_PICTURE:
        legacy = (
            Q(step__kind=HISTORICAL_SCENE_WORK)
            if scene.shows
            else Q(step__kind=kind, step__status=SceneStep.Status.FINISHED)
        )
        direct = Q(
            step__kind=SceneStep.Kind.DRAW_SCENE_PICTURE, step__status=SceneStep.Status.FINISHED
        )
        return scene.produced.filter(legacy | direct, kind=kind).exists()
    return scene.produced.filter(
        kind=kind, step__kind=kind, step__status=SceneStep.Status.FINISHED
    ).exists()


def current_audio(scene: Scene) -> ProducedItem | None:
    """The scene's audio of its line as it stands, in the person's voice as it stands."""
    voice = scene.job.produced.filter(kind=ProducedItem.Kind.VOICE).order_by("version").last()
    return (
        scene.produced.filter(
            kind=ProducedItem.Kind.LINE_AUDIO,
            step__status=SceneStep.Status.FINISHED,
            step__line=scene.line,
            made_from=voice,
        )
        .order_by("version")
        .last()
    )


def current_clip(scene: Scene) -> ProducedItem | None:
    """The scene's newest clip made for the scene as it stands: its line, what it shows, its
    B-roll labels and its reference list, from its audio as it stands."""
    from .work import clip_presenter_is_current, clip_voice_is_current

    clips = scene.produced.filter(
        kind=ProducedItem.Kind.CLIP,
        step__status=SceneStep.Status.FINISHED,
        **SceneStep.made_for(scene, through="step__"),
    )
    picture = scene.current_picture()
    if picture is not None:
        # Of the starting picture as it stands: any version of it, one brought back being
        # the same picture (#143).
        from_current_picture = (
            Q(picture__file=picture.file)
            if scene_pictures.from_agent(picture)
            else Q(picture__step=picture.step)
        )
        # The Producer's example-led take never used the drawn starting frame.
        examples = Q(picture__isnull=True, sent__mode="reference", step__tool_call__tool="film")
        # The Producer explicitly kept footage that did not use a starting picture.
        reused_without_picture = Q(
            picture__isnull=True,
            step__made_from__kind=ProducedItem.Kind.CLIP,
            step__tool_call__tool="reuse_clip",
        )
        # The owner's own footage, placed as it was filmed, never had a picture.
        owner_footage = Q(picture__isnull=True, step__tool_call__tool="use_owner_footage")
        # Going back can adopt an archived product clip made before it ever had a drawing.
        restored_without_picture = Q(
            picture__isnull=True, step__kind=SceneStep.Kind.CLIP, back_to__isnull=False
        )
        clips = clips.filter(
            from_current_picture
            | examples
            | reused_without_picture
            | owner_footage
            | restored_without_picture
        )
    elif scene.shows and _finished(scene, SceneStep.Kind.STARTING_PICTURE):
        clips = clips.filter(picture__isnull=True)
    if scene.owner_video is not None:
        # A scene planned as another owner video's footage no longer plays this one.
        clips = clips.exclude(
            Q(step__tool_call__tool="use_owner_footage")
            & ~Q(sent__owner_footage__video=scene.owner_video)
        )
    return next(
        (
            clip
            for clip in clips.order_by("-version")
            if clip_voice_is_current(scene, clip) and clip_presenter_is_current(scene, clip)
        ),
        None,
    )


def stale_steps(scene: Scene) -> list[SceneStep.Kind]:
    """The kinds of step the scene has made something of whose inputs have changed since, so
    that nothing it has of that kind is made for it as it stands, in the order they are
    made."""
    return [
        kind
        for kind, current in (
            (SceneStep.Kind.STARTING_PICTURE, scene.current_picture() is not None),
            (SceneStep.Kind.CLIP, current_clip(scene) is not None),
        )
        if not current and _finished(scene, kind)
    ]


def is_stale(step: SceneStep) -> bool:
    """Whether a step was made for its scene as it was before an edit: its snapshot no longer
    matches the scene's inputs for its kind."""
    scene = Scene.with_removed.get(pk=step.scene_id)
    made_for = (
        SceneStep.picture_made_for(scene)
        if step.kind in (SceneStep.Kind.STARTING_PICTURE, SceneStep.Kind.DRAW_SCENE_PICTURE)
        else {"line": scene.line}
        if step.kind in (SceneStep.Kind.LINE_AUDIO, SceneStep.Kind.TRANSCRIPT)
        else SceneStep.made_for(scene)
    )
    return not SceneStep.objects.filter(pk=step.pk, **made_for).exists()


def after_edit(scene: Scene) -> str:
    """Mark what an edit of `scene` made stale, and say so, for the tool's answer: a finished
    scene whose clip is stale is planned again, so the ad isn't assembled from that clip, and
    one with a clip made for it as it now stands is finished. Blank when nothing is stale."""
    stale = stale_steps(scene)
    if SceneStep.Kind.CLIP in stale:
        scene.plan_again()
    elif current_clip(scene) is not None:
        # An edit taken back: the clip made for the scene as it stands finishes it again.
        Scene.objects.filter(pk=scene.pk).update(status=Scene.Status.FINISHED)
    if not stale:
        return ""
    names = [STEP_NAMES[kind] for kind in stale]
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    its = "is" if len(names) == 1 else "are"
    return (
        f"Scene {scene.number}'s {listed} {its} stale now: made for the scene as it was. "
        "Nothing is made again by itself."
    )
