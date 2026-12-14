"""Prototype bare-first (free fake run): a product shot is drawn with the product bare and no
panel, then what touches it is added in a second call. Outside services faked. Prints what each
call sends, for reading scene by scene."""

from collections.abc import Callable
from typing import Any

import pytest
from django.conf import settings

from agents import product_shots
from gateway.fake import FakeModel
from jobs.models import ProducedItem

from .conftest import HeldSteps, handoffs
from .test_draw_product_shots import (  # noqa: F401
    drawn,
    form,
    redo,
    shot,
    six_scenes,
    starting_pictures,
)

pytestmark = pytest.mark.django_db(transaction=True)

PEOPLE = "No people. A pale wooden windowsill in soft morning light."


@pytest.fixture(autouse=True)
def bare_first() -> None:
    settings.BARE_FIRST = True
    settings.BARE_FIRST_PANEL = False
    settings.BARE_FIRST_MATCH = True


def _shots() -> tuple[str, dict[str, Any]]:
    return "draw_product_shots", {
        "people_place_light": PEOPLE,
        "shots": [
            shot(1, on_product="A hand holds the mug by its handle."),
            shot(2, on_product="nothing"),
            shot(3, on_product="A slice of lemon rests on the rim."),
        ],
    }


def show(title: str, request: dict[str, Any]) -> None:
    print(f"\n===== {title}: {len(request['pictures'])} pictures {request['pictures']}")
    print(request["prompt"])


@pytest.mark.usefixtures("six_scenes")
def test_bare_first_draws_bare_then_adds_only_where_something_touches(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, _shots())

    assert handoffs(product_shots.WIDE_PURPOSE) == []
    firsts = handoffs(product_shots.SHOT_PURPOSE)
    adds = handoffs(product_shots.ADD_PURPOSE)
    assert len(firsts) == 3 and len(adds) == 2
    for request in firsts:
        show(f"call 1 scene {request['details']['scene']}", request)
        assert "guide for this shot" not in request["prompt"]
        assert product_shots.BARE_LINE in request["prompt"]
        assert request["details"]["panel_key"] == ""
    for request in adds:
        show(f"call 2 scene {request['details']['scene']}", request)
        assert request["pictures"][0] == request["details"]["bare_key"]
    assert {a["details"]["scene"] for a in adds} == {1, 3}
    pictures = starting_pictures()
    assert sorted(pictures) == [1, 2, 3]
    for number, picture in pictures.items():
        record = form(picture)["bare_first"]
        print(number, record, picture.file)
        if number == 2:
            assert picture.file == record["bare_key"] or record["bare_key"]
        else:
            assert record["bare_key"] != picture.file
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).count() == 3


@pytest.mark.usefixtures("six_scenes")
def test_a_blank_on_product_is_refused_and_a_redo_needs_no_wide_picture(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(
        fake_model,
        say,
        steps,
        ("draw_product_shots", {"people_place_light": PEOPLE, "shots": [shot(1)]}),
    )
    assert handoffs(product_shots.SHOT_PURPOSE) == []

    drawn(fake_model, say, steps, _shots())
    drawn(fake_model, say, steps, redo((1, "Turn the handle to the left.")))
    again = handoffs(product_shots.SHOT_PURPOSE)[-1]
    show("redo call 1", again)
    assert "Turn the handle to the left." in again["prompt"]
    show("redo call 2", handoffs(product_shots.ADD_PURPOSE)[-1])
    assert len(handoffs(product_shots.ADD_PURPOSE)) == 3
