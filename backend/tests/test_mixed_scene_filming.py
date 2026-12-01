"""Film scenes from the one plan form at the chat and model boundaries."""

import pytest

from agents import playbooks
from gateway.fake import FakeModel, turn
from gateway.types import Said, ToolUse
from jobs.models import Job, ProducedItem, Scene

from .conftest import NO_CHOICES, ScriptedProducer, facts_ok, handoffs, results_of
from .test_product_shots import SILENT_FILM, opened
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


def test_a_mixed_ad_films_talking_product_voice_over_and_real_photo_scenes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=MIXED_PLAN))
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

    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("use_real_photo", {})]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.steps_run("All three scenes are filmed.")

    scenes = list(Job.objects.get().scenes.order_by("number"))
    assert [scene.status for scene in scenes] == [Scene.Status.FINISHED] * 3
    attempts = [each for each in fake_model.turns_taken if each.purpose == "scene_agent"]
    talking, product, real_photo = attempts[::2]
    assert {"draw_starting_picture", "film"} <= {tool.name for tool in talking.tools}
    assert {"draw_starting_picture", "film"} <= {tool.name for tool in product.tools}
    assert {"use_real_photo", "film_silent"} <= {tool.name for tool in real_photo.tools}
    assert "film_silent" not in {tool.name for tool in talking.tools}
    assert "film" not in {tool.name for tool in real_photo.tools}
    assert "draw_silent_picture" not in {tool.name for tool in real_photo.tools}
    assert playbooks.read("talking-scene") in talking.instructions
    assert playbooks.read("people") in talking.instructions
    assert playbooks.read("product-shot") in product.instructions
    assert playbooks.read("talking-scene") not in product.instructions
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
    assert scenes[2].job.photos.get(position=2).has_face
    [swap] = handoffs("swap_face")
    assert swap["pictures"][0] == scenes[0].job.photos.get(position=1).file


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
    assert job.photos.get(position=1).has_face
    clip = job.produced.get(kind=ProducedItem.Kind.CLIP)
    [first, _] = [each for each in fake_model.turns_taken if each.purpose == "scene_agent"]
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
        assert swap["pictures"] == [job.photos.get(position=1).file, portrait.file]
        assert drawing["pictures"][0] != swap["pictures"][0]
    else:
        assert shared == []
        assert not job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).exists()
        assert handoffs("swap_face") == []
        assert drawing["pictures"][0] == job.photos.get(position=1).file
