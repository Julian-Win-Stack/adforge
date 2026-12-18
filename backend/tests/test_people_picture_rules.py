"""Saved picture answers keep their guidance after their pictures."""

import re

import pytest

from jobs import picture_rules


def people_scenes_in(answer: str) -> list[int]:
    # On the prototype the real-pictures lines (spec #1806 moment 3) follow this closing.
    closings = [
        block
        for block in answer.split("\n\n")
        if block.startswith(picture_rules.BEFORE_PICTURES_PREFIX)
        and block.endswith(f" {picture_rules.PEOPLE_BEFORE_PICTURES}")
    ]
    if not closings:
        return []
    scenes = closings[-1].removesuffix(picture_rules.PEOPLE_BEFORE_PICTURES)
    return [int(number) for number in re.findall(r"\d+", scenes)]


@pytest.mark.parametrize(
    "closing", picture_rules.FILM_CLOSINGS, ids=["product", "product-and-people", "people"]
)
def test_the_film_guidance_is_split_from_the_answer_and_removed_for_a_reread(closing: str) -> None:
    answer = f"Picture ready.\n\n{closing}"

    assert picture_rules.split_picture_answer(answer) == ("Picture ready.", closing)
    assert picture_rules.without_film_closing(answer) == "Picture ready."


@pytest.mark.parametrize("scenes", ["Scene 2 shows a person.", "Scenes 2, 3, 5 show a person."])
def test_the_plan_guidance_with_scene_numbers_is_a_closing_that_stays_on_a_reread(
    scenes: str,
) -> None:
    closing = (
        f"{picture_rules.BEFORE_PICTURES_PREFIX}{scenes} {picture_rules.PEOPLE_BEFORE_PICTURES}"
    )
    answer = f"Plan saved.\n\n{closing}"

    assert picture_rules.split_picture_answer(answer) == ("Plan saved.", closing)
    assert picture_rules.without_film_closing(answer) == answer


def test_unrelated_paragraphs_and_ideas_are_left_on_a_reread() -> None:
    ordinary = "Plan saved.\n\nBefore you make the pictures. Here are a few details."
    ideas = f"Page read.\n\n{picture_rules.BEFORE_IDEAS}"

    assert picture_rules.split_picture_answer(ordinary) == (ordinary, "")
    assert picture_rules.without_film_closing(ordinary) == ordinary
    assert picture_rules.without_film_closing(ideas) == ideas
