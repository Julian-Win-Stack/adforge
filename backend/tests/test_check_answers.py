"""Validate the fact check's answer against the scenes it received."""

from typing import Any

import pydantic
import pytest

from jobs.checks import fact_check_for

from .conftest import FACTS_OK, facts_ok
from .test_producer_checks import shows_wrong


def test_a_fact_check_cannot_return_an_unclear_decision() -> None:
    with pytest.raises(pydantic.ValidationError, match="checked"):
        fact_check_for([1, 2, 3], showing=[]).model_validate(
            {
                "decision": "unclear",
                "reason": "The page contradicts itself.",
                "question": "Which price is right?",
                "lines": [],
            }
        )


def test_a_fact_check_that_keeps_the_rules_is_read() -> None:
    answer = shows_wrong("The page doesn't mention tea.", passing=(1, 3))
    assert fact_check_for([1, 2, 3], showing=[2]).model_validate(answer).lines


@pytest.mark.parametrize(
    ("verdict", "told"),
    [
        pytest.param(
            shows_wrong("The page doesn't mention tea.", passing=(1, 3), wrong="both"),
            'Scene 2 has no "shows": only its line can be wrong.',
            id="a talking scene's line and shows found wrong",
        ),
        pytest.param(
            {
                **FACTS_OK,
                "lines": [
                    *facts_ok(1, 3)["lines"],
                    {
                        "scene": 2,
                        "verdict": "wrong",
                        "wrong": None,
                        "problem": "Unsupported.",
                        "page_says": "Nothing.",
                    },
                ],
            },
            'A "wrong" line needs what is wrong, its problem and what the page says.',
            id="wrong without saying what",
        ),
    ],
)
def test_a_fact_check_that_doesnt_say_which_part_is_wrong_cant_be_read(
    verdict: dict[str, Any], told: str
) -> None:
    # The mug's three scenes, all said to camera.
    with pytest.raises(pydantic.ValidationError, match=told):
        fact_check_for([1, 2, 3], showing=[]).model_validate(verdict)
