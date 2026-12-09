"""The product page's words are in the Producer's conversation once, and the status note given
last on every turn does not repeat them (#1390)."""

from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from agents import page_for_producer
from agents.models import ProducerSummary, SystemNote
from agents.page_for_producer import PAGE_HEADING
from agents.snapshot import ad_as_it_stands
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.types import Happened, Said, StepFinished, Summary, ToolUse
from jobs.models import Job, Product

from .conftest import READABLE, ScriptedProducer
from .test_plan_card import CARD, _answer, _the_card
from .test_producer_see import _library_picture
from .test_producer_summary import _BLOCK, _READ, _check, _summary_reply, _work

pytestmark = pytest.mark.django_db(transaction=True)

REVIEW = "Holds my coffee hot all morning. - Sam"


def _texts(conversation: Sequence[Happened]) -> list[str]:
    texts = []
    for item in conversation:
        if isinstance(item, ToolUse):
            texts.append(item.result)
        elif isinstance(item, Said | StepFinished):
            texts.append(item.text)
    return texts


def _page_copies(conversation: Sequence[Happened]) -> int:
    return sum(text.count(PAGE_HEADING) for text in _texts(conversation))


def _card_shown(producer: ScriptedProducer, fake_model: FakeModel, link: str) -> None:
    """The owner's link is read by code, as in a real chat, and the Producer shows ideas."""
    fake_model.respond("check_page", READABLE)
    fake_model.respond("write_first_reply", {"text": "I'm preparing ideas for your mug."})
    producer.told(
        f"Make an ad for {link}",
        turn(calls=[("show_plan_card", {**CARD, "why": "The page is read."})]),
    )


def _page_facts_shown(snapshot: str) -> None:
    for heading in ("Stock:", "Rating:", "Shop logo:", "Brand colours:"):
        assert heading in snapshot


def test_two_ads_carry_the_page_once_and_only_its_short_facts_in_the_status_note(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(producer, fake_model, product_page_url)
    product = Product.objects.get(session_id=session_id)
    product.page_reviews = [REVIEW]
    product.save(update_fields=["page_reviews"])
    card_id = _the_card(api, session_id)["id"]
    fake_model.respond("produce", turn(says="I'll make both."))

    answered = _answer(api, session_id, card_id, ideas=[0, 1], choices={"length": 1})

    assert answered.status_code == 201, answered.json()
    assert Job.objects.filter(session_id=session_id).count() == 2
    later = [request for request in fake_model.turns_taken if request.purpose == "produce"][-1]
    snapshot = later.handoff.snapshot
    page_text = product.page_text.strip()
    assert page_text and page_text not in snapshot
    assert PAGE_HEADING not in snapshot
    assert REVIEW not in snapshot
    _page_facts_shown(snapshot)
    assert _page_copies(later.handoff.conversation) == 1


def test_the_status_note_is_much_shorter_for_a_long_page(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    _card_shown(producer, fake_model, product_page_url)
    card_id = _the_card(api, session_id)["id"]
    fake_model.respond("produce", turn(says="I'll make both."))
    assert _answer(api, session_id, card_id, ideas=[0, 1], choices={"length": 1}).status_code == 201
    product = Product.objects.get(session_id=session_id)
    sentence = "This hand-thrown stoneware mug keeps coffee warm and fits a car cup holder. "
    product.page_text = sentence * (20_000 // len(sentence))
    product.page_reviews = [REVIEW] * 5
    product.save(update_fields=["page_text", "page_reviews"])

    session = Session.objects.get(pk=session_id)
    after = ad_as_it_stands(session, read_up_to=10_000)
    # The note before #1390 had each line of page_words as its own section, in place of the
    # one section of short facts.
    before = (
        len(after)
        - len("\n".join(page_for_producer.page_facts(product)))
        + len("\n\n".join(page_for_producer.page_words(product)))
    )

    print(f"status note for a {len(product.page_text)}-character page: {before} -> {len(after)}")
    assert len(after) <= 0.4 * before


def test_the_first_read_gives_the_page_in_the_tool_answer_not_the_status_note(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
) -> None:
    _card_shown(producer, fake_model, product_page_url)

    last = [request for request in fake_model.turns_taken if request.purpose == "produce"][-1]
    product = Product.objects.get(session_id=session_id)
    assert product.page_text.strip() not in last.handoff.snapshot
    assert PAGE_HEADING not in last.handoff.snapshot
    reads = [
        item.result
        for item in last.handoff.conversation
        if isinstance(item, ToolUse) and item.tool == "read_page"
    ]
    assert any(PAGE_HEADING in result for result in reads)
    assert _page_copies(last.handoff.conversation) == 1


def test_branding_that_arrives_after_the_read_shows_in_the_next_status_note(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
) -> None:
    _card_shown(producer, fake_model, product_page_url)
    product = Product.objects.get(session_id=session_id)
    product.page_branding_queued_at = timezone.now()
    product.save(update_fields=["page_branding_queued_at"])
    producer.told("How is it going?", "Still reading the branding.")
    waiting = fake_model.turns_taken[-1].handoff.snapshot
    assert "Shop logo:\nStill reading the page's branding." in waiting

    product.page_branding_queued_at = None
    product.brand_colours = ["#112233", "#ddeeff"]
    product.save(update_fields=["page_branding_queued_at", "brand_colours"])
    producer.told("And now?", "The colours are in.")

    snapshot = fake_model.turns_taken[-1].handoff.snapshot
    assert "Brand colours:\n#112233, #ddeeff" in snapshot
    assert PAGE_HEADING not in snapshot


@pytest.fixture
def advance(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    original_now = timezone.now
    elapsed = timedelta()

    def move(seconds: int) -> None:
        nonlocal elapsed
        elapsed += timedelta(seconds=seconds)
        monkeypatch.setattr(timezone, "now", lambda: original_now() + elapsed)

    return move


@pytest.mark.parametrize("page_kept", [False, True])
def test_after_a_summary_the_page_is_in_the_conversation_once(
    page_kept: bool,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    product = job.product
    product.page_html_key = "read-page.html"
    product.page_text = "A hand-thrown stoneware mug that keeps coffee warm."
    product.page_reviews = [REVIEW]
    product.save(update_fields=["page_html_key", "page_text", "page_reviews"])
    product.photos.create(position=1, file=_library_picture(job, 1))
    job.scenes.create(number=1, line="Here is the product.")
    see_page: tuple[str, dict[str, Any]] = ("see_page", {"from_library_number": 1})
    fake_model.INPUT_TOKENS = 300_000
    # No tool read the page here, so the first turn is given it in a note.
    _work(fake_model, *([_READ, _READ, see_page, _READ] if page_kept else [_READ] * 4))
    say("Make it warmer.")
    anthropic_client.files.upload.return_value.id = "file_sheet"
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)

    fake_model.respond("produce", turn(says="I'll make it warmer."))
    say("Carry on.")
    after = fake_model.turns_taken[-1].handoff.conversation

    assert isinstance(after[0], Summary)
    assert _page_copies(after) == 1
    facts = {
        f"note:{pk}"
        for pk in SystemNote.objects.filter(kind=SystemNote.Kind.CHANGING_FACT).values_list(
            "pk", flat=True
        )
    }
    [note] = [
        item for item in after if isinstance(item, StepFinished) and item.source_id not in facts
    ]
    assert (PAGE_HEADING in note.text) is not page_kept
    if not page_kept:
        assert product.page_text in note.text and REVIEW in note.text
    assert PAGE_HEADING not in fake_model.turns_taken[-1].handoff.snapshot


def test_a_chat_summarized_without_the_page_gets_it_back_once_in_a_note(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    product = job.product
    product.page_html_key = "read-page.html"
    product.page_text = "A hand-thrown stoneware mug that keeps coffee warm."
    product.save(update_fields=["page_html_key", "page_text"])
    product.photos.create(position=1, file=_library_picture(job, 1))
    job.scenes.create(number=1, line="Here is the product.")
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("Make it warmer.")
    anthropic_client.files.upload.return_value.id = "file_sheet"
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)
    # A summary saved before #1390 gave the page back in no note.
    note = ProducerSummary.objects.get(session=session).recovery_note
    assert note is not None
    note.text = note.text.split(f"\n\n{PAGE_HEADING}")[0]
    note.save(update_fields=["text"])

    fake_model.respond("produce", turn(says="I'll make it warmer."))
    say("Carry on.")
    fake_model.respond("produce", turn(says="Done."))
    say("Thanks.")

    first, second = [request.handoff.conversation for request in fake_model.turns_taken[-2:]]
    assert _page_copies(first) == _page_copies(second) == 1
    assert second[: len(first)] == first
    # One note on the first turn, now summarized, and one after the summary.
    assert SystemNote.objects.filter(session=session, kind=SystemNote.Kind.PAGE_WORDS).count() == 2
    [given] = [
        item for item in first if isinstance(item, StepFinished) and PAGE_HEADING in item.text
    ]
    assert product.page_text in given.text
