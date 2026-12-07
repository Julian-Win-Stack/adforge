"""Film mixed plans through the Producer's chat and inspect the actual model inputs."""

from typing import Any

import pytest
from django.db.models.signals import post_save
from rest_framework.test import APIClient

from agents import tasks
from agents.models import ToolCall
from agents.scene_agent.draw_starting_picture import SHOP_MODEL_PROMPT
from agents.scene_prompts import (
    LIP_SYNC_LINE,
    NO_SILENT_VOCALS,
    OFF_CAMERA_VOICE,
    ONE_SHOT,
    PRODUCT_DESIGN_LINE,
    REFERENCE_END,
)
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs import colours
from jobs.models import Job, ProducedItem, Scene
from jobs.plan_form import EARLIER_PRESENTER

from .conftest import (
    NO_CHOICES,
    ScriptedProducer,
    facts_ok,
    handoffs,
    paid_for,
    results_of,
)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_restarts import WorkerStopped, the_worker_stops
from .test_product_shots import opened
from .test_scene_face_swap import FACE_PASSES
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, free_plan_from, plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

AD_LOOK = "Soft side light, muted colours and a steady handheld camera."
CLIP_LOOK = "Handheld phone footage,  soft window light, neutral colours and natural texture."
SHOP_MODEL = "The shop's model from library photo 1 lifts the mug at the window."
FACELESS = "A hand lifts the same mug in the window light, with the face out of frame."
MODEL_PICK = {
    "library_item": 1,
    "take": "Keep the person, clothes, setting and mug.",
    "whole_shop_model": True,
}


def _write(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    link: str,
    arguments: dict[str, Any],
    *,
    owner_request: str = "",
) -> None:
    write_through_chat(producer, fake_model, link, arguments, owner_request=owner_request)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


def _work(producer: ScriptedProducer, *calls: tuple[str, dict[str, Any]]) -> None:
    producer.told("Go ahead with those shots.", list(calls), "The scene work is underway.")
    producer.steps.run_held()


def _kept(scene: Scene) -> ProducedItem:
    assert scene.status == Scene.Status.FINISHED
    return scene.produced.get(kind=ProducedItem.Kind.CLIP)


def test_a_music_only_scene_without_a_planned_photo_or_colour_can_be_filmed(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    action = "Steam rises from the mug while the glaze catches the light."
    scene = MIXED_SCENES[2] | {"shows": action, "start_photo": None, "starts_from": "drawn"}
    _write(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[scene], person=None, voice=None, product_colour=None),
    )
    fake_model.respond("fact_check", facts_ok(1))
    producer.told("Check the plan.", ("run_planning_checks", NO_CHOICES), "The plan is checked.")
    assert "checks passed" in results_of("run_planning_checks")[-1]

    _work(producer, draw(description=action))
    _work(producer, film(description=action))
    producer.told("Use this clip.", keep(1), "The clip is kept.")
    job = Job.objects.get()
    assert not job.product_colour
    clip = _kept(job.scenes.get())
    assert clip.sent is not None and clip.sent["colour"] == colours.NONE
    assert action in clip.sent["prompt"] and NO_SILENT_VOCALS in clip.sent["prompt"]
    assert not handoffs("extend_real_photo")


def test_imagined_shots_with_a_hand_and_a_faceless_person_film_without_a_presenter(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    hand = "A hand slides the mug into the light beside a table setting."
    person = "A person lifts the mug to the window light, framed from the shoulders down."
    scenes = [
        MIXED_SCENES[2] | {"shows": shows, "starts_from": "drawn", "start_photo": None}
        for shows in (hand, person)
    ]
    arguments = plan(scenes=scenes, person=None, voice=None)
    _write(producer, fake_model, product_page_url, arguments)
    saved = ToolCall.objects.get(tool="write_plan")
    assert saved.arguments["scenes"] == free_plan_from(arguments)["scenes"]
    assert "Saved 2 scenes" in results_of("write_plan")[-1]
    assert "photo_check" not in handoffs("produce")[-1]["snapshot"]
    owner_scenes = api.get(f"/api/sessions/{producer.session_id}/scenes/")
    assert owner_scenes.status_code == 200
    assert "photo_check" not in owner_scenes.content.decode()

    _work(producer, draw(1, description=hand), draw(2, description=person))
    _work(producer, film(1, description=hand), film(2, description=person))
    producer.told("Keep both.", [keep(1), keep(2)], "Both are kept.")

    job = Job.objects.get()
    assert not job.cast
    assert not job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).exists()
    for scene, shows in zip(job.scenes.order_by("number"), (hand, person), strict=True):
        clip = _kept(scene)
        assert scene.people == []
        assert clip.sent and shows in clip.sent["prompt"] and not clip.sent.get("end_picture")
        assert clip.ruling and clip.ruling["verdict"] == "pass"


def _shop_model_page(fake_model: FakeModel) -> None:
    Job.objects.get().product.library.filter(number=1).update(
        alone="no", label="The shop model with the mug."
    )
    fake_model.answer_unscripted(
        "pick_side_photos",
        lambda _: {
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


@pytest.mark.parametrize("case", ["saved-using", "edit", "fallback", "resume-refusal"])
def test_a_shop_model_redraw_keeps_its_setting_or_films_a_faceless_alternate(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, case: str
) -> None:
    scene = MIXED_SCENES[2] | {"shows": SHOP_MODEL, "starts_from": "drawn", "start_photo": None}
    _write(producer, fake_model, product_page_url, plan(scenes=[scene], person=None, voice=None))
    _shop_model_page(fake_model)
    if case == "saved-using":
        Scene.objects.update(purpose="", people=None, on_screen="using")

    fallback = case in {"fallback", "resume-refusal"}
    if fallback:
        fake_model.respond("draw_scene_picture", BlockedBySafetyFilter("content_policy_violation"))
    producer.told(
        "Redraw the shop model.", draw(description=SHOP_MODEL, picks=[MODEL_PICK]), "Drawing."
    )
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    if case == "resume-refusal":
        failure = the_worker_stops(
            post_save,
            ModelCall,
            when=lambda call: (
                call.purpose == "draw_scene_picture" and call.outcome == ModelCall.Outcome.FAILED
            ),
            after_commit=True,
        )
        with failure, pytest.raises(WorkerStopped):
            producer.steps.run_held()
        tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()
    if fallback:
        assert "faceless person" in recent_results(fake_model)[-1].text
        _work(
            producer,
            draw(
                description=FACELESS, picks=[{"library_item": 2, "take": "Copy the mug's glaze."}]
            ),
        )
    if case == "edit":
        _work(
            producer,
            (
                "edit_scene_picture",
                {"scene": 1, "keep": ["the setting"], "change": "Frame the hand more closely."},
            ),
        )
    action = FACELESS if fallback else SHOP_MODEL
    _work(producer, film(description=action))
    producer.told("Keep this shot.", keep(1), "The scene is filmed.")

    scene_row = Scene.objects.get()
    photo = scene_row.job.product.photos.get(position=1).file
    first, *remaining = handoffs("draw_scene_picture")
    assert first["pictures"][0] == photo
    assert MODEL_PICK["take"] in first["prompt"]
    clip = _kept(scene_row)
    assert clip.sent and action in clip.sent["prompt"] and not clip.sent.get("end_picture")
    assert not scene_row.job.produced.filter(kind=ProducedItem.Kind.ROOM_ALONE).exists()
    picture = clip.picture
    assert picture is not None and picture.sent is not None
    if case == "edit":
        (second,) = remaining
        assert picture.sent["edited_from"] is not None and second["pictures"][0] != photo
    if fallback:
        (second,) = remaining
        assert photo not in second["pictures"] and FACELESS in second["prompt"]
        assert [entry["library_number"] for entry in picture.sent["photos"]] == [2]
        assert picture.sent["shop_model_fallback"] == [1]


@pytest.mark.parametrize("slot", ["text", "real-photo", "cast", "product-alone"])
def test_a_whole_shop_model_flag_is_cleared_in_other_free_plan_slots(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, slot: str
) -> None:
    scene = MIXED_SCENES[2] | {"shows": SHOP_MODEL, "start_photo": None}
    request = ""
    if slot == "real-photo":
        scene["start_photo"] = 2
    elif slot == "cast":
        scene["saved_person_in_shot"] = True
    elif slot == "text":
        request = "Use a text-only screen for the care instructions."
        scene.update(on_screen="text", shows="Care instructions on screen.")
    _write(producer, fake_model, product_page_url, plan(scenes=[scene]), owner_request=request)
    if slot != "product-alone":
        _shop_model_page(fake_model)

    redraw = draw(description=SHOP_MODEL, picks=[MODEL_PICK])
    if slot == "cast":
        producer.told("Try the draw before making the cast portrait.", redraw, "No draw yet.")
        answer = results_of("draw_scene_picture")[-1]
        assert answer.startswith("Refused:") and "Use create_person" in answer
        assert not producer.steps.held
        assert not handoffs("draw_scene_picture")
        producer.told("Create the cast portrait.", ("create_person", {"name": EARLIER_PRESENTER}))

    _work(producer, redraw)
    answer = results_of("draw_scene_picture")[-1]
    assert answer.startswith("Started")
    assert "Code cleared whole_shop_model for library photo 1" in answer
    [picture_request] = handoffs("draw_scene_picture")
    assert SHOP_MODEL_PROMPT not in picture_request["prompt"]
    assert picture_request["details"]["whole_shop_model_numbers"] == []
    assert recent_results(fake_model)[-1].pictures


@pytest.mark.parametrize("look", [None, AD_LOOK], ids=["without-look", "with-look"])
def test_a_mixed_ad_films_talking_product_voice_over_and_real_photo_scenes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, look: str | None
) -> None:
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    arguments = plan(**({"look": look, "clip_look": CLIP_LOOK} if look else {}))
    _write(producer, fake_model, product_page_url, arguments)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    producer.told(
        "Go ahead and film.",
        ("read_ad", {"scene": None}),
        ("run_planning_checks", NO_CHOICES),
        ("create_person", {"name": "presenter"}),
        "The plan and presenter are ready.",
    )
    assert (AD_LOOK in results_of("read_ad")[-1]) == (look is not None)
    job = Job.objects.get()
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT, cast_name="presenter")
    crop = ("use_shop_photo", {"scene": 3, "library_item": 2, "method": "crop"})
    actions = [str(scene["shows"]) for scene in MIXED_SCENES]
    _work(producer, draw(1, description=actions[0]), draw(2, description=actions[1]), crop)
    _work(
        producer,
        (
            "edit_scene_picture",
            {"scene": 1, "change": "Straighten the cloth on the table.", "keep": ["the person"]},
        ),
    )
    _work(
        producer,
        ("make_end_picture", {"scene": 1, "change": "The mug is lifted.", "keep": ["the person"]}),
    )
    end = job.produced.get(kind=ProducedItem.Kind.END_PICTURE)
    description = "Live-action. A medium close-up of the presenter beside the window."
    _work(
        producer,
        film(
            1,
            description=description,
            camera={
                "term": "Push In",
                "start_framing": "medium close-up",
                "end_framing": "close-up of the mug",
                "size": "small",
            },
            actions=actions[0],
            end_picture=end.pk,
            end_picture_reason="Match the final pose.",
        ),
        film(2, description=actions[1]),
        film(3, description=actions[2]),
    )
    producer.told("Keep all three clips.", [keep(1), keep(2), keep(3)], "All three are kept.")

    scenes = list(job.scenes.order_by("number"))
    talking, voice_over, silent = [_kept(scene) for scene in scenes]
    assert [scene.sound for scene in scenes] == ["speaking", "voice_over", "music"]
    assert [scene.people for scene in scenes] == [["presenter"], [], []]
    assert talking.sent and voice_over.sent and silent.sent
    assert talking.sent["end_picture"]["file"] == end.file
    assert LIP_SYNC_LINE in talking.sent["prompt"]
    assert OFF_CAMERA_VOICE in voice_over.sent["prompt"]
    assert LIP_SYNC_LINE not in voice_over.sent["prompt"]
    assert scenes[0].line in talking.sent["prompt"] and scenes[1].line in voice_over.sent["prompt"]
    assert NO_SILENT_VOCALS in silent.sent["prompt"]
    for clip in (talking, voice_over, silent):
        assert clip.sent is not None
        shot, soundscape, music = clip.sent["prompt"].splitlines()
        assert shot.startswith("integrated_multimodal_description: [Shot 1] ")
        assert ONE_SHOT in shot
        assert shot.endswith(CLIP_LOOK) is (look is not None)
        assert soundscape.startswith("overall_soundscape: ")
        assert music == "non_diegetic_music: N/A"
    shot = talking.sent["prompt"].splitlines()[0]
    ordered = [
        description,
        "[Push In] from medium close-up to close-up of the mug, small amplitude.",
        ONE_SHOT,
        actions[0],
        LIP_SYNC_LINE,
        REFERENCE_END,
        PRODUCT_DESIGN_LINE,
    ]
    positions = [shot.index(part) for part in ordered]
    assert positions == sorted(positions)
    assert (
        silent.picture is not None
        and silent.sent["starting_picture"]["file"] == silent.picture.file
    )
    assert opened(silent.picture.file).getpixel((540, 960)) == (236, 229, 206)
    first, product, edited = handoffs("draw_scene_picture")
    assert portrait.file in first["pictures"] and portrait.file not in product["pictures"]
    assert scenes[2].job.product.photos.get(position=2).has_face
    for request in [
        first,
        product,
        edited,
        *handoffs("make_end_picture"),
    ]:
        assert str(request["prompt"]).endswith(AD_LOOK) == (look is not None)
    assert all(AD_LOOK not in request["prompt"] for request in handoffs("make_broll_clip"))

    if look is not None:
        changed_look = "Clear daylight, neutral colours and a locked camera."
        producer.told(
            "Keep the footage and change the look for anything we make next.",
            (
                "write_plan",
                free_plan_from(
                    arguments
                    | {
                        "scenes": [
                            scene | {"same_as": number}
                            for number, scene in enumerate(MIXED_SCENES, 1)
                        ],
                        "look": changed_look,
                        "clip_look": "",
                    }
                ),
            ),
            ("read_ad", {"scene": None}),
            "That look is saved for the next shots.",
        )
        assert changed_look in results_of("read_ad")[-1]
        assert list(
            job.produced.filter(kind=ProducedItem.Kind.CLIP)
            .order_by("scene__number")
            .values_list("pk", flat=True)
        ) == [talking.pk, voice_over.pk, silent.pk]
        producer.told(
            "Set a new room for scene one.",
            ("set_place", {"scene": 1, "new_place": "A kitchen with a table by the window."}),
            "The place is ready.",
        )
        place = job.produced.get(kind=ProducedItem.Kind.SCENE_ROOM)
        _work(
            producer,
            draw(
                1,
                description=actions[0],
                picks=[{"picture": place.pk, "take": "Use this setting."}],
            ),
        )
        _work(producer, film(1, description=actions[0]))
        for purpose in ("draw_scene_room", "draw_scene_picture"):
            assert str(handoffs(purpose)[-1]["prompt"]).endswith(changed_look)
        refilm_prompt = handoffs("make_broll_clip")[-1]["prompt"]
        assert changed_look not in refilm_prompt
        assert refilm_prompt.splitlines()[0].endswith(CLIP_LOOK)


@pytest.mark.parametrize("saved_person", [False, True], ids=["people-from-plan", "saved-person"])
def test_a_drawn_scene_only_uses_a_saved_person_when_that_scene_names_them(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, saved_person: bool
) -> None:
    action = (
        "The saved person pours a cup of tea beside another person."
        if saved_person
        else "A daughter steadies the mug while her mother pours the tea."
    )
    scene = MIXED_SCENES[1] | {"saved_person_in_shot": saved_person, "shows": action}
    fake_model.answer_unscripted("note_face", lambda _: {"has_face": True})
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    _write(producer, fake_model, product_page_url, plan(scenes=[scene]))
    producer.told(
        "Make the ad's presenter.",
        ("create_person", {"name": "presenter"}),
        "The portrait is ready.",
    )
    _work(producer, draw(description=action))
    _work(producer, film(description=action))
    producer.told("Keep this shot.", keep(1), "The scene is filmed.")

    job = Job.objects.get()
    photo = job.product.photos.get(position=1)
    assert photo.has_face
    clip = _kept(job.scenes.get())
    portrait = job.produced.get(kind=ProducedItem.Kind.PORTRAIT)
    [drawing] = handoffs("draw_scene_picture")
    assert action in drawing["prompt"] and clip.sent and action in clip.sent["prompt"]
    assert (portrait.file in drawing["pictures"]) == saved_person
    if saved_person:
        inputs = [swap["pictures"] for swap in handoffs("swap_face")]
        assert [photo.file, portrait.file] in inputs
        assert all(pictures[1] == portrait.file for pictures in inputs)
        assert photo.file not in drawing["pictures"]
    else:
        assert "swap_face" not in paid_for()
        assert photo.file in drawing["pictures"]
