from pathlib import Path

import pytest
from rest_framework.test import APIClient

from agents import producer
from agents.current_limits import current_limits
from agents.hard_limits import hard_limits
from agents.models import ToolCall
from gateway.fake import FakeModel, meanwhile, turn
from jobs import product_card
from jobs.models import Job, PlanCard, ReferenceAdBreakdown

from .conftest import READABLE, HeldSteps, facts_ok, handoffs, paid_for, results_of, scripted_turns
from .test_compare_product_pages import product_links  # noqa: F401 (a fixture)
from .test_free_scene_plan import free_plan, free_scene
from .test_idea_feeling import _directions
from .test_one_agent_scene_pictures import draw
from .test_owner_video_purpose import send_video
from .test_plan_card import CARD
from .test_product_card import MUG_CARD, _written
from .test_reference_ads import LABEL, answer, two_shots  # noqa: F401 (a fixture)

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
    references = next(tool for tool in request.tools if tool.name == "set_references")
    assert "pass_note" not in references.description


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
            turn(
                calls=[
                    (
                        "show_plan_card",
                        {**CARD, "ideas": _directions(), "why": "Present the ideas together."},
                    )
                ]
            ),
        ),
    )
    response = api.post(
        f"/api/sessions/{one_agent_session_id}/messages/", {"text": product_page_url}
    )
    assert response.status_code == 201, response.json()

    assert PlanCard.objects.get(session_id=one_agent_session_id).answer is None
    assert not Job.objects.get(session_id=one_agent_session_id).scenes.exists()

    fake_model.respond(
        "produce", turn(calls=[draw()]), turn(says="The Ideas card can wait for your choice.")
    )
    response = api.post(
        f"/api/sessions/{one_agent_session_id}/messages/", {"text": "Can I choose tomorrow?"}
    )
    assert response.status_code == 201, response.json()

    (early_draw,) = results_of("draw_scene_picture")
    assert early_draw.startswith("Refused:")
    assert PlanCard.objects.get(session_id=one_agent_session_id).answer is None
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


@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_replies_with_its_pick_when_it_starts_reading_the_chosen_page(
    api: APIClient,
    fake_model: FakeModel,
    one_agent_session_id: str,
    product_links: list[str],  # noqa: F811
) -> None:
    first, _, second = product_links
    pick = "I picked the first mug because the page shows its size clearly."
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("compare_product_pages", {"links": [first, second]})]),
        turn(says=pick, calls=[("read_page", {"link": first, "target_seconds": None})]),
        turn(
            calls=[
                (
                    "show_plan_card",
                    {**CARD, "ideas": _directions(), "why": "Present the ideas together."},
                )
            ]
        ),
    )
    response = api.post(
        f"/api/sessions/{one_agent_session_id}/messages/",
        {"text": f"Pick a product and make some ideas.\n{first}\n{second}"},
    )
    assert response.status_code == 201, response.json()

    (comparison,) = results_of("compare_product_pages")
    assert first in comparison and second in comparison
    assert Job.objects.get(session_id=one_agent_session_id).product.product_url == first
    assert PlanCard.objects.filter(session_id=one_agent_session_id).exists()
    shown = api.get(f"/api/sessions/{one_agent_session_id}/messages/").json()
    assert any(message["role"] == "agent" and message["text"] == pick for message in shown)

    fake_model.respond(
        "produce",
        *scripted_turns(
            ("compare_product_pages", {"links": [first, second]}),
            "The options differ, and these ideas still use the first mug.",
        ),
    )
    response = api.post(
        f"/api/sessions/{one_agent_session_id}/messages/",
        {"text": f"How does the first compare with {second}?"},
    )
    assert response.status_code == 201, response.json()
    _, late_comparison = results_of("compare_product_pages")
    assert second in late_comparison and "read_page" not in late_comparison
    assert Job.objects.get(session_id=one_agent_session_id).product.product_url == first


@pytest.mark.real_ffmpeg
@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_uses_an_attached_reference_to_shape_the_ideas_card(
    api: APIClient,
    fake_model: FakeModel,
    one_agent_session_id: str,
    product_page_url: str,
    two_shots: Path,  # noqa: F811
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        *scripted_turns(("read_page", {"link": product_page_url, "target_seconds": None})),
    )
    response = api.post(
        f"/api/sessions/{one_agent_session_id}/messages/", {"text": product_page_url}
    )
    assert response.status_code == 201, response.json()

    fake_model.respond(LABEL, answer())
    fake_model.respond(
        "produce",
        turn(calls=[("break_down_reference_ad", {"video": 1})]),
        turn(calls=[("show_plan_card", {**CARD, "ideas": _directions(), "reference_video": 1})]),
    )
    send_video(api, one_agent_session_id, "Make an ad like this.", two_shots.read_bytes())

    assert ReferenceAdBreakdown.objects.filter(session_id=one_agent_session_id).exists()
    card = PlanCard.objects.get(session_id=one_agent_session_id)
    breakdown = ToolCall.objects.get(
        session_id=one_agent_session_id, tool="break_down_reference_ad"
    )
    assert card.card.get("reference_ad") == breakdown.call_id
    assert not Job.objects.get(session_id=one_agent_session_id).scenes.exists()
