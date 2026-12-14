"""Whether the portraits recorded with a picture or clip still fit the scene's portraits now.
A person's first portrait, saved after the picture, still fits; a replaced one doesn't."""

from typing import Any

import pytest

from jobs.cast import portraits_fit

MIA = ["Mia"]


def recorded(people: list[str], portraits: dict[str, str]) -> dict[str, Any]:
    return {"people": people, "cast_portraits": portraits}


@pytest.mark.parametrize(
    ("record", "now", "fits"),
    [
        pytest.param(recorded(MIA, {"Mia": "a.png"}), {"Mia": "a.png"}, True, id="same file"),
        pytest.param(recorded(MIA, {"Mia": "a.png"}), {"Mia": "b.png"}, False, id="replaced"),
        pytest.param(recorded(MIA, {"Mia": "a.png"}), {}, False, id="removed"),
        pytest.param(recorded(MIA, {}), {"Mia": "a.png"}, True, id="made before first portrait"),
        pytest.param(recorded(MIA, {}), {}, True, id="still no portrait"),
        pytest.param(recorded([], {}), {"Mia": "a.png"}, False, id="not named, portrait now"),
        pytest.param(recorded([], {}), {}, False, id="not named, no portrait"),
    ],
)
def test_each_row_of_the_rule(record: dict[str, Any], now: dict[str, str], fits: bool) -> None:
    assert portraits_fit(record, MIA, now, now) is fits


def test_a_portrait_replaced_after_the_first_one_made_after_the_record() -> None:
    assert portraits_fit(recorded(MIA, {}), MIA, {"Mia": "b.png"}, {"Mia": "a.png"}) is False


def test_a_person_the_record_holds_a_portrait_for_whom_the_scene_no_longer_shows() -> None:
    record = recorded(["Mia", "Kai"], {"Mia": "a.png", "Kai": "k.png"})
    assert portraits_fit(record, MIA, {"Mia": "a.png"}, {"Mia": "a.png"}) is False


def test_a_picture_of_two_made_before_any_portrait_for_a_scene_of_one() -> None:
    now = {"Mia": "a.png"}
    assert portraits_fit(recorded(["Mia", "Kai"], {}), MIA, now, now) is False


def test_a_person_added_to_the_scene_after_the_picture() -> None:
    record = recorded(MIA, {"Mia": "a.png"})
    now = {"Mia": "a.png", "Kai": "k.png"}
    assert portraits_fit(record, ["Mia", "Kai"], now, now) is False


@pytest.mark.parametrize(
    ("record", "now", "fits"),
    [
        pytest.param({"people": MIA}, {"Mia": "a.png"}, False, id="no cast_portraits"),
        pytest.param({"people": MIA}, {}, False, id="no cast_portraits, no portrait"),
        pytest.param({"cast_portraits": {}}, {"Mia": "a.png"}, False, id="no people"),
        pytest.param(
            {"cast_portraits": {"Mia": "a.png"}}, {"Mia": "a.png"}, True, id="no people, same"
        ),
        pytest.param(None, {}, False, id="no record"),
    ],
)
def test_a_record_without_both_fields_is_compared_for_equality_as_before(
    record: dict[str, Any] | None, now: dict[str, str], fits: bool
) -> None:
    assert portraits_fit(record, MIA, now, now) is fits
