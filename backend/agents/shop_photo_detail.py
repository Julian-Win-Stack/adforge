"""Check how much original detail a fitted shop photo can give the scene."""

import re

from jobs import library_items, photo_quality, real_photo, scene_references
from jobs.library import LibraryEntry
from jobs.models import Scene

from . import asked_changes, owner_quotes
from .models import ToolCall

MIN_REAL_PIXELS = 600

_PHOTO_NUMBER = r"(?:library (?:item |photo )?|photo(?: number)? )#?\s*(\d+)\b"
_PHOTO = re.compile(rf"\b{_PHOTO_NUMBER}")
_AD = re.compile(r"\bad (?:number )?#?\s*(\d+)\b")
_SCENE = re.compile(r"\b(?:scene|shot) (?:number )?#?\s*(\d+)\b")
_USE_AS_SHOT = re.compile(
    r"^(?:(?:please|(?:can|could|would) you|i (?:want you to|want to|'d like you to)) +)*"
    rf"(?:use (?:the )?(?:shop )?{_PHOTO_NUMBER}.+\b(?:as|for)\b.+"
    r"\b(?:first frame|start(?:ing)? (?:picture|photo|frame)|shot)\b"
    rf"|start\b.+\bwith (?:the )?(?:shop )?{_PHOTO_NUMBER})"
)
_OTHER_INTENT = re.compile(
    r"\b(?:not|never|avoid|unless|no|don't|reference|inspiration|hint|instead of|rather than)\b"
)


def real_pixels(
    measurement: photo_quality.PhotoMeasure, method: real_photo.FitChoice, x: int, y: int
) -> float:
    width = real_photo.source_width((measurement.width, measurement.height), method, x, y)
    return width * measurement.measured_width / measurement.width / measurement.enlargement


def alternative(
    scene: Scene,
    selected: LibraryEntry,
    measurement: photo_quality.PhotoMeasure,
    method: real_photo.FitChoice,
    x: int,
    y: int,
) -> str:
    other: real_photo.FitChoice = "extend" if method == "crop" else "crop"
    if real_pixels(measurement, other, x, y) >= MIN_REAL_PIXELS:
        return f" This photo has enough detail with the {other} fit."

    excluded = scene_references.excluded(scene) | {selected.number}
    for item in library_items.originals(scene.job):
        if item.number in excluded or not library_items.is_original_shop_photo(item):
            continue
        candidate = photo_quality.measure_file(scene.job, item.file)
        if candidate is None:
            continue
        for fit in (method, other):
            if real_pixels(candidate, fit, x, y) >= MIN_REAL_PIXELS:
                return f" Library photo {item.number} has enough detail with the {fit} fit."
    return ""


def owner_asked_for_shot(
    call: ToolCall, scene: Scene, library_item: int, quote: str | None
) -> bool:
    if not quote or (message := asked_changes.owner_message_for(call)) is None:
        return False
    if not owner_quotes.message_has_owner_sentence(message, quote):
        return False

    words = " ".join(quote.casefold().replace("’", "'").split())
    if _OTHER_INTENT.search(words) or not _USE_AS_SHOT.search(words):
        return False
    if _PHOTO.findall(words) != [str(library_item)]:
        return False

    ads = _AD.findall(words)
    if ads != [str(scene.job.number)] and (ads or call.session.jobs.count() > 1):
        return False
    scenes = _SCENE.findall(words)
    return scenes == [str(scene.number)] or (not scenes and scene.job.scenes.count() == 1)
