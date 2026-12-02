"""Replan a filmed ad through the Producer and keep unchanged scene versions."""

import json
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import SystemNote, ToolCall
from chat import messages
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, turn
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import (
    NO_CHOICES,
    PLAN,
    READABLE,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    facts_ok,
    paid_for,
    results_of,
)
from .test_assembly import clip
from .test_mixed_assembly import _finished_clip
from .test_product_shots import REAL_PHOTO_SCENE
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _shot(shows: str, line: str) -> dict[str, Any]:
    return {**MIXED_SCENES[0], "shows": shows, "line": line, "seconds": 4.7}


SHOTS = [
    _shot(
        "The presenter lifts the mug beside the window.",
        "I always reach for this mug before I open the curtains every morning.",
    ),
    _shot(
        "The presenter sets the mug beside a small plate.",
        "I keep this mug beside my breakfast plate and use it every day.",
    ),
    _shot(
        "The presenter holds the mug up to catch the light.",
        "See how the daylight moves across the glaze when I turn the mug.",
    ),
    _shot(
        "The presenter wraps both hands around the mug.",
        "I like to cup the mug in both hands while the tea cools.",
    ),
]


def _script_shots(fake_model: FakeModel, count: int) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    for _ in range(count):
        fake_model.respond(
            "scene_agent",
            turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
            turn(calls=[("film", FILM)]),
            turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        )


def _start(scene: int, instruction: str, quote: str) -> tuple[str, dict[str, Any]]:
    return (
        "start_scene_agent",
        {"scene": scene, "instruction": instruction, "quotes": [quote]},
    )


@pytest.mark.real_ffmpeg
def test_a_shorter_plan_keeps_two_scene_versions_and_films_only_the_new_scene(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=SHOTS), target_seconds=24
    )
    fake_model.respond("fact_check", facts_ok(1, 2, 3, 4))
    _script_shots(fake_model, 4)
    go = "Go ahead with the four scenes."
    producer.told(
        go,
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {}),
        ("create_person", {}),
        [_start(scene, each["shows"], go) for scene, each in enumerate(SHOTS, 1)],
        "I'll make the four scenes.",
    )
    producer.steps_run("The shots are ready.")
    producer.told("Put it together.", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad.")
    job = Job.objects.get()
    first_ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    initial = list(job.scenes.all())
    shown_before = {
        card["scene"]: card["versions"]
        for card in api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    }
    edited = _shot(
        "The presenter lifts the mug from beside a folded linen cloth.",
        "I set the mug next to a folded towel when I wash it.",
    )

    producer.told(
        "Shorten it to 17 seconds and show me the plan first.",
        (
            "write_plan",
            plan(
                scenes=[{**SHOTS[3], "same_as": 4}, {**SHOTS[0], "same_as": 1}, edited],
                target_seconds=17,
            ),
        ),
        "The shorter plan opens with the mug at the table. Shall I make it?",
    )

    assert "kept" in results_of("write_plan")[-1].lower()
    job.refresh_from_db()
    assert job.target_seconds == 17
    current = list(job.scenes.all())
    assert [scene.number for scene in current] == [1, 2, 3]
    assert [scene.pk for scene in current[:2]] == [initial[3].pk, initial[0].pk]
    assert [scene.status for scene in current] == [
        Scene.Status.FINISHED,
        Scene.Status.FINISHED,
        Scene.Status.PLANNED,
    ]
    assert (
        Scene.with_removed.filter(pk__in=[initial[1].pk, initial[2].pk])
        .exclude(removed_at=None)
        .count()
        == 2
    )
    assert paid_for().count("make_broll_clip") == 4
    polled = api.get(f"/api/sessions/{producer.session_id}/messages/?after=0")
    assert int(polled["X-Scene-Plan-Version"]) > 0
    attachments = [file for message in polled.json() for file in message["attachments"]]
    (finished_ad,) = [file for file in attachments if file["finished_ad"]]
    assert [time["current_scene"] for time in finished_ad["scene_times"]] == [2, None, None, 1]
    retired = [
        file
        for file in attachments
        if file["kind"] == "video" and file["scene"] is None and not file["finished_ad"]
    ]
    assert len(retired) == 2 and all(file["sent"] is not None for file in retired)

    fake_model.respond("fact_check", facts_ok(3))
    _script_shots(fake_model, 1)
    go = "Go ahead and make the shorter version."
    producer.told(
        go,
        ("run_planning_checks", NO_CHOICES),
        _start(3, edited["shows"], go),
        "I'll make the new shot.",
    )
    producer.woken(("assemble_ad", {}), "Here's the shorter ad.")

    current_ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD, version=2)
    assert [cut["clip"] for cut in current_ad.cuts[:2]] == [
        first_ad.cuts[3]["clip"],
        first_ad.cuts[0]["clip"],
    ]
    assert current_ad.cuts[2]["clip"] not in {cut["clip"] for cut in first_ad.cuts}
    shown_after = {
        card["scene"]: card["versions"]
        for card in api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    }
    assert [version["clip"] for version in shown_after[1]] == [
        version["clip"] for version in shown_before[4]
    ]
    assert [version["clip"] for version in shown_after[2]] == [
        version["clip"] for version in shown_before[1]
    ]
    assert paid_for().count("make_broll_clip") == 5
    assert "shorten_script" not in paid_for()


def test_replanning_ad_two_moves_only_its_shown_clips_and_scene_cards(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=SHOTS[:2]))
    session = Session.objects.get(pk=producer.session_id)
    first = session.jobs.get()
    second = Job.start(session)
    producer.told(
        "Show me a two-scene plan for ad 2.",
        ("write_plan", plan(ad=2, scenes=SHOTS[:2])),
        "Here's the plan for ad 2.",
    )
    published = {}
    for job in (first, second):
        for scene in job.scenes.all():
            call = ToolCall.objects.create(
                session=session,
                job=job,
                agent="producer",
                tool="start_scene_agent",
                call_id=f"ad-{job.number}-scene-{scene.number}",
                arguments={"ad": job.number, "scene": scene.number},
                finished_at=timezone.now(),
            )
            step = scene.steps.create(
                kind=SceneStep.Kind.CLIP,
                status=SceneStep.Status.FINISHED,
                tool_call=call,
                **SceneStep.snapshot(scene),
            )
            made = scene.produced.create(
                job=job,
                step=step,
                kind=ProducedItem.Kind.CLIP,
                version=1,
                file=f"ad-{job.number}-scene-{scene.number}.mp4",
            )
            scene.status = Scene.Status.FINISHED
            scene.save(update_fields=["status"])
            posted = messages.add(
                session,
                role=Message.Role.NOTICE,
                step=messages.StepSignal(
                    scene.number, Message.StepKind.CLIP, Message.StepState.MADE, job.number
                ),
                suggested=messages.SuggestedNote(scene.number, "Show this closer."),
                carrying=[
                    messages.AttachedFile(Attachment.Kind.VIDEO, made.file, scene.number, clip=made)
                ],
            )
            published[job.number, scene.number] = posted.seq
            if job == first and scene.number == 2:
                Message.objects.filter(pk=posted.pk).update(step_ad=None)
                posted.attachments.update(ad=None)

    url = f"/api/sessions/{session.pk}/"
    ad_one_before = [card for card in api.get(url + "scenes/").json() if card["ad"] == 1]
    kept = second.scenes.get(number=2)
    producer.told(
        "Shorten only ad 2 to its second scene and show me the plan.",
        ("write_plan", plan(ad=2, scenes=[{**SHOTS[1], "same_as": 2}], target_seconds=8)),
        "Ad 2's shorter plan has one scene. Shall I make it?",
    )

    revised = ToolCall.objects.filter(tool="write_plan").latest("pk")
    assert revised.answer == "made" and revised.job_id == second.pk
    assert revised.arguments["ad"] == 2
    kept.refresh_from_db()
    assert kept.number == 1 and kept.job_id == second.pk
    scene_reply = api.get(url + "scenes/")
    assert int(scene_reply["X-Scene-Plan-Version"]) == revised.pk
    assert json.loads(scene_reply["X-Scene-Plan-Versions"]) == {"2": revised.pk}
    cards = scene_reply.json()
    assert [card for card in cards if card["ad"] == 1] == ad_one_before
    (shorter,) = [card for card in cards if card["ad"] == 2]
    assert shorter["scene"] == 1
    assert [version["clip"] for version in shorter["versions"]] == [kept.produced.get().pk]
    message_reply = api.get(url + "messages/")
    assert message_reply["X-Scene-Plan-Versions"] == scene_reply["X-Scene-Plan-Versions"]
    rows = {message["seq"]: message for message in message_reply.json()}
    for address, number in {(1, 1): 1, (1, 2): 2, (2, 1): None, (2, 2): 1}.items():
        row = rows[published[address]]
        assert row["attachments"][0]["scene"] == number
        assert (row["step"]["scene"] if row["step"] else None) == number
        assert (row["suggested_note"]["scene"] if row["suggested_note"] else None) == number
    assert "make_broll_clip" not in paid_for()


def test_a_replan_refuses_a_scene_marked_the_same_with_different_words_or_choices(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan(), target_seconds=21)
    job = Job.objects.get()
    original = list(job.scenes.values_list("pk", "line", "starts_from"))

    producer.told(
        "Make it shorter.",
        (
            "write_plan",
            plan(
                scenes=[
                    {
                        **MIXED_SCENES[0],
                        "same_as": 1,
                        "line": "I take this mug to the open window and watch the quiet street.",
                    },
                    {**MIXED_SCENES[2], "same_as": 3, "starts_from": "drawn", "start_photo": None},
                ],
                target_seconds=16,
            ),
        ),
        "I'll correct the plan before making anything.",
    )

    refused = results_of("write_plan")[-1]
    assert "Scene 1" in refused and "spoken words" in refused
    assert "Scene 2" in refused and "starting picture" in refused
    job.refresh_from_db()
    assert job.target_seconds == 21
    assert list(job.scenes.values_list("pk", "line", "starts_from")) == original


def test_a_replan_waits_for_the_scene_that_is_already_being_made(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=SHOTS[:2]), target_seconds=13
    )
    fake_model.respond("fact_check", facts_ok(1, 2))
    go = "Go ahead with the second scene first."
    producer.told(
        go,
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {}),
        _start(2, SHOTS[1]["shows"], go),
        "The second scene is being made.",
    )
    assert results_of("start_scene_agent")[-1].startswith("Started scene 2")
    job = Job.objects.get()
    original = list(job.scenes.values_list("pk", flat=True))

    producer.told(
        "Make it shorter and leave out the second scene.",
        ("write_plan", plan(scenes=[{**SHOTS[0], "same_as": 1}], target_seconds=8)),
        "I'll plan it again when that scene is ready.",
    )

    assert "scene 2 is still being made" in results_of("write_plan")[-1]
    job.refresh_from_db()
    assert job.target_seconds == 13
    assert list(job.scenes.values_list("pk", flat=True)) == original


def test_a_saved_replan_leaves_the_producer_waiting_for_the_owner(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=SHOTS[:2]), target_seconds=14
    )
    settings.PRODUCER_MOST_NUDGES = 2

    producer.told(
        "Please shorten it. Let me see the plan before you make it.",
        ("write_plan", plan(scenes=[{**SHOTS[0], "same_as": 1}], target_seconds=8)),
        "The shorter plan is one scene. Shall I make it?",
    )

    assert "go" in results_of("write_plan")[-1]
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()
    assert not producer.steps.held
    producer.told("How long is it?", "About eight seconds. Shall I make it?")
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()

    producer.told(
        "Go ahead.",
        ("create_person", {}),
        "The presenter is ready.",
        "I'll make the clip next.",
    )
    assert SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).count() == 1


def _read_page_for_legacy_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, seconds: int
) -> Job:
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": seconds}),
        "I have the product page.",
    )
    return Job.objects.get()


@pytest.mark.real_ffmpeg
def test_a_replan_keeps_the_original_talking_clip_when_earlier_choices_match(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    job = _read_page_for_legacy_plan(producer, fake_model, product_page_url, seconds=22)
    saved = PLAN["plan"]
    job.status = Job.Status.PLANNED
    job.person_gender = saved["person_gender"]
    job.person_looks = saved["person_looks"]
    job.person_voice = saved["person_voice"]
    job.product_colour = "green"
    job.product_photos = [1, 2]
    job.save()
    for number, shot in enumerate(saved["scenes"], 1):
        job.scenes.create(number=number, kind=shot["kind"], shows=shot["shows"], line=shot["line"])
    older = job.scenes.get(number=1)
    _finished_clip(older, clip(tmp_path, "legacy", seconds=5), 5, last_word=2)
    filmed = older.produced.get(kind=ProducedItem.Kind.CLIP)

    kept = {**MIXED_SCENES[0], "shows": older.shows, "line": older.line, "seconds": 5, "same_as": 1}
    proposed = plan(
        scenes=[kept],
        person={"looks": job.person_looks, "gender": job.person_gender},
        voice=job.person_voice,
        product_option=job.product_option or None,
        target_seconds=8,
    )
    broll = job.scenes.get(number=2)
    uncertain = {
        **MIXED_SCENES[1],
        "line": broll.line,
        "shows": broll.shows,
        "seconds": 6,
        "same_as": 2,
    }
    producer.told(
        "Could we keep the old close-up too?",
        ("write_plan", {**proposed, "scenes": [kept, uncertain], "target_seconds": 18}),
        "The old plan does not say enough about that close-up.",
    )
    assert "does not say enough to confirm these choices" in results_of("write_plan")[-1]
    assert job.scenes.count() == 3

    producer.told(
        "Keep just the opening shot.",
        ("write_plan", proposed),
        "Here is the one-scene plan.",
    )

    assert "Scene 1 kept earlier scene 1" in results_of("write_plan")[-1]
    current = job.scenes.get()
    assert current.pk == older.pk and current.status == Scene.Status.FINISHED
    assert current.produced.get(kind=ProducedItem.Kind.CLIP) == filmed


def test_replanning_a_legacy_real_product_photo_keeps_the_scene(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    source = {**REAL_PHOTO_SCENE, "photo": 1}
    job = _read_page_for_legacy_plan(producer, fake_model, product_page_url, seconds=8)
    job.status = Job.Status.PLANNED
    job.product_colour = "green"
    job.product_photos = [1]
    job.save()
    original = job.scenes.create(
        number=1,
        kind=Scene.Kind.SILENT,
        shows=source["shows"],
        silent={field: source[field] for field in ("start", "photo", "move", "seconds")},
    )
    producer.told(
        "Keep using that same shop photo.",
        (
            "write_plan",
            plan(
                scenes=[
                    {
                        "on_screen": "product",
                        "starts_from": "real_photo",
                        "sound": "music",
                        "seconds": 4,
                        "shows": source["shows"],
                        "saved_person_in_shot": False,
                        "start_photo": 1,
                        "same_as": 1,
                    }
                ],
                person=None,
                voice=None,
                product_option=None,
                product_photos=[1],
            ),
        ),
        "The same shot stays in the plan.",
    )
    assert "Scene 1 kept earlier scene 1" in results_of("write_plan")[-1]
    assert Job.objects.get().scenes.get() == original


def test_the_same_voice_words_can_change_an_off_camera_scene_when_the_gender_changes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan())

    producer.told(
        "Change the presenter, leaving the second shot alone.",
        (
            "write_plan",
            plan(
                scenes=[MIXED_SCENES[0], {**MIXED_SCENES[1], "same_as": 2}],
                person={"looks": "Dark curls and glasses", "gender": "man"},
            ),
        ),
        "The new voice would also change the second shot.",
    )
    answer = results_of("write_plan")[-1]
    assert "Scene 2" in answer and "the ad's voice" in answer
    assert Job.objects.get().person_gender == Job.PersonGender.WOMAN
