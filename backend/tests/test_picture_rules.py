import pytest

from jobs.picture_rules import (
    BEFORE_IDEAS,
    PEOPLE_BEFORE_IDEAS,
    PRODUCT_BEFORE_IDEAS,
    split_picture_answer,
)


def test_the_ideas_closing_keeps_the_product_fact_before_the_people_fact() -> None:
    answer = f"Page and advice.\n\n{BEFORE_IDEAS}"

    body, closing = split_picture_answer(answer)

    assert body == "Page and advice."
    assert closing.splitlines() == [PRODUCT_BEFORE_IDEAS, PEOPLE_BEFORE_IDEAS]


@pytest.mark.parametrize("ending", [PRODUCT_BEFORE_IDEAS, "More page information."])
def test_a_saved_ideas_closing_is_replayed_and_other_endings_are_left_in_the_body(
    ending: str,
) -> None:
    body = "Page and advice."
    answer = f"{body}\n\n{ending}"

    expected = (body, ending) if ending == PRODUCT_BEFORE_IDEAS else (answer, "")
    assert split_picture_answer(answer) == expected
