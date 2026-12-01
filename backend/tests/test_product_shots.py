"""Product-shots ads (spec #767): silent scenes of the product with no presenter and no spoken
line, planned by the producer itself. Driven through the chat, with the producer and the
scene agents scripted and every outside service faked."""

import io
from typing import Any

import PIL.Image
import PIL.ImageChops
import pytest
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge.file_store import read
from agents import playbooks
from agents.models import ToolCall
from agents.scene_forms import SilentVideoForm, silent_video_prompt
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ClipFailed
from jobs import assembly, product_shots, real_photo, work
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.planning import END_CARD_SECONDS

from .conftest import (
    MUG_FRONT,
    NO_CHOICES,
    PRODUCT_PAGE,
    READABLE,
    ScriptedProducer,
    facts_ok,
    handoffs,
    paid_for,
    recorded,
    results_of,
    video,
)
from .test_h3_planning import h3_plan
from .test_producer_checks import failing
from .test_scene_face_swap import FACE_PASSES
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("historical_planning_tools"),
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


# The producer's choose_ad_style arguments for a product-shots ad.
CHOSEN = {
    "doubts": ["Is it beautiful enough to want?", "Will it last?"],
    "chosen_doubt": "Is it beautiful enough to want?",
    "style": "product shots",
    "reason": "Your mug sells on its looks, so it's shown at its best.",
    "owner_asked": True,
}


def plan(scenes: list[dict[str, Any]] = THREE_SCENES, **changes: Any) -> dict[str, Any]:
    """The producer's plan_product_shots arguments."""
    return {
        "story": "A hand-thrown mug, made one at a time, at its best in morning light.",
        "built_on": "Each mug is thrown by hand, so no two are the same.",
        "scenes": scenes,
        "music_mood": "calm warm piano",
        "product_name": "Stoneware Mug",
        "product_colour": "white",
        "end_card_line": "Hand-thrown, holds 350 ml, dishwasher safe.",
        "end_card_price": "$24.00",
        **changes,
    }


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
    "move": "push in",
    "crop_x": 50,
    "crop_y": 50,
    "form": {
        "frame_shows": "A white mug on pale stone in morning light.",
        "product": "a white glazed stoneware mug with a round handle",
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
        ("choose_ad_style", CHOSEN),
        ("plan_product_shots", plan(scenes)),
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
        ("choose_ad_style", CHOSEN),
        ("plan_product_shots", plan()),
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


def test_a_product_shots_ad_is_planned_by_the_producer_and_filmed_with_no_person_and_no_line(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    filmed_product_shots(producer, fake_model, product_page_url)

    job = Job.objects.get()
    assert job.ad_style == "product_shots"
    assert job.shots_plan["built_on"] == "Each mug is thrown by hand, so no two are the same."
    scenes = list(job.scenes.order_by("number"))
    assert [scene.kind for scene in scenes] == [Scene.Kind.SILENT] * 3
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
    filmed = silent_video_prompt(SilentVideoForm(**SILENT_FILM["form"]), "push in")
    assert [sent["prompt"] for sent in handoffs("make_broll_clip")] == [filmed] * 3
    # Each starting picture is drawn by the B-roll path from the photos alone, no shared place.
    for drawn in handoffs("draw_scene_picture"):
        assert SILENT_PICTURE["form"]["setting"].casefold() in drawn["prompt"].casefold()
    # Each clip is filmed between its starting picture and a crop of it: both ends pinned.
    for clip in job.produced.filter(kind=ProducedItem.Kind.CLIP):
        assert clip.sent is not None and clip.sent["end_picture"] is not None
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
    assert planning not in later[-1]["snapshot"]
    assert starting not in later[-1]["snapshot"]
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


def test_an_unsupported_overlay_is_reported_and_music_can_still_be_made(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)
    wrong = facts_ok(1, 2, 3)
    wrong["lines"][1] = {
        "scene": 2,
        "verdict": "wrong",
        "wrong": "line",
        "problem": "The page doesn't say how much it holds in ounces.",
        "page_says": "Holds 350 ml.",
    }
    fake_model.respond("fact_check", wrong)

    producer.told(
        "Go on",
        ("run_planning_checks", NO_CHOICES),
        ("create_music", {"mood": "calm warm piano"}),
        "I'll fix scene 2's overlay.",
    )

    # The overlay was checked against the page, not a spoken line.
    (checked,) = handoffs("fact_check")
    assert [line["overlay"] for line in checked["lines"]] == [
        "Hand-thrown",
        "Holds 350 ml",
        None,
    ]
    assert "Scene 2" in results_of("run_planning_checks")[-1]
    assert results_of("create_music")[-1].startswith("Made the music")
    assert any("Scene 2" in text for _, text in recorded(api, session_id))


@pytest.mark.parametrize("was_wrong", [False, True])
def test_editing_a_silent_scene_rechecks_the_changed_overlay(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, was_wrong: bool
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)
    first = (
        failing(2, "Its overlay lacks support.", passing=(1, 3)) if was_wrong else facts_ok(1, 2, 3)
    )
    fake_model.respond("fact_check", first, facts_ok(2))

    producer.told(
        "Check it and change scene 2 to Dishwasher safe.",
        ("run_planning_checks", NO_CHOICES),
        ("edit_scene", {"scene": 2, "overlay": "Dishwasher safe", "owner_asked": True}),
        ("run_planning_checks", NO_CHOICES),
        "Done.",
    )

    assert results_of("run_planning_checks")[-1].startswith("The checks passed")
    _, second = handoffs("fact_check")
    (edited,) = second["lines"]
    assert (edited["scene"], edited["overlay"]) == (2, "Dishwasher safe")


def test_a_longer_ad_with_more_scenes_is_planned_and_a_new_plan_replaces_the_old(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)
    five = [{**THREE_SCENES[n % 3], "seconds": 5.5} for n in range(5)]

    producer.told(
        "Make it 30 seconds with 5 scenes",
        ("plan_product_shots", plan(five)),
        "Here's the longer plan.",
    )

    job = Job.objects.get()
    assert job.scenes.count() == 5
    assert product_shots.ad_seconds(job) == 30.5  # 5 x 5.5 s and the 3 s end card
    assert job.target_seconds is None  # the owner's own target is kept
    assert Scene.with_removed.filter(job=job, removed_at__isnull=False).count() == 3


def test_a_plan_naming_a_photo_the_library_does_not_hold_is_refused(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.respond("check_page", READABLE)
    bad = [{**THREE_SCENES[0], "photo": 9}]

    producer.told(
        f"Make a product-shots ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("choose_ad_style", CHOSEN),
        ("plan_product_shots", plan(bad)),
        "I'll fix the plan.",
    )

    assert results_of("plan_product_shots")[-1].startswith("Refused")
    assert not Job.objects.get().scenes.exists()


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


def test_the_ad_is_not_planned_again_while_a_scene_is_being_made(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)
    scene = Job.objects.get().scenes.get(number=2)
    SceneStep.objects.create(
        scene=scene,
        kind=SceneStep.Kind.SCENE_AGENT,
        status=SceneStep.Status.RUNNING,
        tool_call=ToolCall.objects.get(tool="plan_product_shots"),
    )

    producer.told(
        "Make it 30 seconds",
        ("plan_product_shots", plan([{**THREE_SCENES[0], "seconds": 7}] * 4)),
        ("plan_ad", {}),
        "I'll plan it again once scene 2 is ready.",
    )

    assert "scene 2 is still being made" in results_of("plan_product_shots")[-1]
    assert results_of("plan_ad")[-1].startswith("Refused")
    job = Job.objects.get()
    assert job.scenes.count() == 3
    assert job.ad_style == "product_shots"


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
        turn(calls=[("film_silent", SILENT_FILM)]),
        turn(calls=[("give_up", {"reason": "The video model refused the clip."})]),
    )

    producer.told(
        f"Make a product-shots ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("choose_ad_style", CHOSEN),
        ("plan_product_shots", plan(THREE_SCENES[:1])),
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


def test_the_style_is_chosen_from_the_buyers_doubt_and_kept_for_the_developer(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.respond("check_page", READABLE)
    chosen = {**CHOSEN, "owner_asked": False}

    producer.told(
        f"Make an ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("choose_ad_style", chosen),
        "Product shots: your mug sells on its looks.",
    )

    job = Job.objects.get()
    assert job.ad_style == "product_shots"
    assert job.style_choice == {
        "doubts": chosen["doubts"],
        "chosen": chosen["chosen_doubt"],
        "style": "product_shots",
        "why": chosen["reason"],
        "owner_asked": False,
    }
    told = results_of("choose_ad_style")[-1]
    assert '"Product shots"' in told and "plan_product_shots" in told


def test_a_doubt_not_among_those_named_is_refused(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.respond("check_page", READABLE)

    producer.told(
        f"Make an ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("choose_ad_style", {**CHOSEN, "chosen_doubt": "Is it cheap?"}),
        "Let me choose again.",
    )

    assert results_of("choose_ad_style")[-1].startswith("Refused")
    assert Job.objects.get().style_choice == {}


def test_asking_for_a_person_talking_instead_switches_the_style_and_plans_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)

    producer.told(
        "Make it a person talking instead",
        (
            "choose_ad_style",
            {**CHOSEN, "style": "person talking", "reason": "You asked for a person."},
        ),
        "Person talking, as you asked.",
    )

    job = Job.objects.get()
    assert job.ad_style == "person_talking"
    assert job.shots_plan == {}
    assert job.target_seconds is None
    assert "earlier plan was taken out" in results_of("choose_ad_style")[-1]
    assert "plan_ad" in results_of("choose_ad_style")[-1]

    fake_model.respond("plan_ad", h3_plan())
    producer.told("Go on", ("plan_ad", {}), "Here's the person-talking plan.")

    job = Job.objects.get()
    assert [scene.kind for scene in job.scenes.order_by("number")] == [
        each["kind"] for each in h3_plan()["plan"]["scenes"]
    ]
    assert job.target_seconds is None


def test_a_chat_pinned_to_person_talking_never_makes_product_shots(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, session_id: str
) -> None:
    Session.objects.filter(pk=session_id).update(pinned_ad_style="person_talking")
    fake_model.respond("check_page", READABLE)

    producer.told(
        f"Make an ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("choose_ad_style", {**CHOSEN, "owner_asked": False}),
        ("plan_product_shots", plan()),
        "I'll plan a person talking.",
    )

    assert "Person talking" in results_of("choose_ad_style")[-1]
    assert results_of("plan_product_shots")[-1].startswith("Refused")
    assert Job.objects.get().ad_style == "person_talking"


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
        music_seconds: float, ad_seconds: float, speech: list[tuple[float, float]]
    ) -> str:
        spoken.append(list(speech))
        return fit_the_music(music_seconds, ad_seconds, speech)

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
    producer.told("Put it together", ("assemble_ad", {}), "Here's your ad!")
    edit = playbooks.read("edit")
    before_assembly, delivered = handoffs("produce")[-2:]
    assert edit in before_assembly["snapshot"]
    assert edit not in delivered["snapshot"]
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
        ("choose_ad_style", CHOSEN),
        ("plan_product_shots", plan([scene])),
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
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        {**REAL_PHOTO_SCENE, "move": move},
        turn(calls=[("use_real_photo", {"focus_x": 50, "focus_y": 50})]),
        turn(calls=[("film_silent", {"move": move, "form": form, "crop_x": 30, "crop_y": 60})]),
    )
    producer.woken("Scene 1 is filmed.")

    scene = Scene.objects.get(number=1)
    (picture,) = scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE)
    start = opened(picture.file)
    assert start.size == (assembly.FRAME_WIDTH, assembly.FRAME_HEIGHT)
    # The cream side photo (1,600 x 1,200) lies across the frame's width, 810 rows tall from
    # row 555, its own pixels kept away from the faded seams; the picture model drew only the
    # bands above and below.
    middle = start.crop((0, 555 + 30, assembly.FRAME_WIDTH, 555 + 810 - 30))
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
    # The crop keeps 432 x 768 pixels around (30%, 60%) of the tall frame.
    (sent,) = handoffs("make_broll_clip")
    first, last = sent["starting_picture"], sent["end_picture"]
    whole, detail = (first, last) if move == "push in" else (last, first)
    assert whole == picture.file
    expected = start.crop((108, 768, 540, 1536)).resize(start.size, PIL.Image.Resampling.LANCZOS)
    assert PIL.ImageChops.difference(opened(detail), expected).getbbox() is None
    for field in ("camera_move", "light", "background", "lock_line"):
        assert form[field].casefold() in sent["prompt"].casefold()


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
        turn(calls=[("use_real_photo", {})]),
        turn(calls=[("film_silent", SILENT_FILM)]),
    )
    producer.woken("Scene 1 is filmed.")

    (sent,) = handoffs("make_broll_clip")
    first, close = opened(sent["starting_picture"]), opened(sent["end_picture"])
    # The square photo occupies rows 420..1499 of the tall frame at half resolution.
    # Its centred 432 x 768 close frame therefore reads the original pixels below.
    source_box = (648, 312, 1512, 1848)
    expected = photo.crop(source_box).resize(first.size, PIL.Image.Resampling.LANCZOS)
    assert PIL.ImageChops.difference(close, expected).getbbox() is None
    fitted_close = first.crop((324, 576, 756, 1344)).resize(
        first.size, PIL.Image.Resampling.LANCZOS
    )
    assert PIL.ImageChops.difference(close, fitted_close).getbbox() is not None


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
        turn(calls=[("use_real_photo", {})]),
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
        turn(calls=[("use_real_photo", {})]),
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
        turn(calls=[("use_real_photo", {})]),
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
        job=job, kind=ProducedItem.Kind.PORTRAIT, file=job.photos.order_by("position")[0].file
    )
    fake_model.respond("fact_check", facts_ok(1))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("use_real_photo", {})]),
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
MADE_UP = {"gender": "woman", "looks": "late twenties, warm smile"}


def model_and_mood_filmed(producer: ScriptedProducer, fake: FakeModel, link: str) -> Job:
    """A two-scene product-shots ad filmed: scene 1 on the shop's side photo (library item 2),
    which shows their model, and scene 2 drawn from the front photo (item 1), which doesn't,
    with the side photo sent along as an extra view."""
    fake.respond("check_page", READABLE)
    fake.respond("fact_check", facts_ok(2))
    fake.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake.respond(
        "scene_agent",
        turn(calls=[("use_real_photo", {})]),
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
        ("choose_ad_style", CHOSEN),
        ("plan_product_shots", plan(MODEL_AND_MOOD)),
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
    side = job.library.get(number=2).source["photo"]
    job.photos.update(has_face=False)
    job.photos.filter(position=side).update(has_face=True)
    return job


def test_a_made_up_person_asked_for_is_swapped_into_the_scenes_that_show_the_model(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
) -> None:
    # The fake face swap answers with a 72-pixel-wide picture.
    monkeypatch.setattr(real_photo, "SMALLEST_WIDTH", 50)
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    job = model_and_mood_filmed(producer, fake_model, product_page_url)
    assert "swap_face" not in paid_for()
    asked = "Use a made-up model instead of the one in my photos"
    producer.told(
        asked, ("make_up_a_person", {**MADE_UP, "quotes": [asked]}), "I've made a new model."
    )

    # Scene 1 starts on the model's photo; scene 2's picture was drawn with it as an extra
    # view, so both are named.
    told = results_of("make_up_a_person")[-1]
    assert "Scenes 1, 2 show" in told and "pass_note" in told
    assert paid_for().count("draw_person") == 1
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    rows = api.get(f"/api/sessions/{producer.session_id}/messages/").json()
    [shown] = [
        row
        for row in rows
        if any(picture["url"].endswith(portrait.file) for picture in row["attachments"])
    ]
    assert shown["ad"] == shown["attachments"][0]["ad"] == job.number

    fake_model.respond(
        "scene_agent",
        turn(calls=[("use_real_photo", {})]),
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
    swapped = job.library.get(file=used["file"])
    assert swapped.source["portrait"] == portrait.file
    clips = {
        scene.number: scene.produced.filter(kind=ProducedItem.Kind.CLIP).count()
        for scene in job.scenes.all()
    }
    assert clips == {1: 2, 2: 1}


def test_a_second_ask_for_a_made_up_person_is_pointed_to_remaking_them(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    model_and_mood_filmed(producer, fake_model, product_page_url)
    asked = "Use a made-up model instead"
    producer.told(asked, ("make_up_a_person", {**MADE_UP, "quotes": [asked]}), "Done.")
    again = "Make her older"
    producer.told(
        again,
        ("make_up_a_person", {**MADE_UP, "looks": "in her fifties", "quotes": [again]}),
        "OK.",
    )

    told = results_of("make_up_a_person")[-1]
    assert told.startswith("Refused") and "remake_person" in told
    assert paid_for().count("draw_person") == 1


def test_a_made_up_person_with_no_scene_showing_the_model_remakes_nothing(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = model_and_mood_filmed(producer, fake_model, product_page_url)
    job.photos.update(has_face=False)
    asked = "Use a made-up model instead"
    producer.told(asked, ("make_up_a_person", {**MADE_UP, "quotes": [asked]}), "Done.")

    assert "nothing is made again" in results_of("make_up_a_person")[-1]
    assert job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).exists()


def test_a_made_up_person_is_refused_in_a_person_talking_ad(
    producer: ScriptedProducer, fake_model: FakeModel, planned: None
) -> None:
    asked = "Plan it"
    producer.told(
        asked, ("make_up_a_person", {**MADE_UP, "quotes": [asked]}), "There's a presenter."
    )

    told = results_of("make_up_a_person")[-1]
    assert told.startswith("Refused") and "person-talking" in told
    assert not Job.objects.get().made_up_person


def test_a_made_up_person_is_refused_without_the_owner_asking(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    planned_product_shots(producer, fake_model, product_page_url, THREE_SCENES)

    producer.told(
        "Go on",
        ("make_up_a_person", {**MADE_UP, "quotes": ["use a made-up model"]}),
        "OK.",
    )

    assert results_of("make_up_a_person")[-1].startswith("Refused")
    assert "draw_person" not in paid_for()


PICTURE_FAILS = {
    **PICTURE_PASSES,
    "product_same": {"passes": False, "says": "The handle is cut off by the frame."},
}


def test_a_real_photo_scene_reports_failed_checks_and_stays_on_the_real_photo(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
) -> None:
    reason = "The handle is cut off by the frame."
    fake_model.respond("check_scene_picture", PICTURE_FAILS, PICTURE_FAILS)
    one_scene_started(
        producer,
        fake_model,
        product_page_url,
        REAL_PHOTO_SCENE,
        turn(calls=[("use_real_photo", {"focus_x": 50, "focus_y": 50})]),
        turn(calls=[("use_real_photo", {"focus_x": 40, "focus_y": 50})]),
        turn(calls=[("draw_silent_picture", SILENT_PICTURE)]),
        turn(calls=[("give_up", {"reason": reason})]),
    )
    producer.woken("The framing still cuts off part of the mug.")

    scene = Scene.objects.get(number=1)
    assert scene.silent is not None and scene.silent["start"] == "real photo"
    assert all(reason in result for result in results_of("use_real_photo"))
    assert results_of("draw_silent_picture")[-1].startswith("Refused")
    assert "draw_scene_picture" not in paid_for()
    assert reason in str(handoffs("produce")[-1])
    assert any("Scene 1" in text and reason in text for _, text in recorded(api, session_id))

    # Saved results still have the reason, but replay doesn't tell the scene agent to redraw.
    old = ToolCall.objects.filter(tool="use_real_photo").latest("pk")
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
