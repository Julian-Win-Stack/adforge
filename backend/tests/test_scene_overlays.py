"""The Producer reads saved overlay words separately from the picture instructions."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel, turn
from gateway.types import ToolUse

from .conftest import FACTS_OK, NO_CHOICES, READABLE, HeldSteps, handoffs
from .legacy_ads import open_legacy_ad
from .test_producer_broll import BROLL_PLAN, picture_of

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.mark.parametrize("overlay", ["Hand-thrown", None])
def test_the_producer_can_read_an_archived_overlay_and_draw_without_its_words(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    steps: HeldSteps,
    overlay: str | None,
) -> None:
    plan = {
        **BROLL_PLAN,
        "plan": {
            **BROLL_PLAN["plan"],
            "scenes": [
                {**scene, "overlay": overlay if number == 2 else None}
                for number, scene in enumerate(BROLL_PLAN["plan"]["scenes"], 1)
            ],
        },
    }
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})]),
        open_legacy_ad(plan),
        turn(says="The plan is ready."),
    )
    fake_model.respond("check_page", READABLE)
    say(product_page_url)
    fake_model.respond(
        "produce",
        turn(calls=[("create_person", {})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(says="The script is checked."),
    )
    fake_model.respond("fact_check", FACTS_OK)
    say("Go on")
    picture_of(fake_model, steps, say, 2)

    producer = [request for request in fake_model.turns_taken if request.purpose == "produce"][-1]
    producer_words = "\n".join(
        each.result if isinstance(each, ToolUse) else each.text
        for each in producer.handoff.conversation
    )
    if overlay:
        assert f'scene 2 "{overlay}"' in producer_words
        assert overlay not in handoffs("draw_scene_picture")[0]["prompt"]
    else:
        assert "Overlays: none." in producer_words
    descriptions = [
        tool.arguments.model_json_schema()["properties"]["overlay"]["description"]
        for tool in producer.tools
        if tool.name in {"edit_scene", "add_scene"}
    ]
    assert len(descriptions) == 2
    assert all("finished ad" in text for text in descriptions)
