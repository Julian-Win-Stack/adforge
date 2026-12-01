"""The machine checks on the Producer's plan, without a database or a model."""

import pytest

from jobs.library import LibraryEntry, Made, PagePhoto
from jobs.plan_checks import check_plan
from jobs.plan_form import PlanForm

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


def test_colours_come_from_the_list_and_a_real_photo_keeps_its_colour() -> None:
    library = [photo(1, "green"), photo(2, "sage-green")]
    plans = [
        PlanForm.model_validate(plan(product_colour=colour))
        for colour in ("Ochre", "Green", "Sage Green")
    ]
    unknown, wrong_photo, right_photo = [
        check_plan(form, library, listed_colours=["green", "sage-green"]) for form in plans
    ]

    assert unknown.problems == ['Choose one of the listed product colours. The plan names "Ochre".']
    assert wrong_photo.problems == [
        'Scene 3: Library picture 2 shows the product in "sage-green". '
        'Choose a shop photo in "green" for this shot.'
    ]
    assert right_photo.problems == []
    assert check_plan(plans[1], [photo(1, "green"), photo(2, "none")]).problems == []


def test_a_real_photo_start_requires_an_original_shop_picture() -> None:
    made = photo(2, "green").model_copy(update={"source": Made(references=[1])})
    form = PlanForm.model_validate(plan())
    assert check_plan(form, [photo(1, "green"), made]).problems == [
        "Scene 3: Library picture 2 is not an original shop photo."
    ]


def test_an_ad_that_films_the_product_needs_a_usable_shop_picture() -> None:
    chart = photo(1, "none").model_copy(update={"kind": "chart", "label": "A sizing chart."})
    scene = MIXED_SCENES[1]
    form = PlanForm.model_validate(plan(scenes=[scene], person=None, product_photos=[]))

    assert check_plan(form, [chart]).problems == [
        "The library has no usable shop photo of this product. Ask for a clear product photo."
    ]


def test_photos_of_several_options_need_an_explicit_choice() -> None:
    library = [
        photo(1, "green").model_copy(update={"option": "Small"}),
        photo(2, "green").model_copy(update={"option": "Large"}),
    ]
    mixed = PlanForm.model_validate(plan(product_option=None))
    all_options = mixed.model_copy(update={"product_option": "all"})

    assert check_plan(mixed, library, listed_options=["Small", "Large"]).problems == [
        "The product photos show different options. Choose one product option, or say all."
    ]
    assert check_plan(all_options, library, listed_options=["Small", "Large"]).problems == []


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


def test_a_short_exact_owner_line_stays_usable_but_cannot_exceed_the_h3_limit() -> None:
    short = "Still hot."
    long = " ".join(["word"] * 40)
    both = [
        {**scene, "line": line} for scene, line in zip(MIXED_SCENES, (short, long), strict=False)
    ]
    form = PlanForm.model_validate(plan(scenes=both))
    checked = check_plan(
        form, [photo(1, "green"), photo(2, "cream")], exact_owner_lines={short, long}
    )
    assert checked.problems == ["Scene 2: The line takes more than 14 seconds to say."]
