"""A drawn scene of a person wearing the product, from the link to the finished ad."""

from pathlib import Path
from typing import Any

import pytest
from pytest_httpserver import HTTPServer

from adforge.file_store import read
from agents import playbooks
from agents.models import ToolCall
from agents.scene_forms import NO_CLIP_SPEECH
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs.models import Job, ProducedItem, Scene

from .conftest import (
    MUG_FRONT,
    MUG_SIDE,
    NO_CHOICES,
    PRODUCT_PAGE,
    READABLE,
    ScriptedProducer,
    facts_ok,
    handoffs,
    loudness,
    paid_for,
    results_of,
)
from .test_assembly import clip
from .test_scene_face_swap import FACE_PASSES
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture
def shop_link(httpserver: HTTPServer) -> str:
    side = httpserver.url_for("/cdn/pendant-side.png")
    html = (
        PRODUCT_PAGE.format(side=side)
        .replace("Stoneware Mug", "Jade pendant")
        .replace("/cdn/mug-front.png", "/cdn/pendant-front.png")
        .replace("Hand-thrown, holds 350 ml, dishwasher safe.", "Jade on a sterling silver chain.")
    )
    httpserver.expect_request("/pendant").respond_with_data(html, content_type="text/html")
    httpserver.expect_request("/cdn/pendant-front.png").respond_with_data(
        MUG_FRONT, content_type="image/png"
    )
    httpserver.expect_request("/cdn/pendant-side.png").respond_with_data(
        MUG_SIDE, content_type="image/png"
    )
    return httpserver.url_for("/pendant")


@pytest.mark.parametrize("saved_person", [False, True], ids=["scene-person", "saved-person"])
def test_a_person_can_wear_the_product_in_a_music_only_scene(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    shop_link: str,
    tmp_path: Path,
    saved_person: bool,
) -> None:
    shows = "A gray-haired shopper fastens the jade pendant and lets it settle against their shirt."
    picture = {
        **PICTURE_FORM,
        "person_and_room": "A gray-haired shopper in a hallway",
        "pose": "The shopper holds both ends of the pendant's chain",
        "picks": [{"item": 1, "take": "Keep the pendant's shape."}],
    }
    form = {
        **FILM["form"],
        "frame_shows": "A shopper holds the jade pendant at their neck",
        "product": "The jade pendant",
        "beats": ["The shopper fastens the clasp", "The pendant settles against their shirt"],
        "lock_line": "The pendant keeps its exact shape and colour",
    }
    scene = {
        "on_screen": "using",
        "starts_from": "drawn",
        "sound": "music",
        "seconds": 6.5,
        "shows": shows,
        "saved_person_in_shot": saved_person,
        "line": None,
        "start_photo": None,
    }
    fake_model.respond("check_page", READABLE)
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", picture)]),
        turn(calls=[("film", {"form": form})]),
    )
    # A provider can return a clip with a sound track even for a silent request.
    fake_model.clips["video-1"] = clip(tmp_path, "provider", seconds=7).read_bytes()
    person: list[tuple[str, dict[str, Any]]] = [("create_person", {})] if saved_person else []
    place: list[tuple[str, dict[str, Any]]] = (
        [] if saved_person else [("set_place", {"scene": 1, "new_place": "A hallway by a window."})]
    )
    producer.told(
        shop_link,
        ("read_page", {"link": shop_link, "target_seconds": None}),
        (
            "write_plan",
            plan(
                scenes=[scene],
                person={"looks": "Gray hair", "gender": "woman"} if saved_person else None,
                voice=None,
                product_option=None,
                product_colour=None,
                product_photos=[1],
            ),
        ),
        ("run_planning_checks", NO_CHOICES),
        *person,
        *place,
        ("create_music", {"mood": "Warm guitar"}),
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Film the planned action.", "quotes": [shop_link]},
        ),
        "I'll film this scene.",
    )
    assert results_of("write_plan") == ["Saved 1 scene with a total scene length of 6.5 seconds."]
    assert results_of("start_scene_agent")[-1].startswith("Started scene 1")
    producer.woken(("assemble_ad", {}), "Here's your ad.")

    (filmed,) = fake_model.broll_clips_asked
    assert filmed["seconds"] == 7
    assert NO_CLIP_SPEECH in filmed["prompt"]
    assert form["after_last_word"] not in filmed["prompt"]
    assert "transcribe_line" not in paid_for()
    assert "check_clip_product" in paid_for()
    assert "check_clip_pass_through" in paid_for()

    job = Job.objects.get()
    finished = job.scenes.get()
    assert finished.status == Scene.Status.FINISHED
    if not saved_person:
        assert finished.place is not None and finished.place.kind == ProducedItem.Kind.SCENE_ROOM
    first_request = next(call for call in fake_model.turns_taken if call.purpose == "scene_agent")
    assert playbooks.read("people") in first_request.instructions
    assert playbooks.read("talking-scene") not in first_request.instructions
    assert shows in str(handoffs("scene_agent")[0]["conversation"])
    portrait = job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).first()
    assert (portrait is not None) == saved_person
    (drawing,) = ModelCall.objects.filter(purpose="draw_scene_picture")
    person_in_room = job.produced.filter(kind=ProducedItem.Kind.PERSON_IN_ROOM).first()
    assert (person_in_room is not None) == saved_person
    if person_in_room is not None:
        assert person_in_room.file in drawing.handoff["pictures"]

    ad = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert [(cut["clip_start"], cut["clip_end"]) for cut in ad.cuts] == [(0.0, 6.5)]
    assert ad.captions == []
    assert ad.seconds == 9.5
    movie = read(ad.file)
    during_scene = (1.0, 6.0)
    during_end_card = (7.0, 8.5)
    assert loudness(movie, "music", between=during_scene) > -40
    assert loudness(movie, "voice", between=during_scene) == pytest.approx(
        loudness(movie, "voice", between=during_end_card), abs=2
    )
    assert (
        loudness(movie, "voice", between=during_scene)
        < loudness(fake_model.clips["video-1"], "voice", between=during_scene) - 20
    )
    producer.told("Show the ad again.", ("assemble_ad", {}), "Here it is again.")
    assert job.produced.get(kind=ProducedItem.Kind.FINISHED_AD) == ad


def test_a_new_voice_refilms_only_the_spoken_scene_and_an_extra_view_keeps_its_own_face(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    shop_link: str,
) -> None:
    line = "I wear this jade pendant with the silver chain on my way to work."
    voice = "An unhurried, bright voice."
    spoken = {**MIXED_SCENES[0], "line": line, "shows": "The presenter holds the pendant."}
    wearing = {
        **MIXED_SCENES[1],
        "on_screen": "using",
        "sound": "music",
        "line": None,
        "seconds": 6.5,
        "shows": "A gray-haired shopper fastens the pendant.",
    }
    fake_model.respond("check_page", READABLE)
    fake_model.respond("fact_check", facts_ok(1, 2))
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    picture = {
        **PICTURE_FORM,
        "picks": [{"item": 1, "take": "Keep the pendant's shape."}],
    }
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", picture)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        turn(calls=[("draw_starting_picture", picture)]),
        turn(calls=[("film", FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
    )
    fake_model.respond("transcribe_line", {"text": line})
    producer.told(
        shop_link,
        ("read_page", {"link": shop_link, "target_seconds": None}),
        (
            "write_plan",
            plan(
                scenes=[spoken, wearing],
                person={"looks": "Brown hair", "gender": "woman"},
                voice="Warm and quiet.",
                product_option=None,
                product_colour=None,
                product_photos=[1, 2],
            ),
        ),
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {}),
        ("create_music", {"mood": "Warm guitar"}),
        (
            "start_scene_agent",
            {"scene": 2, "instruction": "Film the shopper.", "quotes": [shop_link]},
        ),
        "I'll film the shopper first.",
    )
    producer.woken("The shopper's clip is ready.")

    job = Job.objects.get()
    music_scene = job.scenes.get(number=2)
    music_clip = music_scene.produced.get(kind=ProducedItem.Kind.CLIP)
    assert job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).exists()
    extra = job.product.library.get(number=2).file
    (drawing,) = handoffs("draw_scene_picture")
    assert extra in drawing["pictures"]
    assert "swap_face" not in paid_for()

    ask = "Film the first scene now."
    producer.told(
        ask,
        ("start_scene_agent", {"scene": 1, "instruction": "Film the presenter.", "quotes": [ask]}),
        "I'll film the presenter.",
    )
    producer.woken("Both clips are ready.")
    assert job.scenes.filter(status=Scene.Status.FINISHED).count() == 2

    proposal = {"remake": "voice", "voice": voice}
    producer.told(
        "Can the voice sound brighter?", ("remake_person", proposal), "Here is the quote."
    )
    quote = ToolCall.objects.filter(tool="remake_person").latest("pk")
    assert "scene 1" in quote.result
    assert "$" not in quote.result
    confirmation = "Yes, use the brighter voice."
    producer.told(
        confirmation,
        ("remake_person", {**proposal, "cost_quote": quote.pk, "confirmation": confirmation}),
        "I'll refilm the spoken scene.",
    )
    assert job.scenes.get(number=1).status == Scene.Status.PLANNED
    music_scene.refresh_from_db()
    assert music_scene.status == Scene.Status.FINISHED
    assert music_scene.produced.get(kind=ProducedItem.Kind.CLIP) == music_clip
    assert len(fake_model.broll_clips_asked) == 2
