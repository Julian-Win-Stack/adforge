"""Shots get room (#1393): no per-shot length number; a shot's seconds cover its action and
the viewer taking the moment in."""

import json
from typing import Any

from agents import playbooks
from agents.producer import PRODUCER
from gateway.gateway import _arguments_schema


def _plan_card_form() -> dict[str, Any]:
    [spec] = [spec for spec in PRODUCER.tool_specs() if spec.name == "show_plan_card"]
    return _arguments_schema(spec.arguments)


def test_the_shot_length_box_says_what_a_shots_seconds_are_for() -> None:
    form = _plan_card_form()
    seconds = form["$defs"]["Shot"]["properties"]["seconds"]["description"]
    shots = form["$defs"]["OneAgentIdea"]["properties"]["shots"]["description"]

    assert "two to three seconds" not in json.dumps(form)
    assert "take the moment in and feel it" in seconds
    assert "The shot the ad is built on gets the most room" in seconds
    assert "slow motion or a held frame" in seconds
    assert "for the viewer to take it in" in shots
    assert "Every added shot leaves the others less time" in shots


def test_the_playbooks_give_shots_room_without_a_length_number() -> None:
    planning = playbooks.read("planning")
    people = playbooks.read("people")

    assert "takes two to three seconds" not in planning
    assert "two to three seconds" not in people
    assert "take the moment in and feel it" in planning
    assert "Every added shot leaves the others less time" in planning
