"""Check whether the Producer's plan can be made and report all problems together."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import colours, product_options
from .assembly import FRAME_RATE
from .cast import plan_findings
from .library import LibraryEntry, LookFrame, OwnerPhoto, PagePhoto
from .models import Job, Scene
from .pace import (
    END_CARD_SECONDS,
    FIXED_WORDS_PER_SECOND,
    LONGEST_BROLL_LINE_SECONDS,
    LONGEST_CLIP_SECONDS,
    ad_seconds,
    h3_line_problem,
    h3_planned_clip_seconds,
    target_length_finding,
)
from .plan_form import CastMember, PlanForm, ScenePlan
from .scene_paths import ScenePath, free_scene_path, path_for


@dataclass(frozen=True)
class CheckedPlan:
    paths: list[ScenePath]
    problems: list[str]
    product_option: str
    needs_product_photo: bool
    length_finding: str
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Finding:
    text: str
    fix: str = ""
    refuses_free_plan: bool = False

    def with_prefix(self, prefix: str) -> _Finding:
        return _Finding(prefix + self.text, self.fix, self.refuses_free_plan)


def _refusal(text: str, fix: str) -> _Finding:
    return _Finding(text, fix, refuses_free_plan=True)


def advice(warnings: Sequence[str]) -> str:
    if not warnings:
        return ""
    return "\n\nThese findings are advice. Decide which changes serve the ad.\n- " + "\n- ".join(
        warnings
    )


def scene_fields(scene: ScenePlan, path: ScenePath) -> dict[str, Any]:
    """The scene row fields shared by writing and editing a checked plan."""
    fields = scene.model_dump()
    if fields.get("purpose") is None:
        fields.pop("purpose", None)
    return {
        **fields,
        "line": scene.line or "",
        "kind": path.kind,
        "person_shown": path.person_shown,
        "silent": (
            {"start": path.silent_start, "photo": scene.start_photo, "seconds": scene.seconds}
            if path.silent_start is not None
            else None
        ),
    }


def new_scene(
    job: Job, number: int, scene: ScenePlan, path: ScenePath, *, overlay: str = ""
) -> Scene:
    """Create the planned row. A text-only cut already has everything it needs to join."""
    text_only = path.kind == Scene.Kind.TEXT
    return Scene(
        job=job,
        number=number,
        overlay=overlay,
        status=Scene.Status.FINISHED if text_only else Scene.Status.PLANNED,
        fact_checked=text_only,
        **scene_fields(scene, path),
    )


def check_plan(
    plan: PlanForm,
    library: Sequence[LibraryEntry],
    *,
    listed_options: Sequence[str] = (),
    owner_option: object = None,
    suggested_option: object = None,
    listed_colours: Sequence[str] = (),
    target_seconds: int | None = None,
    free_scenes: bool = False,
    cast: Sequence[CastMember] | None = None,
    require_photographed_option: bool = False,
) -> CheckedPlan:
    """Collect every problem without changing the plan. The paths are complete on success."""
    by_number = {item.number: item for item in library}
    paths: list[ScenePath] = []
    findings = [_Finding(problem) for problem in _ad_problems(plan, named_cast=cast is not None)]
    chosen = _option_name(owner_option, listed_options)
    requested = _option_name(plan.product_option, listed_options)
    if plan.product_option and not requested:
        findings.append(
            _Finding(f'The page does not sell an option called "{plan.product_option}".')
        )
    if chosen and chosen != requested and (requested or (free_scenes and plan.product_option)):
        if chosen == product_options.ALL:
            finding = "The shop owner chose all product options on the plan card."
        else:
            finding = f'The shop owner chose "{chosen}" on the plan card.'
        findings.append(_refusal(finding, "Use their choice or leave the option empty to keep it."))
    if requested == product_options.ALL and not chosen:
        findings.append(
            _Finding("Choose one product option. The shop owner can choose all options.")
        )
        requested = ""
    selected = chosen or requested
    if not selected and not plan.product_option:
        named = _photo_options(plan, by_number)
        if len(named) == 1:
            selected = next(iter(named))
        elif len(named) > 1:
            findings.append(
                _Finding("The product photos show different options. Choose one product option.")
            )
        elif len(listed_options) == 1:
            selected = listed_options[0]
        elif free_scenes:
            selected = _option_name(suggested_option, listed_options)
    option = product_options.named_in(listed_options, selected)
    shop_photos = usable_shop_photos(library)
    shown_options = list(dict.fromkeys(photo.option for photo in shop_photos if photo.option))
    missing = any(scene.on_screen != "text" for scene in plan.scenes) and not any(
        not option or item.option in ("", option) for item in shop_photos
    )
    needs_product_photo = missing and (not shop_photos or bool(chosen))
    if require_photographed_option and option and shown_options and option not in shown_options:
        findings.append(
            _refusal(
                f'No usable shop photo shows "{option}".',
                product_options.photographed_options_help(
                    shown_options,
                    listed_options,
                    when_none_listed="Ask the shop owner for a clear photo of a current option.",
                ),
            )
        )
    elif needs_product_photo:
        findings.append(
            _Finding(
                "The library has no usable shop photo of this product. "
                "Ask for a clear product photo."
            )
        )
    elif missing:
        findings.append(
            _Finding(
                f'No usable shop photo shows "{option}". '
                "Choose an option with a clear product photo."
            )
        )
    ad_colour = colours.entry(plan.product_colour or "")
    if ad_colour and listed_colours and ad_colour not in map(colours.entry, listed_colours):
        findings.append(
            _Finding(
                f'Choose one of the listed product colours. The plan names "{plan.product_colour}".'
            )
        )
        ad_colour = ""
    for photo in dict.fromkeys(plan.product_photos):
        findings.extend(
            finding.with_prefix("Product photos: ")
            for finding in _photo_problems(photo, by_number, option, owner_chose=bool(chosen))
        )
    for number, scene in enumerate(plan.scenes, start=1):
        path = (
            free_scene_path(scene)
            if free_scenes
            else path_for(scene.on_screen, scene.starts_from, scene.sound)
        )
        scene_findings = _scene_problems(
            scene,
            plan,
            by_number,
            option,
            ad_colour,
            free_scenes=free_scenes,
            owner_chose=bool(chosen),
            named_cast=cast is not None,
        )
        if isinstance(path, str):
            scene_findings.append(_Finding(path))
        else:
            paths.append(path)
        findings.extend(finding.with_prefix(f"Scene {number}: ") for finding in scene_findings)
    cuts = [scene.seconds for scene in plan.scenes]
    duration = ad_seconds(cuts)
    if not free_scenes:
        return CheckedPlan(
            paths,
            [finding.text for finding in findings],
            selected,
            needs_product_photo,
            target_length_finding(duration, target_seconds),
        )
    if all(seconds is not None and math.isfinite(seconds) and seconds > 0 for seconds in cuts):
        duration = sum(seconds for seconds in cuts if seconds is not None) + END_CARD_SECONDS
    if length_finding := target_length_finding(duration, target_seconds):
        findings.append(_Finding(length_finding))
    cast_problems, cast_warnings = (
        plan_findings(cast, plan.scenes) if cast is not None else ([], [])
    )
    return CheckedPlan(
        paths,
        [f"{finding.text} {finding.fix}" for finding in findings if finding.refuses_free_plan]
        + cast_problems,
        selected,
        needs_product_photo,
        "",
        [finding.text for finding in findings if not finding.refuses_free_plan] + cast_warnings,
    )


def _option_name(said: object, listed_options: Sequence[str]) -> str:
    if not isinstance(said, str):
        return ""
    said = said.strip()
    if said.casefold() == product_options.ALL:
        return product_options.ALL
    # A pack or size may be described in the page text without having its own option in
    # the gallery. Keep those words for the ad, while a listed option has its exact name.
    return product_options.named_in(listed_options, said) if listed_options else said


def _ad_problems(plan: PlanForm, *, named_cast: bool) -> list[str]:
    problems: list[str] = []
    if not plan.scenes:
        problems.append("The ad has no scenes.")
    if not plan.music_mood:
        problems.append("Choose a mood for the ad's music.")
    if plan.person is not None and not any(scene.saved_person_in_shot for scene in plan.scenes):
        problems.append("The plan names a saved person, but no scene shows them.")
    speaks = any(scene.sound != "music" for scene in plan.scenes)
    if speaks and not plan.voice and not named_cast:
        problems.append("Choose a voice for the scenes that have speech.")
    if not speaks and plan.voice:
        problems.append("The plan names a voice, but no scene has speech.")
    if len(colours.entry(plan.product_colour or "")) > 100:
        problems.append("The product colour is longer than 100 characters.")
    return problems


def _scene_problems(
    scene: ScenePlan,
    plan: PlanForm,
    library: Mapping[int, LibraryEntry],
    option: str,
    ad_colour: str,
    *,
    free_scenes: bool,
    owner_chose: bool,
    named_cast: bool,
) -> list[_Finding]:
    problems: list[_Finding] = []
    if free_scenes:
        problems.extend(_free_length_findings(scene))
    elif scene.seconds is None:
        problems.append(_Finding("Give the scene a length in seconds."))
    elif not math.isfinite(scene.seconds) or not 0 < scene.seconds <= LONGEST_CLIP_SECONDS:
        problems.append(
            _Finding(
                f"The length must be more than zero and at most {LONGEST_CLIP_SECONDS} seconds."
            )
        )
    elif scene.on_screen == "text" and scene.seconds < 1 / FRAME_RATE:
        problems.append(
            _Finding(
                f"An only-text scene needs at least one video frame ({1 / FRAME_RATE:g} seconds)."
            )
        )
    if not scene.shows:
        problems.append(_Finding("Say who is in the shot and what happens."))
    if scene.saved_person_in_shot and plan.person is None and not named_cast:
        problems.append(
            _Finding("This shot shows the saved person, but the plan has no saved person.")
        )
    if scene.on_screen == "talking" and not scene.saved_person_in_shot:
        problems.append(_Finding("A talking scene must show the ad's saved person."))
    if scene.on_screen in ("product", "text") and scene.saved_person_in_shot:
        problems.append(
            _Finding("A shot of only the product or text cannot show the saved person.")
        )
    if scene.sound == "music" and scene.line:
        problems.append(_Finding("A scene with only music cannot have a spoken line."))
    if scene.sound != "music" and not scene.line:
        problems.append(_Finding("Give the scene its spoken line."))
    if scene.on_screen == "text":
        if scene.start_photo is not None:
            problems.append(_Finding("An only-text scene has no starting photo."))
            if free_scenes or scene.start_photo not in library:
                problems.extend(
                    _photo_problems(
                        scene.start_photo,
                        library,
                        option,
                        real_start=free_scenes,
                        owner_chose=owner_chose,
                        free_scenes=free_scenes,
                    )
                )
        return problems
    if not free_scenes and scene.sound != "music" and scene.line:
        if problem := speech_problem(scene.line, scene.seconds):
            problems.append(_Finding(problem))
    if scene.starts_from == "real_photo" and scene.start_photo is None:
        problems.append(
            _Finding("Give the library number of the shop photo this shot starts from.")
        )
    if scene.start_photo is not None:
        if scene.starts_from == "drawn":
            problems.append(_Finding("A drawn shot does not start from a shop photo."))
        problems.extend(
            _photo_problems(
                scene.start_photo,
                library,
                option,
                real_start=scene.starts_from == "real_photo",
                ad_colour=ad_colour,
                owner_chose=owner_chose,
                free_scenes=free_scenes,
            )
        )
    return problems


def _free_length_findings(scene: ScenePlan) -> list[_Finding]:
    seconds = scene.seconds
    if scene.on_screen == "text":
        if seconds is None or not math.isfinite(seconds) or seconds < 1 / FRAME_RATE:
            return [
                _refusal(
                    "A words-page scene needs a playable length.",
                    "Give it at least one video frame.",
                )
            ]
        return []
    if seconds is None or not math.isfinite(seconds) or not 0 < seconds <= LONGEST_CLIP_SECONDS:
        return [
            _refusal(
                "The length cannot be filmed.",
                f"Choose a cut above zero and at most {LONGEST_CLIP_SECONDS} seconds.",
            )
        ]
    words = len((scene.line or "").split())
    source_seconds = h3_planned_clip_seconds(seconds)
    limit = math.floor(min(source_seconds, LONGEST_BROLL_LINE_SECONDS) * FIXED_WORDS_PER_SECOND)
    if words > limit:
        problem = h3_line_problem(words, cut_seconds=source_seconds)
        return [
            _refusal(problem, f"At most {limit} words fit. Shorten the line or split the scene.")
        ]
    if words and (problem := h3_line_problem(words, cut_seconds=seconds)):
        return [_Finding(problem)]
    return []


def speech_problem(line: str, seconds: float | None) -> str:
    """Check a spoken line against the model's clip limit and the scene's planned length."""
    return h3_line_problem(len(line.split()), cut_seconds=seconds)


def _photo_problems(
    number: int,
    library: Mapping[int, LibraryEntry],
    option: str,
    *,
    real_start: bool = False,
    ad_colour: str = "",
    owner_chose: bool = False,
    free_scenes: bool = False,
) -> list[_Finding]:
    photo = library.get(number)
    if photo is None:
        return [
            _refusal(f"The library has no picture {number}.", "Use an existing library number.")
        ]
    problems: list[_Finding] = []
    if option and photo.option not in ("", option):
        problems.append(
            _Finding(
                f'Library picture {number} does not show the chosen option, "{option}".',
                "Choose a photo of the shop owner's option." if owner_chose else "",
                refuses_free_plan=owner_chose,
            )
        )
    original = isinstance(photo.source, (PagePhoto, OwnerPhoto))
    processed_owner_photo = (
        isinstance(photo.source, OwnerPhoto) and photo.file != photo.source.original
    )
    if real_start and (not original or (free_scenes and processed_owner_photo)):
        problems.append(
            _refusal(
                f"Library picture {number} is not an original shop photo.",
                "Choose an original shop photo or leave start_photo null to draw a picture.",
            )
        )
    if not _shows_the_product(photo) or (
        not real_start and not (original or isinstance(photo.source, LookFrame))
    ):
        problems.append(_Finding(f"Library picture {number} does not show the actual product."))
    if real_start and ad_colour and photo.colour not in (colours.NONE, ad_colour):
        problems.append(
            _Finding(
                f'Library picture {number} shows the product in "{photo.colour}". '
                f'Choose a shop photo in "{ad_colour}" for this shot.'
            )
        )
    return problems


def _photo_options(plan: PlanForm, library: Mapping[int, LibraryEntry]) -> set[str]:
    starts = [
        scene.start_photo
        for scene in plan.scenes
        if scene.starts_from == "real_photo" and scene.start_photo is not None
    ]
    return {
        item.option
        for number in (*plan.product_photos, *starts)
        if (item := library.get(number)) is not None
        and item.option
        and _shows_the_product(item)
        and isinstance(item.source, (PagePhoto, OwnerPhoto, LookFrame))
    }


def _shows_the_product(item: LibraryEntry) -> bool:
    # The picker uses "none" when the product itself is missing from the photo.
    return item.colour != colours.NONE and item.kind not in ("chart", "how-to")


def usable_shop_photos(library: Sequence[LibraryEntry], option: str = "") -> list[LibraryEntry]:
    return [
        item
        for item in library
        if isinstance(item.source, (PagePhoto, OwnerPhoto))
        and _shows_the_product(item)
        and (not option or item.option in ("", option))
    ]
