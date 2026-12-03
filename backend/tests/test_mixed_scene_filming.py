"""Film scenes from the one plan form at the chat and model boundaries."""

from collections.abc import Callable

import pytest
from django.db.models.signals import post_save
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import playbooks, tasks
from agents.models import ToolCall
from agents.scene_forms import LIP_SYNC_LINE
from gateway.fake import FakeModel, meanwhile, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, Said, ToolUse, Turn
from jobs import colours, work
from jobs.models import AgentFix, Job, OwnerQuestion, ProducedItem, Scene

from .conftest import (
    LABELLED,
    NO_CHOICES,
    READABLE,
    ScriptedProducer,
    facts_ok,
    handoffs,
    paid_for,
    recorded,
    results_of,
)
from .test_owner_answer import WORDS, send_photo
from .test_producer_restarts import WorkerStopped, the_worker_stops
from .test_product_shots import SILENT_FILM, SILENT_PICTURE, opened
from .test_scene_agent_changes import change
from .test_scene_end_pictures import END_PICTURE
from .test_scene_face_swap import FACE_PASSES, one_side  # noqa: F401 (a fixture)
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

MIXED_PLAN = [
    {
        **MIXED_SCENES[0],
        "line": "Every morning I reach for this mug before I even open my curtains.",
    },
    {
        **MIXED_SCENES[1],
        "line": "Look how the morning light moves across the glaze as steam curls up.",
    },
    MIXED_SCENES[2],
]


def test_repeated_scene_library_reads_stop_at_the_work_limit(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=MIXED_PLAN))
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    producer.told(
        "Go ahead and film scene 2.",
        ("run_planning_checks", NO_CHOICES),
        (
            "start_scene_agent",
            {"scene": 2, "instruction": "Film scene 2.", "quotes": ["film scene 2"]},
        ),
        "I'll make scene 2.",
    )
    settings.MAX_TOOL_CALLS_PER_MESSAGE = 2

    def read_again(_request: object) -> Turn:
        if len(results_of("look_at_library")) == 2:
            return turn(calls=[("give_up", {"reason": "Asked to look a third time."})])
        return turn(calls=[("look_at_library", {"item": 1, "video": None, "moment": None})])

    fake_model.answer_unscripted("scene_agent", read_again)
    producer.steps_run("Scene 2 is still planned.")

    assert paid_for().count("scene_agent") == 2
    assert len(results_of("look_at_library")) == 2
    assert Scene.objects.get(number=2).status == Scene.Status.PLANNED
    assert any(
        "Scene 2 couldn't be filmed" in text for _, text in recorded(api, producer.session_id)
    )


LOOK = ("look_at_library", {"item": 1, "video": None, "moment": None})


@pytest.mark.parametrize("legacy_checkpoint", [False, True], ids=["run-key", "old-shared-key"])
def test_the_last_paid_scene_turn_survives_a_stop_before_its_tool_checkpoint(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    legacy_checkpoint: bool,
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=MIXED_PLAN))
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    producer.told(
        "Go ahead and film scene 2.",
        ("run_planning_checks", NO_CHOICES),
        ("start_scene_agent", {"scene": 2, "instruction": "Film scene 2.", "quotes": ["Go ahead"]}),
        "I'll make scene 2.",
    )
    settings.MAX_TOOL_CALLS_PER_MESSAGE = 1
    fake_model.respond("scene_agent", turn(calls=[LOOK]))
    after_answer = the_worker_stops(
        post_save,
        ModelCall,
        when=lambda call: (
            call.purpose == "scene_agent" and call.outcome == ModelCall.Outcome.SUCCEEDED
        ),
        after_commit=True,
    )
    with after_answer, pytest.raises(WorkerStopped):
        producer.steps.run_held()

    assert paid_for().count("scene_agent") == 1
    assert not ToolCall.objects.filter(tool=LOOK[0]).exists()
    (model_answer,) = ModelCall.objects.filter(purpose="scene_agent")
    assert model_answer.output is not None
    request_id = model_answer.output["calls"][0]["call_id"]
    if legacy_checkpoint:
        checkpoint = model_answer.tool_call
        assert checkpoint is not None
        checkpoint.call_id = f"scene_agent-{checkpoint.agent_fix_id}-turns"
        checkpoint.scene_run = None
        checkpoint.save(update_fields=["call_id", "scene_run"])
    tasks.carry_on_after_the_worker_starts()
    producer.steps_run("Scene 2 is still planned.")

    assert paid_for().count("scene_agent") == 1
    assert ToolCall.objects.get(tool=LOOK[0]).call_id == request_id
    assert len(results_of(LOOK[0])) == 1
    assert Scene.objects.get(number=2).status == Scene.Status.PLANNED


def test_an_owner_photo_answer_opens_a_fresh_scene_turn_allowance(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    say: Callable[..., None],
) -> None:
    message_limit = settings.MAX_TOOL_CALLS_PER_MESSAGE
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=MIXED_PLAN))
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    producer.told(
        "Go ahead and film scene 2.",
        ("run_planning_checks", NO_CHOICES),
        ("start_scene_agent", {"scene": 2, "instruction": "Film scene 2.", "quotes": ["Go ahead"]}),
        "I'll make scene 2.",
    )
    settings.MAX_TOOL_CALLS_PER_MESSAGE = 1
    fake_model.answer_unscripted("scene_agent", lambda _: turn(calls=[LOOK]))
    producer.steps_run("The scene needs another view.")
    assert paid_for().count("scene_agent") == 1

    fixing = AgentFix.objects.get(step__scene__number=2)
    # An unanswered photo question from a saved conversation is still accepted by PassNote.
    request = ToolCall.objects.create(
        session_id=producer.session_id,
        job=fixing.step.scene.job,
        agent="scene_agent",
        agent_fix=fixing,
        tool="ask_owner",
        call_id="previous-ask-for-photo",
        arguments={},
        finished_at=timezone.now(),
    )
    question = OwnerQuestion.objects.create(
        scene=fixing.step.scene,
        agent_fix=fixing,
        tool_call=request,
        question="Could you send a view of the lid?",
        wants=OwnerQuestion.Wants.PHOTO,
    )
    # The Producer also uses its own message budget. Set the scene test limit after its turns.
    settings.MAX_TOOL_CALLS_PER_MESSAGE = message_limit
    send_photo(fake_model, say)
    settings.MAX_TOOL_CALLS_PER_MESSAGE = 1
    producer.steps_run("The scene has your photo.")

    question.refresh_from_db()
    assert question.answered_at is not None
    first, second = fixing.scene_runs.order_by("number")
    assert first.asked_filing_id is None and second.asked_filing_id is None
    assert paid_for().count("scene_agent") == 2
    assert len(results_of(LOOK[0])) == 2
    assert WORDS in str(handoffs("scene_agent")[-1])


def test_a_checked_music_only_scene_can_be_filmed_without_a_product_colour(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    scene = {
        **MIXED_PLAN[2],
        "on_screen": "product",
        "starts_from": "drawn",
        "start_photo": None,
    }
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[scene], person=None, voice=None, product_colour=None),
    )
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.told(
        "Go ahead and film.",
        ("run_planning_checks", NO_CHOICES),
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Film the mug.", "quotes": ["Go ahead"]},
        ),
    )
    producer.steps_run()
    job = Job.objects.get()
    assert not job.product_colour
    clip = job.produced.get(kind=ProducedItem.Kind.CLIP)
    assert clip.sent is not None and clip.sent["colour"] == colours.NONE


def test_imagined_shots_with_a_hand_and_a_faceless_person_film_without_a_presenter(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    hand = "A hand slides the mug into the light beside a table setting."
    person = "A person lifts the mug to the window light, framed from the shoulders down."
    scenes = [
        {
            "shows": shows,
            "on_screen": on_screen,
            "sound": "music",
            "seconds": 3,
            "line": None,
            "saved_person_in_shot": False,
            "photo_check": "none shows it",
            "starts_from": "drawn",
            "start_photo": None,
        }
        for shows, on_screen in [(hand, "product"), (person, "using")]
    ]
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=scenes, person=None, voice=None)
    )

    write_tools = [
        tool
        for request in fake_model.turns_taken
        for tool in request.tools
        if tool.name == "write_plan"
    ]
    schema = write_tools[0].arguments.model_json_schema()
    fields = schema["$defs"]["ReplannedScene"]["properties"]
    assert list(fields) == [*scenes[0], "same_as"]
    assert results_of("write_plan") == ["Saved 2 scenes with a total scene length of 6 seconds."]
    saved = ToolCall.objects.get(tool="write_plan")
    assert saved.arguments["scenes"] == scenes
    assert "photo_check" not in handoffs("produce")[-1]["snapshot"]
    owner_scenes = api.get(f"/api/sessions/{producer.session_id}/scenes/")
    assert owner_scenes.status_code == 200
    assert "photo_check" not in owner_scenes.content.decode()

    fake_model.respond("fact_check", facts_ok(1, 2))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    keep = turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})])
    fake_model.respond(
        "scene_agent",
        turn(
            calls=[
                (
                    "draw_silent_picture",
                    {**SILENT_PICTURE, "form": {**SILENT_PICTURE["form"], "anything_else": hand}},
                )
            ]
        ),
        turn(
            calls=[
                (
                    "film_silent",
                    {
                        **SILENT_FILM,
                        "move": "action",
                        "form": {**SILENT_FILM["form"], "frame_shows": hand},
                    },
                )
            ]
        ),
        keep,
        turn(calls=[("draw_starting_picture", {**PICTURE_FORM, "pose": person})]),
        turn(calls=[("film", {"form": {**FILM["form"], "frame_shows": person}})]),
        keep,
    )
    producer.told(
        "Go ahead and film.",
        ("run_planning_checks", NO_CHOICES),
        *[
            (
                "start_scene_agent",
                {"scene": number, "instruction": shows, "quotes": ["Go ahead"]},
            )
            for number, shows in enumerate((hand, person), 1)
        ],
        "Both scenes are on their way.",
    )
    producer.steps_run("Both scenes are filmed.")

    job = Job.objects.get()
    assert list(job.scenes.values_list("status", flat=True)) == [Scene.Status.FINISHED] * 2
    assert not job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).exists()
    clips = list(job.produced.filter(kind=ProducedItem.Kind.CLIP).order_by("scene__number"))
    assert len(clips) == 2
    for clip, shows in zip(clips, (hand, person), strict=True):
        assert clip.sent and shows in clip.sent["prompt"] and not clip.sent.get("end_picture")
        assert clip.ruling and clip.ruling["verdict"] == "pass"


@pytest.mark.parametrize("case", ["redraw", "edit", "fallback", "resume_tool", "resume_refusal"])
def test_a_shop_model_redraw_keeps_its_setting_or_films_a_faceless_alternate(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    shows = "The shop's model from library photo 1 lifts the mug at the window."
    alternate = "A hand lifts the same mug in the window light, with the face out of frame."
    shop_model = case in ("redraw", "edit")
    if shop_model:

        def room_unavailable(*_: object) -> None:
            raise work.PlaceNotDrawn(ProducedItem.Kind.ROOM_ALONE)

        monkeypatch.setattr(work, "person_and_room", room_unavailable)
    scene = {
        **MIXED_PLAN[2],
        "shows": shows,
        "starts_from": "drawn",
        "start_photo": None,
    }
    fake_model.answer_unscripted(
        "label_photo",
        lambda request: (
            {**LABELLED, "alone": "no", "label": "The shop model with the mug."}
            if request.handoff.model_dump()["photo"].endswith("/mug-front.png")
            else LABELLED
        ),
    )
    fake_model.respond(
        "pick_side_photos",
        {
            "sides": [
                {"side": "front", "ranked": [{"photo": 2, "shows": "the mug alone"}]},
                {"side": "back", "ranked": [{"photo": 1, "shows": "the mug held by the model"}]},
            ],
            "boxes": [
                {"photo": 1, "box": {"left": 0.05, "top": 0.1, "right": 0.95, "bottom": 0.9}}
            ],
            "left_out": [],
        },
    )
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=[scene], person=None, voice=None)
    )
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    if not shop_model:
        fake_model.respond("draw_scene_picture", BlockedBySafetyFilter("content_policy_violation"))
    fake_model.respond(
        "scene_agent",
        turn(
            calls=[
                (
                    "draw_starting_picture",
                    {
                        **PICTURE_FORM,
                        "person_and_room": shows,
                        "picks": [
                            {
                                "item": 1,
                                "take": "Keep the person, clothes, setting and mug.",
                                "whole_shop_model": True,
                            }
                        ],
                    },
                )
            ]
        ),
    )
    if not shop_model:
        fake_model.respond(
            "scene_agent",
            turn(
                calls=[
                    (
                        "draw_starting_picture",
                        {
                            **PICTURE_FORM,
                            "person_and_room": alternate,
                            "picks": [{"item": 2, "take": "Copy the mug's glaze and shape."}],
                        },
                    )
                ]
            ),
        )
    if case == "edit":
        fake_model.respond(
            "scene_agent",
            turn(
                calls=[
                    (
                        "edit_starting_picture",
                        {
                            "keep": ["the setting"],
                            "change": "Frame the hand more closely.",
                            "anything_else": "not needed here",
                            "picks": [],
                        },
                    )
                ]
            ),
        )
    frame = shows if shop_model else alternate
    resumed = case.startswith("resume_")
    fake_model.respond(
        "scene_agent",
        turn(calls=[("film", {"form": {**FILM["form"], "frame_shows": frame}})]),
        turn("The scene is filmed.")
        if resumed
        else turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
    )
    producer.told(
        "Go ahead and film.",
        ("run_planning_checks", NO_CHOICES),
        ("start_scene_agent", {"scene": 1, "instruction": shows, "quotes": ["Go ahead"]}),
        "The scene is on its way.",
    )
    if case == "resume_tool":
        after_refusal = the_worker_stops(
            post_save,
            ToolCall,
            when=lambda call: call.tool == "draw_starting_picture" and call.finished_at is not None,
            after_commit=True,
        )
        with after_refusal, pytest.raises(WorkerStopped):
            producer.steps.run_held()
        tasks.carry_on_after_the_worker_starts()
    if case == "resume_refusal":
        after_model_refusal = the_worker_stops(
            post_save,
            ModelCall,
            when=lambda call: (
                call.purpose == "draw_scene_picture" and call.outcome == ModelCall.Outcome.FAILED
            ),
            after_commit=True,
        )
        with after_model_refusal, pytest.raises(WorkerStopped):
            producer.steps.run_held()
        tasks.carry_on_after_the_worker_starts()
    producer.steps_run("The scene is filmed.")

    filmed = Scene.objects.get()
    photo = filmed.job.product.photos.get(position=1).file
    first, *remaining = handoffs("draw_scene_picture")
    assert first["pictures"][0] == photo
    assert "Keep the person, clothes, setting and mug" in first["prompt"]
    assert filmed.status == Scene.Status.FINISHED
    clip = filmed.produced.get(kind=ProducedItem.Kind.CLIP)
    assert clip.sent and frame in clip.sent["prompt"] and not clip.sent.get("end_picture")
    assert not filmed.job.produced.filter(kind=ProducedItem.Kind.ROOM_ALONE).exists()
    if case == "edit":
        (second,) = remaining
        assert clip.picture is not None and clip.picture.sent is not None
        assert clip.picture.sent["edited_from"] is not None
        assert second["pictures"][0] != photo
    if not shop_model:
        (second,) = remaining
        assert photo not in second["pictures"] and alternate in second["prompt"]
        refused, _ = results_of("draw_starting_picture")
        assert "Draw the same shot with a hand or a faceless person" in refused
        assert clip.picture is not None and clip.picture.sent is not None
        assert [entry["library_number"] for entry in clip.picture.sent["photos"]] == [2]
        assert "uses a drawn substitute for the shop model" in str(handoffs("produce")[-1])
        if resumed:
            assert not ToolCall.objects.filter(tool="keep_clip").exists()


AD_LOOK = "Soft side light, muted colours and a steady handheld camera."


@pytest.mark.parametrize("look", [None, AD_LOOK], ids=["without-look", "with-look"])
def test_a_mixed_ad_films_talking_product_voice_over_and_real_photo_scenes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, look: str | None
) -> None:
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", plan(scenes=MIXED_PLAN, **({"look": look} if look is not None else {}))),
        "Here is the plan.",
    )
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told(
        "Go ahead and film.",
        ("read_ad", {"scene": None}),
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {}),
        *[
            (
                "start_scene_agent",
                {"scene": number, "instruction": "Film the plan.", "quotes": ["Go ahead"]},
            )
            for number in (1, 2, 3)
        ],
        "The scenes are on their way.",
    )
    assert len(results_of("start_scene_agent")) == 3
    started = results_of("start_scene_agent")
    assert all(answer.startswith("Started") for answer in started), started
    assert "on screen: talking" in handoffs("produce")[-1]["snapshot"]
    assert "sound: voice over" in handoffs("produce")[-1]["snapshot"]
    assert "starts from: real photo" in handoffs("produce")[-1]["snapshot"]
    assert "sound: music" in results_of("run_planning_checks")[0]

    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(
            calls=[
                (
                    "edit_starting_picture",
                    {
                        "keep": ["The product and person"],
                        "change": "Straighten the cloth on the tabletop",
                        "anything_else": "not needed here",
                        "picks": PICTURE_FORM["picks"],
                    },
                ),
                ("make_end_picture", END_PICTURE),
            ]
        ),
        turn(calls=[("film", FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        turn(calls=[("use_real_photo", {"method": "crop"})]),
        turn(calls=[("film_silent", SILENT_FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
    )
    producer.steps_run("All three scenes are filmed.")

    scenes = list(Job.objects.get().scenes.order_by("number"))
    assert [scene.status for scene in scenes] == [Scene.Status.FINISHED] * 3
    attempts = [each for each in fake_model.turns_taken if each.purpose == "scene_agent"]
    assert len(attempts) == 10
    talking, product, real_photo = attempts[0], attempts[4], attempts[7]
    assert {"draw_starting_picture", "film"} <= {tool.name for tool in talking.tools}
    assert {"draw_silent_picture", "film_silent"} <= {tool.name for tool in product.tools}
    assert {"use_real_photo", "film_silent"} <= {tool.name for tool in real_photo.tools}
    assert "film_silent" not in {tool.name for tool in talking.tools}
    assert "film" not in {tool.name for tool in real_photo.tools}
    assert "draw_silent_picture" not in {tool.name for tool in real_photo.tools}
    assert playbooks.read("talking-scene") in talking.instructions
    assert playbooks.read("people") in talking.instructions
    assert playbooks.read("product-shot") in product.instructions
    assert playbooks.read("talking-scene") not in product.instructions
    assert LIP_SYNC_LINE not in product.instructions
    assert playbooks.read("people") in real_photo.instructions
    assert playbooks.read("product-shot") not in real_photo.instructions
    for scene, request in zip(MIXED_PLAN, (talking, product, real_photo), strict=True):
        assert playbooks.read("checking") in request.instructions
        intro = request.handoff.conversation[0]
        assert isinstance(intro, Said) and str(scene["shows"]) in intro.text
        assert any(
            isinstance(event, Said) and "Film the plan." in event.text and AD_LOOK in event.text
            for event in request.handoff.conversation
        ) == (look is not None)

    assert (AD_LOOK in results_of("read_ad")[0]) == (look is not None)
    job = Job.objects.get()
    for purpose, kind in (
        ("make_before_picture", ProducedItem.Kind.BEFORE_PICTURE),
        ("make_person_in_room", ProducedItem.Kind.PERSON_IN_ROOM),
        ("make_room_alone", ProducedItem.Kind.ROOM_ALONE),
    ):
        (handoff,) = handoffs(purpose)
        base = job.produced.get(kind=kind).text
        assert handoff["prompt"] == (f"{base}\n\n{look}" if look else base)
    drawn = handoffs("draw_scene_picture")
    ending = handoffs("make_end_picture")
    filmed = handoffs("make_broll_clip")
    assert len(drawn) == 3 and len(ending) == 1 and len(filmed) == 3
    assert all(
        str(request["prompt"]).endswith(AD_LOOK) == (look is not None)
        for request in drawn + ending + filmed
    )

    picture = scenes[2].produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    clip = scenes[2].produced.get(kind=ProducedItem.Kind.CLIP)
    assert clip.sent and clip.sent["starting_picture"]["file"] == picture.file
    assert opened(picture.file).getpixel((540, 960)) == (236, 229, 206)
    assert scenes[2].job.product.photos.get(position=2).has_face
    [swap] = handoffs("swap_face")
    assert swap["pictures"][0] == scenes[0].job.product.photos.get(position=1).file

    if look is not None:
        changed_look = "Clear daylight, neutral colours and a locked camera."
        original_clips = [s.produced.get(kind=ProducedItem.Kind.CLIP).pk for s in scenes]
        producer.told(
            "Keep the footage and change the look for anything we make next.",
            (
                "write_plan",
                plan(
                    scenes=[
                        {**scene, "same_as": number} for number, scene in enumerate(MIXED_PLAN, 1)
                    ],
                    look=changed_look,
                ),
            ),
            ("read_ad", {"scene": None}),
            "That look is saved for the next shots.",
        )
        assert changed_look in results_of("read_ad")[-1]
        assert (
            list(
                ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP)
                .order_by("scene__number")
                .values_list("pk", flat=True)
            )
            == original_clips
        )

        fake_model.respond(
            "scene_agent",
            turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
            turn(calls=[("film", FILM)]),
            turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        )
        producer.told(
            "Go ahead and redraw the first scene in a new setting.",
            ("set_place", {"scene": 1, "new_place": "A kitchen with a table by the window."}),
            ("set_place", {"scene": 2, "new_place": "A counter beside a window."}),
            ("set_place", {"scene": 2, "edit": "Remove the folded cloth."}),
            (
                "pass_note",
                {
                    "scenes": [
                        {"scene": 1, "instruction": "Use the new place.", "quotes": ["Go ahead"]}
                    ]
                },
            ),
            "I'll redraw the first scene.",
        )
        producer.steps_run("The first scene uses the new place.")

        for purpose in (
            "make_scene_person_in_room",
            "make_scene_room",
            "draw_scene_room",
            "edit_scene_place",
        ):
            (handoff,) = handoffs(purpose)
            assert str(handoff["prompt"]).endswith(changed_look)
        for purpose in ("draw_scene_picture", "make_broll_clip"):
            *_, handoff = handoffs(purpose)
            assert str(handoff["prompt"]).endswith(changed_look)


@pytest.mark.parametrize("saved_person", [False, True], ids=["people-from-plan", "saved-person"])
def test_a_drawn_scene_only_uses_a_saved_person_when_that_scene_names_them(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    saved_person: bool,
) -> None:
    action = (
        "The saved person pours a cup of tea beside another person."
        if saved_person
        else "A daughter steadies the mug while her mother pours the tea."
    )
    scene = {
        **MIXED_PLAN[1],
        "on_screen": "using",
        "saved_person_in_shot": saved_person,
        "shows": action,
    }
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[scene], **({} if saved_person else {"person": None})),
    )
    fake_model.respond("fact_check", facts_ok(1))
    draw = {**PICTURE_FORM, "person_and_room": action, "pose": action}
    film = {"form": {**FILM["form"], "frame_shows": action}}
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", draw)]),
        turn(calls=[("film", film)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
    )
    producer.told(
        "Go ahead and film.",
        ("run_planning_checks", NO_CHOICES),
        *([("create_person", {})] if saved_person else []),
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Film the plan.", "quotes": ["Go ahead"]},
        ),
        "The scene is on its way.",
    )
    assert results_of("start_scene_agent")[0].startswith("Started")
    producer.steps_run("The scene is filmed.")

    job = Job.objects.get()
    assert job.product.photos.get(position=1).has_face
    clip = job.produced.get(kind=ProducedItem.Kind.CLIP)
    [first, _, _] = [each for each in fake_model.turns_taken if each.purpose == "scene_agent"]
    intro = first.handoff.conversation[0]
    assert isinstance(intro, Said) and action in intro.text
    assert playbooks.read("people") in first.instructions
    assert playbooks.read("talking-scene") not in first.instructions
    [drawing] = handoffs("draw_scene_picture")
    assert action in drawing["prompt"]
    assert clip.sent and action in clip.sent["prompt"]
    shared = [
        item
        for item in first.handoff.conversation
        if isinstance(item, ToolUse) and item.tool == "shared_picture"
    ]
    if saved_person:
        portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
        assert [pic.key for item in shared for pic in item.pictures] == [portrait.file]
        [swap] = handoffs("swap_face")
        assert swap["pictures"] == [job.product.photos.get(position=1).file, portrait.file]
        assert drawing["pictures"][0] != swap["pictures"][0]
    else:
        assert shared == []
        assert not job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).exists()
        assert handoffs("swap_face") == []
        assert drawing["pictures"][0] == job.product.photos.get(position=1).file


def test_a_scene_agent_cannot_switch_a_plan_form_scene_off_its_approved_path(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=[MIXED_PLAN[1], MIXED_PLAN[0]])
    )
    fake_model.respond("fact_check", facts_ok(1, 2))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(
            calls=[
                change(
                    kind="broll",
                    kind_why="The hands are the focus of the shot.",
                    line="In the morning I set this mug by the warm light from my window.",
                )
            ]
        ),
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
    )
    producer.told(
        "Go ahead and film.",
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {}),
        (
            "start_scene_agent",
            {"scene": 2, "instruction": "Film the plan.", "quotes": ["Go ahead"]},
        ),
        "The scene is on its way.",
    )
    producer.steps_run("The scene is filmed.")

    (refused,) = results_of("change_scene")
    assert refused.startswith("Refused:") and "Producer" in refused
    scene = Scene.objects.get(number=2)
    assert scene.kind == Scene.Kind.TALKING
    assert scene.on_screen == "talking" and scene.sound == "speaking"
    assert scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert len(handoffs("fact_check")) == 1


@pytest.mark.parametrize("problem", ["no face", "failed swap", "missing portrait", None])
def test_filming_a_real_photo_with_the_saved_person_requires_a_successful_swap(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    problem: str | None,
) -> None:
    scene = {**MIXED_PLAN[2], "saved_person_in_shot": True}
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": problem != "no face"})
    fake_model.answer_unscripted(
        "check_face_swap",
        lambda _: (
            {"features": "The face remains.", "verdict": "fail", "problem": "Same eyes."}
            if problem == "failed swap"
            else FACE_PASSES
        ),
    )
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[scene], voice=None))
    fake_model.respond("fact_check", facts_ok(1))
    photo = turn(calls=[("use_real_photo", {"method": "crop"})])

    def lose_the_portrait() -> None:
        Job.objects.get().produced.filter(kind=ProducedItem.Kind.PORTRAIT).delete()

    fake_model.respond(
        "scene_agent",
        meanwhile(lose_the_portrait, photo) if problem == "missing portrait" else photo,
        turn(calls=[("film_silent", SILENT_FILM)]),
        *([turn(calls=[("give_up", {"reason": problem})])] if problem else []),
    )
    producer.told(
        "Go ahead and film.",
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {}),
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Film the plan.", "quotes": ["Go ahead"]},
        ),
        "The scene is on its way.",
    )
    producer.steps_run("The scene ended.")

    scene_row = Scene.objects.get()
    assert scene_row.starts_from == "real_photo"
    assert scene_row.silent and scene_row.silent["start"] == "real photo"
    if problem:
        assert results_of("use_real_photo")[0].startswith("Refused:")
        assert not scene_row.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
        assert not {"extend_real_photo", "make_broll_clip"}.intersection(paid_for())
        assert any(
            "couldn't show the saved person" in text
            for _, text in recorded(api, producer.session_id)
        )
    else:
        assert scene_row.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
        assert paid_for().count("swap_face") == 1


def test_a_drawn_product_scene_can_film_without_a_planned_photo_or_move(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    scene = {
        **MIXED_PLAN[2],
        "on_screen": "product",
        "starts_from": "drawn",
        "start_photo": None,
        "shows": "Steam rises from the mug while the glaze catches the light.",
    }
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    write_through_chat(
        producer, fake_model, product_page_url, plan(scenes=[scene], person=None, voice=None)
    )
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.told(
        "Go ahead and film.",
        ("run_planning_checks", NO_CHOICES),
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Film the plan.", "quotes": ["Go ahead"]},
        ),
        "The scene is on its way.",
    )
    producer.steps_run("The scene is filmed.")
    first = next(request for request in fake_model.turns_taken if request.purpose == "scene_agent")
    assert (
        "draw_silent_picture" in first.handoff.tools and "use_real_photo" not in first.handoff.tools
    )
    assert "use_real_photo" not in first.instructions
    assert playbooks.read("product-shot") in first.instructions
    assert Scene.objects.get().produced.filter(kind=ProducedItem.Kind.CLIP).exists()
