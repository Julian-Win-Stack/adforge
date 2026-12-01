"""Approved owner part rules, pinned to their wording and behavior."""

import re

import pytest

from jobs import owner_parts

# The owner part (owner-part approval spec, Julian's design 2026-10-19): drawn from the shop
# owner's one sentence, or the planner's, exactly as it says. Pinned so a change is seen; not
# yet proved by a grade (the real picture test, T5, comes first).
OWNER_PART_RULES = [owner_parts.CHECK_RULE]
# Products and parts of the test ads, and the parts the rules were designed around: none may
# be named in a rule every product gets (CODING_STANDARDS.md, no hardcoding).
TESTED_PRODUCT_WORDS = [
    "glow recipe",
    "rare beauty",
    "olipop",
    "gaiam",
    "native pet",
    "pumpkin",
    "cocolab",
    "cocofloss",
    "floss",
    "blueland",
    "loop",
    "dr squatch",
    "rothy",
    "blush",
    "dew drops",
    "earplug",
    "soap",
    "applicator",
    "doe-foot",
    "wand",
    "brush",
    "tube",
    "gel",
    "lid",
    "cap",
    "fishwife",
    "salmon",
    "ember",
    "hexclad",
    "pan",
    "goodr",
    "sunglasses",
    "true classic",
    "polo",
    "mug",
    "toilet",
]


def test_the_owner_part_rules_are_unchanged() -> None:
    # The B-roll picture writer's rule and label for the part went with the B-roll starting
    # picture (spec #210 point 19, #241); the check's rule stays for the pictures still checked.
    (check,) = OWNER_PART_RULES
    assert check == (
        'One part of the product, named in "owner_part", is in no shop photo: it was drawn '
        "from the one sentence given there, which says how it looks. Use that sentence as you "
        "use the shop photo: only to know what that part is and how it is built. Fail that "
        "part only if it shows something a real one, built as the sentence says, can't have "
        "there."
    )


@pytest.mark.parametrize("rule", OWNER_PART_RULES)
def test_the_owner_part_rules_name_no_tested_product(rule: str) -> None:
    words = set(re.findall(r"[a-z-]+", rule.casefold()))
    named = [
        word
        for word in TESTED_PRODUCT_WORDS
        if (word in rule.casefold() if " " in word else word in words)
    ]
    assert named == []
