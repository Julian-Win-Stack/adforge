"""The named cast, its scene roles and the portraits used to draw them."""

from collections.abc import Mapping, Sequence
from typing import Any

from .models import Job, ProducedItem, Scene
from .plan_form import EARLIER_PRESENTER, CastMember, ScenePlan, SceneWithPurpose

# How a cast member's portrait is labelled when it is shown and joins the library.
_PORTRAIT_LABEL = "Portrait of cast member {name}."


def portrait_label(name: str) -> str:
    return _PORTRAIT_LABEL.format(name=name)


def is_portrait_label(label: str) -> bool:
    prefix, _, suffix = _PORTRAIT_LABEL.partition("{name}")
    return label.startswith(prefix) and label.endswith(suffix)


def members(job: Job) -> list[CastMember]:
    if job.cast is not None:
        return [CastMember.model_validate(person) for person in job.cast]
    if not (job.person_looks or job.person_voice or job.person_gender):
        return []
    return [
        CastMember(
            name=EARLIER_PRESENTER,
            looks=job.person_looks,
            gender="man" if job.person_gender == "man" else "woman",
            voice=job.person_voice,
        )
    ]


def visible(scene: Scene) -> list[str]:
    if scene.people is not None:
        return list(scene.people)
    if scene.saved_person_in_shot or (
        scene.saved_person_in_shot is None
        and (scene.kind == Scene.Kind.TALKING or scene.portrait_shown() is not None)
    ):
        return [EARLIER_PRESENTER]
    return []


def speaker(scene: Scene) -> CastMember | None:
    name = scene.speaker
    if scene.people is None and scene.line:
        name = EARLIER_PRESENTER
    return next((member for member in members(scene.job) if member.name == name), None)


def affected_scenes(job: Job, name: str, *, look: bool, voice: bool) -> list[Scene]:
    """The scenes that show or hear this cast member."""
    return [
        scene
        for scene in job.scenes.exclude(kind=Scene.Kind.TEXT).order_by("number")
        if (look and name in visible(scene))
        or (
            voice
            and scene.line
            and name == (scene.speaker if scene.people is not None else EARLIER_PRESENTER)
        )
    ]


def portrait(job: Job, name: str, *, earliest: bool = False) -> ProducedItem | None:
    """The person's portrait now, or with `earliest` their first one."""
    portraits = job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).exclude(file="")
    order = "-version" if earliest else "version"
    found = portraits.filter(cast_name=name).order_by(order).last()
    if found is None and name == EARLIER_PRESENTER:
        return portraits.filter(cast_name="").order_by(order).last()
    return found


def scene_portraits(scene: Scene) -> dict[str, ProducedItem]:
    found = {}
    for name in visible(scene):
        if item := portrait(scene.job, name):
            found[name] = item
    return found


def portrait_keys(scene: Scene) -> dict[str, str]:
    return {name: item.file for name, item in scene_portraits(scene).items()}


def portraits_fit(
    record: Mapping[str, Any] | None,
    shown: Sequence[str],
    now: Mapping[str, str],
    first: Mapping[str, str],
) -> bool:
    """Whether the people and portraits recorded with a picture or clip (its step's plan
    choices) still fit a scene that shows `shown` with portraits `now`, where `first` is each
    person's first portrait. A person's first portrait, saved after the record, fits; a
    replaced or removed one, or a change of the scene's people, does not. A record without
    both fields is compared as it always was."""
    if record is None:
        return False
    people, portraits = record.get("people"), record.get("cast_portraits")
    if not isinstance(people, list) or not isinstance(portraits, dict):
        return portraits == now
    if not portraits.keys() <= set(shown):
        return False
    pictured_before = [name for name in shown if name not in portraits and name in now]
    if pictured_before and not set(people) <= set(shown):
        return False  # It shows someone the scene no longer does.
    return all(
        now.get(name) == portraits[name]
        if name in portraits
        else name in people and now.get(name) in (None, first.get(name))
        for name in shown
    )


def recorded_portraits_fit(record: Mapping[str, Any] | None, scene: Scene) -> bool:
    shown = visible(scene)
    first = {
        name: item.file
        for name in shown
        if (item := portrait(scene.job, name, earliest=True)) is not None
    }
    return portraits_fit(record, shown, portrait_keys(scene), first)


def made_before_first_portrait(record: Mapping[str, Any] | None, name: str) -> bool:
    """Whether a record names `name` among its people but holds no portrait for them."""
    if record is None:
        return False
    people, portraits = record.get("people"), record.get("cast_portraits")
    return (
        isinstance(people, list)
        and isinstance(portraits, dict)
        and name in people
        and name not in portraits
    )


def plan_findings(
    cast: Sequence[CastMember], scenes: Sequence[ScenePlan]
) -> tuple[list[str], list[str]]:
    problems = []
    warnings = []
    known = {member.name: member for member in cast}
    if len(known) != len(cast):
        problems.append("Give every cast member a different name.")
    shown: set[str] = set()
    for number, scene in enumerate(scenes, 1):
        if not isinstance(scene, SceneWithPurpose) or scene.people is None:
            continue
        names = set(scene.people)
        shown.update(names)
        if scene.speaker:
            names.add(scene.speaker)
        for name in sorted(names - known.keys()):
            problems.append(f'Scene {number}: No cast member named "{name}". Use a saved name.')
        if len(scene.people) > 3:
            warnings.append(f"Scene {number}: More than three people can make faces less reliable.")
        if scene.line and not scene.speaker:
            warnings.append(f"Scene {number}: Name the one speaker who says the line.")
        if scene.line and (member := known.get(scene.speaker)) is not None and not member.voice:
            warnings.append(
                f'Scene {number}: Choose a voice for "{member.name}", or remove the line.'
            )
        if scene.speaker and not scene.line:
            warnings.append(
                f'Scene {number}: "{scene.speaker}" is named as speaker without a line.'
            )
    for name in sorted(known.keys() - shown):
        warnings.append(f'No scene shows cast member "{name}".')
    return problems, warnings
