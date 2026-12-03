"""Which filming path can make a scene's choices."""

from dataclasses import dataclass
from typing import Literal

from .models import Job, Scene
from .plan_form import OnScreen, ScenePlan, Sound, StartsFrom

type SilentStart = Literal["real photo", "ai scene"]


@dataclass(frozen=True)
class ScenePath:
    kind: Scene.Kind
    person_shown: str = ""
    silent_start: SilentStart | None = None


_SILENT_REAL = ScenePath(Scene.Kind.SILENT, silent_start="real photo")
_SILENT_DRAWN = ScenePath(Scene.Kind.SILENT, silent_start="ai scene")

_PATHS: dict[tuple[OnScreen, StartsFrom, Sound], ScenePath] = {
    ("talking", "drawn", "speaking"): ScenePath(Scene.Kind.TALKING),
    ("using", "drawn", "voice_over"): ScenePath(Scene.Kind.BROLL, Scene.PersonShown.HAS_FACE),
    ("using", "drawn", "music"): ScenePath(Scene.Kind.BROLL, Scene.PersonShown.HAS_FACE),
    ("product", "drawn", "voice_over"): _SILENT_DRAWN,
    ("product", "real_photo", "voice_over"): _SILENT_REAL,
    ("using", "real_photo", "music"): _SILENT_REAL,
    ("product", "real_photo", "music"): _SILENT_REAL,
    ("product", "drawn", "music"): _SILENT_DRAWN,
    ("text", "drawn", "music"): ScenePath(Scene.Kind.TEXT),
}


def path_for(on_screen: OnScreen, starts_from: StartsFrom, sound: Sound) -> ScenePath | str:
    """Return the filming path or a plain reason the combination cannot be filmed."""
    if (path := _PATHS.get((on_screen, starts_from, sound))) is not None:
        return path
    if on_screen == "talking":
        if sound != "speaking":
            return "A person talking on screen needs their speaking voice."
        return "A person talking on screen needs a drawn starting picture."
    if sound == "speaking":
        return "To hear someone speak on screen, choose a person talking for the shot."
    if on_screen == "text":
        if sound == "voice_over":
            return "Only-text scenes cannot have a voice-over. Speech comes from filmed clips."
        return "Choose drawn for the automatic plain backdrop of an only-text scene."
    if sound == "voice_over":
        return "Voice-over on a shop photo of someone using the product cannot be filmed yet."
    return "This combination of shot, starting picture and sound cannot be filmed yet."


def free_scene_path(scene: ScenePlan) -> ScenePath:
    """Select the saved clip kind from a free scene's derived choices."""
    if scene.on_screen == "text":
        return ScenePath(Scene.Kind.TEXT)
    if scene.sound == "speaking":
        return ScenePath(Scene.Kind.TALKING)
    if scene.on_screen == "using" and scene.starts_from == "drawn":
        return ScenePath(Scene.Kind.BROLL, Scene.PersonShown.HAS_FACE)
    return _SILENT_REAL if scene.starts_from == "real_photo" else _SILENT_DRAWN


def describe_choices(scene: Scene) -> str:
    """The plan form's choices, in the words the agents read."""
    starts = scene.starts_from.replace("_", " ")
    sound = scene.sound.replace("_", " ")
    return f"on screen: {scene.on_screen}; starts from: {starts}; sound: {sound}"


def describe_planned_scene(scene: Scene) -> str:
    """The current plan-form row as it reads in a tool answer or state snapshot."""
    if scene.kind == Scene.Kind.TEXT:
        assert scene.seconds is not None
        return f"{scene.number}. [text only, {scene.seconds:g} s, no clip] {scene.shows}"
    length = f"; {scene.seconds:g} s" if scene.seconds is not None else ""
    start = f"; library item {scene.start_photo}" if scene.start_photo is not None else ""
    if scene.people is None:
        person = "saved person: " + ("yes" if scene.saved_person_in_shot else "no")
    else:
        person = "people: " + (", ".join(scene.people) if scene.people else "none")
        if scene.speaker:
            person += f"; speaker: {scene.speaker}"
            person += " on camera" if scene.speaker in scene.people else " off camera"
    return (
        f"{scene.number}. [{describe_choices(scene)}{start}{length}; {person}] "
        f"Shows: {scene.shows}"
        + (f' Line: "{scene.line}".' if scene.line else "")
        + (f' Overlay: "{scene.overlay}".' if scene.overlay else "")
    )


def is_silent(scene: Scene) -> bool:
    return scene.kind == Scene.Kind.SILENT


def can_redraw_shop_model(scene: Scene) -> bool:
    """Free plans store a drawn shot with no saved person as a product shot."""
    return (
        scene.starts_from == "drawn"
        and scene.saved_person_in_shot is False
        and (
            scene.on_screen == "using"
            or (
                scene.on_screen == "product"
                and bool(scene.purpose)
                and (session := scene.job.session) is not None
                and session.one_agent
            )
        )
    )


def silent_scene_seconds(scene: Scene) -> float:
    """How long the producer planned the silent scene to play."""
    if scene.seconds is not None:
        return scene.seconds
    return float((scene.silent or {})["seconds"])


def legacy_silent_plan(job: Job) -> bool:
    """Whether the stored plan predates the checked scene form and has silent scenes."""
    return job.scenes.filter(on_screen="", kind=Scene.Kind.SILENT).exists() and not (
        job.scenes.exclude(on_screen="", kind=Scene.Kind.SILENT).exists()
    )
