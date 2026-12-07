"""Retained owner-direction and app-limit rules from the rebuild inventory."""

import pytest

from agents.producer import PRODUCER
from agents.producer_versions import CreateMusic
from jobs.checks import FACT_CHECK_INSTRUCTIONS
from jobs.owner_direction import OWNER_CHANGE_QUESTION, WHOLE_AD_NOTE
from jobs.plan_form import PlanForm

APP_LIMITS = {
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
    # a2-203: the Producer can describe the requested music beyond its mood.
    assert "instrumental" not in CreateMusic.spec().description.casefold()
    music = CreateMusic.model_json_schema()["properties"]["mood"]["description"]
    assert "only the mood" not in music.casefold()
    assert "instrumental" not in music.casefold()
    music = PlanForm.model_json_schema()["properties"]["music_mood"]["description"]
    assert "instrumental" not in music


@pytest.mark.parametrize("rule", OWNER_RULES.values(), ids=OWNER_RULES)
def test_the_producer_gets_the_retained_owner_rules(rule: str) -> None:
    assert rule in PRODUCER.instructions


def test_the_last_owner_fact_rule_is_kept_only_in_the_fact_check() -> None:
    line = "Only a claim the owner never stated and no other source supports is made up."
    assert line in FACT_CHECK_INSTRUCTIONS
    assert line not in PRODUCER.instructions


def test_the_producer_alone_can_clarify_a_blocking_change_request() -> None:
    assert (
        "ask one short question with 2 or 3 concrete options. Wait for the answer before "
        "starting that change." in OWNER_CHANGE_QUESTION
    )
    assert OWNER_CHANGE_QUESTION in PRODUCER.instructions


def test_the_producer_is_told_what_a_whole_ad_note_means() -> None:
    assert WHOLE_AD_NOTE in PRODUCER.instructions
