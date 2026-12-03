"""A drawn scene of a person wearing the product, from the link to the finished ad."""

from pathlib import Path

import pytest
from pytest_httpserver import HTTPServer

from adforge.file_store import read
from agents.models import ToolCall
from agents.scene_prompts import NO_SILENT_VOCALS
from gateway.fake import FakeModel
from jobs.models import Job, ProducedItem, Scene

from .conftest import (
    MUG_FRONT,
    MUG_SIDE,
    NO_CHOICES,
    PRODUCT_PAGE,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    facts_ok,
    handoffs,
    loudness,
    paid_for,
    results_of,
)
from .test_assembly import clip
from .test_free_scene_plan import free_plan, free_scene
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_scene_face_swap import FACE_PASSES
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import write_through_chat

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
    cast = [
        {
            "name": "shopper",
            "looks": "Gray hair",
            "gender": "woman",
            "voice": "",
            "age": "early sixties",
        }
    ]
    scene = free_scene(shows=shows, seconds=6.5, people=["shopper"] if saved_person else [])
    write_through_chat(
        producer,
        fake_model,
        shop_link,
        free_plan(
            scene,
            cast=cast if saved_person else [],
            product_option=None,
            product_colour=None,
            product_photos=[1],
        ),
    )
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    # A provider can return a clip with a sound track even for a silent request.
    fake_model.clips["video-1"] = clip(tmp_path, "provider", seconds=7).read_bytes()
    reference = (
        ("create_person", {"name": "shopper"})
        if saved_person
        else ("set_place", {"scene": 1, "new_place": "A hallway by a window."})
    )
    producer.told(
        "Prepare the music, and the picture for this scene.",
        ("run_planning_checks", NO_CHOICES),
        reference,
        ("create_music", {"mood": "Warm guitar"}),
        "The references and music are ready.",
    )
    finished = Job.objects.get().scenes.get()
    picks = [{"library_item": 1, "take": "Keep the pendant's shape."}]
    if not saved_person:
        assert finished.place is not None and finished.place.kind == ProducedItem.Kind.SCENE_ROOM
        picks.append({"picture": finished.place.pk, "take": "Keep the hallway and its light."})
    producer.told("Draw the shopper.", draw(description=shows, picks=picks), "Drawing the scene.")
    producer.steps_run()
    producer.told(
        "Film the planned action.",
        film(description=shows, sounds="A quiet clasp and the rustle of a shirt."),
        "I'll film this scene.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene with a total scene length of 6.5")
    producer.steps_run()
    producer.told(
        "Show the finished ad.", keep(1), ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad."
    )

    (filmed,) = fake_model.broll_clips_asked
    assert filmed["seconds"] == 7
    assert NO_SILENT_VOCALS in filmed["prompt"]
    assert shows in filmed["prompt"]
    assert "transcribe_line" not in paid_for()
    assert "check_clip_product" in paid_for()
    assert "check_clip_pass_through" in paid_for()

    job = Job.objects.get()
    finished = job.scenes.get()
    assert finished.status == Scene.Status.FINISHED
    portrait = job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).first()
    assert (portrait is not None) == saved_person
    (drawing,) = handoffs("draw_scene_picture")
    assert shows in drawing["prompt"]
    reference_picture = portrait if saved_person else finished.place
    assert reference_picture is not None and reference_picture.file in drawing["pictures"]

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
    talking = "The presenter holds the pendant and speaks to the camera."
    wearing = "A gray-haired shopper fastens the pendant."
    cast = [
        {
            "name": "presenter",
            "looks": "Brown hair",
            "gender": "woman",
            "voice": "Warm and quiet.",
            "age": "mid thirties",
        }
    ]
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    write_through_chat(
        producer,
        fake_model,
        shop_link,
        free_plan(
            free_scene(
                shows=talking, seconds=6, line=line, people=["presenter"], speaker="presenter"
            ),
            free_scene(shows=wearing, seconds=6.5),
            cast=cast,
            product_option=None,
            product_colour=None,
            product_photos=[1, 2],
        ),
    )
    fake_model.respond("fact_check", facts_ok(1, 2))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("transcribe_line", {"text": line})
    producer.told(
        "Check the plan and prepare the ad.",
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {"name": "presenter"}),
        ("create_music", {"mood": "Warm guitar"}),
        draw(
            2,
            description=wearing,
            picks=[
                {"library_item": 1, "take": "Keep the pendant's shape."},
                {"library_item": 2, "take": "Match the side of the clasp."},
            ],
        ),
        "I'll draw the shopper first.",
    )
    producer.steps_run()
    producer.told("Film the shopper.", film(2, description=wearing), "Filming the shopper.")
    producer.steps_run()
    producer.told("Keep the shopper's clip.", keep(2), "The shopper's clip is ready.")

    job = Job.objects.get()
    music_scene = job.scenes.get(number=2)
    music_clip = music_scene.produced.get(kind=ProducedItem.Kind.CLIP)
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    extra = job.product.library.get(number=2).file
    assert job.product.photos.get(position=2).has_face
    (drawing,) = handoffs("draw_scene_picture")
    assert extra in drawing["pictures"] and portrait.file not in drawing["pictures"]
    assert "swap_face" not in paid_for()

    producer.told("Draw the presenter.", draw(1, description=talking), "Drawing the presenter.")
    producer.steps_run()
    producer.told("Film the presenter.", film(1, description=talking), "Filming the presenter.")
    producer.steps_run()
    producer.told("Keep the presenter's clip.", keep(1), "Both clips are ready.")
    assert job.scenes.filter(status=Scene.Status.FINISHED).count() == 2

    proposal = {"name": "presenter", "remake": "voice", "voice": voice}
    producer.told(
        "Can the voice sound brighter?", ("remake_person", proposal), "Here is the quote."
    )
    quote = ToolCall.objects.filter(tool="remake_person").latest("pk")
    assert "scene 1" in quote.result
    assert "$" not in quote.result
    confirmation = "Yes, use the brighter voice."
    producer.told(
        confirmation,
        ("remake_person", {**proposal, "approval": quote.pk, "confirmation": confirmation}),
        "I'll refilm the spoken scene.",
    )
    assert job.scenes.get(number=1).status == Scene.Status.PLANNED
    assert "Refilm scene 1." in results_of("remake_person")[-1]
    music_scene.refresh_from_db()
    assert music_scene.status == Scene.Status.FINISHED
    assert music_scene.produced.get(kind=ProducedItem.Kind.CLIP) == music_clip
    assert len(fake_model.broll_clips_asked) == 2
