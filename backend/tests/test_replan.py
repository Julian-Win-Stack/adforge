"""Replan a filmed ad through the Producer and keep unchanged scene versions."""

import json
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import REPLAN_GO, SystemNote, ToolCall
from agents.replan_go import awaiting_replan_go
from chat import messages
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel, turn
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.picture_rules import PEOPLE_BEFORE_PICTURES
from jobs.plan_form import ShotPermission

from .conftest import (
    NO_CHOICES,
    PLAN,
    READABLE,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    paid_for,
    results_of,
)
from .test_assembly import clip
from .test_edit_plan_form import filming_receipt
from .test_mixed_assembly import _finished_clip
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_people_picture_rules import people_scenes_in
from .test_write_plan import (
    MIXED_SCENES,
    PRODUCT_SHOT,
    free_plan_from,
    free_scene_from,
    plan,
    with_plan_detail,
    write_through_chat,
)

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


def _plan(**changes: Any) -> dict[str, Any]:
    return free_plan_from(plan(**changes))


def _make_shots(
    producer: ScriptedProducer, fake_model: FakeModel, shots: dict[int, dict[str, Any]]
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("transcribe_line", *({"text": shot["line"]} for shot in shots.values()))
    producer.told(
        "Start the planned pictures.",
        [draw(number, description=shot["shows"]) for number, shot in shots.items()],
        "I started the drawings.",
    )
    producer.steps.run_held()
    producer.told(
        "Film the planned scenes.",
        [film(number) for number in shots],
        "I started the filming.",
    )
    producer.steps.run_held()
    producer.told("Keep the clips.", [keep(number) for number in shots], "I kept these takes.")


@pytest.mark.real_ffmpeg
def test_a_shorter_plan_keeps_two_scene_versions_and_films_only_the_new_scene(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_through_chat(
        producer, fake_model, product_page_url, _plan(scenes=SHOTS), target_seconds=24
    )
    go = "Go ahead with the four scenes."
    producer.told(
        go,
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {}),
        ("create_person", {"name": "presenter"}),
        "The portrait and music are ready.",
    )
    _make_shots(producer, fake_model, dict(enumerate(SHOTS, 1)))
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
            _plan(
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
    assert (
        ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP, scene__in=initial[1:3]).count()
        == 2
    )

    go = "Go ahead and make the shorter version."
    producer.told(
        go,
        ("run_planning_checks", NO_CHOICES),
        "The shortened plan is checked.",
    )
    _make_shots(producer, fake_model, {3: edited})
    producer.told(
        "Show the shorter ad.",
        ("set_cut_windows", {"windows": [{"scene": 1, "key_moment_seconds": [0.8, 1.4]}]}),
        ("assemble_ad", {}),
        "Here's the shorter ad.",
    )

    assert results_of("assemble_ad")[-1].startswith("Assembled"), results_of("assemble_ad")[-1]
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
    write_through_chat(producer, fake_model, product_page_url, _plan(scenes=SHOTS[:2]))
    session = Session.objects.get(pk=producer.session_id)
    first = session.jobs.get()
    second = Job.start(session)
    producer.told(
        "Show me a two-scene plan for ad 2.",
        ("write_plan", _plan(ad=2, scenes=SHOTS[:2])),
        "Here's the plan for ad 2.",
    )
    published = {}
    for job in (first, second):
        for scene in job.scenes.all():
            call = ToolCall.objects.create(
                session=session,
                job=job,
                agent="producer",
                tool="film",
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
                sent=filming_receipt(scene),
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
        ("write_plan", _plan(ad=2, scenes=[{**SHOTS[1], "same_as": 2}], target_seconds=8)),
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


def test_a_replan_treats_changed_scenes_as_new_despite_the_same_as_request(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    hands = free_scene_from(MIXED_SCENES[2]) | {"hands": "Both hands wrap around the mug."}
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        _plan(scenes=[*MIXED_SCENES[:2], hands]),
        target_seconds=21,
    )
    job = Job.objects.get()
    original = list(job.scenes.values_list("pk", "line", "starts_from"))

    producer.told(
        "Make it shorter.",
        (
            "write_plan",
            _plan(
                scenes=[
                    {
                        **MIXED_SCENES[0],
                        "same_as": 1,
                        "line": "I take this mug to the open window and watch the quiet street.",
                    },
                    free_scene_from({**MIXED_SCENES[2], "same_as": 3, "start_photo": 1})
                    | PRODUCT_SHOT
                    | {"shows": "Only the mug on the sill.", "hands": ""},
                ],
                target_seconds=16,
            ),
        ),
        "I'll correct the plan before making anything.",
    )

    answer = results_of("write_plan")[-1]
    assert "Scene 1" in answer and "spoken words" in answer
    assert "Scene 2" in answer and "starting picture" in answer
    job.refresh_from_db()
    assert "Saved as a new scene" in answer
    assert PEOPLE_BEFORE_PICTURES not in answer
    assert job.target_seconds == 16
    assert not set(job.scenes.values_list("pk", flat=True)) & {row[0] for row in original}
    assert (
        job.chosen_plan is not None and job.chosen_plan["plan_detail"]["scenes"][1]["hands"] is None
    )
    latest = list(job.scenes.values_list("pk", flat=True))

    producer.told(
        "Keep these two shots as they are.",
        ("write_plan", _plan(scenes=[_kept(1), _kept(2, hands="")])),
        "I kept both shots.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")
    assert list(job.scenes.values_list("pk", flat=True)) == latest


def test_a_replan_waits_for_the_scene_that_is_already_being_made(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, _plan(scenes=SHOTS[:2]), target_seconds=13
    )
    go = "Go ahead with the second scene first."
    producer.told(
        go,
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {"name": "presenter"}),
        draw(2, description=SHOTS[1]["shows"]),
        "The second scene is being made.",
    )
    assert results_of("draw_scene_picture")[-1].startswith("Started scene 2")
    job = Job.objects.get()
    original = list(job.scenes.values_list("pk", flat=True))

    producer.told(
        "Make it shorter and leave out the second scene.",
        ("write_plan", _plan(scenes=[{**SHOTS[0], "same_as": 1}], target_seconds=8)),
        "I'll plan it again when that scene is ready.",
    )

    assert "scene 2 is still being made" in results_of("write_plan")[-1]
    job.refresh_from_db()
    assert job.target_seconds == 13
    assert list(job.scenes.values_list("pk", flat=True)) == original


def test_a_replan_the_owner_asked_for_is_made_in_the_same_turn(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, _plan(scenes=SHOTS[:2]), target_seconds=14
    )
    settings.PRODUCER_MOST_NUDGES = 2

    producer.told(
        "Please make it shorter.",
        ("write_plan", _plan(scenes=[{**SHOTS[0], "same_as": 1}], target_seconds=8)),
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {"name": "presenter"}),
        "The ad is now one scene, about eight seconds. Making it now.",
        "I'll make the clip next.",
    )

    replan = ToolCall.objects.filter(tool="write_plan").last()
    assert replan is not None and replan.asked_about == REPLAN_GO
    assert "wait for the owner's go" not in replan.result
    assert results_of("run_planning_checks") and results_of("create_person")
    job = Job.objects.get()
    assert not awaiting_replan_go(job, job.session)  # type: ignore[arg-type]
    # Stopping before the clip is made is nudged like any unfinished ad.
    assert SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()


def test_a_replan_the_producer_asks_about_waits_until_the_producer_makes_it(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, _plan(scenes=SHOTS[:2]), target_seconds=14
    )
    settings.PRODUCER_MOST_NUDGES = 2

    producer.told(
        "Can you tighten it up?",
        ("write_plan", _plan(scenes=[{**SHOTS[0], "same_as": 1}], target_seconds=8)),
        "Tightening it leaves one scene of about eight seconds. Is one scene what you want?",
    )

    job = Job.objects.get()
    assert awaiting_replan_go(job, job.session)  # type: ignore[arg-type]
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()
    assert not producer.steps.held

    # An owner reply that is no go leaves it waiting: no Nudge pushes paid work on.
    producer.told("Wait, don't make anything yet.", "OK, I'll hold until you say so.")
    assert awaiting_replan_go(job, job.session)  # type: ignore[arg-type]
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()

    producer.told(
        "Yes, one scene.",
        ("create_person", {"name": "presenter"}),
        "The presenter is ready.",
        "I'll make the clip next.",
    )
    assert not awaiting_replan_go(job, job.session)  # type: ignore[arg-type]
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
    proposed = _plan(
        scenes=[kept],
        person={"looks": job.person_looks, "gender": job.person_gender},
        voice=job.person_voice,
        product_option=job.product_option or None,
        target_seconds=8,
    )
    # This presenter was saved before the cast form asked for an age.
    proposed["cast"][0].pop("age", None)
    broll = job.scenes.get(number=2)
    uncertain = {
        **MIXED_SCENES[1],
        "line": broll.line,
        "shows": broll.shows,
        "seconds": 6,
        "photo_this_way": "none",  # The unreadable legacy plan falls back to a new shot.
        "same_as": 2,
    }
    producer.told(
        "Could we keep the old close-up too?",
        (
            "write_plan",
            with_plan_detail(
                proposed
                | {
                    "scenes": [free_scene_from(kept), free_scene_from(uncertain) | PRODUCT_SHOT],
                    "target_seconds": 18,
                }
            ),
        ),
        "The old plan does not say enough about that close-up.",
    )
    assert "does not say enough to confirm these choices" in results_of("write_plan")[-1]
    assert job.scenes.get(number=1).pk == older.pk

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
    shows = "The mug against a clean backdrop."
    job = _read_page_for_legacy_plan(producer, fake_model, product_page_url, seconds=8)
    job.status = Job.Status.PLANNED
    job.product_colour = "green"
    job.product_photos = [1]
    job.save()
    original = job.scenes.create(
        number=1,
        kind=Scene.Kind.SILENT,
        shows=shows,
        silent={"start": "real photo", "photo": 1, "move": "hold", "seconds": 4},
    )
    producer.told(
        "Keep using that same shop photo.",
        (
            "write_plan",
            _plan(
                scenes=[
                    {
                        "on_screen": "product",
                        "starts_from": "real_photo",
                        "sound": "music",
                        "seconds": 4,
                        "shows": shows,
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


def test_changing_the_cast_gender_requires_a_remake_when_a_portrait_exists(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, _plan())
    producer.told("Make the portrait.", ("create_person", {"name": "presenter"}), "It is ready.")

    producer.told(
        "Change the presenter, leaving the second shot alone.",
        (
            "write_plan",
            _plan(
                scenes=[MIXED_SCENES[0], {**MIXED_SCENES[1], "same_as": 2}],
                person={"looks": "Dark curls and glasses", "gender": "man"},
            ),
        ),
        "The new voice needs a cast remake.",
    )
    answer = results_of("write_plan")[-1]
    assert 'Use remake_person to change the saved cast member "presenter".' in answer
    assert Job.objects.get().cast == _plan()["cast"]


def _film_every_scene(job: Job) -> dict[int, tuple[int, int]]:
    """Give each planned scene a kept clip, and return each scene's row and clip."""
    filmed = {}
    session = job.session
    assert session is not None
    for scene in job.scenes.all():
        call = ToolCall.objects.create(
            session=session,
            job=job,
            agent="producer",
            tool="film",
            call_id=f"scene-{scene.number}",
            arguments={"scene": scene.number},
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
            file=f"scene-{scene.number}.mp4",
            sent=filming_receipt(scene),
        )
        scene.status = Scene.Status.FINISHED
        scene.save(update_fields=["status"])
        filmed[scene.number] = (scene.pk, made.pk)
    return filmed


# What the Producer sends to keep a scene: same_as and nothing else filled in.
LEFT_EMPTY: dict[str, Any] = {
    "purpose": None,
    "shows": "",
    "people": [],
    "speaker": None,
    "line": None,
    "seconds": None,
    "start_photo": None,
    "text_only": False,
    "product_motion": None,
    "product_setting": "",
    "distance": None,
    "photo_showing_shot": None,
    "draw_reason": "",
}
NEW_MIDDLE = {
    **MIXED_SCENES[1],
    "shows": "The glaze ripples in close-up as the light moves across it.",
    "purpose": "Show the glaze up close.",
}


def _kept(number: int, **filled: Any) -> dict[str, Any]:
    return LEFT_EMPTY | {"same_as": number} | filled


def _replan(producer: ScriptedProducer, scenes: list[dict[str, Any]], **changes: Any) -> str:
    producer.told(
        "Swap the middle scene for a close-up of the glaze. Leave the others as they are.",
        ("write_plan", _plan(scenes=scenes, target_seconds=21, **changes)),
        "Here is the new plan.",
    )
    replans = ToolCall.objects.filter(tool="write_plan").order_by("pk")[1:]
    assert len(replans) == 1
    return results_of("write_plan")[-1]


@pytest.mark.parametrize("seconds", [None, 6])
def test_a_scene_kept_with_only_same_as_keeps_its_row_clip_and_choices(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, seconds: float | None
) -> None:
    hand_shot = free_scene_from(MIXED_SCENES[2]) | {"hands": "Both hands wrap around the mug."}
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        _plan(scenes=[*MIXED_SCENES[:2], hand_shot]),
        target_seconds=21,
    )
    job = Job.objects.get()
    assert job.chosen_plan is not None
    detail_before = job.chosen_plan["plan_detail"]["scenes"]
    filmed = _film_every_scene(job)
    before = {scene.number: scene for scene in job.scenes.all()}
    job.scenes.filter(number=3).update(
        purpose="",
        owner_shot_quote="Keep the mug still in scene 3.",
        owner_shot_permissions=int(ShotPermission.STILL_MOTION),
    )

    answer = _replan(
        producer,
        [
            _kept(1, seconds=seconds, hands="", words_on_screen=" ", carries=""),
            free_scene_from(NEW_MIDDLE) | {"hands": "A hand turns the mug by its handle."},
            _kept(3, hands="", carries="A different description for the same shot."),
        ],
    )

    assert answer.startswith("Saved 3 scenes"), answer
    assert "Scene 1 kept earlier scene 1 and its versions." in answer
    assert "Scene 3 kept earlier scene 3 and its versions." in answer
    assert "Code changed: Scene 3 had no purpose" in answer
    assert "Scene 2 is new and needs making." in answer
    assert people_scenes_in(answer) == [2]
    current = {scene.number: scene for scene in job.scenes.all()}
    for number in (1, 3):
        assert current[number].pk == filmed[number][0]
        assert list(current[number].produced.values_list("pk", flat=True)) == [filmed[number][1]]
        for field in ("shows", "line", "seconds", "people", "speaker", "product_motion"):
            assert getattr(current[number], field) == getattr(before[number], field), field
        assert current[number].product_motion
    assert current[2].pk not in {pk for pk, _ in filmed.values()}
    assert current[2].shows == NEW_MIDDLE["shows"]
    assert current[3].purpose == before[3].shows
    assert current[3].owner_shot_quote == "Keep the mug still in scene 3."
    assert current[3].owner_shot_permissions == int(ShotPermission.STILL_MOTION)
    job.refresh_from_db()
    assert job.chosen_plan is not None
    detail_after = job.chosen_plan["plan_detail"]["scenes"]
    assert detail_after[0] == detail_before[0]
    assert detail_after[2] == detail_before[2] | {
        "carries": "A different description for the same shot."
    }


@pytest.mark.parametrize("same_as", [1, 99])
def test_a_kept_scene_with_no_earlier_detail_refuses_the_blank_box(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, same_as: int
) -> None:
    write_through_chat(producer, fake_model, product_page_url, _plan(), target_seconds=21)
    job = Job.objects.get()
    before = list(job.scenes.values_list("pk", flat=True))
    if same_as == 1:
        job.chosen_plan = None
        job.save(update_fields=["chosen_plan"])
    chosen = job.chosen_plan

    answer = _replan(producer, [_kept(same_as, hands=" "), NEW_MIDDLE, _kept(3)])

    assert answer.startswith("Refused:") and "Scene 1: the hands box is blank." in answer
    job.refresh_from_db()
    assert job.chosen_plan == chosen
    assert list(job.scenes.values_list("pk", flat=True)) == before


def test_a_removed_scene_cannot_supply_blank_replan_boxes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, _plan(), target_seconds=21)
    producer.told("Remove scene 3.", ("remove_scene", {"scene": 3}), "I removed it.")
    assert "scene 3 removed" in results_of("remove_scene")[-1]
    job = Job.objects.get()
    before = list(job.scenes.values_list("pk", flat=True))
    chosen = job.chosen_plan

    answer = _replan(
        producer,
        [
            _kept(1),
            _kept(2),
            free_scene_from(NEW_MIDDLE)
            | {"same_as": 3, "hands": "", "words_on_screen": "", "carries": ""},
        ],
    )

    assert answer.startswith("Refused:") and "Scene 3: the hands box is blank." in answer
    job.refresh_from_db()
    assert job.chosen_plan == chosen
    assert list(job.scenes.values_list("pk", flat=True)) == before


def test_a_filled_box_that_differs_still_makes_the_kept_scene_new(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, _plan(), target_seconds=21)
    job = Job.objects.get()
    filmed = _film_every_scene(job)

    answer = _replan(
        producer,
        [_kept(1, shows="The presenter pours tea into the mug."), NEW_MIDDLE, _kept(3)],
    )

    assert "It is different from earlier scene 1 in what happens in the shot." in answer
    assert "Saved as a new scene." in answer
    assert "Code changed: Scene 1 had no purpose" in answer
    first = job.scenes.get(number=1)
    assert first.pk != filmed[1][0]
    assert first.purpose == first.shows == "The presenter pours tea into the mug."
    assert job.scenes.get(number=3).pk == filmed[3][0]


def test_a_changed_product_choice_still_unkeeps_scenes_left_empty(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, _plan(), target_seconds=21)
    job = Job.objects.get()
    _film_every_scene(job)

    answer = _replan(producer, [_kept(1), NEW_MIDDLE, _kept(3)], product_photos=[2, 1])

    assert "Scene 1: It is different from earlier scene 1 in the ad's product choices." in answer
    assert "Scene 3: It is different from earlier scene 3 in the ad's product choices." in answer


def test_a_kept_scene_written_out_in_full_is_still_kept(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, _plan(), target_seconds=21)
    job = Job.objects.get()
    filmed = _film_every_scene(job)
    written = free_plan_from(plan())["scenes"]

    answer = _replan(
        producer,
        [written[0] | {"same_as": 1}, NEW_MIDDLE, written[2] | {"same_as": 3}],
    )

    assert answer.startswith("Saved 3 scenes"), answer
    current = list(job.scenes.all())
    assert [current[0].pk, current[2].pk] == [filmed[1][0], filmed[3][0]]


def test_a_changed_kept_scene_does_not_take_the_earlier_owner_shot_permission(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, _plan(), target_seconds=21)
    job = Job.objects.get()
    _film_every_scene(job)
    job.scenes.filter(number=3).update(
        owner_shot_quote="Keep the mug still in scene 3.",
        owner_shot_permissions=int(ShotPermission.STILL_MOTION),
    )

    answer = _replan(
        producer,
        [
            _kept(1),
            NEW_MIDDLE,
            _kept(3, shows="Hands lift the mug toward the window.", purpose="Show it in use."),
        ],
    )

    assert "Scene 3: It is different from earlier scene 3" in answer, answer
    assert "Saved as a new scene." in answer
    assert job.scenes.get(number=3).owner_shot_permissions == 0


def test_same_as_without_a_scene_to_keep_asks_for_what_a_new_scene_needs(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, _plan(), target_seconds=21)
    job = Job.objects.get()
    before = list(job.scenes.values_list("pk", flat=True))

    answer = _replan(producer, [_kept(1), NEW_MIDDLE, _kept(7, purpose="Close on the mug.")])

    assert "Scene 3: earlier scene 7 can't be kept as it was" in answer
    assert "give its seconds" in answer and "choose product_motion" not in answer
    assert list(job.scenes.values_list("pk", flat=True)) == before


def test_a_kept_scene_given_fewer_seconds_points_to_the_cut_window(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, _plan(), target_seconds=21)
    job = Job.objects.get()
    _film_every_scene(job)
    planned = job.scenes.get(number=3).seconds
    assert planned is not None
    shorter = planned - 1

    answer = _replan(producer, [_kept(1), NEW_MIDDLE, _kept(3, seconds=shorter)])

    assert "It is different from earlier scene 3 in the scene length." in answer
    assert "set_cut_windows" in answer
