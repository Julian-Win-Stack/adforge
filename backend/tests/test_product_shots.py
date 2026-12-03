"""Film and rejoin historical silent scenes through the current Producer tools."""

import io
from collections.abc import Callable
from typing import Any

import PIL.Image
import PIL.ImageChops
import pytest
from django.utils import timezone
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge.file_store import read
from agents import playbooks, scene_agent
from agents.models import ToolCall
from agents.scene_agent import run as run_scene_agent
from agents.scene_forms import SILENT_MUSIC_LINE, SILENT_SHOT_HEADING, SILENT_SOUNDSCAPE_HEADING
from gateway.fake import FakeModel, meanwhile, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ClipFailed, Turn
from jobs import assembly, work
from jobs.models import Job, ProducedItem, Product, Scene, SceneStep
from jobs.music_mix import MusicMix
from jobs.pace import END_CARD_SECONDS

from .conftest import (
    MUG_FRONT,
    NO_CHOICES,
    PRODUCT_PAGE,
    READABLE,
    REVIEW_FIRST_AD,
    HeldSteps,
    ScriptedProducer,
    WorkerStopped,
    facts_ok,
    handoffs,
    paid_for,
    recorded,
    results_of,
    video,
)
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


def script_silent_scenes(fake: FakeModel, count: int) -> None:
    """Each silent scene's agent draws an AI-made picture, which passes, and films it once."""
    fake.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    for _ in range(count):
        fake.respond(
            "scene_agent",
            turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
            turn(calls=[("film_silent", SILENT_FILM)]),
            turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
        )


def planned_product_shots(
    producer: ScriptedProducer, fake: FakeModel, link: str, scenes: list[dict[str, Any]]
) -> None:
    fake.respond("check_page", READABLE)
    producer.told(
        f"Make a product-shots ad for {link}",
        ("read_page", {"link": link, "target_seconds": None}),
        keep_legacy_silent_scenes(scenes),
        "Here's the plan.",
    )


def filmed_product_shots(producer: ScriptedProducer, fake: FakeModel, link: str) -> None:
    """A product-shots ad from one link: planned, checked, its music made and its three
    silent scenes filmed."""
    fake.respond("check_page", READABLE)
    fake.respond("fact_check", facts_ok(1, 2, 3))
    script_silent_scenes(fake, 3)
    producer.told(
        f"Make a product-shots ad for {link}",
        ("read_page", {"link": link, "target_seconds": None}),
        keep_legacy_silent_scenes(),
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {"mood": "calm warm piano"}),
        [
            (
                "start_scene_agent",
                {"scene": n, "instruction": "Film the planned shot.", "quotes": [link]},
            )
            for n in (1, 2, 3)
        ],
        "I'm making your ad.",
    )
    producer.finished_meanwhile()
    producer.finished_meanwhile()
    producer.woken("Every scene is filmed.")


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
    # Each clip is filmed from the silent video form: no presenter and no line.
    for number, sent in enumerate(handoffs("make_broll_clip"), 1):
        assert sent["prompt"].startswith(SILENT_SHOT_HEADING.format(shot=number))
        assert SILENT_FILM["form"]["camera_move"].casefold() in sent["prompt"].casefold()
    # Each starting picture is drawn by the B-roll path from the photos alone, no shared place.
    for drawn in handoffs("draw_scene_picture"):
        assert SILENT_PICTURE["form"]["setting"].casefold() in drawn["prompt"].casefold()
    # A clip starts with only its starting picture unless its end was chosen explicitly.
    for clip in job.produced.filter(kind=ProducedItem.Kind.CLIP):
        assert clip.sent is not None and clip.sent.get("end_picture") is None
    # Both plans use the same instrumental prompt. This track leaves room to cut on a beat.
    (music,) = handoffs("make_music")
    assert music["prompt"] == work.music_prompt("Calm warm piano")
    assert music["seconds"] > 4 + 5 + 4 + END_CARD_SECONDS

    prompts = ModelCall.objects.filter(purpose="scene_agent").select_related("system_prompt")
    assert prompts.exists()
    for call in prompts:
        assert call.system_prompt is not None
        words = call.system_prompt.instructions
        assert playbooks.read("product-shot") in words
        assert playbooks.read("checking") in words
        assert playbooks.read("people") not in words
        assert playbooks.read("talking-scene") not in words

    before, page, *later = handoffs("produce")
    planning = playbooks.read("planning")
    starting = playbooks.read("starting-guide")
    edit = playbooks.read("edit")
    assert planning not in before.get("snapshot", "")
    assert edit not in before.get("snapshot", "")
    assert planning in page["snapshot"]
    assert starting in page["snapshot"]
    assert edit not in page["snapshot"]
    assert edit not in later[-2]["snapshot"]
    assert edit in later[-1]["snapshot"]
    assert planning in later[-1]["snapshot"]
    assert starting in later[-1]["snapshot"]
    assert playbooks.read("ad-types") in later[-1]["snapshot"]
    for words in (
        ModelCall.objects.filter(purpose="produce")
        .values_list("system_prompt__instructions", flat=True)
        .distinct()
    ):
        assert words is not None
        assert planning not in words
        assert edit not in words


def test_no_person_is_created_for_a_product_shots_ad(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)

    producer.told("Go on", ("create_person", {}), "No presenter in this ad.")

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
    script_silent_scenes(fake_model, 1)

    producer.told(
        "Go on",
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {"mood": "calm warm piano"}),
        (
            "start_scene_agent",
            {"scene": number, "instruction": "Film the saved shot.", "quotes": ["Go on"]},
        ),
        "I have the check's findings.",
    )
    producer.woken("The scene is filmed.")

    (checked,) = handoffs("fact_check")
    assert [line["overlay"] for line in checked["lines"]] == [
        "Hand-thrown",
        "Holds 350 ml",
        None,
    ]
    result = results_of("run_planning_checks")[-1]
    assert f"Scene {number}" in result and source in result
    assert f"The {source} claim is unsupported." in result
    assert results_of("start_scene_agent")[-1].startswith("Started")
    job = Job.objects.get()
    assert job.end_card_price == "$24.00"
    assert job.scenes.get(number=2).overlay == "Holds 350 ml"
    scene = job.scenes.get(number=number)
    assert not scene.fact_checked
    assert scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert "rewrite_line" not in paid_for()
    assert any(f"Scene {number}" in text for _, text in recorded(api, session_id))


def test_a_note_on_a_silent_scene_opens_another_run_of_its_agent(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    filmed_product_shots(producer, fake_model, product_page_url)
    script_silent_scenes(fake_model, 1)

    producer.told(
        "Scene 2 should be warmer",
        (
            "pass_note",
            {
                "scenes": [
                    {
                        "scene": 2,
                        "instruction": "Make the light warmer.",
                        "quotes": ["should be warmer"],
                        "owner_asked": True,
                        "new_asked_change": "Scene 2's light is warmer.",
                    }
                ]
            },
        ),
        "I'll make scene 2 warmer.",
    )
    producer.steps_run("Scene 2 is warmer now.")

    scene = Job.objects.get().scenes.get(number=2)
    assert scene.produced.filter(kind=ProducedItem.Kind.CLIP).count() == 2
    assert paid_for().count("make_broll_clip") == 4


def test_a_link_can_plan_talking_and_broll_without_an_ad_style(planned: None) -> None:
    job = Job.objects.get()
    assert {scene.kind for scene in job.scenes.all()} == {Scene.Kind.TALKING, Scene.Kind.BROLL}
    assert ToolCall.objects.filter(tool="write_plan", answer="made").exists()
    assert not ToolCall.objects.filter(tool__in=["choose_ad_style", "plan_ad"]).exists()


def test_an_overlay_is_changed_on_a_filmed_ad_without_filming_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    filmed_product_shots(producer, fake_model, product_page_url)

    producer.told(
        "Make scene 1 say Made by hand",
        ("edit_scene", {"scene": 1, "overlay": "Made by hand", "owner_asked": True}),
        "Changed.",
    )

    scene = Job.objects.get().scenes.get(number=1)
    assert scene.overlay == "Made by hand"
    assert not scene.fact_checked
    assert "nothing is filmed again" in results_of("edit_scene")[-1]
    assert paid_for().count("make_broll_clip") == 3


def test_a_silent_scene_keeps_its_plan_when_asked_for_a_spoken_line(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)

    producer.told(
        "Add a line",
        ("edit_scene", {"scene": 1, "line": "Look at this mug.", "owner_asked": True}),
        ("add_scene", {"at": 4, "line": "Buy it now.", "kind": "broll", "owner_asked": True}),
        "I'll plan it again.",
    )

    assert results_of("edit_scene")[-1].startswith("Refused")
    assert results_of("add_scene")[-1].startswith("Refused")
    job = Job.objects.get()
    assert [scene.kind for scene in job.scenes.all()] == [Scene.Kind.SILENT] * 3
    assert job.scenes.get(number=1).line == ""


def test_silent_scenes_can_film_before_music_is_made_for_this_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    script_silent_scenes(fake_model, 1)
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
        "Go on",
        ("run_planning_checks", NO_CHOICES),
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Film the planned shot.", "quotes": ["Go on"]},
        ),
        "I'll film the scene.",
    )
    producer.woken("The scene is filmed.")

    assert results_of("start_scene_agent")[-1].startswith("Started scene 1")
    assert Scene.objects.get(number=1).produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert "create_music" not in paid_for()


def test_a_clip_the_video_model_refuses_is_told_to_the_developer_record(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.respond("make_clip", ClipFailed("H3 rejected the picture pair"))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("show_close_frame", {"closeness": 2.0})]),
        turn(calls=[("film_silent", {**SILENT_FILM, "move": "push in", "closeness": 2.0})]),
        turn(calls=[("give_up", {"reason": "The video model refused the clip."})]),
    )

    producer.told(
        f"Make a product-shots ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        keep_legacy_silent_scenes(THREE_SCENES[:1]),
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {"mood": "calm warm piano"}),
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Film the planned shot.", "quotes": [product_page_url]},
        ),
        "I'm making your ad.",
    )
    producer.woken("Scene 1 couldn't be filmed.")

    assert "H3 rejected the picture pair" in results_of("film_silent")[-1]
    assert any(
        "refused scene 1's clip" in text and "H3 rejected the picture pair" in text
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
    producer.told("Put it together", ("assemble_ad", {}), "Here's your ad!")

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
    edit = playbooks.read("edit")
    before_assembly, first_look, deciding_what_to_show = handoffs("produce")[-3:]
    assert edit in before_assembly["snapshot"]
    assert edit in first_look["snapshot"]
    assert edit in deciding_what_to_show["snapshot"]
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
    before_change, after_change, after_check, delivered = handoffs("produce")[-4:]
    assert edit not in before_change["snapshot"]
    assert edit in after_change["snapshot"]
    assert edit in after_check["snapshot"]
    assert edit not in delivered["snapshot"]


def test_an_ad_put_together_again_from_the_same_scenes_is_not_made_twice(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    filmed_product_shots(producer, fake_model, product_page_url)

    producer.told("Put it together", ("assemble_ad", {}), ("assemble_ad", {}), "Here's your ad!")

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

    producer.told("Put it together", ("assemble_ad", {}), "Here's your ad!")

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


EXTEND_REAL_PHOTO = {
    "method": "extend",
    "continues_above": "Continue the backdrop above the photo.",
    "continues_below": "Continue the surface below the photo.",
}


def one_scene_started(
    producer: ScriptedProducer, fake: FakeModel, link: str, scene: dict[str, Any], *agent: Any
) -> None:
    """A one-scene product-shots ad planned, checked and its music made, its scene agent
    taking `agent`'s turns when its scene is started."""
    fake.respond("check_page", READABLE)
    fake.respond("fact_check", facts_ok(1))
    fake.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake.respond("scene_agent", *agent)
    producer.told(
        f"Make a product-shots ad for {link}",
        ("read_page", {"link": link, "target_seconds": None}),
        keep_legacy_silent_scenes([scene]),
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {"mood": "calm warm piano"}),
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Film the planned shot.", "quotes": [link]},
        ),
        "I'm making your ad.",
    )


def opened(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(read(key))) as picture:
        return picture.convert("RGB")


def test_a_real_photo_scene_can_crop_a_wide_photo_without_drawing_bands(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        REAL_PHOTO_SCENE,
        turn(
            calls=[
                ("use_real_photo", {}),
                ("use_real_photo", {"method": "crop", "focus_x": 60, "focus_y": 50}),
            ]
        ),
        turn(calls=[("give_up", {"reason": "Stop after fitting the picture for this test."})]),
    )
    producer.woken("I fitted the photo.")

    refusal, fitted_answer = results_of("use_real_photo")
    assert refusal.startswith("Refused:") and "crop or extend" in refusal
    assert not fitted_answer.startswith("Refused:")
    offered = [entry for entry in fake_model.turns_taken if entry.purpose == "scene_agent"][0]
    (tool,) = (item for item in offered.tools if item.name == "use_real_photo")
    schema = tool.arguments.model_json_schema()
    assert "method" in schema["required"]
    assert schema["properties"]["method"]["enum"] == ["crop", "extend"]
    picture = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    fitted = opened(picture.file)
    assert fitted.size == (assembly.FRAME_WIDTH, assembly.FRAME_HEIGHT)
    assert fitted.getcolors() == [(fitted.width * fitted.height, (236, 229, 206))]
    assert "extend_real_photo" not in paid_for()


def test_a_saved_photo_call_can_finish_without_a_fit_choice(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        REAL_PHOTO_SCENE,
        turn(calls=[("give_up", {"reason": "Stop after the saved fit for this test."})]),
    )
    step = SceneStep.objects.get(kind=SceneStep.Kind.SCENE_AGENT)
    checkpoint = ToolCall.objects.create(
        session=step.tool_call.session,
        job=step.scene.job,
        agent=scene_agent.AGENT,
        agent_fix=scene_agent.started(step),
        call_id="older-fit",
        tool="use_real_photo",
        arguments={"focus_x": 50},
    )

    producer.woken("The saved fit finished.")

    checkpoint.refresh_from_db()
    assert checkpoint.answer == "made"
    assert paid_for().count("extend_real_photo") == 1
    picture = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert (picture.sent or {})["form"]["feather_rows"] == 32


def test_a_real_photo_scene_can_name_what_continues_in_both_bands(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    above = "The pale wall continues upwards."
    below = "The dark tabletop continues downwards."
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        REAL_PHOTO_SCENE,
        turn(
            calls=[
                (
                    "use_real_photo",
                    {"method": "extend", "continues_above": above, "continues_below": below},
                )
            ]
        ),
        turn(calls=[("give_up", {"reason": "Stop after fitting the picture for this test."})]),
    )
    look = "Flat light, muted colours and a static camera."
    Job.objects.filter(session_id=producer.session_id).update(look=look)
    producer.woken("I fitted the photo.")

    (fill,) = handoffs("extend_real_photo")
    assert above in fill["prompt"] and below in fill["prompt"]
    assert look not in fill["prompt"]
    (answer,) = results_of("use_real_photo")
    assert "extension" in answer.lower() and "focus" in answer.lower()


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
    from .conftest import recorded
    from .test_scene_pictures import PICTURE_PASSES

    fake_model.respond(
        "check_scene_picture",
        {**PICTURE_PASSES, "physics": {"passes": passed, "says": "The mug's shadow is off."}},
    )
    form = {
        **SILENT_FILM["form"],
        "camera_move": f"{move}: track between the mug and its rim with background parallax",
        "light": "sunlight slowly travels across the glaze",
        "background": "the curtain ripples independently behind the mug",
        "lock_line": "The mug holds its position and keeps its exact shape",
    }
    framing = {"crop_x": 30, "crop_y": 60, "closeness": 2.0}
    filming = {"move": move, "form": form, **framing}
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        {**REAL_PHOTO_SCENE, "move": move},
        turn(calls=[("use_real_photo", EXTEND_REAL_PHOTO)]),
        turn(calls=[("film_silent", filming)]),
        turn(calls=[("show_close_frame", framing), ("film_silent", filming)]),
        turn(calls=[("film_silent", {**filming, "closeness": 2.1})]),
        turn(calls=[("film_silent", filming)]),
    )
    producer.woken("Scene 1 is filmed.")

    scene = Scene.objects.get(number=1)
    (picture,) = scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
    start = opened(picture.file)
    assert start.size == (assembly.FRAME_WIDTH, assembly.FRAME_HEIGHT)
    # The cream side photo (1,600 x 1,200) lies across the frame's width, 810 rows tall from
    # row 555, its own pixels kept away from the faded seams; the picture model drew only the
    # bands above and below.
    middle = start.crop((0, 555 + 40, assembly.FRAME_WIDTH, 555 + 810 - 40))
    assert middle.getcolors() == [(middle.width * middle.height, (236, 229, 206))]
    assert start.getpixel((10, 10)) != (236, 229, 206)
    assert start.getpixel((10, assembly.FRAME_HEIGHT - 10)) != (236, 229, 206)
    assert paid_for().count("extend_real_photo") == 1
    assert "draw_scene_picture" not in paid_for()
    assert (
        any(
            f"filmed starting picture {picture.pk} despite its failed check" in text
            for _, text in recorded(api, session_id)
        )
        is not passed
    )
    # The crop keeps 540 x 960 pixels around (30%, 60%) of the tall frame.
    (sent,) = handoffs("make_broll_clip")
    first, last = sent["starting_picture"], sent["end_picture"]
    whole, detail = (first, last) if move == "push in" else (last, first)
    assert whole == picture.file
    expected = start.crop((54, 672, 594, 1632)).resize(start.size, PIL.Image.Resampling.LANCZOS)
    assert PIL.ImageChops.difference(opened(detail), expected).getbbox() is None
    preview = ToolCall.objects.get(tool="show_close_frame")
    assert preview.pictures[1]["key"] == detail
    assert not preview.model_calls.exists()
    attempts = results_of("film_silent")
    assert len(attempts) == 4
    assert all("Call show_close_frame" in refused for refused in attempts[:3])
    for field in ("camera_move", "light", "background", "lock_line"):
        assert form[field].casefold() in sent["prompt"].casefold()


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
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        REAL_PHOTO_SCENE,
        turn(calls=[("use_real_photo", EXTEND_REAL_PHOTO)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.woken("Scene 1 is filmed.")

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
    one_scene_started(
        producer,
        fake_model,
        httpserver.url_for("/products/mug"),
        REAL_PHOTO_SCENE,
        turn(calls=[("use_real_photo", EXTEND_REAL_PHOTO)]),
        turn(calls=[("show_close_frame", {"closeness": 2.0})]),
        turn(calls=[("film_silent", {**SILENT_FILM, "move": "push in", "closeness": 2.0})]),
    )
    producer.woken("Scene 1 is filmed.")

    (sent,) = handoffs("make_broll_clip")
    first, close = opened(sent["starting_picture"]), opened(sent["end_picture"])
    # The square photo occupies rows 420..1499 of the tall frame at half resolution.
    # Its centred 540 x 960 close frame therefore reads the original pixels below.
    source_box = (540, 120, 1620, 2040)
    expected = photo.crop(source_box).resize(first.size, PIL.Image.Resampling.LANCZOS)
    assert PIL.ImageChops.difference(close, expected).getbbox() is None
    fitted_close = first.crop((270, 480, 810, 1440)).resize(
        first.size, PIL.Image.Resampling.LANCZOS
    )
    assert PIL.ImageChops.difference(close, fitted_close).getbbox() is not None


def test_a_pinned_shot_uses_the_matching_preview_the_agent_actually_saw(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    preview = ("show_close_frame", {"closeness": 2.0})
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        THREE_SCENES[0],
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[preview]),
        turn(calls=[preview]),
        BlockedBySafetyFilter("The second close frame was refused."),
        turn(calls=[("film_silent", {**SILENT_FILM, "move": "push in", "closeness": 2.0})]),
    )
    producer.woken("Scene 1 is filmed.")

    first, second = ToolCall.objects.filter(tool="show_close_frame")
    assert first.pictures[1]["key"] != second.pictures[1]["key"]
    (sent,) = handoffs("make_broll_clip")
    assert sent["end_picture"] == first.pictures[1]["key"]


def test_a_drawn_product_action_films_with_only_the_starting_frame(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    action = "The mug tips and water pours out of it."
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        {**THREE_SCENES[0], "shows": action, "move": "action"},
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("film_silent", {**SILENT_FILM, "move": "action"})]),
    )
    producer.woken("Scene 1 is filmed.")

    (sent,) = handoffs("make_broll_clip")
    starting = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert sent["starting_picture"] == starting.file
    assert sent.get("end_picture") is None
    assert action in sent["prompt"]


def test_a_shop_photo_films_from_one_frame_by_default_and_can_add_spare_seconds(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    form = {
        **SILENT_FILM["form"],
        "camera_move": "Slider: move from the whole mug to its handle as the wall shifts behind it",
        "light": "sunlight travels from left to right across the mug's rim",
        "background": "the curtain lifts and settles behind the mug",
        "action": "The hand reaches for the handle, turns the mug, then holds it facing the camera",
        "soundscape": "Quiet room tone and cloth rustling from the window",
    }
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        REAL_PHOTO_SCENE,
        turn(calls=[("use_real_photo", EXTEND_REAL_PHOTO)]),
        turn(
            calls=[
                (
                    "film_silent",
                    {
                        "form": {
                            **form,
                            "light": "not needed here",
                            "background": "Not needed here.",
                        }
                    },
                )
            ]
        ),
        turn(calls=[("film_silent", {"form": form, "spare_seconds": 2.5})]),
        turn(calls=[("film_silent", {"form": form, "spare_seconds": 1.5})]),
    )
    producer.woken("Scene 1 is filmed.")

    (sent,) = handoffs("make_broll_clip")
    starting = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert sent["starting_picture"] == starting.file
    assert sent.get("end_picture") is None
    assert sent["seconds"] == 7
    description, soundscape, music = sent["prompt"].splitlines()
    assert description.startswith(SILENT_SHOT_HEADING.format(shot=1))
    for box in ("frame_shows", "camera_move", "light", "background", "action"):
        assert form[box].casefold() in description.casefold()
    assert REAL_PHOTO_SCENE["shows"] in description
    assert soundscape.startswith(SILENT_SOUNDSCAPE_HEADING)
    assert form["soundscape"] in soundscape
    assert music == SILENT_MUSIC_LINE
    assert "Name at least one visible movement" in results_of("film_silent")[0]
    assert "spare_seconds" in results_of("film_silent")[1]


@pytest.mark.real_ffmpeg
def test_a_product_shot_keeps_its_edited_ending_in_the_default_cut(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    def film_with_end() -> Turn:
        end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
        return turn(calls=[("film_silent", {**SILENT_FILM, "end_picture": end.pk})])

    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        {**THREE_SCENES[0], "seconds": 3},
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(
            calls=[
                (
                    "make_end_picture",
                    {
                        "keep": ["The mug shape, handle and setting"],
                        "change": "The camera faces the mug's original printed mark squarely",
                        "anything_else": "not needed here",
                    },
                )
            ]
        ),
        film_with_end,
    )
    producer.woken("Scene 1 is filmed.")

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
    def change_the_scene() -> Turn:
        Scene.objects.filter(number=1).update(shows="The mug is tilted toward the camera.")
        return turn(
            calls=[
                (
                    "make_end_picture",
                    {
                        "keep": [],
                        "change": "The handle faces camera",
                        "anything_else": "not needed here",
                    },
                )
            ]
        )

    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        THREE_SCENES[0],
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        change_the_scene,
        turn(calls=[("give_up", {"reason": "I need a fresh view of the new pose."})]),
    )
    producer.woken("The scene needs a fresh starting picture.")

    assert "starting picture is out of date" in results_of("make_end_picture")[-1]
    assert "make_end_picture" not in paid_for()


def test_a_paid_end_edit_recovers_against_its_original_start_and_run(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, steps: HeldSteps
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES, WorkerStopped())
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        THREE_SCENES[0],
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(
            calls=[
                (
                    "make_end_picture",
                    {
                        "keep": [],
                        "change": "The handle faces the camera",
                        "anything_else": "not needed here",
                    },
                )
            ]
        ),
    )
    with pytest.raises(WorkerStopped):
        steps.run_held()

    call = ToolCall.objects.get(tool="make_end_picture")
    fixing = call.agent_fix
    old_run = call.scene_run
    assert fixing is not None and old_run is not None
    start = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert start.scene_id is not None
    # A newer run has started and the original scene is no longer current.
    newer = fixing.scene_runs.create(number=2, instruction="Turn the mug to face the window.")
    fixing.finished_at = timezone.now()
    fixing.save(update_fields=["finished_at"])
    Scene.objects.filter(pk=start.scene_id).update(shows="The mug faces the window.")
    ProducedItem.objects.create(
        job=start.job,
        scene=start.scene,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        version=start.version + 1,
        file=start.file,
    )

    run_scene_agent(fixing.step)

    edit = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    assert edit.made_from_id == start.pk
    old_run.refresh_from_db()
    newer.refresh_from_db()
    assert (old_run.end_pictures, newer.end_pictures) == (1, 0)
    assert paid_for().count("make_end_picture") == 1


def test_the_planned_small_photo_can_remain_the_real_starting_frame(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        {**REAL_PHOTO_SCENE, "photo": 1},
        turn(calls=[("use_real_photo", {"method": "crop"})]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.woken("Scene 1 is filmed.")

    assert not results_of("use_real_photo")[-1].startswith("Refused")
    assert not results_of("draw_silent_picture")
    assert Scene.objects.get(number=1).produced.filter(kind=ProducedItem.Kind.CLIP).exists()


def test_a_real_photo_with_a_blocked_background_is_reported_and_stays_in_the_plan(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.respond("extend_real_photo", BlockedBySafetyFilter("content_policy_violation"))
    reason = "the picture service's safety filter refused it"
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        REAL_PHOTO_SCENE,
        turn(calls=[("use_real_photo", EXTEND_REAL_PHOTO)]),
        turn(
            calls=[
                ("give_up", {"reason": f"The background couldn't be extended because {reason}."})
            ]
        ),
    )
    producer.woken("Scene 1 could not start on the planned photo.")

    (refusal,) = results_of("use_real_photo")
    assert refusal.startswith("Refused") and reason in refusal
    assert reason in str(handoffs("produce")[-1])
    assert any(
        "safety filter refused to look at library item 2" in text
        for _, text in recorded(api, session_id)
    )
    scene = Scene.objects.get(number=1)
    assert scene.silent is not None and scene.silent["start"] == "real photo"
    assert not scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert "draw_scene_picture" not in paid_for()


def test_an_ai_scene_cant_start_on_the_real_photo(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        THREE_SCENES[0],
        turn(calls=[("use_real_photo", {"method": "crop"})]),
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.woken("Scene 1 is filmed.")

    assert results_of("use_real_photo")[-1].startswith("Refused")
    assert "extend_real_photo" not in paid_for()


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

    producer.told("Put it together", ("assemble_ad", {}), "Here's your ad!")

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

    producer.told("Put it together", ("assemble_ad", {}), "Here's your ad!")

    (ad,) = Job.objects.get().produced.filter(kind=ProducedItem.Kind.FINISHED_AD)
    lengths = [round(cut["end"] - cut["start"], 3) for cut in ad.cuts]
    # Scene 1 plays its 2 s clip to its last beat; scene 2 isn't stretched to make up for
    # it (planned 5 s), so the ad ends about 2 seconds early, within a beat of 11 s.
    assert lengths[0] <= 2.0
    assert lengths[1] <= 5.0
    assert abs(ad.cuts[-1]["end"] - 11.0) <= 0.6


def test_the_shops_model_shows_as_photographed_with_no_portrait_and_no_swap(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    from .conftest import chat

    # Every page photo shows the shop's model wearing the product.
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        REAL_PHOTO_SCENE,
        turn(calls=[("use_real_photo", EXTEND_REAL_PHOTO)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.woken("Scene 1 is filmed.")

    assert Scene.objects.get(number=1).produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert not {"swap_face", "check_face_swap", "draw_person"} & set(paid_for())
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.PORTRAIT).exists()
    assert not any("face" in text.lower() for _, text in chat(api, session_id))
    assert not any("face" in text.lower() for _, text in recorded(api, session_id))


def test_an_ai_scene_drawn_from_the_models_photo_keeps_the_model(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        THREE_SCENES[0],
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.woken("Scene 1 is filmed.")

    assert Scene.objects.get(number=1).produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert not {"swap_face", "check_face_swap", "draw_person"} & set(paid_for())
    # Not even a "no presenter to swap in" notice: the model is meant to be there.
    assert not any("face" in text.lower() for _, text in recorded(api, session_id))


def test_a_presenter_left_from_a_person_talking_plan_is_not_swapped_onto_the_model(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    planned_product_shots(producer, fake_model, product_page_url, [REAL_PHOTO_SCENE])
    # The chat planned a person-talking ad first and made its presenter.
    job = Job.objects.get()
    ProducedItem.objects.create(
        job=job,
        kind=ProducedItem.Kind.PORTRAIT,
        file=job.product.photos.order_by("position")[0].file,
    )
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("use_real_photo", EXTEND_REAL_PHOTO)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.told(
        "Go on",
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {"mood": "calm warm piano"}),
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Film the planned shot.", "quotes": [product_page_url]},
        ),
        "I'm making your ad.",
    )
    producer.woken("Scene 1 is filmed.")

    assert Scene.objects.get(number=1).produced.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert not {"swap_face", "check_face_swap"} & set(paid_for())


MODEL_AND_MOOD = [REAL_PHOTO_SCENE, THREE_SCENES[0]]


def model_and_mood_filmed(producer: ScriptedProducer, fake: FakeModel, link: str) -> Job:
    """A two-scene product-shots ad filmed: scene 1 on the shop's side photo (library item 2),
    which shows their model, and scene 2 drawn from the front photo (item 1), which doesn't,
    with the side photo sent along as an extra view."""
    fake.respond("check_page", READABLE)
    fake.respond("fact_check", facts_ok(2))
    fake.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake.respond(
        "scene_agent",
        turn(calls=[("use_real_photo", EXTEND_REAL_PHOTO)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
    )
    fake.respond(
        "scene_agent",
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("film_silent", SILENT_FILM)]),
        turn(calls=[("keep_clip", {"try": 1, "still_wrong": ""})]),
    )
    producer.told(
        f"Make a product-shots ad for {link}",
        ("read_page", {"link": link, "target_seconds": None}),
        keep_legacy_silent_scenes(MODEL_AND_MOOD),
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {"mood": "calm warm piano"}),
        [
            (
                "start_scene_agent",
                {"scene": n, "instruction": "Film the planned shot.", "quotes": [link]},
            )
            for n in (1, 2)
        ],
        "I'm making your ad.",
    )
    producer.finished_meanwhile()
    producer.woken("Every scene is filmed.")
    job = Job.objects.get()
    side = job.product.library.get(number=2).source["photo"]
    job.product.photos.update(has_face=False)
    job.product.photos.filter(position=side).update(has_face=True)
    return job


def test_an_archived_model_swap_is_used_when_refilming_its_silent_scene(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    job = model_and_mood_filmed(producer, fake_model, product_page_url)
    assert "swap_face" not in paid_for()
    extensions = paid_for().count("extend_real_photo")
    # These are the saved fields and portrait of an earlier owner-approved swap.
    job.made_up_person = True
    job.save(update_fields=["made_up_person"])
    portrait = job.produced.create(
        kind=ProducedItem.Kind.PORTRAIT,
        file=job.product.photos.get(position=1).file,
    )
    producer.told("Keep the made-up model", "I'll keep that model.")

    fake_model.respond(
        "scene_agent",
        turn(calls=[("use_real_photo", {"method": "crop"})]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.told(
        "Go ahead",
        (
            "pass_note",
            {
                "scenes": [
                    {
                        "scene": 1,
                        "instruction": "Start again on the photo with the made-up person.",
                        "quotes": ["made-up model"],
                        "owner_asked": True,
                        "new_asked_change": "A made-up model replaces the shop's model.",
                    }
                ]
            },
        ),
        "Remaking scene 1.",
    )
    producer.steps_run("Scene 1 has the new model.")

    # The real-photo scene starts on the side photo with the made-up person swapped in.
    assert paid_for().count("swap_face") == 1
    assert paid_for().count("extend_real_photo") == extensions
    assert not results_of("use_real_photo")[-1].startswith("Refused")
    newest = (
        job.scenes.get(number=1)
        .produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
        .order_by("-pk")
        .first()
    )
    assert newest is not None
    (used,) = (newest.sent or {})["photos"]
    assert used["library_number"] == 2 and used["file"] != used["original_file"]
    swapped = job.product.library.get(file=used["file"])
    assert swapped.source["portrait"] == portrait.file
    clips = {
        scene.number: scene.produced.filter(kind=ProducedItem.Kind.CLIP).count()
        for scene in job.scenes.all()
    }
    assert clips == {1: 2, 2: 1}


PICTURE_FAILS = {
    **PICTURE_PASSES,
    "product_same": {"passes": False, "says": "The handle is cut off by the frame."},
}


@pytest.mark.parametrize("earlier_clip", [False, True])
def test_two_failed_fits_hand_the_scene_back_without_a_third_picture(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    earlier_clip: bool,
) -> None:
    reason = "The handle is cut off by the frame."
    fake_model.respond("check_scene_picture", PICTURE_FAILS, PICTURE_FAILS)
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        REAL_PHOTO_SCENE,
        turn(calls=[("use_real_photo", EXTEND_REAL_PHOTO)]),
        *([turn(calls=[("film_silent", SILENT_FILM)])] if earlier_clip else []),
        turn(
            calls=[
                ("use_real_photo", {**EXTEND_REAL_PHOTO, "focus_x": 40}),
                ("use_real_photo", {**EXTEND_REAL_PHOTO, "focus_x": 30}),
            ]
        ),
    )
    producer.woken("The framing still cuts off part of the mug.")

    scene = Scene.objects.get(number=1)
    assert scene.silent is not None and scene.silent["start"] == "real photo"
    first, second, third = results_of("use_real_photo")
    assert reason in first and reason in second
    assert third.startswith("Refused: the run ended.")
    assert len(handoffs("scene_agent")) == 2 + earlier_clip
    assert paid_for().count("extend_real_photo") == 2
    assert "draw_scene_picture" not in paid_for()
    producer_handoff = str(handoffs("produce")[-1])
    assert reason in producer_handoff and "drawn shot or another photo" in producer_handoff
    assert any("Scene 1" in text and reason in text for _, text in recorded(api, session_id))

    # Saved results still have the reason, but replay doesn't tell the scene agent to redraw.
    old = ToolCall.objects.filter(tool="use_real_photo", answer="made").latest("pk")
    directive = "The scene is an AI scene now: draw it with draw_silent_picture."
    old.result += (
        "\nlibrary item 2 can't start the scene: its picture failed its check twice. " + directive
    )
    old.save(update_fields=["result"])
    owner = "Try the same photo again"
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": reason})]))
    producer.told(
        owner,
        (
            "start_scene_agent",
            {"scene": 1, "instruction": "Keep the same photo.", "quotes": [owner]},
        ),
        "I'll try the same photo.",
    )
    producer.woken("The framing still cuts off part of the mug.")
    reread = str(handoffs("scene_agent")[-1]["conversation"])
    assert reason in reread
    assert directive not in reread
    old.refresh_from_db()
    assert directive in old.result
