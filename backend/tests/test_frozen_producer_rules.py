"""The Producer receives the work-order and assembly guidance together."""

from agents.producer import ASSEMBLY_RULES, WORK_ORDER_RULES
from agents.producer import INSTRUCTIONS as PRODUCER_INSTRUCTIONS


def test_the_producer_gets_the_work_order_followed_by_assembly_guidance() -> None:
    assert WORK_ORDER_RULES + ASSEMBLY_RULES in PRODUCER_INSTRUCTIONS


def test_nothing_in_the_producers_instructions_waits_for_a_yes_before_making_the_ad() -> None:
    # The Ideas card discussion (spec #825) has one go-ahead before planning. The full ad
    # plan and script need no additional approval.
    said = " ".join(PRODUCER_INSTRUCTIONS.split()).lower()
    for waiting in ("shall i", "wait for their yes", "wait for a yes", "yes button"):
        assert waiting not in said
