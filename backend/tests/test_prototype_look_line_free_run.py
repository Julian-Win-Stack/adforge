"""Prototype #1551, try-it free run: the look line is measured, written in fixed parts, tested
on two test pictures, rewritten once, and the saved version reaches a product shot's prompt.
Every outside service is faked. Prints what each step sends."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from adforge import file_store
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from chat.models import Message
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import notices, product_look
from jobs.models import Job, Product

from .conftest import HeldSteps, handoffs, recorded
from .test_one_agent_scene_pictures import saved_plan  # noqa: F401 (a fixture)
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("saved_plan")]

BOX = {"left": 0.2, "top": 0.1, "right": 0.8, "bottom": 0.9}
MEASURES = [
    {"name": "handle width / mug height", "share": 0.3},
    {"name": "mug width / mug height", "share": 0.9},
    {"name": "rim thickness / mug height", "share": 0.05},
]
PARTS = {
    "what_it_is": "A stoneware mug with a loop handle",
    "parts": "the cup, the handle",
    "size": "9 cm tall, about the height of a palm",
    "proportions": "about as wide as it is tall; the handle is a third of the height",
    "depth": "a round solid body, not flat",
    "edges_and_surface": "a rounded rim, a glossy glaze",
    "joins": "the handle joins the side at two points",
    "missing": "no lid, no saucer",
    "colour_and_material": "green stoneware, not blue",
    "printed_words": "none",
    "sides": "front and side; no photo shows the bottom",
    "use_line": "An adult holds it by the handle and drinks from it.",
}
FIRST = {**PARTS, "measures": MEASURES}
REWRITTEN = {**PARTS, "joins": "the handle joins the side at the top and bottom, a closed loop"}


def compared(*, joins_same: bool, width: float) -> dict[str, Any]:
    return {
        "parts": [
            {"part": part, "same": part != "joins" or joins_same, "what_differs": ""}
            for part in product_look.PART_NAMES
        ]
        if joins_same
        else [
            {"part": "joins", "same": False, "what_differs": "the handle is an open hook"},
            {"part": "depth", "same": True, "what_differs": ""},
        ],
        "measures": [
            {"name": "Handle width / mug height", "share": 0.31},
            {"name": "mug width / mug height", "share": width},
            {"name": "rim thickness / mug height", "share": 0.05},
        ],
    }


def test_the_look_line_is_tested_rewritten_once_and_reaches_a_product_shot(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    job = Job.objects.get()
    Product.objects.filter(pk=job.product_id).update(real_size="Mug: 9 cm x 3 cm")
    fake_model.respond("pick_measuring_photo", {"photo": 2, "box": BOX})
    fake_model.respond("write_product_look", FIRST, REWRITTEN)
    fake_model.answer_unscripted("find_drawn_product", lambda _: {"box": BOX})
    # Round 1: one picture shows a wrong join, the other a measure 20% off. Round 2 passes.
    fake_model.respond(
        "compare_product_look",
        compared(joins_same=False, width=0.9),
        compared(joins_same=True, width=1.08),
        compared(joins_same=True, width=0.92),
        compared(joins_same=True, width=0.88),
    )
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "draw_product_shots",
                    {
                        "people_place_light": "A woman at a kitchen table, morning light.",
                        "picks": [],
                        "shots": [
                            {
                                "scene": 1,
                                "description": "Her hand lifts the mug by its handle.",
                                "real_size": "The mug is 9 cm tall, the height of a palm.",
                                "product_words": "none in view",
                            },
                            {
                                "scene": 2,
                                "description": "The mug on the table, close.",
                                "real_size": "The mug is 9 cm tall, the height of a palm.",
                                "product_words": "none in view",
                            },
                        ],
                    },
                )
            ]
        ),
    )
    say("Draw the product shots.")
    steps.run_held()

    product = Product.objects.get(pk=job.product_id)
    print("\n=== measuring:", handoffs("pick_measuring_photo"))
    for each in handoffs("write_product_look"):
        print("\n=== writer round", each["round"], "differences:", each["differences"])
    tests = ModelCall.objects.filter(purpose="draw_look_test").order_by("created_at")
    for call in tests:
        print("\n=== test picture", call.handoff["details"], "\n", call.handoff["prompt"])
    for each in handoffs("compare_product_look"):
        print("\n=== compare", each["round"], each["picture"], each["measures"])
    print("\n=== saved look:", product.product_look)

    assert product.product_look_status == product_look.READY
    assert product.product_look == product_look.joined(product_look.LookParts(**REWRITTEN))
    assert [each["round"] for each in handoffs("write_product_look")] == [1, 2]
    # The two pictures run at the same time, so either may get either scripted answer.
    assert sorted(
        line.split(": ", 1)[1] for line in handoffs("write_product_look")[1]["differences"]
    ) == [
        "joins: the handle is an open hook",
        "mug width / mug height reads 1.08 on the drawing, 0.90 on the real product (20% off)",
    ]
    assert len(tests) == 4
    assert sorted(call.handoff["details"]["picture"] for call in tests) == [
        "in_hand",
        "in_hand",
        "in_use",
        "in_use",
    ]
    for call in tests:
        prompt = call.handoff["prompt"]
        assert prompt.startswith("Image 1: The product, a real photo of it (library photo")
        assert prompt.endswith(
            product_look.DRAWING_LINE.format(look=call.handoff["details"]["look"])
            + "\n"
            + PRODUCT_DESIGN_LINE
        )
        assert "Real size of the product: Mug: 9 cm x 3 cm" in prompt
    warnings = recorded(api, session_id, kind=notices.PRODUCT_LOOK_TESTED.name)
    print("\n=== notice:", warnings)
    [(_, text)] = warnings
    key = text.rsplit("Record: ", 1)[1].rstrip(".")
    record = json.loads(file_store.read(key))
    assert record["saved_round"] == 2 and record["passed"]
    assert [each["round"] for each in record["rounds"]] == [1, 2]
    assert {
        each["pictures"][name]["measures"][1]["off"] is not None
        for each in record["rounds"]
        for name in ("in_hand", "in_use")
    } == {True}

    shots = handoffs("draw_product_shot")
    print("\n=== product shot prompts:", len(shots))
    for shot in shots:
        print(shot["prompt"][-400:])
    assert shots
    for shot in shots:
        assert shot["prompt"].endswith(product_look.drawing_line(job) + "\n" + PRODUCT_DESIGN_LINE)

    product_look.show_owner(job)
    shown = Message.objects.filter(text__startswith="How I read your product").get()
    assert product.product_look in shown.text
