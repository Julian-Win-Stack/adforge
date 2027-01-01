"""Check whether the Producer's plan can be made and report all problems together."""

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from chat.models import Message

from . import colours, library_items, notices, product_options
from .assembly import FRAME_RATE
from .cast import plan_findings
from .clothes_ad import makes_clothes_ad
from .library import LibraryEntry, LookFrame, OwnerPhoto, shown_as_it_is
from .models import Job, Scene
from .pace import (
    END_CARD_SECONDS,
    FIXED_WORDS_PER_SECOND,
    LONGEST_BROLL_LINE_SECONDS,
    LONGEST_CLIP_SECONDS,
    MAX_AD_TARGET_SECONDS,
    ad_seconds,
    h3_line_problem,
    h3_planned_clip_seconds,
    target_length_finding,
)
from .plan_form import (
    AD_TARGET_LIMIT,
    CastMember,
    PlanForm,
    ScenePlan,
    SceneWithPurpose,
    ShotDistance,
    ShotPermission,
    photo_showing_shot_text,
    restoring_archived_plan,
)
from .scene_paths import ScenePath, free_scene_path

PHOTO_THIS_WAY_BLANK = (
    "Scene {number}: the photo_this_way box is blank. Give the library number of the photo "
    "that shows the product the way this shot does (used, worn, held, open, next to a person "
    'or thing), or "none".'
)
PHOTO_THIS_WAY_OUTSIDE_LIBRARY = (
    "Scene {number}: library photo {photo} is not among this ad's originals, "
    'so photo_this_way is "none".'
)

# Asked of every shot of a clothes ad.
CLOTHES_AD_BOXES = ("distance", "ends_on_end_picture")
DISTANCE_BLANK = "Scene {number}: Choose a distance: wide, close or detail."
END_PICTURE_BLANK = (
    "Scene {number}: Say in ends_on_end_picture whether this shot ends on an end picture: "
    "yes or no."
)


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
    if "owner_asked_for" in fields:
        fields["owner_asked_for"] = fields["owner_asked_for"] or ""
    if "distance" in fields:
        fields["distance"] = fields["distance"] or ""
    if "ends_on_end_picture" in fields:
        fields["ends_on_end_picture"] = fields["ends_on_end_picture"] or ""
    for box in ("photo_showing_shot", "photo_this_way"):
        if box in fields:
            fields[box] = photo_showing_shot_text(fields[box])
    return {
        **fields,
        "line": scene.line or "",
        "product_motion": scene.product_motion or "",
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
    fields = scene_fields(scene, path)
    if isinstance(scene, SceneWithPurpose) and not scene.purpose:
        # A purpose is read downstream; a new scene without one takes its own words.
        fields["purpose"] = scene.shows
    return Scene(
        job=job,
        number=number,
        overlay=overlay,
        status=Scene.Status.FINISHED if text_only else Scene.Status.PLANNED,
        fact_checked=text_only,
        **fields,
    )


def _new_product_only_shot(
    scene: ScenePlan, number: int, checking: Collection[int], reused: Collection[int]
) -> SceneWithPurpose | None:
    if (
        not isinstance(scene, SceneWithPurpose)
        or scene.on_screen != "product"
        or scene.saved_person_in_shot
        or number in reused
        or number not in checking
        or ShotPermission(scene.owner_shot_permissions) & ShotPermission.SETTING
        or scene.owner_video is not None
    ):
        return None
    return scene


def photo_this_way_problem(scene: ScenePlan, number: int) -> str:
    """Only a shot of the product needs a choice, and only a blank is refused."""
    if (
        isinstance(scene, SceneWithPurpose)
        and scene.on_screen != "text"
        and scene.product_motion != "not shown"
        and scene.owner_video is None
        and scene.photo_this_way is None
    ):
        return PHOTO_THIS_WAY_BLANK.format(number=number)
    return ""


def clothes_ad_shot_problems(
    job: Job, scenes: Sequence[ScenePlan], *, checking: Collection[int]
) -> list[str]:
    """Every shot drawn for a clothes ad says how far the camera is and whether it ends on an end
    picture. Only a blank box is sent back."""
    if restoring_archived_plan() or not makes_clothes_ad(job):
        return []
    problems = []
    for number, scene in enumerate(scenes, 1):
        if (
            number not in checking
            or not isinstance(scene, SceneWithPurpose)
            or scene.on_screen == "text"
            # The owner's own footage is shown as it was filmed.
            or scene.owner_video is not None
        ):
            continue
        if scene.distance is None:
            problems.append(DISTANCE_BLANK.format(number=number))
        if scene.ends_on_end_picture is None:
            problems.append(END_PICTURE_BLANK.format(number=number))
    return problems


def without_unasked_end_picture[Plan: ScenePlan](job: Job, scene: Plan) -> Plan:
    """Only a clothes ad's shot says whether it ends on an end picture, so what reads the box
    never has to ask which ad it is in."""
    if (
        isinstance(scene, SceneWithPurpose)
        and scene.ends_on_end_picture is not None
        and (scene.on_screen == "text" or not makes_clothes_ad(job))
    ):
        return scene.model_copy(update={"ends_on_end_picture": None})
    return scene


def normalize_photo_this_way[Plan: ScenePlan](
    job: Job, scene: Plan, number: int, originals: Collection[int] | None = None
) -> tuple[Plan, str]:
    """An unrecognized choice is harmless. Save it as none and say what changed."""
    if not isinstance(scene, SceneWithPurpose):
        return scene, ""
    photo = scene.photo_this_way
    if not isinstance(photo, int):
        return scene, ""
    if originals is None:
        originals = {item.number for item in library_items.drawing_photos(job)}
    if photo in originals:
        return scene, ""
    note = PHOTO_THIS_WAY_OUTSIDE_LIBRARY.format(number=number, photo=photo)
    notices.post_notice(job, notices.PLAN_PHOTO_THIS_WAY_UNAVAILABLE, note, Message.Level.INFO)
    return scene.model_copy(update={"photo_this_way": "none"}), note


def _new_shot_with_people(
    scene: ScenePlan, number: int, checking: Collection[int], reused: Collection[int]
) -> SceneWithPurpose | None:
    """A new shot with a person in it that shows the product. The owner's own footage plays as
    it was filmed, so nothing is drawn for it and it is never one."""
    if (
        not isinstance(scene, SceneWithPurpose)
        or scene.on_screen == "text"
        or not scene.saved_person_in_shot
        or scene.product_motion == "not shown"
        or number in reused
        or number not in checking
        or scene.owner_video is not None
    ):
        return None
    return scene


def real_photo_first_problems(
    scenes: Sequence[ScenePlan], *, checking: Collection[int], reused: Collection[int] = ()
) -> list[str]:
    """A new drawn product-only shot names the shop photo that shows it, or none; one a photo
    shows says why it is drawn. A new shot with people that shows the product names the shop
    photo whose real product goes into it, or none with why it is drawn. Only a blank box is
    sent back; what is written is not judged."""
    problems = []
    for number, scene in enumerate(scenes, 1):
        with_people = _new_shot_with_people(scene, number, checking, reused)
        if with_people is not None:
            if with_people.photo_showing_shot is None:
                problems.append(
                    f"Scene {number}: Fill photo_showing_shot with the library number of the "
                    "shop photo whose real product goes into this shot (use_shop_photo with "
                    'real_product_in_scene), or "none" with draw_reason saying why it is drawn.'
                )
            elif with_people.photo_showing_shot == "none" and not with_people.draw_reason:
                problems.append(
                    f"Scene {number}: Fill draw_reason with why this shot is drawn rather than "
                    "holding the shop's real product."
                )
            continue
        shot = _new_product_only_shot(scene, number, checking, reused)
        if shot is None or shot.start_photo is not None:
            continue
        if shot.photo_showing_shot is None:
            problems.append(
                f"Scene {number}: Fill photo_showing_shot with the library number of the shop "
                'photo that already shows this shot, or "none" when no shop photo shows it.'
            )
        elif shot.photo_showing_shot != "none" and not shot.draw_reason:
            problems.append(
                f"Scene {number}: Shop photo {shot.photo_showing_shot} shows this shot. Start "
                "from it with start_photo, or fill draw_reason with why it is drawn anyway."
            )
    return problems


def product_shot_problems(
    scenes: Sequence[ScenePlan],
    library: Sequence[LibraryEntry],
    *,
    checking: Collection[int],
    reused: Collection[int] = (),
) -> list[str]:
    """Check new product shots and repeated views involving a changed scene."""
    plain = {
        photo.number for photo in library if photo.alone == "yes" and not shown_as_it_is(photo)
    }
    views: dict[tuple[int, ShotDistance], int] = {}
    problems = []
    for number, scene in enumerate(scenes, 1):
        if (
            not isinstance(scene, SceneWithPurpose)
            or scene.on_screen != "product"
            or scene.saved_person_in_shot
            or number in reused
            # The owner's own footage is shown as it was filmed: no view or setting is drawn.
            or scene.owner_video is not None
        ):
            continue
        permission = ShotPermission(scene.owner_shot_permissions)
        if _new_product_only_shot(scene, number, checking, reused) is not None:
            if scene.distance is None:
                problems.append(DISTANCE_BLANK.format(number=number))
            plain_start = scene.start_photo in plain
            if (scene.start_photo is None or plain_start) and not scene.product_setting:
                problems.append(
                    f"Scene {number}: Fill product_setting with the place, surface, light "
                    "and depth."
                    + (
                        " For a plain shop photo it is the place and light drawn around the "
                        "real product."
                        if plain_start
                        else ""
                    )
                )
        if (
            scene.start_photo is not None
            and scene.distance is not None
            and not permission & ShotPermission.REPEAT_VIEW
        ):
            view = (scene.start_photo, scene.distance)
            earlier = views.setdefault(view, number)
            if earlier != number and (earlier in checking or number in checking):
                problems.append(
                    f"Scenes {earlier} and {number} start from the same shop photo at the same "
                    "distance. Choose another photo or distance for one of them."
                )
    return problems


def product_motion_warning(scene: ScenePlan, option_photos: Sequence[LibraryEntry]) -> str:
    if scene.on_screen == "text" or scene.product_motion != "moved":
        return ""
    if not any(photo.printed_text == "many words or small print" for photo in option_photos):
        return ""
    return (
        "Small print can waver when the product moves because the video model redraws "
        "the label in every frame. If a viewer must read the words in this shot, keep the "
        "product still and pin the last frame with the same words; the camera or nearby "
        "hands can move. Or keep the action and let the words be read in another shot, "
        "if the plan has one."
    )


def check_plan(
    plan: PlanForm,
    library: Sequence[LibraryEntry],
    *,
    listed_options: Sequence[str] = (),
    owner_option: object = None,
    owner_option_in_words: bool = False,
    suggested_option: object = None,
    listed_colours: Sequence[str] = (),
    target_seconds: int | None = None,
    cast: Sequence[CastMember] | None = None,
    motion_warnings_for: Collection[int] | None = None,
) -> CheckedPlan:
    """Collect every problem without changing the plan. The paths are complete on success."""
    by_number = {item.number: item for item in library}
    paths: list[ScenePath] = []
    findings = [_Finding(problem) for problem in _ad_problems(plan, named_cast=cast is not None)]
    if target_seconds is not None and target_seconds > MAX_AD_TARGET_SECONDS:
        findings.append(
            _refusal(f"The plan's target is {target_seconds:,} seconds.", AD_TARGET_LIMIT)
        )
    chosen = _option_name(owner_option, listed_options)
    requested = _option_name(plan.product_option, listed_options)
    if plan.product_option and not requested:
        findings.append(
            _Finding(f'The page does not sell an option called "{plan.product_option}".')
        )
    if chosen and chosen != requested and (requested or plan.product_option):
        where = "in their words" if owner_option_in_words else "on the plan card"
        if chosen == product_options.ALL:
            finding = f"The shop owner chose all product options {where}."
        else:
            finding = f'The shop owner chose "{chosen}" {where}.'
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
        else:
            selected = _option_name(suggested_option, listed_options)
    option = product_options.named_in(listed_options, selected)
    # Whether a photo shows the option is the Ideas card's check (product_options.shown_in),
    # so the plan doesn't test it a second, different way.
    shop_photos = usable_shop_photos(library)
    option_photos = usable_shop_photos(shop_photos, option)
    missing = any(scene.on_screen != "text" for scene in plan.scenes) and not option_photos
    needs_product_photo = missing and not shop_photos
    if needs_product_photo:
        findings.append(
            _Finding(
                "The library has no usable shop photo of this product. "
                "Ask for a clear product photo."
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
        paths.append(free_scene_path(scene))
        scene_findings = _scene_problems(
            scene,
            plan,
            by_number,
            option,
            ad_colour,
            owner_chose=bool(chosen),
            named_cast=cast is not None,
        )
        if (motion_warnings_for is None or number in motion_warnings_for) and (
            warning := product_motion_warning(scene, option_photos)
        ):
            scene_findings.append(_Finding(warning))
        findings.extend(finding.with_prefix(f"Scene {number}: ") for finding in scene_findings)
    cuts = [scene.seconds for scene in plan.scenes]
    duration = ad_seconds(cuts)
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
    owner_chose: bool,
    named_cast: bool,
) -> list[_Finding]:
    problems: list[_Finding] = []
    problems.extend(_free_length_findings(scene))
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
            problems.extend(
                _photo_problems(
                    scene.start_photo, library, option, real_start=True, owner_chose=owner_chose
                )
            )
        return problems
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
    source_seconds = h3_planned_clip_seconds(seconds, spoken=bool(words))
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
                f'Library picture {number} does not show the chosen option, "{option}". It '
                f"shows \"{photo.option}\", so it is left out of this ad's library: it can't be "
                "picked as a reference or shown.",
                "Choose a photo of the shop owner's option." if owner_chose else "",
                refuses_free_plan=owner_chose,
            )
        )
    original = library_items.is_original_shop_photo(photo)
    if real_start and not original:
        problems.append(
            _refusal(
                f"Library picture {number} is not an original shop photo.",
                "Choose an original shop photo or leave start_photo null to draw a picture.",
            )
        )
    # A start picture shown as it is may be the product's own screen or pages.
    shows_product = _shows_the_product(photo) or (real_start and shown_as_it_is(photo))
    if not shows_product or (
        not real_start and not (original or isinstance(photo.source, OwnerPhoto))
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
        and (_shows_the_product(item) or (number in starts and shown_as_it_is(item)))
        and (
            library_items.is_original_shop_photo(item)
            or isinstance(item.source, OwnerPhoto | LookFrame)
        )
    }


def _shows_the_product(item: LibraryEntry) -> bool:
    # The picker uses "none" when the product itself is missing from the photo.
    return item.colour != colours.NONE and item.kind not in ("chart", "how-to")


def usable_shop_photos(library: Sequence[LibraryEntry], option: str = "") -> list[LibraryEntry]:
    return [
        item
        for item in library
        if (library_items.is_original_shop_photo(item) or isinstance(item.source, OwnerPhoto))
        and _shows_the_product(item)
        and (not option or item.option in ("", option))
    ]
