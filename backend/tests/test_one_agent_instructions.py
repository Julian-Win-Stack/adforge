import pytest
from rest_framework.test import APIClient

from agents import producer
from agents.current_limits import current_limits
from agents.hard_limits import hard_limits
from gateway.fake import FakeModel, meanwhile, turn
from jobs import product_card
from jobs.models import Job, PlanCard

from .conftest import READABLE, HeldSteps, facts_ok, handoffs, paid_for, results_of, scripted_turns
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_scene_pictures import draw
from .test_plan_card import CARD
from .test_product_card import MUG_CARD, _written

pytestmark = pytest.mark.django_db(transaction=True)


def test_the_one_agents_chat_turn_has_short_system_instructions(
    api: APIClient, fake_model: FakeModel, one_agent_session_id: str
) -> None:
    fake_model.respond("produce", turn(says="Send the product page when you're ready."))
    response = api.post(
        f"/api/sessions/{one_agent_session_id}/messages/", {"text": "I'd like an ad."}
    )
    assert response.status_code == 201, response.json()

    (request,) = fake_model.turns_taken
    limits = f"\n{hard_limits()}\n{current_limits()}"
    assert request.instructions.endswith(limits)
    assert len(request.instructions.removesuffix(limits).split()) <= 700


def test_the_legacy_producer_still_uses_its_full_instructions_and_tool_definitions(
    api: APIClient, fake_model: FakeModel, session_id: str
) -> None:
    fake_model.respond("produce", turn(says="Send the product page when you're ready."))
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": "I'd like an ad."})
    assert response.status_code == 201, response.json()

    (request,) = fake_model.turns_taken
    assert request.instructions == producer.PRODUCER.instructions
    assert request.tools == tuple(
        tool.spec(asks_why=producer.PRODUCER.asks_why) for tool in producer.PRODUCER.tools
    )


@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_shows_ideas_before_it_makes_the_ad(
    api: APIClient, fake_model: FakeModel, one_agent_session_id: str, product_page_url: str
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("read_page", {"link": product_page_url, "target_seconds": None}),
            turn(calls=[("show_plan_card", {**CARD, "why": "Present the ideas together."})]),
        ),
    )
    response = api.post(
        f"/api/sessions/{one_agent_session_id}/messages/", {"text": product_page_url}
    )
    assert response.status_code == 201, response.json()

    assert PlanCard.objects.get(session_id=one_agent_session_id).answer is None
    assert not Job.objects.get(session_id=one_agent_session_id).scenes.exists()
    assert not {"draw_person", "draw_scene_picture", "make_music", "make_broll_clip"} & set(
        paid_for()
    )


@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_saves_the_owners_product_correction_before_checking_work(
    api: APIClient, fake_model: FakeModel, one_agent_session_id: str, product_page_url: str
) -> None:
    endpoint = f"/api/sessions/{one_agent_session_id}/messages/"
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    fake_model.respond(
        "produce",
        *scripted_turns(("read_page", {"link": product_page_url, "target_seconds": None})),
    )
    response = api.post(endpoint, {"text": product_page_url})
    assert response.status_code == 201, response.json()
    job = _written()

    corrected_size = "380 ml, 12 cm tall"
    correction = f"The mug is {corrected_size}."
    fake_model.respond(
        "produce",
        *scripted_turns(
            (
                "correct_product_card",
                {"line": "real_size", "value": corrected_size, "owner_quote": correction},
            )
        ),
    )
    response = api.post(endpoint, {"text": correction})
    assert response.status_code == 201, response.json()
    job.refresh_from_db()
    assert product_card.card_of(job).size_words == corrected_size

    fake_model.respond("fact_check", facts_ok(1))
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("write_plan", free_plan(free_scene(line=f"This mug holds {corrected_size}."))),
            ("run_planning_checks", {}),
        ),
    )
    response = api.post(endpoint, {"text": "Go ahead and make the ad."})
    assert response.status_code == 201, response.json()
    (checking,) = handoffs("fact_check")
    assert corrected_size in str(checking)
    assert str(MUG_CARD["real_size"]) not in str(checking)


@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_starts_no_new_picture_after_the_owner_pauses(
    api: APIClient,
    fake_model: FakeModel,
    one_agent_session_id: str,
    product_page_url: str,
    steps: HeldSteps,
) -> None:
    endpoint = f"/api/sessions/{one_agent_session_id}/messages/"
    first = free_scene(line="Take it with you in the morning.")
    second = free_scene(line="Set it down by the window.")
    fake_model.respond("check_page", READABLE)
    fake_model.respond("fact_check", facts_ok(1, 2))
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("read_page", {"link": product_page_url, "target_seconds": None}),
            ("write_plan", free_plan(first, second)),
            ("run_planning_checks", {}),
        ),
    )
    response = api.post(endpoint, {"text": f"Go ahead and make the ad for {product_page_url}."})
    assert response.status_code == 201, response.json()

    def pause() -> None:
        response = api.post(f"/api/sessions/{one_agent_session_id}/pause/", {})
        assert response.status_code == 200, response.json()

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("produce", turn(calls=[draw()]), meanwhile(pause, turn(calls=[draw(2)])))
    response = api.post(endpoint, {"text": "Draw the scenes."})
    assert response.status_code == 201, response.json()

    queued, refused = results_of("draw_scene_picture")
    assert "started" in queued.casefold()
    assert "paused" in refused.casefold()
    assert len(steps.held) == 1
    steps.run_held()
    assert not handoffs("draw_scene_picture")
