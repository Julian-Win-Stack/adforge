"""Film scenes from the one plan form at the chat and model boundaries."""

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import playbooks
from agents.scene_forms import LIP_SYNC_LINE
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import Said, ToolUse, Turn
from jobs import colours
from jobs.models import Job, ProducedItem, Scene

from .conftest import (
    NO_CHOICES,
    READABLE,
    ScriptedProducer,
    facts_ok,
    handoffs,
    paid_for,
    recorded,
    results_of,
)
from .test_product_shots import SILENT_FILM, SILENT_PICTURE, opened
from .test_scene_agent_changes import change
from .test_scene_face_swap import FACE_PASSES, one_side  # noqa: F401 (a fixture)
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, plan, write_through_chat

pytestmark = pytest.mark.django_db(transaction=True)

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


def test_a_mixed_ad_films_talking_product_voice_over_and_real_photo_scenes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", plan(scenes=MIXED_PLAN)),
        "Here is the plan.",
    )
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told(
        "Go ahead and film.",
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
        turn(calls=[("film", FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        turn(calls=[("use_real_photo", {})]),
        turn(calls=[("film_silent", SILENT_FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
    )
    producer.steps_run("All three scenes are filmed.")

    scenes = list(Job.objects.get().scenes.order_by("number"))
    assert [scene.status for scene in scenes] == [Scene.Status.FINISHED] * 3
    attempts = [each for each in fake_model.turns_taken if each.purpose == "scene_agent"]
    assert len(attempts) == 9
    talking, product, real_photo = attempts[::3]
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

    picture = scenes[2].produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    clip = scenes[2].produced.get(kind=ProducedItem.Kind.CLIP)
    assert clip.sent and clip.sent["starting_picture"]["file"] == picture.file
    assert opened(picture.file).getpixel((540, 960)) == (236, 229, 206)
    assert scenes[2].job.product.photos.get(position=2).has_face
    [swap] = handoffs("swap_face")
    assert swap["pictures"][0] == scenes[0].job.product.photos.get(position=1).file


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
    photo = turn(calls=[("use_real_photo", {})])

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
