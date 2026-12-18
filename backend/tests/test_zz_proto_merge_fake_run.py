"""Free fake run for the prototype on main (proto/real-pictures-on-main): the ideas closing
carries piece 16's text then main's people text, the two idea photo boxes still work, and the
plan guidance carries the picked idea's pictures, the real-picture facts and main's people text.
Prints to MERGE_FAKE_RUN_OUT."""

import copy
import os
from pathlib import Path
from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import ToolCall
from gateway.fake import turn
from gateway.models import ModelCall
from jobs import picture_rules

from .conftest import READABLE, ScriptedProducer
from .test_plan_card import CARD, _answer, _the_card

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]
OUT = Path(os.environ.get("MERGE_FAKE_RUN_OUT", "/tmp/merge-fake-run.txt"))


def _card() -> dict[str, Any]:
    card = copy.deepcopy(CARD)
    card["ideas"][1]["shots"][0]["starts_from_photo"] = "999"
    card["ideas"][2]["shots"][1]["no_photo_because"] = "no product"
    # A person in the first idea, so main's people text comes before the plan.
    card["ideas"][0]["face_on_screen"] = "people_without_face"
    return card


def test_the_merged_prototype_tells_both_sides_texts(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    out = []
    blank = _card()
    blank["ideas"][0]["shots"][1]["no_photo_because"] = ""
    producer.fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make an ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None, "why": "To start."}),
        ("show_plan_card", {**blank, "why": "The page is read."}),
        turn(calls=[("show_plan_card", {**_card(), "why": "Fixed."})]),
    )
    page = ToolCall.objects.get(tool="read_page")
    out += ["=== read_page answer: closing before the ideas ===", page.result[-2600:]]
    assert page.result.endswith(f"\n\n{picture_rules.BEFORE_IDEAS}")
    assert picture_rules.BEFORE_IDEAS.splitlines() == [
        picture_rules.ROUND_4_BEFORE_IDEAS,
        picture_rules.PEOPLE_BEFORE_IDEAS,
    ]

    first, second = ToolCall.objects.filter(tool="show_plan_card").order_by("pk")
    out += ["=== blank box answer ===", first.result, "=== card shown answer ===", second.result]
    assert "no_photo_because box" in first.result and "Nothing was done" in first.result
    shown = _the_card(api, session_id)

    producer.fake_model.respond("produce", turn(says="Planning."))
    answered = _answer(api, session_id, shown["id"], ideas=[0, 2], choices={"length": 0})
    out.append(f"answer status {answered.status_code}")
    last = ModelCall.objects.filter(purpose="produce").order_by("created_at", "id").last()
    assert last is not None
    told = [p["text"] for p in last.handoff["conversation"] if p.get("by") == "user"][-1]
    out += ["=== told with the owner's answer (plan guidance) ===", told]
    assert "starts its shots from these real pictures" in told
    assert picture_rules.REAL_PICTURE_ORDER in told
    assert told.rstrip().endswith(picture_rules.PEOPLE_BEFORE_PLAN)
    OUT.write_text("\n".join(out))
