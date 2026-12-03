"""Planning and producer tools never stop an ad to ask the owner (#662, #663)."""

from collections.abc import Callable

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from gateway.types import Turn, TurnRequest
from jobs.models import Job

from .conftest import READABLE, chat, checked_plan, results_of
from .test_write_plan import free_plan_from

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_the_producer_has_no_tool_to_ask_the_owner(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    def decide(request: TurnRequest) -> Turn:
        assert "ask_owner" not in {tool.name for tool in request.tools}
        return turn(says="I'll use the main option on your page.")

    fake_model.answer_unscripted("produce", decide)
    say("Make an ad for my product")
    assert fake_model.turns_taken
    assert all(
        "ask_owner" not in {tool.name for tool in request.tools}
        for request in fake_model.turns_taken
    )


@pytest.mark.without_end_card_rules
def test_doubtful_photos_plan_at_once_without_an_owner_question(
    api: APIClient,
    fake_model: FakeModel,
    shampoo_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": shampoo_page_url, "target_seconds": None})]),
        turn(calls=[("write_plan", free_plan_from(checked_plan(product_colour=None)))]),
        turn(says="I planned with the product photo on your page."),
    )
    fake_model.respond("check_page", READABLE)
    say(shampoo_page_url)

    job = Job.objects.get()
    worry = job.product.photo_worry
    assert worry and worry in results_of("read_page")[0]
    assert results_of("write_plan")[0].startswith("Saved 3 scenes")
    assert not any("?" in text for role, text in chat(api, session_id) if role != "user")


def test_no_clear_product_photo_warns_the_producer_without_asking_the_owner(
    api: APIClient,
    fake_model: FakeModel,
    page_read: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    Job.objects.get().product.library.update(kind="chart")
    fake_model.respond(
        "produce", turn(calls=[("write_plan", free_plan_from(checked_plan()))]), turn(says="")
    )
    say("Plan the ad")

    assert Job.objects.get().scenes.count() == 3
    answer = results_of("write_plan")[0]
    assert answer.startswith("Saved 3 scenes")
    assert "The library has no usable shop photo of this product" in answer
    assert "Ask for a clear product photo" in answer
    assert not any("clear photo of your product" in text for _, text in chat(api, session_id))
