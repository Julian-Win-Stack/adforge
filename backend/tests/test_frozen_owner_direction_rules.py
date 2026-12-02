"""Retained owner-direction and app-limit rules from the rebuild inventory."""

import pytest

from agents.producer import PRODUCER
from agents.producer_versions import CreateMusic
from agents.scene_agent.instructions import INSTRUCTIONS as SCENE_INSTRUCTIONS
from jobs.owner_direction import OWNER_CHANGE_QUESTION, OWNER_WORDS_RULE
from jobs.plan_form import PlanForm

APP_LIMITS = {
    "a2-100": 'say "can\'t, because" and offer what can be done before starting work.',
    "a2-205": "Exact length. Offer fewer scenes or shorter lines and report the resulting length.",
    "a2-206": "Stop a clip once filming starts. It still finishes and is paid for. "
    "Change the next try instead.",
    "a2-208": "Side-by-side versions. Offer Make a copy after completion.",
    "a2-209": "Insert owner's footage unchanged: movement reference only.",
}

OWNER_RULES = {
    "a1-062": "Producer messages are not a source of facts.",
    "a1-067": (
        "Read all their messages, respect later corrections, and never replace their fact "
        "with the page's conflicting value."
    ),
    "a1-178": "Only an unsupported fact or video-model maximum may require changing it.",
    "a1-179": "An exact owner line is never lengthened or refused for being short.",
    "a2-035": "Keep their checked exact words, especially a line or script they gave verbatim.",
    "a2-036": "Tell the owner the old line, the new line and why it changed.",
    "a2-037": "Film it at the video model's minimum clip length.",
    "a2-040": (
        "The shop owner's stated facts are authoritative, including their corrections, "
        "even when the product page, its videos or the old plan say something different."
    ),
}


@pytest.mark.parametrize("rule", APP_LIMITS.values(), ids=APP_LIMITS)
def test_the_producer_gets_the_retained_app_limits(rule: str) -> None:
    assert rule in PRODUCER.instructions


def test_the_music_forms_allow_an_owner_to_describe_the_music() -> None:
    # #942 supplies a full default brief while retaining the owner's choice (a2-203).
    creation = CreateMusic.model_json_schema()["properties"]["mood"]["description"].casefold()
    planned = PlanForm.model_json_schema()["properties"]["music_mood"]["description"].casefold()
    for brief in (creation, planned):
        for concept in ("tempo", "instruments", "build", "lift", "instrumental", "vocals", "avoid"):
            assert concept in brief
    assert "length" in creation
    assert "duration" in planned
    assert "owner" in creation


@pytest.mark.parametrize("rule", OWNER_RULES.values(), ids=OWNER_RULES)
def test_both_agents_get_the_retained_owner_rules(rule: str) -> None:
    assert rule in OWNER_WORDS_RULE
    assert OWNER_WORDS_RULE in PRODUCER.instructions
    assert OWNER_WORDS_RULE in SCENE_INSTRUCTIONS


def test_the_producer_alone_can_clarify_a_blocking_change_request() -> None:
    # a1-181 stays with the Producer. The scene agent cannot ask the owner.
    assert (
        "ask one short question with 2 or 3 concrete options. Wait for the answer before "
        "starting that change." in OWNER_CHANGE_QUESTION
    )
    assert OWNER_CHANGE_QUESTION in PRODUCER.instructions
    assert OWNER_CHANGE_QUESTION not in SCENE_INSTRUCTIONS
