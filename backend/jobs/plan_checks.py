"""Check whether the Producer's plan can be made and report all problems together."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from . import colours, product_options
from .library import LibraryEntry, OwnerPhoto, PagePhoto
from .pace import LONGEST_CLIP_SECONDS
from .plan_form import PlanForm, ScenePlan
from .scene_paths import ScenePath, path_for


@dataclass(frozen=True)
class CheckedPlan:
    paths: list[ScenePath]
    problems: list[str]
    product_option: str


def check_plan(
    plan: PlanForm,
    library: Sequence[LibraryEntry],
    *,
    listed_options: Sequence[str] = (),
    owner_option: object = None,
) -> CheckedPlan:
    """Collect every problem without changing the plan. The paths are complete on success."""
    by_number = {item.number: item for item in library}
    paths: list[ScenePath] = []
    problems = _ad_problems(plan)
    chosen = _option_name(owner_option, listed_options)
    requested = _option_name(plan.product_option, listed_options)
    if plan.product_option and not requested:
        problems.append(f'The page does not sell an option called "{plan.product_option}".')
    if chosen and requested and chosen != requested:
        if chosen == product_options.ALL:
            problems.append("The shop owner chose all product options on the plan card.")
        else:
            problems.append(f'The shop owner chose "{chosen}" on the plan card.')
    selected = chosen or requested
    option = product_options.named_in(listed_options, selected)
    for photo in dict.fromkeys(plan.product_photos):
        if problem := _photo_problem(photo, by_number, option):
            problems.append(f"Product photos: {problem}")
    for number, scene in enumerate(plan.scenes, start=1):
        path = path_for(scene.on_screen, scene.starts_from, scene.sound)
        scene_problems = _scene_problems(scene, plan, by_number, option)
        if isinstance(path, str):
            scene_problems.append(path)
        else:
            paths.append(path)
        problems.extend(f"Scene {number}: {problem}" for problem in scene_problems)
    return CheckedPlan(paths, problems, selected)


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
    scene: ScenePlan, plan: PlanForm, library: Mapping[int, LibraryEntry], option: str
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
    if scene.starts_from == "real_photo" and scene.start_photo is None:
        problems.append("Give the library number of the shop photo this shot starts from.")
    if scene.start_photo is not None:
        if scene.starts_from == "drawn":
            problems.append("A drawn shot does not start from a shop photo.")
        if problem := _photo_problem(scene.start_photo, library, option):
            problems.append(problem)
        elif scene.starts_from == "real_photo" and not isinstance(
            library[scene.start_photo].source, (PagePhoto, OwnerPhoto)
        ):
            problems.append(f"Library picture {scene.start_photo} is not an original shop photo.")
    return problems


def _photo_problem(photo: int, library: Mapping[int, LibraryEntry], option: str) -> str:
    if photo not in library:
        return f"The library has no picture {photo}."
    if option and library[photo].option not in ("", option):
        return f'Library picture {photo} does not show the chosen option, "{option}".'
    return ""
