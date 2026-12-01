"""Check whether the Producer's plan can be made and report all problems together."""

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import colours, product_options
from .library import LibraryEntry, LookFrame, OwnerPhoto, PagePhoto
from .pace import (
    END_CARD_SECONDS,
    FIXED_WORDS_PER_SECOND,
    LENGTH_ALLOWANCE_SECONDS,
    LONGEST_CLIP_SECONDS,
    h3_clip_seconds,
    h3_line_problem,
)
from .plan_form import PlanForm, ScenePlan
from .scene_paths import ScenePath, path_for


@dataclass(frozen=True)
class CheckedPlan:
    paths: list[ScenePath]
    problems: list[str]
    product_option: str
    needs_product_photo: bool


def scene_fields(scene: ScenePlan, path: ScenePath) -> dict[str, Any]:
    """The scene row fields shared by writing and editing a checked plan."""
    return {
        **scene.model_dump(),
        "line": scene.line or "",
        "kind": path.kind,
        "person_shown": path.person_shown,
        "silent": (
            {"start": path.silent_start, "photo": scene.start_photo, "seconds": scene.seconds}
            if path.silent_start is not None
            else None
        ),
    }


def check_plan(
    plan: PlanForm,
    library: Sequence[LibraryEntry],
    *,
    listed_options: Sequence[str] = (),
    owner_option: object = None,
    listed_colours: Sequence[str] = (),
    target_seconds: int | None = None,
    exact_owner_lines: Collection[str] = (),
) -> CheckedPlan:
    """Collect every problem without changing the plan. The paths are complete on success."""
    by_number = {item.number: item for item in library}
    paths: list[ScenePath] = []
    problems = _ad_problems(plan)
    if target_seconds is not None and (problem := _target_problem(plan, target_seconds)):
        problems.append(problem)
    chosen = _option_name(owner_option, listed_options)
    requested = _option_name(plan.product_option, listed_options)
    if plan.product_option and not requested:
        problems.append(f'The page does not sell an option called "{plan.product_option}".')
    if chosen and requested and chosen != requested:
        if chosen == product_options.ALL:
            problems.append("The shop owner chose all product options on the plan card.")
        else:
            problems.append(f'The shop owner chose "{chosen}" on the plan card.')
    if requested == product_options.ALL and not chosen:
        problems.append("Choose one product option. The shop owner can choose all options.")
        requested = ""
    selected = chosen or requested
    if not selected and not plan.product_option:
        named = _photo_options(plan, by_number)
        if len(named) == 1:
            selected = next(iter(named))
        elif len(named) > 1:
            problems.append("The product photos show different options. Choose one product option.")
        elif len(listed_options) == 1:
            selected = listed_options[0]
    option = product_options.named_in(listed_options, selected)
    shop_photos = [
        item
        for item in library
        if isinstance(item.source, (PagePhoto, OwnerPhoto)) and _shows_the_product(item)
    ]
    missing = any(scene.on_screen != "text" for scene in plan.scenes) and not any(
        not option or item.option in ("", option) for item in shop_photos
    )
    needs_product_photo = missing and (not shop_photos or bool(chosen))
    if needs_product_photo:
        problems.append(
            "The library has no usable shop photo of this product. Ask for a clear product photo."
        )
    elif missing:
        problems.append(
            f'No usable shop photo shows "{option}". Choose an option with a clear product photo.'
        )
    ad_colour = colours.entry(plan.product_colour or "")
    if ad_colour and listed_colours and ad_colour not in map(colours.entry, listed_colours):
        problems.append(
            f'Choose one of the listed product colours. The plan names "{plan.product_colour}".'
        )
        ad_colour = ""
    for photo in dict.fromkeys(plan.product_photos):
        problems.extend(
            f"Product photos: {problem}" for problem in _photo_problems(photo, by_number, option)
        )
    for number, scene in enumerate(plan.scenes, start=1):
        path = path_for(scene.on_screen, scene.starts_from, scene.sound)
        scene_problems = _scene_problems(
            scene,
            plan,
            by_number,
            option,
            ad_colour,
            owner_exact=scene.line in exact_owner_lines,
        )
        if isinstance(path, str):
            scene_problems.append(path)
        else:
            paths.append(path)
        problems.extend(f"Scene {number}: {problem}" for problem in scene_problems)
    return CheckedPlan(paths, problems, selected, needs_product_photo)


def _option_name(said: object, listed_options: Sequence[str]) -> str:
    if not isinstance(said, str):
        return ""
    said = said.strip()
    if said.casefold() == product_options.ALL:
        return product_options.ALL
    # A pack or size may be described in the page text without having its own option in
    # the gallery. Keep those words for the ad, while a listed option has its exact name.
    return product_options.named_in(listed_options, said) if listed_options else said


def _ad_problems(plan: PlanForm) -> list[str]:
    problems: list[str] = []
    if not plan.scenes:
        problems.append("The ad has no scenes.")
    if not plan.music_mood:
        problems.append("Choose a mood for the ad's music.")
    if plan.person is not None and not any(scene.saved_person_in_shot for scene in plan.scenes):
        problems.append("The plan names a saved person, but no scene shows them.")
    speaks = any(scene.sound != "music" for scene in plan.scenes)
    if speaks and not plan.voice:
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
    owner_exact: bool,
) -> list[str]:
    problems: list[str] = []
    if scene.seconds is None:
        problems.append("Give the scene a length in seconds.")
    elif not math.isfinite(scene.seconds) or not 0 < scene.seconds <= LONGEST_CLIP_SECONDS:
        problems.append(
            f"The length must be more than zero and at most {LONGEST_CLIP_SECONDS} seconds."
        )
    if not scene.shows:
        problems.append("Say who is in the shot and what happens.")
    if scene.saved_person_in_shot and plan.person is None:
        problems.append("This shot shows the saved person, but the plan has no saved person.")
    if scene.on_screen == "talking" and not scene.saved_person_in_shot:
        problems.append("A talking scene must show the ad's saved person.")
    if scene.on_screen in ("product", "text") and scene.saved_person_in_shot:
        problems.append("A shot of only the product or text cannot show the saved person.")
    if scene.sound == "music" and scene.line:
        problems.append("A scene with only music cannot have a spoken line.")
    if scene.sound != "music" and not scene.line:
        problems.append("Give the scene its spoken line.")
    if scene.sound != "music" and scene.line:
        if problem := speech_problem(scene.line, scene.seconds, owner_exact=owner_exact):
            problems.append(problem)
    if scene.starts_from == "real_photo" and scene.start_photo is None:
        problems.append("Give the library number of the shop photo this shot starts from.")
    if scene.start_photo is not None:
        if scene.starts_from == "drawn":
            problems.append("A drawn shot does not start from a shop photo.")
        problems.extend(
            _photo_problems(
                scene.start_photo,
                library,
                option,
                real_start=scene.starts_from == "real_photo",
                ad_colour=ad_colour,
            )
        )
    return problems


def _target_problem(plan: PlanForm, target_seconds: int) -> str:
    lengths = [scene.seconds for scene in plan.scenes if scene.seconds is not None]
    if len(lengths) != len(plan.scenes) or not all(
        math.isfinite(seconds) and 0 < seconds <= LONGEST_CLIP_SECONDS for seconds in lengths
    ):
        return ""
    total = math.fsum(lengths) + END_CARD_SECONDS
    if total <= target_seconds + LENGTH_ALLOWANCE_SECONDS:
        return ""
    return (
        f"The scenes and end card total {total:g} seconds, more than the "
        f"{target_seconds}-second target plus {LENGTH_ALLOWANCE_SECONDS} seconds. "
        "Shorten the scenes or revise the target."
    )


def speech_problem(line: str, seconds: float | None, *, owner_exact: bool) -> str:
    """Check a spoken line against the model's clip limit and the scene's planned length."""
    words = len(line.split())
    if problem := h3_line_problem(words, owner_exact=owner_exact):
        return problem
    if seconds is None or not 0 < seconds <= LONGEST_CLIP_SECONDS:
        return ""
    speech = words / FIXED_WORDS_PER_SECOND
    if speech > seconds:
        return (
            f"The spoken line cannot fit in {seconds:g} seconds. "
            f"It takes about {speech:.2f} seconds to say."
        )
    filmed = h3_clip_seconds(words)
    if seconds > filmed:
        return (
            f"This line makes a {filmed}-second clip. "
            "Shorten the planned cut or give the scene a longer line."
        )
    return ""


def _photo_problems(
    number: int,
    library: Mapping[int, LibraryEntry],
    option: str,
    *,
    real_start: bool = False,
    ad_colour: str = "",
) -> list[str]:
    photo = library.get(number)
    if photo is None:
        return [f"The library has no picture {number}."]
    problems = []
    if option and photo.option not in ("", option):
        problems.append(f'Library picture {number} does not show the chosen option, "{option}".')
    original = isinstance(photo.source, (PagePhoto, OwnerPhoto))
    if real_start and not original:
        problems.append(f"Library picture {number} is not an original shop photo.")
    if not _shows_the_product(photo) or (
        not real_start and not (original or isinstance(photo.source, LookFrame))
    ):
        problems.append(f"Library picture {number} does not show the actual product.")
    if real_start and ad_colour and photo.colour not in (colours.NONE, ad_colour):
        problems.append(
            f'Library picture {number} shows the product in "{photo.colour}". '
            f'Choose a shop photo in "{ad_colour}" for this shot.'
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
