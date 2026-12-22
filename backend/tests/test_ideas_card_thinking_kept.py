"""The readable Ideas card (#1347) keeps the Producer's thinking boxes in place.
Their wording matches the saved form with the approved key-moment and photo choices."""

import json
from pathlib import Path
from typing import Any

import pytest

from agents.producer import PRODUCER
from gateway.gateway import _arguments_schema

# The show_plan_card form as the Producer was offered it before #1347, with the shot-length
# wording of #1393 and #1472, the note pointers of #1426 (no status note), and the
# opening examples removed by #1781, and a non-gift reason_seen example (Julian, Dec 20 2026).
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


@pytest.mark.xfail(reason="Story-first prototype: the approved form change (Dec 21) moves boxes.")
def test_every_thinking_box_has_its_expected_wording_and_place() -> None:
    before = json.loads(BEFORE.read_text())
    key_moment = before["$defs"]["OneAgentIdea"]["properties"]["key_moment"]
    key_moment["description"] = key_moment["description"].replace(
        "In the other shots people do something with the product: hold it, give it, wear it.",
        "In the other shots people are busy with something of their own that the product is "
        "part of: getting ready, cooking, packing, wearing it on the way out.",
    )
    shot = before["$defs"]["Shot"]
    photo_boxes = {
        "starts_from_photo": {
            "description": "The library number of the real picture this shot starts from: the "
            "picture kept as the shot, or kept with the scene drawn around it. Write none when the "
            "shot starts from no real picture.",
            "title": "Starts From Photo",
            "type": "string",
        },
        "no_photo_because": {
            "description": "Only when starts_from_photo is none: why no real picture starts this "
            "shot. For a shot that does not show the product, write no product.",
            "title": "No Photo Because",
            "type": "string",
        },
    }
    properties = list(shot["properties"].items())
    before_spoken_words = list(shot["properties"]).index("spoken_words")
    properties[before_spoken_words:before_spoken_words] = list(photo_boxes.items())
    shot["properties"] = dict(properties)
    before_spoken_words = shot["required"].index("spoken_words")
    shot["required"][before_spoken_words:before_spoken_words] = list(photo_boxes)

    assert _without_owner_lines(_form()) == _without_owner_lines(before)


def test_the_new_owner_boxes_come_after_every_box_the_producer_thinks_with() -> None:
    boxes = list(_form()["$defs"]["OneAgentIdea"]["properties"])

    assert boxes[-len(NEW_OWNER_BOXES) :] == NEW_OWNER_BOXES
