"""A drawn scene of a person wearing the product, from the link to the finished ad."""

from pathlib import Path
from typing import Any

import pytest
from pytest_httpserver import HTTPServer

from adforge.file_store import read
from agents import playbooks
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
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES
from .test_write_plan import plan

pytestmark = pytest.mark.django_db(transaction=True)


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
    assert "<d>" not in filmed["prompt"] and "After the last word" not in filmed["prompt"]
    assert "transcribe_line" not in paid_for()
    assert "check_clip_product" in paid_for()
    assert "check_clip_pass_through" in paid_for()

    job = Job.objects.get()
    assert job.scenes.get().status == Scene.Status.FINISHED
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
