"""Spec #1806 piece 16 free fake run (prototype): the ideas form's photo boxes and the plan guidance."""

import copy
from pathlib import Path
from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from gateway.fake import turn

from .conftest import ScriptedProducer
from .test_plan_card import CARD, _answer, _the_card

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]
OUT = Path(
    "/tmp/claude-0/-home-user/9fdcb821-24e3-5086-b6d0-9c1f1c03b127/scratchpad/piece16-fake-run.txt"
)


def _card() -> dict[str, Any]:
    card = copy.deepcopy(CARD)
    card["ideas"][1]["shots"][0]["starts_from_photo"] = "999"
    card["ideas"][2]["shots"][1]["no_photo_because"] = "no product"
    return card


def test_print_the_photo_boxes_and_the_plan_guidance(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    out = []
    # A blank box is sent back once, then the fixed card is shown.
    blank = _card()
    blank["ideas"][0]["shots"][1]["no_photo_because"] = ""
    producer.fake_model.respond(
        "check_page", __import__("tests.conftest", fromlist=["READABLE"]).READABLE
    )
    producer.told(
        f"Make an ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None, "why": "To start."}),
        ("show_plan_card", {**blank, "why": "The page is read."}),
        turn(calls=[("show_plan_card", {**_card(), "why": "Fixed."})]),
    )
    first, second = ToolCall.objects.filter(tool="show_plan_card").order_by("pk")
    out += ["=== blank box answer ===", first.result, "=== card shown answer ===", second.result]
    shown = _the_card(api, session_id)
    out += [
        "=== owner sees shots of idea 1 ===",
        str({k: v for k, v in shown.items() if k != "id"})[:1500],
    ]
    producer.fake_model.respond("produce", turn(says="Planning."))
    answered = _answer(api, session_id, shown["id"], ideas=[0, 2], choices={"length": 0})
    out.append(f"answer status {answered.status_code}")
    from gateway.models import ModelCall

    last = ModelCall.objects.filter(purpose="produce").order_by("created_at", "id").last()
    told = [p["text"] for p in last.handoff["conversation"] if p.get("by") == "user"][-1]
    out += ["=== told with the owner's answer (plan guidance) ===", told]
    OUT.write_text("\n".join(out))
