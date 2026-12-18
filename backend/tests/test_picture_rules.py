import pytest

from jobs.picture_rules import (
    BEFORE_IDEAS,
    MAIN_BEFORE_IDEAS,
    OLD_BEFORE_IDEAS_ALL,
    PEOPLE_BEFORE_IDEAS,
    PRODUCT_BEFORE_IDEAS,
    ROUND_4_BEFORE_IDEAS,
    split_picture_answer,
)


def test_the_ideas_closing_keeps_the_real_pictures_fact_before_the_people_fact() -> None:
    answer = f"Page and advice.\n\n{BEFORE_IDEAS}"

    body, closing = split_picture_answer(answer)

    assert body == "Page and advice."
    assert closing.splitlines() == [ROUND_4_BEFORE_IDEAS, PEOPLE_BEFORE_IDEAS]


@pytest.mark.parametrize("closing", OLD_BEFORE_IDEAS_ALL)
def test_every_ideas_closing_either_side_shipped_is_replayed(closing: str) -> None:
    assert split_picture_answer(f"Page and advice.\n\n{closing}") == ("Page and advice.", closing)


def test_mains_ideas_closing_is_among_the_old_closings() -> None:
    assert MAIN_BEFORE_IDEAS.splitlines() == [PRODUCT_BEFORE_IDEAS, PEOPLE_BEFORE_IDEAS]
    assert MAIN_BEFORE_IDEAS in OLD_BEFORE_IDEAS_ALL


@pytest.mark.parametrize("ending", [PRODUCT_BEFORE_IDEAS, "More page information."])
def test_a_saved_ideas_closing_is_replayed_and_other_endings_are_left_in_the_body(
    ending: str,
) -> None:
    body = "Page and advice."
    answer = f"{body}\n\n{ending}"

    expected = (body, ending) if ending == PRODUCT_BEFORE_IDEAS else (answer, "")
    assert split_picture_answer(answer) == expected
