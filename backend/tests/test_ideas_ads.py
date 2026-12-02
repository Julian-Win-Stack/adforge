"""Accept three Ideas and make their ads independently through the chat."""

from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.plan_tools import WritePlan
from agents.producer_common import _with_its_page
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter
from jobs import notices
from jobs.models import ProducedItem, SceneStep

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, chat, facts_ok, handoffs, results_of
from .scene_script import script_scene_agents
from .test_plan_card import _answer, _card_shown, _the_card
from .test_write_plan import MIXED_SCENES, plan

pytestmark = pytest.mark.django_db(transaction=True)


def test_three_ideas_keep_filming_when_one_ad_finishes_and_another_fails(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    settings: Settings,
) -> None:
    settings.ONE_AD_AT_A_TIME = True
    _card_shown(producer, product_page_url)
    card_id = _the_card(api, session_id)["id"]
    reply_quote = "Hot all morning"
    numbers = (1, 2, 3)
    voices = ["Warm and clear", "Low and bright", "Easy and upbeat"]
    moods = ["Acoustic guitar", "Bright strings", "Soft piano"]
    looks = ["Dark curls", "Round glasses", "Short auburn hair"]
    talking = {
        **MIXED_SCENES[0],
        "line": "I reach for this stoneware mug every single morning before I leave for work.",
    }
    calls: list[tuple[str, dict[str, Any]]] = []
    for ad, voice, mood, look in zip(numbers, voices, moods, looks, strict=True):
        calls.extend(
            [
                (
                    "write_plan",
                    plan(
                        ad=ad,
                        scenes=[talking],
                        voice=voice,
                        music_mood=mood,
                        person={"looks": look, "gender": "woman"},
                    ),
                ),
                ("create_person", {"ad": ad}),
                ("run_planning_checks", {"ad": ad}),
                ("create_music", {"ad": ad}),
            ]
        )
    calls.extend(
        (
            "start_scene_agent",
            {"ad": ad, "scene": 1, "instruction": "Film the plan.", "quotes": [reply_quote]},
        )
        for ad in numbers
    )
    fake_model.respond("fact_check", *(facts_ok(1) for _ in numbers))
    fake_model.respond("produce", turn(calls=calls), turn(says="I'm filming all three ads."))

    answered = _answer(api, session_id, card_id, ideas=[0, 1, 2])

    assert answered.status_code == 201, answered.json()
    owner = Session.objects.get(pk=session_id)
    ads = list(owner.jobs.order_by("number"))
    assert {ad.product_id for ad in ads} == {owner.product.pk}
    assert owner.product.product_url == product_page_url
    assert [ad.person_looks for ad in ads] == looks
    assert [ad.person_voice for ad in ads] == voices
    assert [ad.music_mood for ad in ads] == moods
    for kind in (ProducedItem.Kind.PORTRAIT, ProducedItem.Kind.MUSIC):
        assert len({ad.produced.get(kind=kind).file for ad in ads}) == 3
    pending = producer.steps.held
    assert list(
        SceneStep.objects.filter(pk__in=pending, status=SceneStep.Status.RUNNING)
        .order_by("scene__job__number")
        .values_list("scene__job__number", flat=True)
    ) == [1, 2, 3], [results_of(tool) for tool in ("write_plan", "start_scene_agent")]

    other = api.post("/api/sessions/", {}, format="json").json()["id"]
    refused = api.post(f"/api/sessions/{other}/messages/", {"text": "Make an ad."})
    assert refused.status_code == 409
    assert api.get(f"/api/sessions/{other}/messages/").json() == []

    # A worker for ad 3 is the first to return, while ads 1 and 2 remain in flight.
    pending.insert(0, pending.pop())
    script_scene_agents(fake_model)
    producer.woken(
        ("assemble_ad", {"ad": 3}),
        ("see", {**REVIEW_FIRST_AD[1], "ad": 3}),
        "Here is ad 3.",
    )
    finished = ads[2].produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    look_call = ToolCall.objects.get(session_id=session_id, tool="see")
    assert look_call.job_id == ads[2].pk, look_call.result
    assert look_call.answer == "made", look_call.result
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert any(
        finished.file in item["url"] and item["kind"] == "video"
        for message in messages
        for item in message["attachments"]
    ), (look_call.finished_at, finished.created_at)
    assert ads[0].scenes.get().steps.filter(status=SceneStep.Status.RUNNING).exists()

    pending.reverse()
    failure = "No usable view of the handle."
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": failure})]))
    producer.woken("Ad 2 needs another view of the handle. Ad 1 is still filming.")
    assert failure in str(handoffs("produce")[-1]["conversation"])
    assert failure in ads[1].scenes.get().steps.get(kind=SceneStep.Kind.SCENE_AGENT).result
    assert not ads[1].produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()

    script_scene_agents(fake_model)
    producer.woken(
        ("assemble_ad", {"ad": 1}),
        REVIEW_FIRST_AD,
        "Here is ad 1.",
    )
    other_finished = ads[0].produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert other_finished.file != finished.file
    files = [
        item["url"]
        for message in api.get(f"/api/sessions/{session_id}/messages/").json()
        for item in message["attachments"]
        if item["kind"] == "video"
    ]
    assert all(any(ad.file in url for url in files) for ad in (finished, other_finished))
    assert ("agent", "Here is ad 3.") in chat(api, session_id)
    assert ("agent", "Here is ad 1.") in chat(api, session_id)


def test_a_blocked_required_tool_holds_only_its_ad_until_the_owner_replies(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _card_shown(producer, product_page_url)
    tried: list[int] = []
    blocked = True

    save = WritePlan.run

    def required_write(tool: WritePlan, call: ToolCall) -> str:
        job = _with_its_page(call, "its plan needs it", ad=tool.ad)
        tried.append(job.number)
        if blocked and job.number == 2:
            raise BlockedBySafetyFilter("content_policy_violation")
        return save(tool, call)

    # Inject the required-tool failure at the ad boundary. Saving a plan makes no model call.
    monkeypatch.setattr(WritePlan, "stops_ad_when_filter_blocks", True)
    monkeypatch.setattr(WritePlan, "run", required_write)
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", plan(ad=ad)) for ad in (2, 1, 2)]),
        turn(calls=[("write_plan", plan(ad=ad)) for ad in (2, 3)]),
        turn(says="I can keep making the other ads."),
    )

    answered = _answer(api, session_id, _the_card(api, session_id)["id"], ideas=[0, 1, 2])
    assert answered.status_code == 201

    session = Session.objects.get(pk=session_id)
    first, second, third = session.jobs.order_by("number")
    assert [first.scenes.count(), second.scenes.count(), third.scenes.count()] == [3, 0, 3]
    assert tried == [2, 1, 3]
    assert list(
        session.tool_calls.filter(tool="write_plan").order_by("pk").values_list("answer", flat=True)
    ) == ["cant", "made", "cant", "cant", "made"]
    assert any(w["kind"] == notices.AD_WAITING_AFTER_FILTER.name for w in second.ad_warnings)
    assert not any(
        w["kind"] == notices.AD_BLOCKED_BY_FILTER.name for w in notices.warnings_for_ad(first)
    )
    assert not any(w["kind"] == notices.AD_WAITING_AFTER_FILTER.name for w in third.ad_warnings)

    blocked = False
    producer.told(
        "Try ad 2 with a different opening.", ("write_plan", plan(ad=2)), "I have its plan."
    )
    assert second.scenes.count() == 3
    assert tried[-1] == 2
