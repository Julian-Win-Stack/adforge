"""Pin the retained Producer guidance against the approved rule table."""

import json
from pathlib import Path

import pytest

from agents import playbooks
from agents.producer import (
    ASSEMBLY_RULES,
    CHECKS_RULES,
    CUT_WINDOW_RULES,
    FINISHED_AD_REVIEW_RULES,
    INSTRUCTIONS,
    PLAN_CARD_RULES,
    PRODUCER,
    SCENE_WORK_RULES,
    WORK_ORDER_RULES,
)
from agents.producer_words import WORDS_PAGE_RULES

RULE_TABLE = Path(__file__).resolve().parents[2] / "docs/rebuild/rules/agents-producer-py.json"
RULES = {rule["id"]: rule for rule in json.loads(RULE_TABLE.read_text())["rules"]}

# Rules type-checked and enforced in the tools keep their existing behavior tests. These
# entries are the kept rules the table assigns to model instructions.
KEPT_INSTRUCTIONS = {
    "a2-042": (
        "agent draws the starting picture when needed, films and checks the clip. "
        "Code makes shared room"
    ),
    "a2-051": "Wait until every scene agent has reported how its latest run ended before joining.",
    "a2-055": "ask whether to split it into two scenes, with splitting as your pick, or shorten it",
    "a2-056": "Keep that scene waiting and let the other scenes continue.",
    "a2-057": "cut at a natural break, keeping every word in order",
    "a2-061": "make again only the stale steps the change needs",
    "a2-063": "tell the shop owner in one line what changed",
    "a2-067": "so don't swap it again",
    "a2-068": "assemble the ad again to put it in",
    "a2-072": "A clear agreement to the approval request in their own words is consent.",
    "a2-076": "Keep amounts for making or changing the ad out of the chat.",
    "a2-083": "don't call the tool again to see whether it has finished",
    "a2-085": "tell the shop owner only what they can act on",
    "a2-089": "tell them in one line that you paused and what is still finishing",
    "a2-097": "Every product fact comes from the page or the shop owner.",
    "a2-100": "say why and offer what can be done before paid work",
    "a2-102": "the chat opens a panel where the owner can paste its text and photos",
    "a2-106": "Ask the owner and wait for the required refilm consent.",
    "a2-107": "part and is shown in the chat",
    "a2-108": "call correct_owner_part to redraw",
    "a2-111": "Use the words-page preview pictures returned by write_words_page.",
    "a2-118": "call cant_use_owner_files naming it and saying plainly why.",
    "a2-121": "For words on screen, use write_words_page once the clips and music are kept.",
    "a2-126": "When a scene agent returns hand_back, read its reason",
    "a2-128": "respect corrections across messages",
    "a2-129": "Pass other scene notes right away, even while a scene agent works",
    "a2-130": "Never take a later thanks as the note.",
    "a2-132": "same result still belongs to the existing asked change.",
    "a2-133": "a reply to the scene, so it needs no filing",
    "a2-134": "give every note for it the same new_asked_change sentence in one pass_note call",
    "a2-135": "Pass a note only for each scene the owner wants changed in this message.",
    "a2-137": "Keep the change closed for that scene even if the owner rewords it.",
    "a2-138": "a clearly different result is a new asked change.",
    "a2-139": "follow the options and scene details from the app.",
    "a2-140": "Put earlier versions back only when the owner picks that option",
    "a2-142": "While the result says tries remain, tell the owner what is still wrong",
    "a2-143": "only when the owner asked for that change.",
    "a2-145": "Combine the changes that can still be tried on a scene in one note.",
    "a2-148": "every clip plays at real-time speed",
}

# a2-216 applied to a failed copy reply. The filter now keeps the text on failure (#954),
# covered in test_producer_page.test_a_failed_text_filter_keeps_the_whole_page_and_records_why.
DYNAMIC_INSTRUCTIONS = {"a2-216"}


@pytest.mark.parametrize(("id", "wording"), KEPT_INSTRUCTIONS.items())
def test_the_producer_keeps_approved_instructions(id: str, wording: str) -> None:
    assert RULES[id]["pick"] == "keep"
    assert wording.casefold() in " ".join(PRODUCER.instructions.casefold().split())


def test_every_kept_model_instruction_is_accounted_for() -> None:
    assert set(KEPT_INSTRUCTIONS) | DYNAMIC_INSTRUCTIONS == {
        id
        for id, rule in RULES.items()
        if rule["pick"] == "keep" and rule["enforced"] == "instruction to the model"
    }


@pytest.mark.parametrize(
    ("id", "legacy_wording"),
    [
        ("a2-003", "choose_ad_style"),
        ("a2-013", "plan_product_shots"),
        ("a2-091", "plan_ad"),
        ("a2-020", "make_up_a_person"),
        ("a2-043", "Never tell the shop owner which scenes are which"),
        ("a2-044", "Before a tool that takes a while"),
        ("a2-047", "Start all ready scenes together"),
        ("a2-049", "Film it without waiting for approval."),
        ("a2-069", "[total cost]"),
        ("a2-152", "give a scene that gives up one different idea"),
        ("a2-154", "code starts a talking scene with the same line"),
        ("a2-155", "code removes the scene"),
        ("a2-160", "Keep your messages short and friendly"),
        ("a2-161", "the rules the planner made it by"),
        ("a2-170", "The styles:"),
        ("a2-187", "the style is never selfie"),
    ],
)
def test_the_producer_instruction_leaves_removed_rules_out(id: str, legacy_wording: str) -> None:
    assert RULES[id]["pick"] == "remove"
    assert legacy_wording.casefold() not in " ".join(INSTRUCTIONS.casefold().split())


def test_the_work_order_keeps_the_page_timeline_and_word_sections() -> None:
    sections = (
        PLAN_CARD_RULES,
        WORK_ORDER_RULES,
        SCENE_WORK_RULES,
        CHECKS_RULES,
        CUT_WINDOW_RULES,
        WORDS_PAGE_RULES,
        ASSEMBLY_RULES,
        FINISHED_AD_REVIEW_RULES,
    )
    positions = [PRODUCER.instructions.index(section) for section in sections if section]
    assert positions == sorted(set(positions))
    assert "tell the owner the planned length with the end card" in WORK_ORDER_RULES
    for kind in ("planning", "starting-guide", "edit"):
        for line in playbooks.read(kind).splitlines():
            if line.startswith("- "):
                assert line not in PRODUCER.instructions
