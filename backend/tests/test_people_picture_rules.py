"""Saved picture answers keep their guidance after their pictures."""

import re

import pytest

from jobs import picture_rules


def test_a_later_product_flag_stays_after_the_picture_on_replay() -> None:
    flag = picture_rules.SECOND_FLAG_FACT.format(count=3)
    film = picture_rules.BEFORE_FILM_FACT
    answer = f"Picture ready.\n\n{film}\n\n{flag}"

    assert picture_rules.split_picture_answer(answer) == ("Picture ready.", f"{film}\n\n{flag}")
    assert picture_rules.without_film_closing(answer) == f"Picture ready.\n\n{flag}"


def people_scenes_in(answer: str) -> list[int]:
    _, closing = picture_rules.split_picture_answer(answer)
    people = closing.partition("\n\n")[0]
    if not people.startswith(picture_rules.BEFORE_PICTURES_PREFIX) or not people.endswith(
        picture_rules.PEOPLE_BEFORE_PICTURES
    ):
        return []
    scenes = people.removesuffix(picture_rules.PEOPLE_BEFORE_PICTURES)
    return [int(number) for number in re.findall(r"\d+", scenes)]


@pytest.mark.parametrize(
    "closing",
    [
        picture_rules.BEFORE_FILM_FACT,
        picture_rules.PEOPLE_FILM_FACT,
        picture_rules.PEOPLE_BEFORE_FILM,
        picture_rules.CLOTHES_AD_PEOPLE_FILM_FACT,
        picture_rules.CLOTHES_AD_PEOPLE_BEFORE_FILM,
        picture_rules.CLOTHES_AD_STAY_FILM_FACT,
        picture_rules.CLOTHES_AD_STAY_BEFORE_FILM,
        picture_rules.JAN1_CLOTHES_AD_PEOPLE_FILM_FACT,
        picture_rules.JAN1_CLOTHES_AD_PEOPLE_BEFORE_FILM,
        picture_rules.DEC31_BEFORE_FILM_FACT,
        picture_rules.DEC31_PEOPLE_FILM_FACT,
        picture_rules.DEC31_PEOPLE_BEFORE_FILM,
        picture_rules.DEC31_CLOTHES_AD_PEOPLE_FILM_FACT,
        picture_rules.DEC31_CLOTHES_AD_PEOPLE_BEFORE_FILM,
        picture_rules.DEC29_CLOTHES_AD_PEOPLE_FILM_FACT,
        picture_rules.DEC29_CLOTHES_AD_PEOPLE_BEFORE_FILM,
        picture_rules.DEC25_PEOPLE_FILM_FACT,
        picture_rules.DEC25_PEOPLE_BEFORE_FILM,
        picture_rules.DEC24_PEOPLE_FILM_FACT,
        picture_rules.DEC24_PEOPLE_BEFORE_FILM,
    ],
    ids=[
        "product",
        "product-and-people",
        "people",
        "clothes-ad-product-and-people",
        "clothes-ad-people",
        "clothes-ad-stay-product-and-people",
        "clothes-ad-stay-people",
        "saved-jan1-clothes-ad-product-and-people",
        "saved-jan1-clothes-ad-people",
        "saved-dec31-product",
        "saved-dec31-product-and-people",
        "saved-dec31-people",
        "saved-dec31-clothes-ad-product-and-people",
        "saved-dec31-clothes-ad-people",
        "older-clothes-ad-product-and-people",
        "older-clothes-ad-people",
        "saved-dec25-product-and-people",
        "saved-dec25-people",
        "saved-dec24-product-and-people",
        "saved-dec24-people",
    ],
)
def test_the_film_guidance_is_split_from_the_answer_and_removed_for_a_reread(closing: str) -> None:
    answer = f"Picture ready.\n\n{closing}"

    assert picture_rules.split_picture_answer(answer) == ("Picture ready.", closing)
    assert picture_rules.without_film_closing(answer) == "Picture ready."


@pytest.mark.parametrize(
    "people",
    [picture_rules.PEOPLE_BEFORE_PICTURES, picture_rules.DEC24_PEOPLE_BEFORE_PICTURES],
    ids=["new", "saved"],
)
@pytest.mark.parametrize("scenes", ["Scene 2 shows a person.", "Scenes 2, 3, 5 show a person."])
def test_the_plan_guidance_with_scene_numbers_is_a_closing_that_stays_on_a_reread(
    scenes: str, people: str
) -> None:
    closing = f"{picture_rules.BEFORE_PICTURES_PREFIX}{scenes} {people}"
    answer = f"Plan saved.\n\n{closing}"

    assert picture_rules.split_picture_answer(answer) == ("Plan saved.", closing)
    assert picture_rules.without_film_closing(answer) == answer


def test_unrelated_paragraphs_and_ideas_are_left_on_a_reread() -> None:
    ordinary = "Plan saved.\n\nBefore you make the pictures. Here are a few details."
    ideas = f"Page read.\n\n{picture_rules.BEFORE_IDEAS}"

    assert picture_rules.split_picture_answer(ordinary) == (ordinary, "")
    assert picture_rules.without_film_closing(ordinary) == ordinary
    assert picture_rules.without_film_closing(ideas) == ideas


@pytest.mark.parametrize("saved_before_part_fix", [False, True])
def test_first_product_flag_stays_last_when_pictures_are_replayed_or_hidden(
    saved_before_part_fix: bool,
) -> None:
    first = picture_rules.FIRST_FLAG_FACT
    if saved_before_part_fix:
        first = (
            "The check failed this picture on the product. Drawing or editing the same way again "
            "mostly gives the same fault, so the next try for this shot goes by a more exact way "
            "when the shot has one, not another edit of this drawing. "
            f"{picture_rules.MORE_EXACT_WAYS}"
        )
    flag = f"{first}\nReal picture list\n1. Mug."
    closing = f"{picture_rules.PEOPLE_FILM_FACT}\n\n{flag}"
    answer = f"Picture ready.\n\n{closing}"

    assert picture_rules.split_picture_answer(answer) == ("Picture ready.", closing)
    assert picture_rules.without_film_closing(answer) == f"Picture ready.\n\n{flag}"
    assert picture_rules.with_picture_answer_detail(answer, "Picture hidden.") == (
        f"Picture ready.\nPicture hidden.\n\n{closing}"
    )


def test_later_plan_guidance_keeps_both_closings_below_tool_advice() -> None:
    people = (
        f"{picture_rules.BEFORE_PICTURES_PREFIX}Scene 1 shows a person. "
        f"{picture_rules.PEOPLE_BEFORE_PICTURES}"
    )
    pictures = f"{picture_rules.BEFORE_PICTURES}\nScene 1: picture 2 is the shot."
    answer = f"Plan saved.\n\n{people}\n\n{pictures}"

    assert picture_rules.split_picture_answer(answer) == ("Plan saved.", f"{people}\n\n{pictures}")
    assert people_scenes_in(answer) == [1]
    assert people_scenes_in(f"Plan saved.\n\n{pictures}") == []
    assert picture_rules.with_picture_answer_detail(answer, "Plan advice.") == (
        f"Plan saved.\nPlan advice.\n\n{people}\n\n{pictures}"
    )
