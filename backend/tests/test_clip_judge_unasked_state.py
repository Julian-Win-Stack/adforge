"""An unrequested product state reaches PRODUCT instead of bypassing its check."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs.models import ProducedItem, Scene

from .archived_cards import edit_scene_fields
from .conftest import (
    CLIP_PRODUCT_OK,
    REFERENCES_ENOUGH,
    ScriptedProducer,
    chat,
    handoffs,
    paid_for,
    recorded,
    results_of,
)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_broll import BROLL_PLAN, checked  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)
UNSEEN = "the mug's underside"
FAULT = "The mug grows a second handle at 4.6 s; the reference shows one."


@pytest.mark.parametrize(
    "asked_for, product_verdict, expected",
    [
        (False, "fail", "fail"),
        (False, "pass", "pass"),
        (False, "unsure", "unsure"),
        (True, "fail", "unsure"),
        (None, "fail", "unsure"),
    ],
)
def test_only_product_can_fail_an_unrequested_state_and_requested_states_stay_optional(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
    asked_for: bool | None,
    product_verdict: str,
    expected: str,
) -> None:
    first: dict[str, Any] = {
        **REFERENCES_ENOUGH,
        "verdict": "product not shown",
        "clip_shows": "The camera catches the mug's underside just before tea is poured.",
        "references_never_show": UNSEEN,
        **({"asked_for": asked_for} if asked_for is not None else {}),
    }
    fake_model.respond("check_clip_references", *([first, first] if asked_for is None else [first]))
    if asked_for is False:
        fake_model.respond(
            "check_clip_product",
            {
                **CLIP_PRODUCT_OK,
                "verdict": product_verdict,
                "compared_against": "Image 1" if product_verdict == "fail" else None,
                "clip_shows": FAULT if product_verdict == "fail" else None,
                "real_product_shows": "One handle." if product_verdict == "fail" else None,
                "fault_frame_times": [4.6] if product_verdict == "fail" else [],
                "fault": FAULT if product_verdict == "fail" else None,
                "references_never_show": UNSEEN if product_verdict == "unsure" else None,
            },
        )
    scene = Scene.objects.get(number=2)
    action = scene.shows
    if asked_for:
        action += " The camera tilts up to show the mug's underside before the pour."
        producer.told(
            "Show the underside of the mug before pouring.",
            ("edit_scene", {"scene": 2, "scene_plan": edit_scene_fields(scene, shows=action)}),
            "I changed the planned action.",
        )
        assert results_of("edit_scene")[-1].startswith("Changed the plan")
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    producer.told("Draw the mug.", draw(2, description=action), "I started the picture.")
    producer.steps_run()
    fake_model.respond("transcribe_line", {"text": BROLL_PLAN["plan"]["scenes"][1]["line"]})
    producer.told("Film the scene.", film(2, description=action, seconds=5), "I started the clip.")
    producer.steps_run()
    filmed = recent_results(fake_model)[-1].text
    choice = keep(2, still_wrong=FAULT, clean_seconds=[0, 4.5]) if expected == "fail" else keep(2)
    producer.told("Keep the usable footage.", choice, "I kept the shot.")
    [kept] = results_of("keep_clip")
    assert kept.startswith("Kept try 1 for scene 2.")
    assert paid_for().count("make_broll_clip") == 1

    clip = ProducedItem.objects.get(kind=ProducedItem.Kind.CLIP)
    ruling = clip.ruling
    assert ruling is not None
    assert ruling["verdict"] == expected
    assert ("check_clip_product" in paid_for()) is (asked_for is False)
    if asked_for is not None:
        assert (UNSEEN in handoffs("check_clip_references")[-1]["order"]) is asked_for
        assert ruling["answers"]["references"]["asked_for"] is asked_for
    assert ("It passes." in filmed.splitlines()) is (expected == "pass")
    if expected == "fail":
        assert "It fails." in filmed
        assert FAULT in filmed
        assert "Clean from 0 to 4.5 s." in kept
    if expected == "unsure":
        assert "You may keep this clip." in filmed
        assert any("Please watch scene 2's clip" in text for _, text in recorded(api, session_id))
        assert not any("Please watch" in text for _, text in chat(api, session_id))
    if asked_for is None:
        assert ModelCall.objects.filter(purpose="check_clip_references").count() == 2
        assert any("references show enough" in text for _, text in recorded(api, session_id))
