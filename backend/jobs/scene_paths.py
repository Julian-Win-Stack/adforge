"""Which filming path can make a scene's choices."""

from dataclasses import dataclass
from typing import Literal

from .models import Scene
from .plan_form import OnScreen, Sound, StartsFrom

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
        return "Only-text scenes with music cannot be made yet."
    if sound == "voice_over":
        return "Voice-over on a shop photo of someone using the product cannot be filmed yet."
    return "This combination of shot, starting picture and sound cannot be filmed yet."


def describe_choices(scene: Scene) -> str:
    """The plan form's choices, in the words the agents read."""
    starts = scene.starts_from.replace("_", " ")
    sound = scene.sound.replace("_", " ")
    return f"on screen: {scene.on_screen}; starts from: {starts}; sound: {sound}"
