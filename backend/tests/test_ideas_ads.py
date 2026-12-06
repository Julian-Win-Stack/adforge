"""Accept three Ideas and make their ads independently through the chat."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.plan_tools import OneAgentWritePlan
from agents.producer_common import _with_its_page
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter, ModelRequest
from jobs import library_sheets, notices
from jobs.cast import members
from jobs.library import Moment, VideoWatch, keep_watch
from jobs.models import Job, ProducedItem, ProductVideo, ReferenceAdBreakdown, SceneStep

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, chat, facts_ok, handoffs, results_of
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_owner_video_purpose import send_video
from .test_plan_card import (
    CARD,
    IDEAS,
    _answer,
    _card_idea,
    _card_shown,
    _messages,
    _the_card,
    an_idea,
)
from .test_producer_checks import failing
from .test_reference_ads import answer as reference_labels
from .test_reference_ads import two_shots  # noqa: F401 (a fixture)
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, free_plan_from
from .test_write_plan import plan as checked_plan

pytestmark = pytest.mark.django_db(transaction=True)

# The owner fixes 15 seconds, so these short plans are not held to their own length.
OWNERS_15 = {"length": 1}


def plan(**changes: Any) -> dict[str, Any]:
    return free_plan_from(checked_plan(**changes))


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
    claim = "This mug costs $1.00 today."
    labelled = reference_labels()
    labelled["shots"][0]["on_screen"] = claim
    fake_model.respond("label_reference_ad", labelled)
    difference = "A cut to the mug replaces the split screen."
    prior = {
        **an_idea("Follow your video", kind="Reference ad", seconds=15),
        "different_from_video": difference,
    }
    initial_card = {
        **CARD,
        "ideas": [_card_idea(prior), *IDEAS[1:]],
        "ideas_pick": 1,
        "reference_video": 1,
    }
    if already_made:
        fake_model.respond(
            "produce",
            turn(calls=[("break_down_reference_ad", {"video": 1})]),
            turn(calls=[("show_plan_card", initial_card)]),
        )
        send_video(api, session_id, "Can you make an ad like this video?", two_shots.read_bytes())
        fake_model.respond(
            "produce",
            turn(calls=[("write_plan", plan(scenes=[MIXED_SCENES[0]]))]),
            turn(says="The first ad's plan is ready."),
        )
        first_go = _answer(
            api, session_id, _the_card(api, session_id)["id"], choices={"plan": 0, **OWNERS_15}
        )
        assert first_go.status_code == 201
        first = Job.objects.get()
        assert first.scenes.count() == 1, results_of("write_plan")
        ProducedItem.objects.create(job=first, kind=ProducedItem.Kind.FINISHED_AD, file="first.mp4")
        assert "Reference ad (" not in handoffs("produce")[-1]["snapshot"]

    # Even if the Producer mistakenly uses the claim in its title, picking the Idea is not
    # the owner's own statement of a price. A product question the owner answers still is.
    idea = {**prior, "title": claim}
    card = {
        **initial_card,
        "ideas": [IDEAS[0], _card_idea(idea), IDEAS[2]],
        "ideas_pick": 2,
        "questions": [
            {
                "asks": "What price is live?",
                "choices": ["$25.00", "$27.00"],
                "pick": 1,
                "product_options": None,
            }
        ],
    }
    fake_model.respond(
        "produce",
        turn(calls=[("break_down_reference_ad", {"video": 1})]),
        turn(calls=[("show_plan_card", card)]),
    )

    if already_made:
        say("Make another ad like the same video I sent earlier.")
    else:
        send_video(api, session_id, "Can you make an ad like this video?", two_shots.read_bytes())

    [shown] = [
        plan_card
        for message in _messages(api, session_id)
        if (plan_card := message.get("plan_card")) and plan_card["state"] == "open"
    ]
    assert shown["questions"][0]["pick"] == 1
    private = {"who_is_on_screen", "face_on_screen", "spoken_lines", "feeling"}
    assert shown["questions"][0]["choices"][1] == {
        **{key: value for key, value in _card_idea(idea).items() if key not in private},
        "seconds": idea["seconds"],
    }
    snapshot = handoffs("produce")[-1]["snapshot"]
    _, breakdown = snapshot.split("Breakdown for owner video 1", maxsplit=1)
    assert claim in json.loads(breakdown.splitlines()[1])
    assert all(claim not in text for _, text in chat(api, session_id))
    assert len(handoffs("label_reference_ad")) == 1

    fake_model.respond("produce", turn(says="I’ll show the mug with a straight cut."))
    say("What would change in the reference idea?")
    assert claim in handoffs("produce")[-1]["snapshot"]
    for tool in ("show_plan_card", "break_down_reference_ad"):
        ToolCall.objects.filter(session_id=session_id, tool=tool).update(fold_line="Folded.")

    problem = "The $1.00 price from the reference ad is unsupported."
    page_video_words = "The mug has a ceramic lid."
    page_video_shows = "The mug sits on a coaster."
    if already_made:
        # The movement library can separately hold the very same file, including its words.
        stored = ReferenceAdBreakdown.objects.get(session_id=session_id)
        for file, words, visible in (
            (stored.file, claim, claim),
            ("page-product-video.mp4", page_video_words, page_video_shows),
        ):
            latest = first.product.videos.order_by("position").last()
            video, _ = first.product.videos.get_or_create(
                file=file,
                defaults={
                    "kind": ProductVideo.Kind.VIDEO,
                    "position": 1 if latest is None else latest.position + 1,
                    "transcript": words,
                },
            )
            video.transcript = words
            video.save(update_fields=["transcript"])
            keep_watch(
                video,
                VideoWatch(
                    moments=[Moment(number=1, start=0, end=1, happens=visible, on_screen=visible)],
                    look_frames=[],
                    colour="none",
                    transcript=words,
                ),
            )

    def check(request: ModelRequest[Any]) -> dict[str, Any]:
        evidence = request.handoff.model_dump()
        assert evidence.pop("lines")[0]["line"] == claim
        assert claim not in str(evidence)
        assert "$1.00" not in str(evidence)
        assert "$27.00" in str(evidence)
        if already_made:
            assert evidence["video_transcripts"] == [page_video_words]
            assert page_video_shows in evidence["video_moments"]
        return failing(1, problem)

    fake_model.answer_unscripted("fact_check", check)
    scene = {**MIXED_SCENES[0], "line": claim, "seconds": 5}
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", plan(ad=number, scenes=[MIXED_SCENES[0]]))]),
        turn(calls=[("write_plan", plan(ad=number + 1, scenes=[scene]))]),
        turn(calls=[("run_planning_checks", {"ad": number + 1})]),
        turn(says="I’ll fix the price."),
    )

    go = _answer(api, session_id, shown["id"], ideas=[0, 1], choices={"question_1": 1, **OWNERS_15})

    assert go.status_code == 201, go.json()
    assert Job.objects.count() == number + 1
    assert Job.objects.get(number=number + 1).scenes.get().line == claim, results_of("write_plan")
    if already_made:
        assert Job.objects.get(number=1).scenes.get().line == MIXED_SCENES[0]["line"]
        assert first.product.videos.get(file=stored.file).transcript == claim
        assert claim in library_sheets.moments_text(first)
    original, reference, *_ = handoffs("produce")[-4:]
    assert difference in str(original["conversation"])
    assert f"Breakdown for owner video 1 (for ad {number + 1})" in reference["snapshot"]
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
    calls.extend(draw(ad=ad) for ad in numbers)
    fake_model.respond("fact_check", *(facts_ok(1) for _ in numbers))
    fake_model.respond("produce", turn(calls=calls), turn(says="I'm filming all three ads."))

    answered = _answer(api, session_id, card_id, ideas=[0, 1, 2], choices=OWNERS_15)

    assert answered.status_code == 201, answered.json()
    owner = Session.objects.get(pk=session_id)
    ads = list(owner.jobs.order_by("number"))
    assert {ad.product_id for ad in ads} == {owner.product.pk}
    assert owner.product.product_url == product_page_url
    assert [(members(ad)[0].looks, members(ad)[0].voice) for ad in ads] == list(
        zip(looks, voices, strict=True)
    )
    assert [ad.music_mood for ad in ads] == moods
    for kind in (ProducedItem.Kind.PORTRAIT, ProducedItem.Kind.MUSIC):
        assert len({ad.produced.get(kind=kind).file for ad in ads}) == 3
    pending = producer.steps.held
    assert list(
        SceneStep.objects.filter(pk__in=pending, status=SceneStep.Status.RUNNING)
        .order_by("scene__job__number")
        .values_list("scene__job__number", flat=True)
    ) == [1, 2, 3], [results_of(tool) for tool in ("write_plan", "draw_scene_picture")]

    other = api.post("/api/sessions/", {}, format="json").json()["id"]
    refused = api.post(f"/api/sessions/{other}/messages/", {"text": "Make an ad."})
    assert refused.status_code == 409
    assert api.get(f"/api/sessions/{other}/messages/").json() == []

    # Ad 3's draw and film finish while the other ads' draws are still queued.
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("transcribe_line", lambda _: {"text": talking["line"]})
    pending.insert(0, pending.pop())
    producer.steps.run_next()
    producer.told("Film the third ad.", film(ad=3), "I'm filming ad 3.")
    pending.insert(0, pending.pop())
    producer.steps.run_next()
    producer.told(
        "Finish ad 3.",
        keep(1, ad=3),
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
    producer.steps.run_next()
    producer.told(
        "Use the best of the other ads.",
        (
            "give_up",
            {
                "ad": 2,
                "scene": 1,
                "reason": failure,
                "alternative": "Try a view from the other side.",
            },
        ),
        "Ad 2 needs a different view of the handle.",
    )
    assert failure in results_of("give_up")[-1]
    assert not ads[1].produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()

    producer.steps.run_next()
    producer.told("Film ad 1.", film(ad=1), "I'm filming ad 1.")
    producer.steps.run_held()
    producer.told(
        "Finish ad 1.",
        keep(1, ad=1),
        ("assemble_ad", {"ad": 1}),
        ("see", {**REVIEW_FIRST_AD[1], "ad": 1}),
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

    save = OneAgentWritePlan.run

    def required_write(tool: OneAgentWritePlan, call: ToolCall) -> str:
        job = _with_its_page(call, "its plan needs it", ad=tool.ad)
        tried.append(job.number)
        if blocked and job.number == 2:
            raise BlockedBySafetyFilter("content_policy_violation")
        return save(tool, call)

    # Inject the required-tool failure at the ad boundary. Saving a plan makes no model call.
    monkeypatch.setattr(OneAgentWritePlan, "stops_ad_when_filter_blocks", True)
    monkeypatch.setattr(OneAgentWritePlan, "run", required_write)
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", plan(ad=ad)) for ad in (2, 1, 2)]),
        turn(calls=[("write_plan", plan(ad=ad)) for ad in (2, 3)]),
        turn(says="I can keep making the other ads."),
    )

    first_turn = len(handoffs("produce"))
    answered = _answer(api, session_id, _the_card(api, session_id)["id"], ideas=[0, 1, 2])
    assert answered.status_code == 201

    stopped = "Ad 2 waits for the owner after a safety-filter stop."
    before, after, *_ = handoffs("produce")[first_turn:]
    assert stopped not in before["snapshot"]
    assert after["snapshot"].count(stopped) == 1
    assert "Ad 1 waits" not in after["snapshot"] and "Ad 3 waits" not in after["snapshot"]
    assert results_of("write_plan")[3].startswith(
        "Refused: ad 2 is waiting for the shop owner after a safety-filter stop."
    )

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
    resumed = len(handoffs("produce"))
    producer.told(
        "Try ad 2 with a different opening.", ("write_plan", plan(ad=2)), "I have its plan."
    )
    assert second.scenes.count() == 3
    assert tried[-1] == 2
    assert stopped not in handoffs("produce")[resumed]["snapshot"]
