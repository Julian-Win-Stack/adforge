"""Production amounts remain in the accounting records rather than the Producer's chat."""

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from agents.models import SystemNote, ToolCall
from chat import messages
from chat.models import Message, Session
from gateway.fake import FakeModel
from jobs.models import Job

from .conftest import READABLE, ScriptedProducer, chat, handoffs, results_of
from .test_write_plan import free_plan_from, plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_the_plan_choice_still_tells_the_shop_owner_the_selected_product_price(
    api: APIClient,
    fake_model: FakeModel,
    producer: ScriptedProducer,
    product_page_url: str,
    session_id: str,
) -> None:
    choice = "I picked the 350 ml Stoneware Mug at $24.00."
    fake_model.respond("check_page", READABLE)

    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", free_plan_from(plan())),
        choice,
    )

    assert Job.objects.get().product_option == "350 ml"
    assert results_of("write_plan")[-1].startswith("Saved 3 scenes")
    assert "24.00 USD" in ToolCall.objects.get(tool="read_page").result
    assert "24.00 USD" in str(handoffs("produce")[-1]["conversation"])
    assert choice in [text for _, text in chat(api, session_id)]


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


def test_old_production_amounts_and_guidance_are_omitted_from_the_next_turn(
    producer: ScriptedProducer, session_id: str
) -> None:
    owner_words = "The ad cost $0.50? The mug costs $24.00."
    product_price = "The ad shows the 350 ml mug I picked. It costs $24.00."
    old_reply = (
        f"{product_price} Scene 2 now shows the handle. It cost $0.12. "
        "Your ad has cost $0.50 so far."
    )
    session = Session.objects.get(pk=session_id)
    messages.add(session, role=Message.Role.USER, text=owner_words)
    reply = messages.add(session, role=Message.Role.AGENT, text=old_reply)
    old_note = (
        "Try 1: Show the handle · failed · $0.12\n"
        "Keep the scene's clip. Tell the owner what was tried, how it went and what it cost.\n"
        "A free reset is unavailable for scene 2. Explain why and leave the ad as it stands "
        "until the owner chooses another way."
    )
    earlier = ToolCall.objects.create(
        session_id=session_id,
        agent="producer",
        tool="pass_note",
        call_id="old-note",
        arguments={},
        result=old_note,
        answer="made",
        finished_at=timezone.now(),
    )
    pause = SystemNote.objects.create(
        session_id=session_id,
        kind=SystemNote.Kind.PAUSED,
        text=(
            "The shop owner pressed pause. Every tool that costs money answers paused until "
            "they write. Cancelled before a worker took them, so nothing was made or paid for: "
            "scene 2's clip."
        ),
    )
    swap = SystemNote.objects.create(
        session_id=session_id,
        kind=SystemNote.Kind.VERSION_USED,
        assembled=True,
        text=(
            "The shop owner put scene 1's v2 in the ad from the scene's card, so it is the "
            "scene's clip now, as v3: nothing was made, judged or paid for. It is done: don't "
            "swap it again. The ad was put together again and shown to the shop owner. Tell "
            "them in one line what changed: it cost nothing."
        ),
    )

    producer.told("What changed?", "Scene 2 now shows the handle.")

    history = handoffs("produce")[-1]["conversation"]
    assert owner_words in [item.get("text") for item in history]
    assert f"{product_price} Scene 2 now shows the handle." in [
        item.get("text") for item in history
    ]
    assert "$0.12" not in str(history)
    assert "what it cost" not in str(history)
    assert "free reset" not in str(history)
    assert "costs money" not in str(history)
    assert "paid for" not in str(history)
    assert "cost nothing" not in str(history)
    assert "Try 1: Show the handle · failed" in str(history)
    assert "Reset is unavailable for scene 2." in str(history)
    assert "No new clip was made or judged." in str(history)
    reply.refresh_from_db()
    earlier.refresh_from_db()
    pause.refresh_from_db()
    swap.refresh_from_db()
    assert reply.text == old_reply
    assert earlier.result == old_note
    assert "paid for" in pause.text and "cost nothing" in swap.text
