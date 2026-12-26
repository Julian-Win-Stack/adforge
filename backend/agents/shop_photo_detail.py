"""Check how much original detail a fitted shop photo can give the scene."""

import re

from jobs import library_items, photo_quality, real_photo, scene_references
from jobs.library import LibraryEntry, shown_as_it_is
from jobs.models import Scene

from . import asked_changes
from .models import ToolCall
from .scene_agent import new_place_photo

MIN_REAL_PIXELS = 400

_PHOTO_NUMBER = r"(?:library (?:item |photo )?|photo(?: number)? )#?\s*(\d+)\b"
_AD_NUMBER = r"ad (?:number )?#?\s*(\d+)\b"
_SCENE_NUMBER = r"(?:scene|shot) (?:number )?#?\s*(\d+)\b"
_PHOTO = re.compile(rf"\b{_PHOTO_NUMBER}")
_AD = re.compile(rf"\b{_AD_NUMBER}")
_SCENE = re.compile(rf"\b{_SCENE_NUMBER}")
_PICTURE = rf"(?:the )?(?:shop )?{_PHOTO_NUMBER}"
_FRAME = r"(?:(?:first|starting|opening) frame|(?:starting|opening) (?:picture|photo)|shot)"
_SCOPE = rf"(?:(?:,)? (?:for |of |in |on )?(?:the )?(?:{_AD_NUMBER}|{_SCENE_NUMBER}))*"
_USE_AS_SHOT = re.compile(
    r"(?:(?:please|(?:can|could|would) you|i (?:want you to|want to|would like you to)"
    r"|i'd like you to) )*"
    rf"(?:use {_PICTURE} (?:as |for )(?:the |this )?{_FRAME}"
    rf"|make {_PICTURE} (?:the )?{_FRAME}"
    rf"|start (?:the scene|the shot|{_SCENE_NUMBER}){_SCOPE} with {_PICTURE}){_SCOPE}"
    r"(?:, please)?[.!?]?"
)


def fit_used(item: LibraryEntry, method: real_photo.FitChoice) -> real_photo.FitChoice:
    """The fit code really makes when asked for `method` on this photo."""
    if real_photo.cut_instead_of_extended(item.file, item.alone, method):
        return "crop"
    # Extending sends the picture to the picture model, which a how-to never reaches.
    if item.kind == "how-to" and shown_as_it_is(item):
        return "crop"
    return method


def real_pixels(
    measurement: photo_quality.PhotoMeasure, method: real_photo.FitChoice, x: int, y: int
) -> float:
    width = real_photo.source_width(
        (measurement.measured_width, measurement.measured_height), method, x, y
    )
    return width / measurement.enlargement


def alternative(
    scene: Scene,
    selected: LibraryEntry,
    measurement: photo_quality.PhotoMeasure,
    method: real_photo.FitChoice | None,
    x: int,
    y: int,
) -> str:
    """Another way to start the scene from a shop photo with enough detail: the selected photo
    with its other fit, or another photo. `method` None: the selected photo is put in a new
    place, which has no other fit. A plain photo another photo would be is counted at the full
    width of the frame, as a new place lays it by default."""
    if method is not None:
        other: real_photo.FitChoice = "extend" if method == "crop" else "crop"
        if fit_used(selected, other) == other and real_pixels(measurement, other, x, y) >= (
            MIN_REAL_PIXELS
        ):
            return f" This photo has enough detail with the {other} fit."

    excluded = scene_references.excluded(scene) | {selected.number}
    for item in library_items.originals(scene.job):
        if (
            item.number in excluded
            or not library_items.is_original_shop_photo(item)
            or (selected.option and item.option not in ("", selected.option))
        ):
            continue
        candidate = photo_quality.measure_file(scene.job, item.file)
        if candidate is None:
            continue
        if new_place_photo.is_new_place(item, scene):
            if new_place_photo.own_detail(candidate) >= MIN_REAL_PIXELS:
                return f" Library photo {item.number} has enough detail in a new place."
            continue
        fits: tuple[real_photo.FitChoice, ...] = ("crop", "extend")
        if method == "extend":
            fits = ("extend", "crop")
        for fit in fits:
            if fit_used(item, fit) == fit and real_pixels(candidate, fit, x, y) >= MIN_REAL_PIXELS:
                return f" Library photo {item.number} has enough detail with the {fit} fit."
    return ""


def owner_asked_for_shot(
    call: ToolCall, scene: Scene, library_item: int, quote: str | None
) -> bool:
    """Did the owner ask for this photo as the shot in a message the Producer had read?"""
    if not quote:
        return False

    words = " ".join(quote.casefold().replace("’", "'").split())
    if not _USE_AS_SHOT.fullmatch(words):
        return False
    if _PHOTO.findall(words) != [str(library_item)]:
        return False

    ads = _AD.findall(words)
    if ads != [str(scene.job.number)] and (ads or call.session.jobs.count() > 1):
        return False
    scenes = _SCENE.findall(words)
    if scenes != [str(scene.number)] and (scenes or scene.job.scenes.count() != 1):
        return False
    owner_texts = asked_changes.owner_messages_for(call).values_list("text", flat=True)
    quoted_message = quote.strip()
    return any(text.strip() == quoted_message for text in owner_texts.iterator())
