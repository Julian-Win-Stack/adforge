"""The machine checks on the Producer's plan, without a database or a model."""

import pytest

from jobs.library import LibraryEntry, LookFrame, Made, OwnerPhoto, PagePhoto
from jobs.on_screen_check import OWN_SCREEN_OR_PAGE
from jobs.plan_checks import (
    _photo_options,
    _photo_problems,
    check_plan,
    photo_this_way_problem,
    product_shot_problems,
    real_photo_first_problems,
)
from jobs.plan_form import (
    PHOTO_THIS_WAY_BOX,
    FreeScenePlan,
    PlanForm,
    SceneWithPurpose,
    ShotPermission,
)

from .test_write_plan import MIXED_SCENES, plan


def photo(number: int, colour: str) -> LibraryEntry:
    return LibraryEntry(
        number=number,
        file=f"shop/{number}.png",
        kind="side",
        side="front",
        alone="yes",
        colour=colour,
        label="The product from the front.",
        source=PagePhoto(photo=number),
    )


def test_a_start_picture_of_the_products_own_page_is_not_called_a_picture_without_it() -> None:
    page = photo(1, "none").model_copy(
        update={"kind": "how-to", "on_screen": "yes", "on_screen_note": OWN_SCREEN_OR_PAGE}
    )
    size_chart = photo(2, "none").model_copy(update={"kind": "chart", "on_screen": "no"})
    library = {1: page, 2: size_chart}

    assert not _photo_problems(1, library, "", real_start=True)
    [finding] = _photo_problems(2, library, "", real_start=True)
    assert "does not show the actual product" in finding.text


def test_the_option_of_a_start_picture_of_the_products_own_page_counts() -> None:
    page = photo(1, "none").model_copy(
        update={
            "kind": "chart",
            "option": "Digital",
            "on_screen": "yes",
            "on_screen_note": OWN_SCREEN_OR_PAGE,
        }
    )
    start = _shot(start_photo=1)
    form = PlanForm.model_validate(plan()).model_copy(
        update={"scenes": [start], "product_photos": []}
    )
    assert _photo_options(form, {1: page}) == {"Digital"}
    assert _photo_options(form, {1: page.model_copy(update={"on_screen": "no"})}) == set()


@pytest.mark.parametrize(
    ("print_on_photo", "motion", "photo_option", "warns"),
    [
        ("many words or small print", "moved", "Small", True),
        ("many words or small print", "moved", "", True),
        ("many words or small print", "moved", "Large", False),
        ("many words or small print", "still", "Small", False),
        ("many words or small print", "not shown", "Small", False),
        ("many words or small print", None, "Small", False),
        ("a few large words", "moved", "Small", False),
        ("none", "moved", "Small", False),
        (None, "moved", "Small", False),
    ],
)
def test_only_moving_a_product_with_small_print_on_a_usable_photo_warns(
    print_on_photo: str | None, motion: str | None, photo_option: str, warns: bool
) -> None:
    library = [
        photo(1, "green").model_copy(update={"option": "Small"}),
        photo(2, "green").model_copy(
            update={"option": photo_option, "printed_text": print_on_photo}
        ),
    ]
    form = PlanForm.model_validate(
        plan(
            scenes=[{**MIXED_SCENES[0], "product_motion": motion}],
            product_option="Small",
            product_photos=[1],
        )
    )

    checked = check_plan(form, library, listed_options=["Small", "Large"])

    assert not checked.problems
    warnings = [warning.casefold() for warning in checked.warnings]
    assert any("small print can waver" in warning for warning in warnings) == warns
    for warning in warnings:
        if "small print can waver" in warning:
            assert "pin the last frame with the same words" in warning
            assert "read in another shot" in warning
            assert "turned away" not in warning
            assert "on screen in the edit" not in warning


def test_colours_come_from_the_list_and_a_real_photo_keeps_its_colour() -> None:
    library = [photo(1, "green"), photo(2, "sage-green")]
    plans = [
        PlanForm.model_validate(plan(product_colour=colour))
        for colour in ("Ochre", "Green", "Sage Green")
    ]
    unknown, wrong_photo, right_photo = [
        check_plan(form, library, listed_colours=["green", "sage-green"]) for form in plans
    ]

    assert unknown.warnings == ['Choose one of the listed product colours. The plan names "Ochre".']
    assert wrong_photo.warnings == [
        'Scene 3: Library picture 2 shows the product in "sage-green". '
        'Choose a shop photo in "green" for this shot.'
    ]
    assert right_photo.problems == []


def test_a_real_photo_start_requires_an_original_shop_picture() -> None:
    made = photo(2, "green").model_copy(update={"source": Made(references=[1])})
    form = PlanForm.model_validate(plan())
    checked = check_plan(form, [photo(1, "green"), made])
    assert checked.warnings == [
        "Product photos: Library picture 2 does not show the actual product."
    ]
    [problem] = checked.problems
    assert problem.startswith("Scene 3: Library picture 2 is not an original shop photo.")


def test_a_plan_can_name_a_page_video_frame_as_the_shot_and_a_product_reference() -> None:
    frame = photo(2, "green").model_copy(update={"source": LookFrame(video=1, second=2)})
    scene = _shot(start_photo=2, photo_showing_shot=2, photo_this_way=2)
    form = PlanForm.model_validate(plan(product_photos=[2])).model_copy(update={"scenes": [scene]})

    checked = check_plan(form, [frame])

    assert not checked.problems
    assert not checked.needs_product_photo
    assert not any("Library picture 2" in warning for warning in checked.warnings)
    assert not real_photo_first_problems([scene], checking=(1,))
    assert not photo_this_way_problem(scene, 1)


def test_free_scene_checks_separate_source_length_from_the_planned_cut() -> None:
    shot = {**MIXED_SCENES[0], "seconds": 3.5}
    form = PlanForm.model_validate(plan(scenes=[shot]))
    checked = check_plan(form, [photo(1, "green"), photo(2, "green")])
    assert not checked.problems
    assert any("cannot fit in 3.5 seconds" in warning for warning in checked.warnings)

    longer = PlanForm.model_validate(plan(scenes=[{**shot, "seconds": 10}]))
    checked = check_plan(longer, [photo(1, "green"), photo(2, "green")])
    assert not checked.problems
    assert any("Shorten the planned cut" in warning for warning in checked.warnings)


@pytest.mark.parametrize(
    "source", [Made(references=[1]), OwnerPhoto(original="owner/original.jpg")]
)
def test_a_free_scene_refuses_a_derived_starting_picture_with_a_fix(
    source: Made | OwnerPhoto,
) -> None:
    made = photo(2, "green").model_copy(update={"source": source})
    scene = {**MIXED_SCENES[2], "seconds": 5}
    form = PlanForm.model_validate(plan(scenes=[scene], product_photos=[1]))

    checked = check_plan(form, [photo(1, "green"), made])

    assert checked.problems == [
        "Scene 1: Library picture 2 is not an original shop photo. "
        "Choose an original shop photo or leave start_photo null to draw a picture."
    ]


@pytest.mark.parametrize(
    ("kind", "colour"), [("chart", "green"), ("content", "none"), ("result", "none")]
)
def test_product_free_pictures_cannot_ground_an_ad(kind: str, colour: str) -> None:
    item = photo(2, colour).model_copy(update={"kind": kind})
    scene = MIXED_SCENES[1]
    form = PlanForm.model_validate(plan(scenes=[scene], person=None, product_photos=[]))
    missing = check_plan(form, [item])

    assert missing.needs_product_photo
    assert missing.warnings == [
        "The library has no usable shop photo of this product. Ask for a clear product photo."
    ]
    named = check_plan(PlanForm.model_validate(plan()), [photo(1, "green"), item])
    assert not named.needs_product_photo
    assert named.warnings == [
        "Product photos: Library picture 2 does not show the actual product.",
        "Scene 3: Library picture 2 does not show the actual product.",
    ]


def test_a_photo_can_fail_the_option_source_and_colour_checks_together() -> None:
    made = photo(2, "pink").model_copy(update={"source": Made(references=[1]), "option": "Large"})
    form = PlanForm.model_validate(plan(product_photos=[1], product_option="Small"))
    checked = check_plan(form, [photo(1, "green"), made], listed_options=["Small", "Large"])
    [problem] = checked.problems
    assert problem.startswith("Scene 3: Library picture 2 is not an original shop photo.")
    other_option, *rest = checked.warnings
    # The finding names the option the photo shows as well as the chosen one.
    assert other_option.startswith("Scene 3: Library picture 2 ")
    assert '"Small"' in other_option and '"Large"' in other_option
    assert rest == [
        'Scene 3: Library picture 2 shows the product in "pink". '
        'Choose a shop photo in "green" for this shot.',
    ]


def test_photos_of_several_options_need_an_explicit_choice() -> None:
    library = [
        photo(1, "green").model_copy(update={"option": "Small"}),
        photo(2, "green").model_copy(update={"option": "Large"}),
    ]
    mixed = PlanForm.model_validate(plan(product_option=None))
    all_options = mixed.model_copy(update={"product_option": "all"})

    listed = ["Small", "Large"]
    assert check_plan(mixed, library, listed_options=listed).warnings == [
        "The product photos show different options. Choose one product option."
    ]
    assert check_plan(all_options, library, listed_options=listed).warnings == [
        "Choose one product option. The shop owner can choose all options."
    ]
    for form in [mixed, all_options]:
        accepted = check_plan(form, library, listed_options=listed, owner_option="all")
        assert accepted.problems == []
        assert accepted.product_option == "all"

    large = mixed.model_copy(update={"product_photos": [2]})
    inferred = check_plan(large, library, listed_options=listed)
    assert inferred.problems == []
    assert inferred.product_option == "Large"


def test_the_plan_checks_do_not_repeat_the_cards_option_photo_check() -> None:
    library = [photo(1, "green").model_copy(update={"option": "Small"})]
    drawn = MIXED_SCENES[0]
    form = PlanForm.model_validate(plan(scenes=[drawn], product_photos=[], product_option="Large"))
    listed = ["Small", "Large"]

    for owner_pick in (None, "Large"):
        checked = check_plan(form, library, listed_options=listed, owner_option=owner_pick)
        assert checked.warnings == []
        assert not checked.needs_product_photo


@pytest.mark.parametrize(("scene_index", "seconds"), [(0, 7), (1, 6)])
def test_a_spoken_cut_cannot_outlast_the_clip_h3_will_film(scene_index: int, seconds: int) -> None:
    scenes = [
        {**scene, "seconds": seconds} if index == scene_index else scene
        for index, scene in enumerate(MIXED_SCENES)
    ]
    form = PlanForm.model_validate(plan(scenes=scenes))
    checked = check_plan(form, [photo(1, "green"), photo(2, "green")])
    assert checked.warnings == [
        f"Scene {scene_index + 1}: This line makes a {seconds - 1}-second clip. "
        "Shorten the planned cut or give the scene a longer line."
    ]


@pytest.mark.parametrize(("scene_seconds", "target_seconds"), [(12, 12), (10, 12), (15, None)])
def test_target_includes_the_end_card_and_allows_a_shorter_ad(
    scene_seconds: float, target_seconds: int | None
) -> None:
    scene = {**MIXED_SCENES[2], "seconds": scene_seconds}
    form = PlanForm.model_validate(plan(scenes=[scene], person=None, voice=None))
    checked = check_plan(
        form, [photo(1, "cream"), photo(2, "green")], target_seconds=target_seconds
    )
    assert checked.problems == []
    assert not checked.length_finding


def test_a_short_line_is_usable_and_the_h3_maximum_still_applies() -> None:
    short = "Still hot."
    long = " ".join(["word"] * 40)
    both = [
        {**MIXED_SCENES[0], "line": short, "seconds": 5},
        {**MIXED_SCENES[1], "line": long},
    ]
    form = PlanForm.model_validate(plan(scenes=both))
    checked = check_plan(form, [photo(1, "green"), photo(2, "cream")])
    [problem] = checked.problems
    assert problem.startswith("Scene 2: The line takes more than 14 seconds to say.")


def _shot(**changes: object) -> SceneWithPurpose:
    boxes: dict[str, object] = {
        "shows": "The product sits on a table.",
        "seconds": 4,
        "text_only": False,
        "product_setting": "On a table in side light.",
        "distance": "close",
        "product_motion": "still",
    }
    return FreeScenePlan.model_validate(boxes | changes).for_storage()


def test_a_drawn_product_shot_names_the_photo_that_shows_it_or_none() -> None:
    scenes = [
        _shot(),
        _shot(photo_showing_shot=2),
        _shot(photo_showing_shot=2, draw_reason="A hand lifts it."),
        _shot(photo_showing_shot="none"),
        _shot(start_photo=1),
    ]
    problems = real_photo_first_problems(scenes, checking=range(1, 6))
    assert len(problems) == 2
    blank, unexplained = problems
    assert blank.startswith("Scene 1:") and '"none"' in blank and "photo_showing_shot" in blank
    assert unexplained.startswith("Scene 2:")
    assert "start_photo" in unexplained and "draw_reason" in unexplained


def test_shots_that_are_not_new_product_only_shots_are_not_asked() -> None:
    blank = _shot()
    scenes = [
        _shot(people=["Mia"], photo_showing_shot=2),
        FreeScenePlan.model_validate(
            {"shows": "Words.", "seconds": 2, "text_only": True}
        ).for_storage(),
        blank,
        blank,
        blank.model_copy(update={"owner_shot_permissions": int(ShotPermission.SETTING)}),
        blank,
    ]
    assert real_photo_first_problems(scenes, checking=(1, 2, 3, 5), reused=(3,)) == []
    assert real_photo_first_problems(scenes, checking=(6,))[0].startswith("Scene 6:")


def test_a_plain_photo_start_is_asked_for_its_place_and_a_photo_in_a_place_is_not() -> None:
    library = [photo(1, "red"), photo(2, "red").model_copy(update={"alone": "no"})]
    plain, placed, drawn = (
        _shot(start_photo=1, product_setting=""),
        _shot(start_photo=2, product_setting="", distance="wide"),
        _shot(product_setting="", distance="detail"),
    )
    problems = product_shot_problems([plain, placed, drawn], library, checking=(1, 2, 3))
    assert [problem.split(":")[0] for problem in problems] == ["Scene 1", "Scene 3"]
    assert "place and light drawn around the real product" in problems[0]
    assert not any("starts from a plain shop photo" in problem for problem in problems)
    assert "place and light drawn around" not in problems[1]

    page = library[0].model_copy(update={"on_screen": "yes", "on_screen_note": OWN_SCREEN_OR_PAGE})
    assert product_shot_problems([plain], [page], checking=(1,)) == []


def test_the_plan_asks_which_photo_shows_the_product_this_way() -> None:
    box = FreeScenePlan.model_json_schema()["properties"]["photo_this_way"]
    assert box["description"] == PHOTO_THIS_WAY_BOX


def test_a_blank_photo_this_way_is_refused_for_a_scene_showing_the_product() -> None:
    assert photo_this_way_problem(_shot(), 3) == (
        "Scene 3: the photo_this_way box is blank. Give the library number of the photo that "
        "shows the product the way this shot does (used, worn, held, open, next to a person or "
        'thing), or "none".'
    )


@pytest.mark.parametrize(
    "boxes",
    [
        {"text_only": True},
        {"product_motion": "not shown"},
        {"owner_video": 1},
        {"photo_this_way": "none"},
        {"photo_this_way": 2},
    ],
)
def test_photo_this_way_accepts_an_answer_and_does_not_ask_exempt_shots(
    boxes: dict[str, object],
) -> None:
    assert photo_this_way_problem(_shot(**boxes), 1) == ""


def test_a_new_shot_with_people_names_its_photo_or_why_it_is_drawn_and_footage_is_not_asked() -> (
    None
):
    with_people = _shot(people=["Mia"])
    scenes = [
        with_people,
        _shot(people=["Mia"], photo_showing_shot="none"),
        _shot(people=["Mia"], photo_showing_shot="none", draw_reason="Her hand hides it."),
        _shot(people=["Mia"], photo_showing_shot=2),
        _shot(people=["Mia"], product_motion="not shown"),
        with_people.model_copy(update={"owner_video": 1}),
        with_people,
    ]
    problems = real_photo_first_problems(scenes, checking=range(1, 8), reused=(7,))
    assert problems == [
        "Scene 1: Fill photo_showing_shot with the library number of the shop photo whose real "
        'product goes into this shot (use_shop_photo with real_product_in_scene), or "none" '
        "with draw_reason saying why it is drawn.",
        "Scene 2: Fill draw_reason with why this shot is drawn rather than holding the shop's "
        "real product.",
    ]
