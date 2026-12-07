"""The readable Ideas card (#1347) must not change how the Producer thinks: every box it
thinks with keeps its wording and its place in the form."""

import json
from pathlib import Path
from typing import Any

from agents.producer import PRODUCER
from gateway.gateway import _arguments_schema

# The show_plan_card form as the Producer was offered it before #1347.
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


def test_every_thinking_box_keeps_its_wording_and_its_place() -> None:
    before = json.loads(BEFORE.read_text())

    assert _without_owner_lines(_form()) == _without_owner_lines(before)


def test_the_new_owner_boxes_come_after_every_box_the_producer_thinks_with() -> None:
    boxes = list(_form()["$defs"]["OneAgentIdea"]["properties"])

    assert boxes[-len(NEW_OWNER_BOXES) :] == NEW_OWNER_BOXES


def test_each_owner_line_says_who_reads_it_and_gives_an_invented_example() -> None:
    form = _form()
    idea = form["$defs"]["OneAgentIdea"]["properties"]
    lines = [
        form["properties"][OWNER_PICK_WHY]["description"],
        form["$defs"]["Shot"]["properties"]["shows"]["description"],
        *(idea[box]["description"] for box in ("title", "opens", *NEW_OWNER_BOXES)),
    ]
    for line in lines:
        assert "shop owner" in line and "Example" in line, line
