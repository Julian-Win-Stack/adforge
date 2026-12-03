"""Text scenes go straight from the plan to the ad's words page and join."""

from pathlib import Path
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import ToolCall
from gateway.fake import FakeModel, turn
from gateway.types import BlockedBySafetyFilter
from jobs import assembly, words_page
from jobs.models import Job, ProducedItem, Scene
from jobs.pace import END_CARD_SECONDS

from .conftest import (
    ScriptedProducer,
    _rgb,
    facts_ok,
    handoffs,
    loudness,
    paid_for,
    picture_at,
    results_of,
    served,
)
from .test_assembly import clip, generate, music
from .test_mixed_assembly import _finished_clip
from .test_one_agent_film import film, product_plan
from .test_one_agent_scene_pictures import draw
from .test_producer_assemble import ads_shown
from .test_write_plan import MIXED_SCENES, free_plan_from, free_scene_from, plan, write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

TEXT_SCENE = {
    "on_screen": "text",
    "starts_from": "drawn",
    "sound": "music",
    "seconds": 0.64,
    "shows": "Only a line of text, shown on a plain background.",
    "saved_person_in_shot": False,
}
TEXT_REQUEST = "Add a screen with just the words 'Ready to go'."


def write_an_owner_text_plan(
    producer: ScriptedProducer, fake_model: FakeModel, link: str, arguments: dict[str, Any]
) -> None:
    scenes = [
        scene | {"owner_text_only_quote": TEXT_REQUEST} if scene["on_screen"] == "text" else scene
        for scene in arguments["scenes"]
    ]
    write_through_chat(
        producer, fake_model, link, arguments | {"scenes": scenes}, owner_request=TEXT_REQUEST
    )


@pytest.mark.parametrize(
    ("owner_request", "quote"),
    [
        ("", None),
        ("Make the opening shorter.", "Make the opening shorter."),
        ("The product page has no video.", "The product page has no video."),
        ("I already tried a text-only scene.", "I already tried a text-only scene."),
        (
            "Replace the text-only screen with footage.",
            "Replace the text-only screen with footage.",
        ),
        ("Don't add a text-only scene.", "add a text-only scene."),
        (
            "Keep the filmed opening, not a text-only scene.",
            "Keep the filmed opening, not a text-only scene.",
        ),
    ],
    ids=[
        "no-quote",
        "unrelated",
        "no-video-description",
        "text-only-description",
        "texts-removed",
        "negated-fragment",
        "negated-sentence",
    ],
)
def test_new_text_cuts_need_the_owners_request(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    owner_request: str,
    quote: str | None,
) -> None:
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[TEXT_SCENE | {"owner_text_only_quote": quote}], person=None, voice=None),
        owner_request=owner_request,
    )

    [written] = results_of("write_plan")
    assert written.startswith("Refused:")
    assert "over a filmed shot" in written and "on the end card" in written
    assert "guarantee" in written and "returns" in written and "warranty" in written
    assert not Job.objects.get().scenes.exists()


def test_the_producer_cannot_add_text_or_replace_failed_footage_without_an_owner_request(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> None:
    settings.QUALITY_CHECKS = False
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told("Draw the opening shot.", draw(), "The picture is underway.")
    producer.steps.run_held()
    fake_model.respond("make_clip", BlockedBySafetyFilter("The service refused the shot."))
    producer.told("Try filming the opening.", film(), "The clip is underway.")
    producer.steps.run_held()
    text = free_scene_from(TEXT_SCENE)
    producer.told(
        "Let me know what happened.",
        (
            "give_up",
            {"scene": 1, "reason": "The service refused the shot.", "alternative": "Replan it."},
        ),
        ("add_scene", {"at": 3, "owner_asked": True, "scene_plan": text}),
        (
            "edit_scene",
            {
                "scene": 1,
                "owner_asked": True,
                "scene_plan": text | {"owner_text_only_quote": "Please use a text-only scene."},
            },
        ),
        "I'll suggest a new shot.",
    )

    assert "ended without a new clip" in results_of("give_up")[-1]
    for tool in ("add_scene", "edit_scene"):
        [answer] = results_of(tool)
        assert answer.startswith("Refused:")
        assert "over a filmed shot" in answer and "on the end card" in answer
    job = Job.objects.get()
    assert job.scenes.count() == 2 and not job.scenes.filter(kind=Scene.Kind.TEXT).exists()


@pytest.mark.real_words_page
@pytest.mark.real_ffmpeg
def test_the_owner_gets_an_ad_with_moving_words_over_a_full_screen_shop_photo(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    session_id: str,
    settings: Settings,
) -> None:
    opening = {
        **TEXT_SCENE,
        "seconds": 3.0,
        "shows": "Animated text over a full-screen shop photo of the product.",
    }
    write_an_owner_text_plan(
        producer, fake_model, product_page_url, plan(scenes=[opening], person=None, voice=None)
    )
    page = """
      <style>
        @keyframes slide { to { transform:translateX(180px) } }
        img { position:absolute; inset:0; width:100%; height:100%; object-fit:cover }
        p { position:absolute; top:560px; left:40px; color:white; font:bold 110px Inter;
            animation:slide 3s linear both; }
        aside { position:absolute; inset:0; background:black; color:white;
                padding:400px 100px; font:bold 80px Inter }
      </style>
      <section data-end="cut:1:end"><img src="picture-1.png"><p>Stoneware Mug</p></section>
      <aside data-start="end-card:start">Stoneware Mug · $24.00</aside>
    """
    producer.told(
        "Make the ad with words moving over the product photo.",
        ("create_music", {}),
        ("write_words_page", {"html": page}),
        ("assemble_ad", {}),
        ("see", {"what": "finished_ad", "ad": 1, "scene": None, "number": None}),
        "Here is the ad.",
    )

    assert results_of("write_words_page")[-1].startswith("Stored the words page")
    [message] = ads_shown(api, session_id)
    [video] = message["attachments"]
    data = served(video["url"], settings)
    middle = picture_at(data, 1.5)
    assert middle.size == (1080, 1920)
    corner = _rgb(middle, 10, 10)
    assert all(110 < channel < 240 for channel in corner)
    assert _rgb(middle, 1060, 1900) == corner
    assert any(
        isinstance(pixel, tuple) and min(pixel) > 240
        for pixel in middle.crop((140, 680, 1000, 810)).get_flattened_data()
    )
    assert max(_rgb(picture_at(data, 3.1), 10, 10)) < 15


@pytest.mark.real_ffmpeg
def test_an_all_text_plan_needs_no_scene_worker_and_keeps_its_planned_seconds(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_an_owner_text_plan(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[{**TEXT_SCENE, "seconds": 1.1}], person=None, voice=None),
    )
    [written] = results_of("write_plan")
    assert written.startswith("Saved 1 scene with a total scene length of 1.1 seconds.")
    scene = Job.objects.get().scenes.get()
    question = "Show the mug's size as words."
    fake_model.music_beat_every = 0.75
    fake_model.MUSIC_FIRST_BEAT = 0.75

    producer.told(
        question,
        ("run_planning_checks", {}),
        ("create_person", {}),
        ("create_music", {}),
        film(),
        ("set_place", {"scene": 1, "new_place": "A sunny kitchen"}),
        ("set_cut_windows", {"windows": [{"scene": 1, "start": 0, "length": 0.75}]}),
        ("set_cut_windows", {}),
        ("read_ad", {"scene": 1}),
        ("assemble_ad", {}),
        "The planned words have their space in the ad.",
    )

    assert "The checks passed" in results_of("run_planning_checks")[-1]
    assert results_of("create_person")[-1].startswith("Refused:")
    assert "write_words_page" in results_of("film")[-1]
    assert "write_words_page" in results_of("set_place")[-1]
    rejected, timeline = results_of("set_cut_windows")
    assert rejected.startswith("Refused:") and "no clip" in rejected
    assert "Scene 1 has no clip. In the ad it plays from 0 to 1.1." in timeline
    assert "text" in results_of("read_ad")[-1] and "no clip" in results_of("read_ad")[-1]
    assert not scene.steps.exists()
    assert not scene.produced.exists()
    assert Job.objects.get().produced.filter(kind=ProducedItem.Kind.MUSIC).exists()
    ad = Job.objects.get().produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    [only] = ad.cuts
    assert only["clip"] is None and not only["sounded"]
    assert only["end"] == pytest.approx(1.1)
    assert ad.seconds == pytest.approx(1.1 + END_CARD_SECONDS)
    assert ad.end_card is not None and ad.end_card["start"] == pytest.approx(1.1)
    assert max(_rgb(picture_at(file_store.read(ad.file), 0.4), 20, 630)) < 15
    assert {"draw_person", "fact_check", "make_broll_clip"}.isdisjoint(paid_for())


def test_a_text_cut_checks_a_fallback_card_without_checking_its_direction(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_an_owner_text_plan(
        producer, fake_model, product_page_url, plan(scenes=[TEXT_SCENE], person=None, voice=None)
    )
    job = Job.objects.get()
    job.end_card_line = "A lifetime guarantee."
    job.save(update_fields=["end_card_line"])
    finding = facts_ok(1)
    finding["lines"][0].update(
        verdict="wrong",
        wrong="line",
        problem="The guarantee is unsupported.",
        page_says="No guarantee is stated.",
    )
    fake_model.respond("fact_check", finding)

    producer.told(
        "Check the ad and use a short heading in the text cut.",
        ("run_planning_checks", {}),
        (
            "edit_scene",
            {
                "scene": 1,
                "scene_plan": free_scene_from(
                    {**TEXT_SCENE, "shows": "A short heading on a plain background."}
                ),
            },
        ),
        ("run_planning_checks", {}),
        "I checked it.",
    )

    [given] = handoffs("fact_check")[0]["lines"]
    assert given["end_card_line"] == "A lifetime guarantee."
    assert not (given["line"] or given["shows"] or given["overlay"])
    assert results_of("edit_scene")[-1].startswith("Changed the plan")
    assert all(
        "The guarantee is unsupported." in each for each in results_of("run_planning_checks")
    )
    assert len(handoffs("fact_check")) == 1

    job.end_card_line = ""
    job.save(update_fields=["end_card_line"])
    producer.told("Check again.", ("run_planning_checks", {}), "I checked it again.")

    assert len(handoffs("fact_check")) == 1
    assert results_of("run_planning_checks")[-1].startswith("The checks passed.")


def test_the_plan_explains_why_a_text_cut_cannot_have_a_voice_over(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_an_owner_text_plan(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[{**TEXT_SCENE, "sound": "voice_over", "line": "Meet the mug."}], person=None),
    )

    plan_result = results_of("write_plan")[-1]
    assert "Scene 1" in plan_result and "cannot have a spoken line" in plan_result
    assert Job.objects.get().scenes.get().kind == Scene.Kind.TEXT
    producer.told("Can those words be spoken?", film(), "This text cut has no filmed sound.")
    assert "write_words_page" in results_of("film")[-1]
    assert "make_broll_clip" not in paid_for()


def test_the_plan_refuses_text_shorter_than_one_video_frame(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_an_owner_text_plan(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[{**TEXT_SCENE, "seconds": 0.02}], person=None, voice=None),
    )

    assert "one video frame" in results_of("write_plan")[-1]
    assert not Job.objects.get().scenes.exists()

    producer.told(
        "Use one full frame for the text.",
        (
            "write_plan",
            free_plan_from(
                plan(
                    scenes=[{**TEXT_SCENE, "seconds": 0.04, "owner_text_only_quote": TEXT_REQUEST}],
                    person=None,
                    voice=None,
                )
            ),
        ),
        "I saved the cut.",
    )
    assert results_of("write_plan")[-1].startswith(
        "Saved 1 scene with a total scene length of 0.04 seconds."
    )


def test_plan_edits_keep_text_ready_and_only_footage_needs_filming(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, plan(scenes=[MIXED_SCENES[0]]))
    job = Job.objects.get()
    paid = paid_for()
    request = "No video for the second scene, please."
    producer.told(
        request,
        (
            "add_scene",
            {
                "ad": job.number,
                "at": 2,
                "scene_plan": free_scene_from(TEXT_SCENE) | {"owner_text_only_quote": request},
            },
        ),
        "I added the cut.",
    )
    cut = job.scenes.get(number=2)
    assert cut.kind == Scene.Kind.TEXT and cut.status == Scene.Status.FINISHED
    assert "no clip" in results_of("add_scene")[-1]

    producer.told(
        "Hold the words for one second.",
        (
            "edit_scene",
            {
                "ad": job.number,
                "scene": 2,
                "scene_plan": free_scene_from({**TEXT_SCENE, "seconds": 1}),
            },
        ),
        "I updated the timing.",
    )
    cut.refresh_from_db()
    assert cut.seconds == 1 and cut.status == Scene.Status.FINISHED
    assert "no clip" in results_of("edit_scene")[-1]

    producer.told(
        "Use footage of the mug there instead.",
        (
            "edit_scene",
            {"ad": job.number, "scene": 2, "scene_plan": free_scene_from(MIXED_SCENES[1])},
        ),
        "I updated the plan.",
    )
    cut.refresh_from_db()
    assert cut.kind == Scene.Kind.SILENT and cut.status == Scene.Status.PLANNED
    assert not cut.fact_checked
    assert not cut.steps.exists()
    assert paid_for() == paid


def test_an_approved_voice_change_only_refilms_footage_and_leaves_the_text_ready(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    write_an_owner_text_plan(
        producer, fake_model, product_page_url, plan(scenes=[MIXED_SCENES[0], TEXT_SCENE])
    )
    job = Job.objects.get()
    speaker, text = job.scenes.order_by("number")
    source = clip(tmp_path, "speaking", seconds=1.6)
    _finished_clip(speaker, source, 1.6, last_word=0.84)
    producer.told("Make the presenter.", ("create_person", {}), "The presenter is ready.")
    paid = paid_for()
    change = {"remake": "voice", "voice": "Calm with a clear, low tone."}

    producer.told("Can you change the voice?", ("remake_person", change), "Please confirm.")
    approval = ToolCall.objects.get(tool="remake_person")
    confirm = "Yes, change the voice."
    producer.told(
        confirm,
        ("remake_person", {**change, "approval": approval.pk, "confirmation": confirm}),
        "I changed the voice.",
    )

    assert "filming scene 1 again" in approval.result
    speaker.refresh_from_db()
    text.refresh_from_db()
    assert speaker.status == Scene.Status.PLANNED
    assert text.status == Scene.Status.FINISHED
    assert not text.steps.exists() and not text.produced.exists()
    assert paid_for() == paid

    _finished_clip(speaker, source, 1.6, last_word=0.84, version=2)
    producer.told("Read the new cuts.", ("set_cut_windows", {}), "Here is the new edit.")
    assert "Scene 2 has no clip. In the ad it plays" in results_of("set_cut_windows")[-1]


def test_a_part_correction_reaches_the_other_shot_and_leaves_the_text_ready(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    written = plan(
        scenes=[
            {**MIXED_SCENES[1], "shows": "The lid rests beside the mug."},
            {**TEXT_SCENE, "shows": "A line about the lid."},
            {**MIXED_SCENES[1], "shows": "The lid sits on the mug."},
        ],
        person=None,
    )
    write_an_owner_text_plan(producer, fake_model, product_page_url, written)
    shot, text, sibling = Job.objects.get().scenes.order_by("number")
    shot.fact_checked = True
    shot.owner_part = {"what": "the lid", "source": "owner's words", "looks": "A wooden lid."}
    shot.save(update_fields=["fact_checked", "owner_part"])
    corrected = "A round pink lid with a small knob."

    producer.told(
        corrected,
        ("correct_owner_part", {"scene": 1, "words": corrected, "photo": None}),
        "I corrected the lid.",
    )

    assert "was drawn" in results_of("correct_owner_part")[-1]
    sibling.refresh_from_db()
    assert sibling.owner_part is not None and sibling.owner_part["looks"] == corrected
    text.refresh_from_db()
    assert text.status == Scene.Status.FINISHED
    assert text.owner_part is None and not text.steps.exists() and not text.produced.exists()


@pytest.mark.real_words_page
@pytest.mark.real_ffmpeg
def test_one_text_frame_holds_its_place_between_footage_and_sound(tmp_path: Path) -> None:
    # The planned boundaries are halfway between video frames. Only time .24 is inside
    # the text cut. FFmpeg must leave time .28 to the next clip, with its audio playing.
    cuts = assembly.planned_cuts(
        [(1, 1, 0.22, ""), (2, None, 0.04, ""), (3, 2, 0.48, "")],
        sounded=[False, False, True],
    )
    html = """
      <p data-start="cut:2:start" data-end="cut:2:end"
        style="position:absolute;top:600px;left:100px;width:700px;color:white;
        background:lime;font:bold 70px Inter;padding:20px;margin:0">One frame</p>
      <div data-start="end-card:start" style="position:absolute;inset:0;background:yellow">
        End card</div>
    """
    end = 0.96
    layer = words_page.draw_words_draft(
        html, seconds=end, cuts=cuts, output=tmp_path / "words.mov", files={}
    )
    assert layer.value is not None, layer.problems
    assert "One frame" in layer.value.text

    red = clip(tmp_path, "single-frame-first", seconds=0.48)
    blue = generate(
        tmp_path / "single-frame-after.mp4",
        "color=c=blue:s=72x128:r=25,drawbox=c=magenta:t=fill:enable='eq(n,0)'",
        f"sine=frequency={FakeModel.VOICE_HERTZ}:sample_rate=8000",
        seconds=0.64,
    )
    joined = tmp_path / "ad.mp4"
    assembly.join(
        list(zip((red, None, blue), cuts, strict=True)),
        joined,
        music=music(tmp_path, seconds=1.5),
        drawn=[],
        words_layer=assembly.WordsLayer(layer.value.path, end),
    )
    result = joined.read_bytes()
    assert _rgb(picture_at(result, 0.2), 20, 630)[0] > 200
    during = picture_at(result, 0.24)
    assert max(_rgb(during, 20, 630)) < 15
    assert _rgb(during, 750, 630)[1] > 200
    first_red, _, first_blue = _rgb(picture_at(result, 0.28), 20, 630)
    assert min(first_red, first_blue) > 200
    later_red, _, later_blue = _rgb(picture_at(result, 0.32), 20, 630)
    assert later_red < 30 and later_blue > 200
    assert loudness(result, "voice", between=(0.16, 0.23)) < -45
    assert loudness(result, "voice", between=(0.29, 0.39)) > -40


@pytest.mark.real_words_page
@pytest.mark.real_ffmpeg
def test_a_real_ad_joins_two_clips_around_the_text_cut_and_rejoins_changed_words(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, tmp_path: Path
) -> None:
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        plan(scenes=[MIXED_SCENES[0], {**MIXED_SCENES[2], "seconds": 0.64}]),
    )
    job = Job.objects.get()
    first, third = job.scenes.all()
    third.number = 3
    third.save(update_fields=["number"])
    text = job.scenes.create(
        **TEXT_SCENE,
        number=2,
        kind=Scene.Kind.TEXT,
        status=Scene.Status.FINISHED,
        fact_checked=True,
    )
    _finished_clip(first, clip(tmp_path, "first", seconds=1.5), 1.5, last_word=0.84)
    _finished_clip(third, clip(tmp_path, "third", seconds=0.64, colour="blue"), 0.64, last_word=0.8)
    job.produced.create(
        kind=ProducedItem.Kind.MUSIC,
        file=file_store.save("music.wav", music(tmp_path, seconds=4).read_bytes()),
        seconds=4,
    )

    def page(words: str, colour: str) -> str:
        return f"""
          <p data-start="cut:2:start" data-end="cut:2:end" style="position:absolute;
            top:600px;left:100px;width:700px;color:white;background:{colour};
            font:bold 70px Inter;padding:20px;margin:0">{words}</p>
          <div data-start="end-card:start" style="position:absolute;inset:0;background:yellow">
            End card</div>
        """

    paid = paid_for()
    producer.told(
        "Show me the first draft, then change the words in its middle.",
        ("write_words_page", {"html": page("Meet the mug", "lime"), "end_card_seconds": 2}),
        ("assemble_ad", {}),
        (
            "edit_scene",
            {"scene": 2, "scene_plan": free_scene_from(TEXT_SCENE), "overlay": "Make it yours"},
        ),
        ("write_words_page", {"html": page("Make it yours", "magenta"), "end_card_seconds": 2}),
        ("assemble_ad", {}),
        "Here are the two edits.",
    )

    original, revised = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by("version")
    assert results_of("edit_scene")[-1].startswith("Changed the plan")
    assert original.cuts == revised.cuts
    middle = revised.cuts[1]
    assert middle["clip"] is None and not middle["sounded"]
    assert middle["end"] - middle["start"] == pytest.approx(0.64)
    desc = f"Scene 2 has no clip. In the ad it plays from {middle['start']:g} to {middle['end']:g}."
    assert all(desc in result for result in results_of("write_words_page"))
    assert not text.steps.exists() and not text.produced.exists()
    assert paid_for() == paid
    job.refresh_from_db()
    assert job.words_page is not None and "Make it yours" in job.words_page["text"]

    original_bytes, revised_bytes = file_store.read(original.file), file_store.read(revised.file)
    centre = middle["start"] + 0.32
    assert _rgb(picture_at(revised_bytes, 0.2), 20, 630)[0] > 200
    middle_frame = picture_at(revised_bytes, centre)
    assert max(_rgb(middle_frame, 20, 630)) < 15
    assert _rgb(picture_at(original_bytes, centre), 750, 630)[1] > 200
    r, g, b = _rgb(middle_frame, 750, 630)
    assert min(r, b) > 200 and g < 30
    assert any(
        min(_rgb(middle_frame, x, y)) > 180 for x in range(120, 600) for y in range(625, 700)
    )
    assert _rgb(picture_at(revised_bytes, middle["end"] + 0.2), 20, 630)[2] > 200
    assert loudness(revised_bytes, "music", between=(centre - 0.08, centre + 0.08)) > -45
    assert loudness(revised_bytes, "voice", between=(centre - 0.08, centre + 0.08)) < -45
