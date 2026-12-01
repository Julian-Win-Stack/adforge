"""Production amounts remain in the accounting records rather than the Producer's chat."""

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from agents.models import ToolCall
from gateway.fake import FakeModel

from .conftest import PLAN, READABLE, ScriptedProducer, chat, handoffs, results_of

pytestmark = [pytest.mark.django_db(transaction=True)]


def test_the_plan_choice_still_tells_the_shop_owner_the_selected_product_price(
    api: APIClient,
    fake_model: FakeModel,
    producer: ScriptedProducer,
    product_page_url: str,
    session_id: str,
) -> None:
    choice = "I picked the 350 ml Stoneware Mug at $24.00."
    fake_model.respond("check_page", READABLE)
    fake_model.respond("plan_ad", {**PLAN, "choices": choice})

    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("plan_ad", {}),
        "Your plan is ready.",
    )

    assert choice in [text for _, text in chat(api, session_id)]
    assert choice in results_of("plan_ad")[-1]


def test_old_tool_answers_keep_the_product_price_when_the_producer_reads_them_again(
    producer: ScriptedProducer, session_id: str
) -> None:
    old_answer = (
        "The ad was already planned, so nothing was planned or paid for again. "
        "Planning it cost $0.003.\nI picked the 350 ml mug at $24.00."
    )
    earlier = ToolCall.objects.create(
        session_id=session_id,
        agent="producer",
        tool="plan_ad",
        call_id="old-plan",
        arguments={},
        result=old_answer,
        answer="made",
        fold_line="plan_ad: made (The ad was already planned); cost $0.003.",
        finished_at=timezone.now(),
    )

    producer.told(
        "What did you choose?",
        ("read_earlier_call", {"call_id": earlier.call_id}),
        "I picked the 350 ml mug at $24.00.",
    )

    history = handoffs("produce")[-1]["conversation"]
    assert "$0.003" not in str(history)
    assert "I picked the 350 ml mug at $24.00." in results_of("read_earlier_call")[0]
    earlier.refresh_from_db()
    assert earlier.result == old_answer and "$0.003" in earlier.fold_line
