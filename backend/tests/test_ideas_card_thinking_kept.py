"""The readable Ideas card (#1347) keeps the Producer's thinking boxes in place.
Their wording matches the saved form with the approved key-moment change (#1813)."""

import json
from pathlib import Path
from typing import Any

from agents.producer import PRODUCER
from gateway.gateway import _arguments_schema

# The show_plan_card form as the Producer was offered it before #1347, with the shot-length
# wording of #1393 and #1472, the note pointers of #1426 (no status note), and the
# opening examples removed by #1781.
BEFORE = Path(__file__).parent / "fixtures" / "show_plan_card_form_before_1347.json"
# Lines written only for the shop owner, whose wording #1347 may change.
OWNER_LINES = {("OneAgentIdea", "title"), ("OneAgentIdea", "opens"), ("Shot", "shows")}
OWNER_PICK_WHY = "pick_why"
# Owner-only boxes added by #1347, written after every box the Producer thinks with.
NEW_OWNER_BOXES = ["who_in_it", "sells"]


def _form() -> dict[str, Any]:
    [spec] = [spec for spec in PRODUCER.tool_specs() if spec.name == "show_plan_card"]
    return _arguments_schema(spec.arguments)


def _without_owner_lines(form: dict[str, Any]) -> str:
    form = json.loads(json.dumps(form))
    form["properties"][OWNER_PICK_WHY].pop("description")
    for model, box in OWNER_LINES:
        form["$defs"][model]["properties"][box].pop("description")
    idea = form["$defs"]["OneAgentIdea"]
    for box in NEW_OWNER_BOXES:
        idea["properties"].pop(box, None)
        if box in idea.get("required", []):
            idea["required"].remove(box)
    return json.dumps(form, indent=2, ensure_ascii=False)


def test_every_thinking_box_has_its_expected_wording_and_place() -> None:
    before = json.loads(BEFORE.read_text())
    key_moment = before["$defs"]["OneAgentIdea"]["properties"]["key_moment"]
    key_moment["description"] = key_moment["description"].replace(
        "In the other shots people do something with the product: hold it, give it, wear it.",
        "In the other shots people are busy with something of their own that the product is "
        "part of: getting ready, cooking, packing, wearing it on the way out.",
    )

    assert _without_owner_lines(_form()) == _without_owner_lines(before)


def test_the_new_owner_boxes_come_after_every_box_the_producer_thinks_with() -> None:
    boxes = list(_form()["$defs"]["OneAgentIdea"]["properties"])

    assert boxes[-len(NEW_OWNER_BOXES) :] == NEW_OWNER_BOXES
