"""Accept three Ideas and make their ads independently through the chat."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.plan_tools import WritePlan
from agents.producer_common import _with_its_page
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter, ModelRequest
from jobs import notices
from jobs.models import Job, ProducedItem, SceneStep

from .conftest import ScriptedProducer, chat, facts_ok, handoffs, results_of
from .scene_script import script_scene_agents
from .test_owner_video_purpose import send_video
from .test_plan_card import CARD, IDEAS, _answer, _card_shown, _the_card, an_idea
from .test_producer_checks import failing
from .test_reference_ads import answer as reference_labels
from .test_reference_ads import two_shots  # noqa: F401 (a fixture)
from .test_write_plan import MIXED_SCENES, plan

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.real_ffmpeg
@pytest.mark.parametrize("already_made", [False, True], ids=["first ad", "after a finished ad"])
def test_the_reference_breakdown_guides_ideas_and_planning_without_supporting_a_claim(
    fake_model: FakeModel,
    page_read: str,
    api: APIClient,
    session_id: str,
    say: Callable[..., None],
    two_shots: Path,  # noqa: F811 (the fixture)
    already_made: bool,
) -> None:
    number = 2 if already_made else 1
    if already_made:
        fake_model.respond(
            "produce",
            turn(calls=[("write_plan", plan(scenes=[MIXED_SCENES[0]]))]),
            turn(says="The first ad's plan is ready."),
        )
        say("Plan the first ad.")
        first = Job.objects.get()
        assert first.scenes.count() == 1, results_of("write_plan")
        ProducedItem.objects.create(job=first, kind=ProducedItem.Kind.FINISHED_AD, file="first.mp4")

    claim = "This mug costs $1.00 today."
    labelled = reference_labels()
    labelled["shots"][0]["on_screen"] = claim
    fake_model.respond("label_reference_ad", labelled)
    idea = {
        **an_idea("Follow your video", kind="Reference ad", seconds=8),
        "different_from_video": "A cut to the mug replaces the split screen.",
    }
    card = {**CARD, "ideas": [idea, *IDEAS[1:]], "ideas_pick": 1}
    fake_model.respond(
        "produce",
        turn(calls=[("break_down_reference_ad", {"video": 1})]),
        turn(calls=[("show_plan_card", card)]),
    )

    send_video(api, session_id, "Can you make an ad like this video?", two_shots.read_bytes())

    shown = _the_card(api, session_id)
    assert shown["questions"][0]["pick"] == 0
    assert shown["questions"][0]["choices"][0] == idea
    assert "Reference ad (" in handoffs("produce")[-1]["snapshot"]
    assert claim in handoffs("produce")[-1]["snapshot"]
    assert all(claim not in text for _, text in chat(api, session_id))

    fake_model.respond("produce", turn(says="I’ll show the mug with a straight cut."))
    say("What would change in the first idea?")
    assert claim in handoffs("produce")[-1]["snapshot"]

    problem = "The $1.00 price from the reference ad is unsupported."

    def check(request: ModelRequest[Any]) -> dict[str, Any]:
        evidence = request.handoff.model_dump()
        assert evidence.pop("lines")[0]["line"] == claim
        assert claim not in str(evidence)
        assert "$1.00" not in str(evidence)
        return failing(1, problem)

    fake_model.answer_unscripted("fact_check", check)
    scene = {**MIXED_SCENES[0], "line": claim, "seconds": 5}
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", plan(ad=number, scenes=[scene]))]),
        turn(calls=[("run_planning_checks", {"ad": number})]),
        turn(says="I’ll fix the price."),
    )

    go = _answer(api, session_id, shown["id"], use_picks=True)

    assert go.status_code == 201, go.json()
    assert Job.objects.count() == number
    assert Job.objects.get(number=number).scenes.get().line == claim, results_of("write_plan")
    if already_made:
        assert Job.objects.get(number=1).scenes.get().line == MIXED_SCENES[0]["line"]
    assert all("Reference ad (" not in h["snapshot"] for h in handoffs("produce")[-2:])
    assert problem in results_of("run_planning_checks")[0]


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
    producer.woken(("assemble_ad", {"ad": 3}), "Here is ad 3.")
    finished = ads[2].produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert any(
        finished.file in item["url"] and item["kind"] == "video"
        for message in messages
        for item in message["attachments"]
    )
    assert ads[0].scenes.get().steps.filter(status=SceneStep.Status.RUNNING).exists()

    pending.reverse()
    failure = "No usable view of the handle."
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": failure})]))
    producer.woken("Ad 2 needs another view of the handle. Ad 1 is still filming.")
    assert failure in str(handoffs("produce")[-1]["conversation"])
    assert failure in ads[1].scenes.get().steps.get(kind=SceneStep.Kind.SCENE_AGENT).result
    assert not ads[1].produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()

    script_scene_agents(fake_model)
    producer.woken(("assemble_ad", {"ad": 1}), "Here is ad 1.")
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
