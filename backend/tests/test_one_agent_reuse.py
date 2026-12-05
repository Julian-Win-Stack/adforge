"""The Producer can use saved media again across scenes and ads of the same chat."""

import re

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from agents.one_agent_scenes import DrawScenePicture
from agents.scene_prompts import REFERENCE_END
from chat.models import Session
from gateway.fake import FakeModel, turn
from jobs import colours, stale, work
from jobs.library import SentList, StartingPicture, library_of
from jobs.models import Job, ProducedItem, Scene, SceneAgentRun, SceneStep

from .conftest import REVIEW_FIRST_AD, ScriptedProducer, handoffs, results_of, shop_owner
from .test_free_scene_plan import free_from_checked, free_plan
from .test_one_agent_cast import CAST, shot
from .test_one_agent_film import film, keep, product_plan, write_through_chat
from .test_one_agent_scene_pictures import draw
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import write_through_chat as write_free_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture(autouse=True)
def checks_off(settings: Settings) -> None:
    settings.QUALITY_CHECKS = False


def test_draw_with_one_scenes_picture_then_film_another_from_it(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    plan = product_plan()
    plan["scenes"].append({**plan["scenes"][0], "shows": "Light crosses the tabletop."})
    write_through_chat(producer, fake_model, product_page_url, plan)
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the first starting picture.", draw(), "The picture is underway.")
    producer.steps.run_next()
    first = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    finding = "The lid's printed name is partly hidden."
    first.ruling = {
        "status": "failed",
        "answers": {"product": {"passes": False, "says": finding}},
    }
    first.save(update_fields=["ruling"])
    portrait = ProducedItem.objects.create(
        job=first.job,
        kind=ProducedItem.Kind.PORTRAIT,
        file=file_store.save("earlier-portrait.jpg", file_store.read(first.file)),
    )
    reuse_turn = len(handoffs("produce"))
    producer.told(
        "Keep the room and the picture of the person as references for scene two.",
        draw(
            2,
            picks=[
                {"picture": first.pk, "take": "Keep the setting."},
                {"picture": portrait.pk, "take": "Keep the person's clothes."},
            ],
        ),
        "The picture is underway.",
    )
    note = handoffs("produce")[reuse_turn]["snapshot"]
    assert f"Saved pictures: portrait {portrait.pk}." in note
    assert re.search(rf"(?m)^1\b.*\bPicture {first.pk}\.", note)
    assert len(producer.steps.held) == 1
    assert finding in results_of("draw_scene_picture")[-1]
    pending = ToolCall.objects.filter(tool="draw_scene_picture").latest("id")
    assert finding in DrawScenePicture.model_validate(pending.arguments).run(pending)
    assert len(producer.steps.held) == 1
    producer.steps.run_next()
    assert {first.file, portrait.file} <= set(handoffs("draw_scene_picture")[-1]["pictures"])

    producer.told(
        "Use the first picture as scene three’s start.",
        film(3, picture=first.pk),
        "The film is underway.",
    )
    assert len(producer.steps.held) == 1
    assert finding in results_of("film")[-1]
    producer.steps.run_next()
    assert handoffs("make_broll_clip")[0]["starting_picture"] == first.file
    assert len(handoffs("draw_scene_picture")) == 2
    assert list(
        SceneAgentRun.objects.order_by("agent_fix__step__scene__number").values_list(
            "starting_pictures", "clips"
        )
    ) == [(1, 0), (1, 0), (0, 1)]
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    assert cards[0]["pictures"][0]["url"] == cards[2]["pictures"][0]["url"]


@pytest.mark.real_ffmpeg
def test_a_kept_clip_finishes_other_scenes_and_ads_with_its_own_window(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    original = product_plan()
    write_through_chat(producer, fake_model, product_page_url, original)
    ad_one = Job.objects.get()
    assert ad_one.session is not None
    ad_two = Job.start(ad_one.session)
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told(
        "Plan the second ad with one shot, and make scene two of the first.",
        ("write_plan", free_plan(free_from_checked(original["scenes"][0]), ad=2)),
        draw(2, ad=1),
        "The picture is underway.",
    )
    producer.steps.run_next()
    producer.told("Film that scene.", film(2, ad=1), "The film is underway.")
    producer.steps.run_next()
    producer.told("Keep it.", keep(2, ad=1), "It's kept.")
    source = ad_one.produced.get(kind=ProducedItem.Kind.CLIP)
    tries = list(SceneAgentRun.objects.values_list("pk", "starting_pictures", "clips"))
    reuse_turn = len(handoffs("produce"))
    producer.told(
        "Use that clip in scene one of both ads.",
        [
            ("reuse_clip", {"ad": 1, "scene": 1, "clip": source.pk}),
            ("reuse_clip", {"ad": 2, "scene": 1, "clip": source.pk}),
        ],
        ("set_cut_windows", {"ad": 1, "windows": [{"scene": 1, "key_moment_seconds": [1, 2]}]}),
        (
            "set_cut_windows",
            {
                "ad": 2,
                "windows": [{"scene": 1, "start": 0.5, "length": 2, "key_moment_seconds": [1, 2]}],
            },
        ),
        [("create_music", {"ad": 1}), ("create_music", {"ad": 2})],
        [("assemble_ad", {"ad": 1}), ("assemble_ad", {"ad": 2})],
        [REVIEW_FIRST_AD, ("see", {"what": "finished_ad", "ad": 2, "scene": None, "number": None})],
        "Both ads are ready.",
    )
    note = handoffs("produce")[reuse_turn]["snapshot"]
    first_ad_note = note.partition("Ad 1\n")[2].partition("Ad 2\n")[0]
    assert re.search(rf"(?m)^2\b.*\bClip {source.pk}\.", first_ad_note)
    assert len(handoffs("make_broll_clip")) == 1
    assert len(handoffs("draw_scene_picture")) == 1
    assert list(SceneAgentRun.objects.values_list("pk", "starting_pictures", "clips")) == tries
    copies = list(
        ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP)
        .exclude(pk=source.pk)
        .order_by("job__number")
    )
    assert [copy.file for copy in copies] == [source.file, source.file]
    [same_ad, other_ad] = copies
    assert (same_ad.job_id, other_ad.job_id) == (ad_one.pk, ad_two.pk)
    assert same_ad.scene is not None and other_ad.scene is not None
    assert work.clip_window(same_ad.scene, same_ad.pk) is None
    assert work.clip_window(other_ad.scene, other_ad.pk) == (0.5, 2.5)
    first_ad, second_ad = ProducedItem.objects.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by(
        "job__number"
    )
    assert [cut["clip"] for cut in first_ad.filmed_cuts] == [same_ad.pk, source.pk]
    assert [cut["clip"] for cut in second_ad.filmed_cuts] == [other_ad.pk]
    assert second_ad.filmed_cuts[0]["window"] == [0.5, 2.5]
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    assert len(cards) == 3 and all(card["versions"][0]["in_ad"] for card in cards)


def test_picture_and_kept_clip_numbers_from_another_chat_are_refused(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    foreign = Session.objects.create(owner=shop_owner())
    other = Job.start(foreign)
    scene = Scene.objects.create(job=other, number=1, status=Scene.Status.FINISHED)
    call = ToolCall.objects.create(session=foreign, call_id="foreign", tool="film", arguments={})
    step = SceneStep.objects.create(
        scene=scene,
        tool_call=call,
        kind=SceneStep.Kind.CLIP,
        status=SceneStep.Status.FINISHED,
        **SceneStep.snapshot(scene),
    )
    picture = ProducedItem.objects.create(
        job=other,
        scene=scene,
        step=step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        file="private.jpg",
    )
    clip = ProducedItem.objects.create(
        job=other, scene=scene, step=step, kind=ProducedItem.Kind.CLIP, file="private.mp4"
    )
    producer.told(
        "Try media from a different chat.",
        [
            draw(picks=[{"picture": picture.pk, "take": "Use the background."}]),
            film(picture=picture.pk),
            ("reuse_clip", {"scene": 1, "clip": clip.pk}),
        ],
        "That media isn't available here.",
    )
    for tool in ("draw_scene_picture", "film", "reuse_clip"):
        assert "this chat" in results_of(tool)[-1]
    assert not producer.steps.held
    assert not handoffs("draw_scene_picture")
    assert not handoffs("make_broll_clip")


def finished_step(scene: Scene, kind: SceneStep.Kind) -> SceneStep:
    assert scene.job.session is not None
    call = ToolCall.objects.create(
        session=scene.job.session,
        agent="fixture",
        call_id=f"{scene.pk}-{kind}",
        tool="fixture",
        arguments={},
    )
    return SceneStep.objects.create(
        scene=scene,
        tool_call=call,
        kind=kind,
        status=SceneStep.Status.FINISHED,
        **SceneStep.snapshot(scene),
    )


def saved_start(scene: Scene) -> ProducedItem:
    return ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        step=finished_step(scene, SceneStep.Kind.DRAW_SCENE_PICTURE),
        file=f"start-{scene.pk}.png",
    )


def saved_clip(
    scene: Scene, *, picture: ProducedItem | None = None, end: ProducedItem | None = None
) -> ProducedItem:
    scene.status = Scene.Status.FINISHED
    scene.save(update_fields=["status"])
    return ProducedItem.objects.create(
        job=scene.job,
        scene=scene,
        step=finished_step(scene, SceneStep.Kind.CLIP),
        kind=ProducedItem.Kind.CLIP,
        file=f"clip-{scene.pk}.mp4",
        seconds=5,
        picture=picture,
        sent=SentList(
            colour=colours.NONE,
            pictures=[],
            pieces=[],
            left_out=[],
            recolours=[],
            prompt="The camera holds on the product.",
            mode="start_frame" if picture is not None else "reference",
            starting_picture=StartingPicture(file=picture.file) if picture is not None else None,
            end_picture=StartingPicture(file=end.file) if end is not None else None,
        ).model_dump(mode="json"),
    )


def test_a_reused_clip_cannot_replace_the_destinations_saved_presenter(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    plan = product_plan()
    write_through_chat(producer, fake_model, product_page_url, plan)
    first_ad = Job.objects.get()
    assert first_ad.session is not None
    second_ad = Job.start(first_ad.session)
    second_scenes = [free_from_checked(scene) for scene in plan["scenes"]]
    producer.told(
        "Plan the second ad.", ("write_plan", free_plan(*second_scenes, ad=2)), "Planned."
    )
    first = first_ad.scenes.get(number=1)
    second = second_ad.scenes.get(number=1)
    for scene in (first, second):
        scene.people = None  # Earlier plans stored the presenter flag without a cast list.
        scene.saved_person_in_shot = True
        scene.save(update_fields=["people", "saved_person_in_shot"])
        ProducedItem.objects.create(
            job=scene.job, kind=ProducedItem.Kind.PORTRAIT, file=f"presenter-{scene.pk}.png"
        )
    source = saved_clip(first)
    assert work.voice_words(first_ad) == work.voice_words(second_ad)

    producer.told(
        "Use the first ad's footage in the second ad.",
        ("reuse_clip", {"ad": 2, "scene": 1, "clip": source.pk}),
        "This shot needs the second presenter's face.",
    )
    assert "presenter" in results_of("reuse_clip")[-1]
    assert not second.produced.filter(kind=ProducedItem.Kind.CLIP).exists()


def test_named_cast_can_reuse_its_own_frames_and_clips_but_not_another_cast(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    line = "The handle fits my hand."
    look = "Soft window light with muted blue shadows."
    guest = CAST[1] | {"voice": CAST[0]["voice"], "gender": CAST[0]["gender"]}
    plan = free_plan(
        shot(["host"], "host", line),
        shot(["host"], "host", line),
        shot(["guest"], "guest", line),
        shot(["host"], "guest", line),
        cast=[CAST[0], guest],
        look=look,
    )
    write_free_through_chat(producer, fake_model, product_page_url, plan)
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told(
        "Make both portraits and draw the host's opening.",
        [("create_person", {"name": "host"}), ("create_person", {"name": "guest"})],
        draw(1),
    )
    producer.steps.run_next()
    job = Job.objects.get()
    host, same_cast, wrong_cast, wrong_speaker = job.scenes.order_by("number")
    picture = host.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert picture.step is not None
    assert picture.step.plan_choices["cast_portraits"].keys() == {"host"}
    assert work.scene_speech(host)[0] == work.scene_speech(wrong_speaker)[0]

    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told(
        "Make the host’s final frame.",
        (
            "make_end_picture",
            {"scene": 1, "change": "The host sets it down.", "keep": ["the host"]},
        ),
        "The end is underway.",
    )
    producer.steps.run_next()
    end = host.produced.get(kind=ProducedItem.Kind.END_PICTURE)
    assert end.made_from_id == picture.pk
    fake_model.respond("transcribe_line", *({"text": line} for _ in range(2)))
    producer.told(
        "Film the first take.",
        film(1, end_picture=end.pk, end_picture_reason="Match the finished pose."),
    )
    producer.steps.run_next()
    producer.told("Keep the take.", keep(1))
    clip = stale.current_clip(host)
    assert clip is not None

    producer.told(
        "Use the host’s exact frames to film scene two.",
        film(
            2, picture=picture.pk, end_picture=end.pk, end_picture_reason="Match the finished pose."
        ),
    )
    assert len(producer.steps.held) == 1, results_of("film")[-1]
    producer.steps.run_next()
    for film_request in handoffs("make_broll_clip"):
        assert film_request["starting_picture"] == picture.file
        assert film_request["end_picture"] == end.file
        prompt = film_request["prompt"]
        assert all(part in prompt for part in (REFERENCE_END, line, "host", "warm contralto"))
        assert look not in prompt

    reuse_turn = len(handoffs("produce"))
    producer.told(
        "Keep the host's original clip in scene two.", ("reuse_clip", {"scene": 2, "clip": clip.pk})
    )
    note = handoffs("produce")[reuse_turn]["snapshot"]
    assert re.search(r"(?m)^People: host \(picture \d+\), guest \(picture \d+\)\.", note)
    assert re.search(rf"(?m)^1\b.*\bClip {clip.pk}\.", note)
    assert f"end picture {end.pk}" in note
    same_cast.refresh_from_db()
    reused = stale.current_clip(same_cast)
    assert reused is not None and reused.file == clip.file
    assert reused.step is not None and reused.step.made_from_id == clip.pk
    assert reused.picture is not None and reused.picture.file == picture.file
    assert reused.picture.step is not None
    assert reused.picture.step.made_from_id == picture.pk

    producer.told(
        "Try that same material in the guest's scene and with the guest's voice.",
        [
            film(3, picture=reused.picture.pk),
            ("reuse_clip", {"scene": 3, "clip": reused.pk}),
            ("reuse_clip", {"scene": 4, "clip": reused.pk}),
        ],
    )
    assert "cast" in results_of("film")[-1]
    assert "cast" in results_of("reuse_clip")[-2]
    assert "voice" in results_of("reuse_clip")[-1]
    assert not wrong_cast.produced.exists() and not wrong_speaker.produced.exists()
    assert not producer.steps.held
    assert len(handoffs("draw_scene_picture")) == 1
    assert len(handoffs("make_broll_clip")) == 2


def test_an_exact_end_cannot_carry_a_page_view_the_destination_excluded(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    job = Job.objects.get()
    [original, destination] = job.scenes.order_by("number")
    start = saved_start(original)
    view = library_of(job)[0]
    end = ProducedItem.objects.create(
        job=job,
        scene=original,
        kind=ProducedItem.Kind.END_PICTURE,
        step=finished_step(original, SceneStep.Kind.END_SCENE_PICTURE),
        made_from=start,
        file="past-end.png",
        sent={
            "photos": [
                {
                    "file": view.file,
                    "line": "The page's view.",
                    "library_number": view.number,
                    "page_view": True,
                },
            ]
        },
    )
    clip = saved_clip(original, picture=start, end=end)
    destination.excluded = [view.number]
    destination.save(update_fields=["excluded"])

    producer.told(
        "Use the clip or film into its saved end.",
        [
            ("reuse_clip", {"scene": 2, "clip": clip.pk}),
            film(
                2,
                picture=start.pk,
                end_picture=end.pk,
                end_picture_reason="Match the finished pose.",
            ),
        ],
        "That ending used a photo set aside for this scene.",
    )
    for tool in ("reuse_clip", "film"):
        assert "excluded" in results_of(tool)[-1]
    assert not destination.produced.exists()
    assert not producer.steps.held


def test_a_kept_clip_without_a_start_replaces_an_unused_drawing(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    [original, destination] = Job.objects.get().scenes.order_by("number")
    saved_start(destination)
    clip = saved_clip(original)
    producer.told(
        "Use the already kept clip instead.",
        ("reuse_clip", {"scene": 2, "clip": clip.pk}),
        "The other shot is kept here as well.",
    )
    destination.refresh_from_db()
    reused = stale.current_clip(destination)
    assert reused is not None and reused.file == clip.file and reused.picture is None
