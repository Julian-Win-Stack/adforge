"""The owner starts at a product link and receives the ad the one agent checked."""

import subprocess
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from chat.messages import chat_pictures
from gateway.fake import FakeModel, turn
from gateway.types import StepFinished, ToolUse, Turn
from jobs import assembly, product_options, words_page
from jobs.models import Job, ProducedItem

from .conftest import (
    CLIP_PRODUCT_OK,
    MUG_FRONT,
    READABLE,
    REVIEW_FIRST_AD,
    ScriptedProducer,
    handoffs,
    results_of,
)
from .test_plan_card import CARD, _the_card
from .test_producer_assemble import ads_shown
from .test_producer_auto_fix import failing
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import plan, with_plan_detail


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.QUALITY_CHECKS = True


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_makes_the_approved_ad_and_shows_the_reviewed_join(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    look = "Soft window light and steady, natural movement."
    fault = "The handle bends when she lifts the mug."
    first_line, second_line = "Want to try my mug?", "It fits in my hand."
    purposes = ["Show why the mug attracts attention.", "Show the size in a second person's hand."]
    cast = [
        {
            "name": "Host",
            "looks": "Dark curls",
            "gender": "woman",
            "voice": "Warm contralto",
            "age": "late twenties",
        },
        {
            "name": "Guest",
            "looks": "Round glasses",
            "gender": "man",
            "voice": "Soft baritone",
            "age": "early forties",
        },
    ]
    scenes = [
        {
            "purpose": purpose,
            "shows": shows,
            "seconds": 7,
            "text_only": False,
            "product_motion": "moved",
            "people": [person["name"]],
            "speaker": person["name"],
            "line": line,
            "photo_showing_shot": "none",
            "draw_reason": "The mug is handled, which no shop photo shows.",
        }
        for purpose, shows, person, line in zip(
            purposes,
            ("The host lifts the mug by its handle.", "The guest holds the mug beside the window."),
            cast,
            (first_line, second_line),
            strict=True,
        )
    ]
    idea = "Two friends pass a favourite mug across the kitchen table."
    chosen = {
        **CARD["ideas"][0],
        "title": "A mug in two hands",
        "built_on": idea,
        "opens": scenes[0]["shows"],
        "who_is_on_screen": "The host offers the mug to the guest. Each says one line.",
        "key_moment": "",
        "face_on_screen": "face_in_view",
        "spoken_lines": 2,
        "feeling": "Sharing a familiar mug makes the morning feel a little warmer.",
    }
    other_ideas = [
        {**item, "who_is_on_screen": people, "face_on_screen": face, "feeling": feeling}
        for item, (people, face, feeling) in zip(
            CARD["ideas"][1:],
            (
                (
                    "A commuter checks the fit, without speaking.",
                    "face_in_view",
                    "Their commute feels easier.",
                ),
                (
                    "No one. No spoken lines.",
                    "no_one",
                    "The guarantee gives the viewer confidence to buy.",
                ),
            ),
            strict=True,
        )
    ]
    card = {**CARD, "ideas": [chosen, *other_ideas], "ideas_pick": 1}

    def draw_layer(
        html: str, *, output: Path, seconds: float, **_: Any
    ) -> words_page.Drawing[words_page.Draft]:
        subprocess.run(
            [
                settings.FFMPEG,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=black@0:s={assembly.FRAME_WIDTH}x{assembly.FRAME_HEIGHT}:r={assembly.FRAME_RATE},format=argb",
                "-t",
                str(seconds),
                "-c:v",
                "qtrle",
                str(output),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return words_page.Drawing(words_page.Draft(output, {0.0: MUG_FRONT}, ("Stoneware Mug",)))

    monkeypatch.setattr(words_page, "draw_words_draft", draw_layer)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        turn(calls=[("show_plan_card", {**card, "why": "Ask which idea the owner wants."})]),
    )
    assert _the_card(api, producer.session_id)["state"] == "open"
    assert not Job.objects.get().scenes.exists()

    producer.told(
        f"Go ahead with {chosen['title']}.",
        ("take_owners_idea", {"idea": None, "idea_number": 1, "option_named": ""}),
        (
            "write_plan",
            with_plan_detail(
                plan(
                    idea=idea,
                    key_moment=2,
                    key_moment_face="Guest",
                    scenes=scenes,
                    person=None,
                    voice=None,
                    cast=cast,
                    look=look,
                )
            ),
        ),
        [("create_person", {"name": person["name"]}) for person in cast],
        "The two people are ready.",
    )
    saved = results_of("write_plan")
    assert saved and saved[-1].startswith("Saved 2 scenes"), (results_of("take_owners_idea"), saved)
    job = Job.objects.filter(scenes__isnull=False).distinct().get()
    assert job.chosen_plan and job.chosen_plan["idea"] == {**chosen, "seconds": 15}
    assert job.idea == idea
    assert job.key_moment_id == job.scenes.get(number=2).pk
    assert job.key_moment_face == "Guest"
    assert list(job.scenes.order_by("number").values_list("purpose", flat=True)) == purposes
    portraits = dict(
        job.produced.filter(kind=ProducedItem.Kind.PORTRAIT).values_list("cast_name", "file")
    )
    assert set(portraits) == {person["name"] for person in cast}

    fake_model.respond("check_scene_picture", PICTURE_PASSES, PICTURE_PASSES)
    producer.told(
        "Draw the pictures.",
        [
            (
                "draw_scene_picture",
                {
                    "ad": job.number,
                    "scene": number,
                    "real_size": "The whole mug, about a palm high.",
                    "product_words": "none in view",
                    "one_step_because": "no product",
                    "description": scene["shows"],
                },
            )
            for number, scene in enumerate(scenes, 1)
        ],
    )
    assert len(producer.steps.held) == 2
    producer.steps.run_held()
    [first_draw, second_draw] = handoffs("draw_scene_picture")
    product_photos = set(job.product.photos.values_list("file", flat=True))
    assert product_photos and all(
        product_photos <= set(drawing["pictures"]) for drawing in (first_draw, second_draw)
    )
    assert (
        portraits["Host"] in first_draw["pictures"]
        and portraits["Guest"] in second_draw["pictures"]
    )
    assert all(look in drawing["prompt"] for drawing in (first_draw, second_draw))

    def film(number: int, motion: str) -> tuple[str, dict[str, Any]]:
        return "film", {
            "ad": job.number,
            "scene": number,
            "description": motion,
            "sounds": "Quiet room tone",
        }

    fake_model.respond(
        "transcribe_line", *({"text": line} for line in (first_line, second_line, first_line))
    )
    fake_model.respond("check_clip_product", failing(fault), CLIP_PRODUCT_OK, CLIP_PRODUCT_OK)
    producer.told(
        "Film them both.",
        [
            film(1, "Lift the mug in one steady movement."),
            film(2, "Turn the mug towards the light."),
        ],
    )
    assert len(producer.steps.held) == 2
    producer.steps.run_next()
    [failure] = [
        entry.text
        for entry in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(entry, StepFinished) and fault in entry.text
    ]
    assert all(part in failure for part in (idea, purposes[0], "try 1 of 2"))
    producer.steps.run_next()
    first_scene = job.scenes.get(number=1)
    first_clip = first_scene.produced.get(kind=ProducedItem.Kind.CLIP)
    assert first_clip.ruling and first_clip.ruling["verdict"] == "fail"
    producer.told("Redo the opening.", film(1, "Slide the mug to the centre of the table."))
    producer.steps.run_held()
    assert len(handoffs("check_clip_product")) == 3
    requests = handoffs("make_broll_clip")
    assert len(requests) == 3 and all(look not in request["prompt"] for request in requests)
    second_clip = job.scenes.get(number=2).produced.get(kind=ProducedItem.Kind.CLIP)
    assert cast[0]["voice"] in (first_clip.sent or {})["voice_words"]
    assert cast[1]["voice"] in (second_clip.sent or {})["voice_words"]

    def review_before_delivery() -> Turn:
        assert not ads_shown(api, producer.session_id)
        return turn(calls=[(REVIEW_FIRST_AD[0], {**REVIEW_FIRST_AD[1], "ad": job.number})])

    html = '<p data-end="cut:1:end" style="position:absolute;top:420px">Your morning mug</p>'
    producer.told(
        "Keep the good takes and show me the finished ad.",
        [
            (
                "keep_clip",
                {
                    "ad": job.number,
                    "scene": n,
                    "try": take,
                    "still_wrong": "",
                    "clean_seconds": None,
                    "key_moment_seconds": [0.8, 1.4] if n == 2 else None,
                },
            )
            for n, take in [(1, 2), (2, 1)]
        ],
        ("create_music", {"ad": job.number}),
        ("write_words_page", {"end_card_line": "Made to last.", "ad": job.number, "html": html}),
        ("assemble_ad", {"ad": job.number}),
        review_before_delivery,
        "Here is your ad.",
    )
    assert all(reply.startswith("Kept try") for reply in results_of("keep_clip"))
    assert len(handoffs("make_music")) == 1
    job.refresh_from_db()
    assert job.words_page is not None and job.words_page["words_html"] == html
    # The app put its own end card after the words.
    assert 'id="example-card"' in job.words_page["html"]
    joined = job.produced.get(kind=ProducedItem.Kind.FINISHED_AD)
    assert joined.cuts[0]["clip"] != first_clip.pk
    review = results_of(REVIEW_FIRST_AD[0])[-1]
    assert review and not review.startswith(("Refused", "Failed"))
    [delivery] = ads_shown(api, producer.session_id)
    assert any(file["url"].endswith(joined.file) for file in delivery["attachments"])

    # With no status note (#1426), the conversation itself holds each fact before the first
    # call that uses it, and no turn was given a note after its conversation.
    assert all(not request.handoff.snapshot for request in fake_model.turns_taken)
    conversation = fake_model.turns_taken[-1].handoff.conversation

    def told_before(tool: str) -> str:
        first = next(
            i
            for i, each in enumerate(conversation)
            if isinstance(each, ToolUse) and each.tool == tool
        )
        return "\n".join(
            text
            for each in conversation[:first]
            for text in (
                getattr(each, "result", "") or getattr(each, "text", ""),
                *(picture.label for picture in each.pictures),
            )
        )

    assert f"Today: {timezone.localdate().isoformat()}." in told_before("show_plan_card")
    if options := product_options.in_the_photos(job.product):
        assert options in told_before("show_plan_card")
    assert "may be shown:" in told_before("write_words_page")
    assert "Tries: 1/4. Next: the scene as written, try 2 of 2." in told_before("keep_clip")
    starting = job.scenes.get(number=1).current_picture()
    assert starting is not None and job.session is not None
    numbers = {picture.file: number for number, picture in chat_pictures(job.session).items()}
    # Filming posted the picture it films (#1970).
    assert f"(chat picture {numbers[starting.file]})" in "".join(results_of("film"))
