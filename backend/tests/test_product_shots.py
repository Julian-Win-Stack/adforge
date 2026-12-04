"""Film and rejoin historical silent scenes through the current Producer tools."""

import io
from collections.abc import Callable
from typing import Any

import PIL.Image
import PIL.ImageChops
import pytest
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge.file_store import read
from agents.models import ToolCall
from agents.scene_prompts import NO_SILENT_VOCALS
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import BlockedBySafetyFilter, ClipFailed, Turn
from jobs import assembly, work
from jobs.models import Job, ProducedItem, Product, Scene
from jobs.music_mix import MusicMix
from jobs.pace import END_CARD_SECONDS

from .conftest import (
    MUG_FRONT,
    NO_CHOICES,
    PRODUCT_PAGE,
    READABLE,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    facts_ok,
    handoffs,
    paid_for,
    recorded,
    results_of,
    video,
)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_real_photo import scene_seeded
from .test_scene_face_swap import FACE_PASSES
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

THREE_SCENES: list[dict[str, Any]] = [
    {
        "shows": "The mug alone on pale stone, the light crossing its glaze.",
        "photo": 1,
        "start": "ai scene",
        "move": "push in",
        "overlay": "Hand-thrown",
        "seconds": 4,
    },
    {
        "shows": "The mug from the side, its handle in soft window light.",
        "photo": 2,
        "start": "ai scene",
        "move": "pull back",
        "overlay": "Holds 350 ml",
        "seconds": 5,
    },
    {
        "shows": "The mug on a breakfast table, steam rising.",
        "photo": 1,
        "start": "ai scene",
        "move": "push in",
        "overlay": "",
        "seconds": 4,
    },
]


def keep_legacy_silent_scenes(
    scenes: list[dict[str, Any]] = THREE_SCENES,
) -> Callable[[], Turn]:
    """Open saved silent scenes with the fields older ads still use."""

    def keep() -> None:
        job = Job.objects.get()
        Product.objects.filter(pk=job.product_id).update(product_name="Stoneware Mug")
        job.product_colour = "white"
        job.product_photos = list(dict.fromkeys(scene["photo"] for scene in scenes))
        job.end_card_line = "Hand-thrown, holds 350 ml, dishwasher safe."
        job.end_card_price = "$24.00"
        job.status = Job.Status.PLANNED
        job.save(
            update_fields=[
                "product_colour",
                "product_photos",
                "end_card_line",
                "end_card_price",
                "status",
            ]
        )
        for number, scene in enumerate(scenes, start=1):
            job.scenes.create(
                number=number,
                kind=Scene.Kind.SILENT,
                shows=scene["shows"],
                overlay=scene["overlay"],
                silent={
                    "photo": scene["photo"],
                    "start": scene["start"],
                    "move": scene["move"],
                    "seconds": scene["seconds"],
                },
            )

    return meanwhile(keep, turn(calls=[("read_ad", {"scene": None})]))


SILENT_PICTURE: dict[str, Any] = {
    "picks": [{"item": 1, "take": "the mug's exact shape, glaze and handle"}],
    "form": {
        "setting": "on smooth pale stone beside a sunlit window",
        "product": "the whole mug, large in the middle of the frame, handle to the right",
        "light": "soft morning light from the left",
        "framing": "close-up, the mug fills the middle",
        "anything_else": "not needed here",
    },
}
SILENT_FILM: dict[str, Any] = {
    "move": "action",
    "crop_x": 50,
    "crop_y": 50,
    "form": {
        "frame_shows": "A white mug on pale stone in morning light.",
        "product": "a white glazed stoneware mug with a round handle",
        "camera_move": "Slider: travel from the handle toward the rim as the wall slides behind it",
        "light": "a slow soft sweep of light across the glaze",
        "lock_line": "The mug keeps its exact shape, colour and details.",
    },
}


def planned_product_shots(
    producer: ScriptedProducer, fake: FakeModel, link: str, scenes: list[dict[str, Any]]
) -> None:
    fake.answer_unscripted("produce", lambda _: turn())
    fake.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake.respond("check_page", READABLE)
    producer.told(
        f"Make a product-shots ad for {link}",
        ("read_page", {"link": link, "target_seconds": None}),
        keep_legacy_silent_scenes(scenes),
        "Here's the plan.",
    )


def draw_shot(number: int = 1, **details: Any) -> tuple[str, dict[str, Any]]:
    scene = Scene.objects.get(number=number)
    return draw(number, description=scene.shows, **details)


def film_shot(number: int = 1, **details: Any) -> tuple[str, dict[str, Any]]:
    scene = Scene.objects.get(number=number)
    assert scene.silent is not None
    return film(
        number,
        **{
            "seconds": max(scene.silent["seconds"], 5),
            "description": scene.shows,
            "sounds": "Quiet room ambience.",
            **details,
        },
    )


def filmed_product_shots(producer: ScriptedProducer, fake: FakeModel, link: str) -> None:
    """Open, check and make the three saved music-only scenes through the Producer."""
    planned_product_shots(producer, fake, link, THREE_SCENES)
    fake.respond("fact_check", facts_ok(1, 2, 3))
    producer.told(
        "Make the music and the three pictures.",
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {"mood": "calm warm piano"}),
        [draw_shot(number) for number in (1, 2, 3)],
        turn(),
    )
    producer.steps.run_held()
    producer.told("Film the scenes.", [film_shot(number) for number in (1, 2, 3)], turn())
    producer.steps.run_held()
    producer.told("Keep the scenes.", [keep(number) for number in (1, 2, 3)], turn())
    assert len(results_of("keep_clip")) == 3
    assert all(each.startswith("Kept try 1") for each in results_of("keep_clip"))


def test_a_saved_silent_ad_films_with_no_person_and_no_spoken_line(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    filmed_product_shots(producer, fake_model, product_page_url)

    job = Job.objects.get()
    scenes = list(job.scenes.order_by("number"))
    assert [scene.kind for scene in scenes] == [Scene.Kind.SILENT] * 3
    saved_plan = results_of("read_ad")[0]
    for scene, seconds in zip(scenes, (4, 5, 4), strict=True):
        assert f"{scene.number}. [silent, {seconds} s, from library item " in saved_plan
        assert scene.shows in saved_plan
    assert [scene.line for scene in scenes] == ["", "", ""]
    assert [scene.overlay for scene in scenes] == ["Hand-thrown", "Holds 350 ml", ""]
    assert [(scene.silent or {})["seconds"] for scene in scenes] == [4, 5, 4]
    # No person: no portrait, no voice, no room.
    assert not {"draw_person", "make_person_in_room", "make_room_alone"} & set(paid_for())
    assert not job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).exists()
    # Every scene reached a passed clip, judged by the clip judge, never transcribed.
    assert [scene.status for scene in scenes] == [Scene.Status.FINISHED] * 3
    assert paid_for().count("make_broll_clip") == 3
    assert paid_for().count("check_clip_pass_through") == 3
    assert "transcribe_line" not in paid_for()
    for scene, sent in zip(scenes, handoffs("make_broll_clip"), strict=True):
        assert scene.shows in sent["prompt"]
        assert NO_SILENT_VOCALS in sent["prompt"]
        clip = scene.produced.get(kind=ProducedItem.Kind.CLIP)
        starting = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
        assert sent["starting_picture"] == starting.file
        assert clip.sent is not None and clip.sent.get("end_picture") is None
    assert not job.produced.filter(kind=ProducedItem.Kind.SCENE_ROOM).exists()
    (music,) = handoffs("make_music")
    assert music["prompt"] == work.music_prompt("Calm warm piano")
    assert music["seconds"] > 4 + 5 + 4 + END_CARD_SECONDS


def test_no_person_is_created_for_a_product_shots_ad(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)

    producer.told("Go on", ("create_person", {"name": "presenter"}), "No presenter in this ad.")

    assert results_of("create_person")[-1].startswith("Refused")
    assert "draw_person" not in paid_for()


@pytest.mark.parametrize(("number", "source"), [(2, "overlay"), (3, "end card")])
def test_a_legacy_words_finding_is_reported_and_the_scene_can_film(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    number: int,
    source: str,
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)
    wrong = facts_ok(1, 2, 3)
    wrong["lines"][number - 1] = {
        "scene": number,
        "verdict": "wrong",
        "wrong": "line",
        "problem": f"The {source} claim is unsupported.",
        "page_says": "Holds 350 ml.",
    }
    fake_model.respond("fact_check", wrong)

    producer.told(
        "Check the plan and draw the scene.",
        ("run_planning_checks", NO_CHOICES),
        draw_shot(number),
        turn(),
    )
    producer.steps.run_next()
    producer.told("Film the saved shot.", film_shot(number), turn())
    producer.steps.run_next()

    (checked,) = handoffs("fact_check")
    assert [line["overlay"] for line in checked["lines"]] == [
        "Hand-thrown",
        "Holds 350 ml",
        None,
    ]
    result = results_of("run_planning_checks")[-1]
    assert f"Scene {number}" in result and source in result
    assert f"The {source} claim is unsupported." in result
    assert results_of("film")[-1].startswith("Started")
    job = Job.objects.get()
    assert job.end_card_price == "$24.00"
    assert job.scenes.get(number=2).overlay == "Holds 350 ml"
    scene = job.scenes.get(number=number)
    assert not scene.fact_checked
    assert scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert "rewrite_line" not in paid_for()
    assert any(f"Scene {number}" in text for _, text in recorded(api, session_id))


def test_an_owner_note_can_refilm_one_silent_scene(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    from .test_one_agent_asked_changes import file_change

    filmed_product_shots(producer, fake_model, product_page_url)
    note = "Scene 2 should be warmer."
    producer.told(
        note,
        file_change(note, instruction="Give the scene warmer light."),
        draw(2, description="The mug sits in warmer light."),
        turn(),
    )
    producer.steps.run_next()
    producer.told("Film the warmer scene.", film_shot(2, owner_asked=True), turn())
    producer.steps.run_next()
    producer.told("Use that take.", keep(2), turn())

    scene = Job.objects.get().scenes.get(number=2)
    assert scene.produced.filter(kind=ProducedItem.Kind.CLIP).count() == 2
    assert paid_for().count("make_broll_clip") == 4


def test_an_overlay_is_changed_on_a_filmed_ad_without_filming_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    filmed_product_shots(producer, fake_model, product_page_url)
    fake_model.respond("fact_check", facts_ok(1))

    producer.told(
        "Make scene 1 say Made by hand",
        ("edit_scene", {"scene": 1, "overlay": "Made by hand", "owner_asked": True}),
        ("run_planning_checks", NO_CHOICES),
        "Changed.",
    )

    scene = Job.objects.get().scenes.get(number=1)
    assert scene.overlay == "Made by hand"
    assert scene.fact_checked
    assert [line["overlay"] for line in handoffs("fact_check")[-1]["lines"]] == ["Made by hand"]
    assert "Nothing made for the ad is stale." in results_of("edit_scene")[-1]
    assert paid_for().count("make_broll_clip") == 3


def test_silent_scenes_can_film_before_music_is_made_for_this_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    # Music from an earlier plan, with a voice over it in mind and too short for this one.
    ProducedItem.objects.create(
        job=Job.objects.get(),
        kind=ProducedItem.Kind.MUSIC,
        file="old-music.mp3",
        text="calm piano for a voice-over",
        seconds=8,
        version=1,
    )

    producer.told(
        "Check the ad and draw the scene.",
        ("run_planning_checks", NO_CHOICES),
        draw_shot(),
        turn(),
    )
    producer.steps.run_next()
    producer.told("Film the shot before changing the music.", film_shot(), turn())
    producer.steps.run_next()

    assert results_of("film")[-1].startswith("Started")
    assert Scene.objects.get(number=1).produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert "create_music" not in paid_for()


def test_a_clip_the_video_model_refuses_is_told_to_the_developer_record(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES[:1])
    fake_model.respond("make_clip", ClipFailed("H3 rejected the picture pair"))
    producer.told("Draw the shot.", draw_shot(), turn())
    producer.steps.run_next()
    producer.told("Film the shot.", film_shot(), turn())
    producer.steps.run_next()

    assert "H3 rejected the picture pair" in recent_results(fake_model)[-1].text
    assert any(
        text == "Scene 1's clip couldn't be made: the video model couldn't make it."
        for _, text in recorded(api, session_id)
    )


def test_a_filmed_product_shots_ad_is_put_together_with_its_overlays_and_the_music_alone(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
    session_id: str,
) -> None:
    filmed_product_shots(producer, fake_model, product_page_url)

    def clips_are_not_listened_to(media: object) -> bool:
        raise AssertionError("a product-shots ad plays the music only")

    monkeypatch.setattr(assembly, "has_sound", clips_are_not_listened_to)
    spoken = []
    fit_the_music = assembly.music_filters

    def music_filters(
        music_seconds: float, ad_seconds: float, speech: list[tuple[float, float]], mix: MusicMix
    ) -> str:
        spoken.append(list(speech))
        return fit_the_music(music_seconds, ad_seconds, speech, mix)

    monkeypatch.setattr(assembly, "music_filters", music_filters)
    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad!")

    (ad,) = Job.objects.get().produced.filter(kind=ProducedItem.Kind.FINISHED_AD)
    # The fake music is a held hum with no beat: each clip is cut to its planned length, with
    # its overlay, then the end card, and the developer is told.
    assert any("No clear beat" in text for _, text in recorded(api, session_id))
    assert [(cut["start"], cut["end"], cut["overlay"]) for cut in ad.cuts] == [
        (0.0, 4.0, "Hand-thrown"),
        (4.0, 9.0, "Holds 350 ml"),
        (9.0, 13.0, ""),
    ]
    assert ad.captions == []
    # No one talks, so the music plays at its level alone all through.
    assert spoken == [[]]
    told = results_of("assemble_ad")[-1]
    assert "the music alone" in told
    assert "captions" not in told and "voice" not in told
    assert ad.seconds == 13.0 + END_CARD_SECONDS
    width, height, seconds = video(read(ad.file))
    assert (width, height) == (assembly.FRAME_WIDTH, assembly.FRAME_HEIGHT)
    assert seconds == pytest.approx(13.0 + END_CARD_SECONDS, abs=1.0)


def test_a_changed_overlay_makes_a_new_version_without_filming_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    filmed_product_shots(producer, fake_model, product_page_url)
    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad!")
    fake_model.respond("fact_check", facts_ok(1))

    producer.told(
        "Make scene 1 say Made by hand",
        ("edit_scene", {"scene": 1, "overlay": "Made by hand", "owner_asked": True}),
        ("run_planning_checks", NO_CHOICES),
        ("assemble_ad", {}),
        "Here's the new version.",
    )

    ads = list(
        Job.objects.get().produced.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by("version")
    )
    assert [ad.version for ad in ads] == [1, 2]
    assert ads[-1].cuts[0]["overlay"] == "Made by hand"
    assert paid_for().count("make_broll_clip") == 3


def test_an_ad_put_together_again_from_the_same_scenes_is_not_made_twice(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    filmed_product_shots(producer, fake_model, product_page_url)

    producer.told(
        "Put it together",
        ("assemble_ad", {}),
        REVIEW_FIRST_AD,
        ("assemble_ad", {}),
        "Here's your ad!",
    )

    assert Job.objects.get().produced.filter(kind=ProducedItem.Kind.FINISHED_AD).count() == 1


def test_a_clip_shorter_than_planned_shortens_the_ad_and_tells_the_developer(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    filmed_product_shots(producer, fake_model, product_page_url)
    ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP, scene__number=1).update(seconds=3.0)

    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad!")

    (ad,) = Job.objects.get().produced.filter(kind=ProducedItem.Kind.FINISHED_AD)
    assert [(cut["start"], cut["end"]) for cut in ad.cuts] == [(0.0, 3.0), (3.0, 8.0), (8.0, 12.0)]
    assert any(
        "Scene 1's clip lasts 3 seconds, shorter than the 4 seconds planned" in text
        for _, text in recorded(api, session_id)
    )


# One real-photo scene: the mug's side photo (1,600 x 1,200, cream), far wider than the tall
# frame, so its background is extended above and below it.
REAL_PHOTO_SCENE: dict[str, Any] = {
    "shows": "The shop's own photo of the mug from the side, light crossing its glaze.",
    "photo": 2,
    "start": "real photo",
    "move": "push in",
    "overlay": "",
    "seconds": 4,
}


def fit_photo(
    producer: ScriptedProducer, *, library_item: int = 2, method: str = "extend", **details: Any
) -> None:
    bands = (
        {
            "continues_above": "Continue the backdrop above the photo.",
            "continues_below": "Continue the surface below the photo.",
        }
        if method == "extend"
        else {}
    )
    producer.told(
        "Fit the original shop photo.",
        (
            "use_shop_photo",
            {"scene": 1, "library_item": library_item, "method": method, **bands, **details},
        ),
        turn(),
    )
    assert not results_of("use_shop_photo")[-1].startswith("Refused")
    producer.steps.run_held()


def preview_close(producer: ScriptedProducer, **framing: Any) -> ToolCall:
    producer.told(
        "Preview the close frame.",
        ("show_close_frame", {"scene": 1, "closeness": 2.0, **framing}),
        turn(),
    )
    preview = ToolCall.objects.filter(tool="show_close_frame").latest("pk")
    assert preview.answer == "made"
    return preview


def opened(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(read(key))) as picture:
        return picture.convert("RGB")


def test_a_real_photo_scene_can_crop_a_wide_photo_without_drawing_bands(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, [REAL_PHOTO_SCENE])
    producer.told(
        "Fit the side photo.", ("use_shop_photo", {"scene": 1, "library_item": 2}), turn()
    )
    assert "method" in results_of("use_shop_photo")[-1]
    fit_photo(producer, method="crop", focus_x=60, focus_y=50)
    picture = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    fitted = opened(picture.file)
    assert fitted.size == (assembly.FRAME_WIDTH, assembly.FRAME_HEIGHT)
    assert fitted.getcolors() == [(fitted.width * fitted.height, (236, 229, 206))]
    assert "extend_real_photo" not in paid_for()


def test_a_real_photo_scene_can_name_what_continues_in_both_bands(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    above = "The pale wall continues upwards."
    below = "The dark tabletop continues downwards."
    planned_product_shots(producer, fake_model, product_page_url, [REAL_PHOTO_SCENE])
    look = "Flat light, muted colours and a static camera."
    Job.objects.filter(session_id=producer.session_id).update(look=look)
    fit_photo(producer, continues_above=above, continues_below=below)

    (fill,) = handoffs("extend_real_photo")
    assert above in fill["prompt"] and below in fill["prompt"]
    assert look not in fill["prompt"]
    picture = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert picture.sent is not None and picture.sent["form"]["how"] == "extended"


@pytest.mark.parametrize(("move", "passed"), [("push in", True), ("pull back", False)])
def test_a_real_photo_scene_starts_on_the_shops_own_pixels_and_films_a_move_over_them(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    move: str,
    passed: bool,
) -> None:
    fake_model.respond(
        "check_scene_picture",
        {**PICTURE_PASSES, "physics": {"passes": passed, "says": "The mug's shadow is off."}},
    )
    planned_product_shots(producer, fake_model, product_page_url, [REAL_PHOTO_SCENE])
    fit_photo(producer)

    scene = Scene.objects.get(number=1)
    (picture,) = scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
    start = opened(picture.file)
    assert start.size == (assembly.FRAME_WIDTH, assembly.FRAME_HEIGHT)
    # The wide photo remains intact between the two generated bands.
    middle = start.crop((0, 555 + 40, assembly.FRAME_WIDTH, 555 + 810 - 40))
    assert middle.getcolors() == [(middle.width * middle.height, (236, 229, 206))]
    assert start.getpixel((10, 10)) != (236, 229, 206)
    assert start.getpixel((10, assembly.FRAME_HEIGHT - 10)) != (236, 229, 206)
    assert paid_for().count("extend_real_photo") == 1
    assert "draw_scene_picture" not in paid_for()

    producer.told("Film the camera move without a preview.", film_shot(move=move), turn())
    assert "show_close_frame" in results_of("film")[-1]
    preview = preview_close(producer, crop_x=30, crop_y=60)
    motion = f"{move}: track between the mug and its rim while the glaze catches the light."
    producer.told(
        "Film the previewed move.",
        film_shot(move=move, close_frame=preview.pk, description=motion),
        turn(),
    )
    producer.steps.run_next()
    assert (
        any(
            f"filmed starting picture {picture.pk} despite its failed check" in text
            for _, text in recorded(api, session_id)
        )
        is not passed
    )
    (sent,) = handoffs("make_broll_clip")
    first, last = sent["starting_picture"], sent["end_picture"]
    whole, detail = (first, last) if move == "push in" else (last, first)
    assert whole == picture.file
    expected = start.crop((54, 672, 594, 1632)).resize(start.size, PIL.Image.Resampling.LANCZOS)
    assert PIL.ImageChops.difference(opened(detail), expected).getbbox() is None
    assert preview.pictures[1]["key"] == detail
    assert not preview.model_calls.exists()
    assert motion in sent["prompt"]


def detailed_photo(*, top_half_only: bool = False) -> bytes:
    """A 1,600 x 1,200 photo full of detail: soft blobs of many greys crossed by two dark
    lines, its bottom half plain when `top_half_only`."""
    picture = scene_seeded(3).resize((1600, 1200))
    if top_half_only:
        picture.paste((180, 170, 150), (0, 600, 1600, 1200))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue()


@pytest.mark.parametrize(
    ("top_half_only", "edges"),
    [(False, "top and bottom edges"), (True, "top edge")],
)
def test_a_real_photo_whose_drawn_background_cant_be_lined_up_under_it_is_recorded(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    httpserver: HTTPServer,
    api: APIClient,
    session_id: str,
    top_half_only: bool,
    edges: str,
) -> None:
    from .conftest import recorded

    # The shop's side photo has detail (in its top half only, or all over); the picture
    # model's drawing (a plain colour, as the fake draws) holds no copy of it to line up by.
    httpserver.expect_oneshot_request("/cdn/mug-side.png").respond_with_data(
        detailed_photo(top_half_only=top_half_only), content_type="image/png"
    )
    planned_product_shots(producer, fake_model, product_page_url, [REAL_PHOTO_SCENE])
    fit_photo(producer)

    assert paid_for().count("extend_real_photo") == 1
    assert any(
        "Scene 1: library item 2's drawn background couldn't be lined up under the photo "
        f"along its {edges}, so" in text
        for _, text in recorded(api, session_id)
    )


def test_a_large_real_photo_keeps_its_native_detail_in_the_close_frame(
    producer: ScriptedProducer, fake_model: FakeModel, httpserver: HTTPServer
) -> None:
    row = PIL.Image.new("RGB", (2160, 1))
    row.putdata([(0, 0, 0) if x % 4 < 2 else (255, 255, 255) for x in range(row.width)])
    photo = row.resize((2160, 2160), PIL.Image.Resampling.NEAREST)
    upload = io.BytesIO()
    photo.save(upload, format="PNG")
    httpserver.expect_request("/products/mug").respond_with_data(
        PRODUCT_PAGE.format(side=httpserver.url_for("/cdn/mug-side.png")),
        content_type="text/html; charset=utf-8",
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        MUG_FRONT, content_type="image/png"
    )
    httpserver.expect_request("/cdn/mug-side.png").respond_with_data(
        upload.getvalue(), content_type="image/png"
    )
    planned_product_shots(
        producer, fake_model, httpserver.url_for("/products/mug"), [REAL_PHOTO_SCENE]
    )
    fit_photo(producer)
    preview = preview_close(producer)
    first, close = (opened(frame["key"]) for frame in preview.pictures)
    # The square photo occupies rows 420..1499 of the tall frame at half resolution.
    # Its centred 540 x 960 close frame therefore reads the original pixels below.
    source_box = (540, 120, 1620, 2040)
    expected = photo.crop(source_box).resize(first.size, PIL.Image.Resampling.LANCZOS)
    assert PIL.ImageChops.difference(close, expected).getbbox() is None
    fitted_close = first.crop((270, 480, 810, 1440)).resize(
        first.size, PIL.Image.Resampling.LANCZOS
    )
    assert PIL.ImageChops.difference(close, fitted_close).getbbox() is not None


def test_a_pinned_shot_uses_the_specific_preview_the_producer_chose(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES[:1])
    producer.told("Draw the shot.", draw_shot(), turn())
    producer.steps.run_next()
    first = preview_close(producer, crop_x=25)
    second = preview_close(producer, crop_x=75)
    assert first.pictures[1]["key"] != second.pictures[1]["key"]

    producer.told(
        "Film toward the first crop.", film_shot(move="push in", close_frame=first.pk), turn()
    )
    producer.steps.run_next()
    (sent,) = handoffs("make_broll_clip")
    assert sent["end_picture"] == first.pictures[1]["key"]


def test_a_drawn_product_action_films_with_only_the_starting_frame(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    action = "The mug tips and water pours out of it."
    planned_product_shots(
        producer, fake_model, product_page_url, [{**THREE_SCENES[0], "shows": action}]
    )
    producer.told("Draw the shot.", draw_shot(), turn())
    producer.steps.run_next()
    producer.told("Film the action.", film_shot(), turn())
    producer.steps.run_next()

    (sent,) = handoffs("make_broll_clip")
    starting = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert sent["starting_picture"] == starting.file
    assert sent.get("end_picture") is None
    assert action in sent["prompt"]


@pytest.mark.real_ffmpeg
def test_a_product_shot_keeps_its_edited_ending_in_the_default_cut(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(
        producer, fake_model, product_page_url, [{**THREE_SCENES[0], "seconds": 3}]
    )
    producer.told("Draw the shot.", draw_shot(), turn())
    producer.steps.run_next()
    producer.told(
        "Make the end frame.",
        (
            "make_end_picture",
            {
                "scene": 1,
                "keep": ["The mug shape, handle and setting"],
                "change": "The camera faces the mug's original printed mark squarely",
            },
        ),
        turn(),
    )
    producer.steps.run_next()
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    producer.told(
        "Film to the end frame.",
        film_shot(end_picture=end.pk, end_picture_reason="Match the finished result."),
        turn(),
    )
    producer.steps.run_next()
    producer.told("Keep the edited ending.", keep(1), turn())

    (sent,) = handoffs("make_broll_clip")
    start = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    assert [sent["starting_picture"], sent["end_picture"]] == [start.file, end.file]

    producer.told("Show the timings.", ("set_cut_windows", {}), "Here are the timings.")
    assert "Scene 1 uses clip seconds 2 to 5" in results_of("set_cut_windows")[-1]
    producer.told(
        "Use the first two seconds of the shot instead.",
        ("set_cut_windows", {"windows": [{"scene": 1, "start": 0, "length": 2}]}),
        "I set the cut.",
    )
    assert "Scene 1 uses clip seconds 0 to 2" in results_of("set_cut_windows")[-1]
    assert end.sent is not None
    assert ToolCall.objects.get(tool="make_end_picture").scene_run_id == end.sent["run"]


def test_a_product_shot_cannot_edit_an_end_from_an_outdated_starting_picture(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES[:1])
    producer.told("Draw the shot.", draw_shot(), turn())
    producer.steps.run_next()
    Scene.objects.filter(number=1).update(shows="The mug is tilted toward the camera.")
    producer.told(
        "Make the end frame.",
        ("make_end_picture", {"scene": 1, "keep": [], "change": "The handle faces camera."}),
        turn(),
    )
    assert "starting picture is out of date" in results_of("make_end_picture")[-1]
    assert "make_end_picture" not in paid_for()


def test_the_owners_requested_small_photo_can_remain_the_real_starting_frame(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, [REAL_PHOTO_SCENE | {"photo": 1}])
    request = "Use library photo 1 as the first frame for scene 1."
    producer.told(
        request,
        (
            "use_shop_photo",
            {"scene": 1, "library_item": 1, "method": "crop", "owner_photo_quote": request},
        ),
        turn(),
    )
    assert not results_of("use_shop_photo")[-1].startswith("Refused")
    producer.steps.run_held()
    producer.told("Film from the original photo.", film_shot(), turn())
    producer.steps.run_next()

    assert not results_of("draw_scene_picture")
    assert Scene.objects.get(number=1).produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert "extend_real_photo" not in paid_for()


def test_a_real_photo_with_a_blocked_background_is_reported_and_stays_in_the_plan(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond("extend_real_photo", BlockedBySafetyFilter("content_policy_violation"))
    reason = "the picture service's safety filter refused it"
    planned_product_shots(producer, fake_model, product_page_url, [REAL_PHOTO_SCENE])
    fit_photo(producer)
    assert reason in recent_results(fake_model)[-1].text
    assert any(
        "safety filter refused to look at library item 2" in text
        for _, text in recorded(api, session_id)
    )
    scene = Scene.objects.get(number=1)
    assert scene.silent is not None and scene.silent["start"] == "real photo"
    assert not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert "draw_scene_picture" not in paid_for()


def test_every_cut_of_a_product_shots_ad_lands_on_a_beat_of_its_music(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    # A beat every 0.6 seconds (100 BPM), off the planned 4, 9 and 13 second cuts.
    fake_model.music_beat_every = 0.6
    filmed_product_shots(producer, fake_model, product_page_url)

    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad!")

    job = Job.objects.get()
    (ad,) = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD)
    # The fake music knocks every 0.6 seconds from 0.3.
    beats = [round(0.3 + 0.6 * n, 3) for n in range(40)]
    one_frame = 1 / 30
    cut_times = [cut["end"] for cut in ad.cuts]
    assert all(min(abs(time - beat) for beat in beats) <= one_frame for time in cut_times)
    # Off the planned cuts, but each within one beat of its own; the ad keeps its length.
    assert cut_times != [4.0, 9.0, 13.0]
    assert all(
        abs(time - want) <= 0.6 for time, want in zip(cut_times, [4.0, 9.0, 13.0], strict=True)
    )
    assert ad.end_card is not None and ad.end_card["start"] == cut_times[-1]
    assert not any("No clear beat" in text for _, text in recorded(api, session_id))


def test_a_short_clip_shortens_an_ad_cut_on_the_beat_without_stretching_the_next_scene(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.music_beat_every = 0.6
    filmed_product_shots(producer, fake_model, product_page_url)
    ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP, scene__number=1).update(seconds=2.0)

    producer.told("Put it together", ("assemble_ad", {}), REVIEW_FIRST_AD, "Here's your ad!")

    (ad,) = Job.objects.get().produced.filter(kind=ProducedItem.Kind.FINISHED_AD)
    lengths = [round(cut["end"] - cut["start"], 3) for cut in ad.cuts]
    # Scene 1 plays its 2 s clip to its last beat; scene 2 isn't stretched to make up for
    # it (planned 5 s), so the ad ends about 2 seconds early, within a beat of 11 s.
    assert lengths[0] <= 2.0
    assert lengths[1] <= 5.0
    assert abs(ad.cuts[-1]["end"] - 11.0) <= 0.6


@pytest.mark.parametrize("saved_portrait", [False, True])
def test_the_shops_model_stays_as_photographed_when_fitting_its_picture(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    saved_portrait: bool,
) -> None:
    from .conftest import chat

    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    planned_product_shots(producer, fake_model, product_page_url, [REAL_PHOTO_SCENE])
    job = Job.objects.get()
    if saved_portrait:
        job.produced.create(
            kind=ProducedItem.Kind.PORTRAIT,
            file=job.product.photos.order_by("position")[0].file,
        )
    fit_photo(producer)
    producer.told("Film the shop's model.", film_shot(), turn())
    producer.steps.run_next()

    scene = job.scenes.get(number=1)
    assert scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    picture = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert picture.sent is not None
    [reference] = picture.sent["photos"]
    assert reference["file"] == job.product.library.get(number=2).file
    assert not {"swap_face", "check_face_swap", "draw_person"} & set(paid_for())
    assert not any("face" in text.lower() for _, text in chat(api, session_id))
    assert not any("face" in text.lower() for _, text in recorded(api, session_id))


def test_a_drawn_product_scene_can_keep_the_shops_model_without_a_presenter(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES[:1])
    original = Job.objects.get().product.library.get(number=1)
    original.alone = "no"
    original.label = "The shop model with the mug."
    original.save(update_fields=["alone", "label"])
    Scene.objects.filter(number=1).update(
        on_screen="using", starts_from="drawn", saved_person_in_shot=False, people=[]
    )
    producer.told(
        "Draw the shot with the shop's model.",
        draw_shot(
            picks=[{"library_item": 1, "take": "Keep the shop's model.", "whole_shop_model": True}]
        ),
        turn(),
    )
    assert results_of("draw_scene_picture")[-1].startswith("Started"), results_of(
        "draw_scene_picture"
    )[-1]
    producer.steps.run_next()
    producer.told("Film the drawn shot.", film_shot(), turn())
    producer.steps.run_next()

    scene = Scene.objects.get(number=1)
    assert scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    picture = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert picture.sent is not None and picture.sent["shop_model_redraw"]
    assert picture.sent["photos"][0]["file"] == scene.job.product.library.get(number=1).file
    assert not {"swap_face", "check_face_swap", "draw_person"} & set(paid_for())
    assert not any("face" in text.lower() for _, text in recorded(api, session_id))


def test_a_redrawn_archived_silent_scene_still_uses_its_approved_model_swap(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    from .test_one_agent_asked_changes import file_change

    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    planned_product_shots(
        producer, fake_model, product_page_url, [THREE_SCENES[0], REAL_PHOTO_SCENE]
    )
    job = Job.objects.get()
    fit_photo(producer)
    producer.told("Film the original model.", film_shot(), turn())
    producer.steps.run_next()
    producer.told("Keep the shot.", keep(1), turn())
    assert results_of("keep_clip")[-1].startswith("Kept try 1")

    # The archived plan already had an owner-approved made-up model.
    job.made_up_person = True
    job.save(update_fields=["made_up_person"])
    portrait = job.produced.create(
        kind=ProducedItem.Kind.PORTRAIT, file=job.product.photos.get(position=1).file
    )
    side = job.product.library.get(number=2)
    job.product.photos.filter(position=side.source["photo"]).update(has_face=True)
    note = "Draw the first shot with the approved model."
    tool, request = file_change(note, instruction=note)
    producer.told(
        note,
        (tool, request | {"scene": 1, "new_asked_change": note}),
        draw_shot(
            picks=[{"library_item": 2, "take": "Keep this angle and use the approved model."}]
        ),
        turn(),
    )
    producer.steps.run_next()
    producer.told("Film the shot with the approved model.", film_shot(owner_asked=True), turn())
    producer.steps.run_next()

    scene = job.scenes.get(number=1)
    newest = scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).latest("pk")
    assert newest.sent is not None
    used = next(photo for photo in newest.sent["photos"] if photo["library_number"] == 2)
    assert used["original_file"] == side.file and used["file"] != side.file
    swapped = job.product.library.get(file=used["file"])
    assert swapped.source["portrait"] == portrait.file
    assert paid_for().count("swap_face") == 1
    assert paid_for().count("extend_real_photo") == 1
    assert scene.produced.filter(kind=ProducedItem.Kind.CLIP).count() == 2


PICTURE_FAILS = {
    **PICTURE_PASSES,
    "product_same": {"passes": False, "says": "The handle is cut off by the frame."},
}


def test_failed_fits_keep_the_checks_and_let_the_producer_draw_an_alternative(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, [REAL_PHOTO_SCENE])
    fake_model.respond("check_scene_picture", PICTURE_FAILS, PICTURE_FAILS)
    fit_photo(producer)
    first = recent_results(fake_model)[-1].text
    fit_photo(producer, focus_x=40)
    second = recent_results(fake_model)[-1].text
    assert "The handle is cut off by the frame." in first
    assert "The handle is cut off by the frame." in second

    producer.told("Draw an angle that shows the whole product.", draw_shot(), turn())
    producer.steps.run_next()
    scene = Job.objects.get().scenes.get(number=1)
    starting = list(scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).order_by("pk"))
    assert [(picture.ruling or {})["status"] for picture in starting] == [
        "failed",
        "failed",
        "passed",
    ]
    assert (scene.silent or {})["start"] == "real photo"
    assert paid_for().count("extend_real_photo") == 2
    assert paid_for().count("draw_scene_picture") == 1
