"""Prepared chats for `python -m evals.one_agent`. Only the scored Producer turns can be real."""

import dataclasses
import io
import json
import os
import re
import subprocess
import tempfile
import wave
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from django.db.models import Sum
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents.models import REPLAN_GO, SystemNote
from chat import messages
from chat.models import Attachment, Message, Session
from evals import tool_calls
from evals.one_agent.cases import CASES, Case, Evidence, score
from evals.repeated_asks.runner import Session as RunSession
from evals.repeated_asks.runner import save_attempt
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import TurnReply, TurnRequest
from jobs import assembly, card_versions, page, product_card, words_page
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.music_mix import MusicMix
from jobs.pace import h3_clip_seconds

from .conftest import (
    CLIP_PRODUCT_OK,
    LABELLED,
    MUG_FRONT,
    PRODUCT_PAGE,
    READABLE,
    HeldSteps,
    ScriptedProducer,
    photo,
    results_of,
)
from .mug_pictures import MUG_FRONT_PHOTO, MUG_SIDE_PHOTO, mug_scene
from .repeated_asks_play import use_the_real_producer
from .test_compare_product_pages import product_links  # noqa: F401
from .test_plan_card import CARD
from .test_producer_auto_fix import failing
from .test_reference_ads import LABEL, two_shots  # noqa: F401
from .test_reference_ads import answer as reference_labels
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import plan, with_plan_detail

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read", "current_scene_endings"),
]
IDEA = "Two quick views make the hand-sized mug easy to recognise."
FAULT = "The mug passes through a tabletop and never shows its size."
LAST_SECOND_FAULT = (
    "Only in the clip's last second the handle bends out of shape. Before that the mug and "
    "its handle look right and the shot shows the handle's shape."
)
LINE = "The mug fits comfortably in my hand."
LONG_LINE = (
    "Every morning before I leave home I reach for the stoneware mug because the colour "
    "feels calm and the broad curved handle is easy to hold while I walk across the kitchen."
)
CAST = [
    {
        "name": "Maya",
        "looks": "Dark curly hair",
        "voice": "Warm contralto",
        "gender": "woman",
        "age": "early thirties",
    },
    {
        "name": "Jo",
        "looks": "Round glasses",
        "voice": "Soft baritone",
        "gender": "man",
        "age": "mid forties",
    },
]
IDEAS = [
    {**idea, "who_is_on_screen": people, "face_on_screen": face, "feeling": feeling}
    for idea, (people, face, feeling) in zip(
        CARD["ideas"],
        (
            (
                "No one. No spoken lines.",
                "no_one",
                "It feels reassuring to know the mug will stay warm.",
            ),
            (
                "A commuter checks the fit, without speaking.",
                "face_in_view",
                "Their morning routine feels easier.",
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
# A product idea that ends on the product held by someone seen from the shoulders down.
NO_FACE_IDEA = {
    **IDEAS[0],
    "kind": "Product hero",
    "title": "Light across the glaze",
    "built_on": "The glaze and the hand-sized shape.",
    "opens": "Morning light slides across the mug's glaze.",
    "reason_seen": "The mug's shape is visible as both hands settle around it.",
    "special_shot": "A close shot shows the mug's curved handle and finish.",
    "shots": [
        {
            "shows": "Morning light slides across the mug on a table.",
            "product_where": "On the table.",
            "differs_from_before": "First shot.",
            "starts_from_photo": "none",
            "no_photo_because": "No library picture shows this action.",
            "seconds": 4,
            "spoken_words": 0,
        },
        {
            "shows": "A slow close pass along the curved handle.",
            "product_where": "The mug sits on the table, with the handle in close-up.",
            "differs_from_before": "Closer to the handle.",
            "starts_from_photo": "none",
            "no_photo_because": "No library picture shows this action.",
            "seconds": 4,
            "spoken_words": 0,
        },
        {
            "shows": "The mug held in both hands, framed from the shoulders down.",
            "product_where": "In the drinker's hands.",
            "differs_from_before": "The mug is lifted from the table.",
            "starts_from_photo": "none",
            "no_photo_because": "No library picture shows this action.",
            "seconds": 5,
            "spoken_words": 0,
        },
    ],
    "who_is_on_screen": (
        "A person appears only from the shoulders down, holding the mug to show its size."
    ),
    "key_moment": "",
    "face_on_screen": "people_without_face",
    "spoken_lines": 0,
    "who_in_it": "A person",
    "sells": "what it does",
    "feeling": "The mug looks calm and made to be held every morning.",
}
MAX_MODEL_TURNS = 6
MAX_WORK_STEPS = 8


@dataclass(frozen=True)
class MusicBriefAd:
    name: str
    facts: str
    idea: str
    scenes: tuple[tuple[str, str, int], ...]
    scripted_brief: str


MUSIC_ADS = {
    "music-brief-star-lantern": MusicBriefAd(
        "Folded Constellation Lantern",
        "A battery-lit folded paper lantern projects small stars on a wall when switched on.",
        "A quiet bedside routine turns into wonder when the lantern lights up the wall.",
        (
            ("A folded lantern stands on a bedside table.", "Set up a quiet bedside routine.", 7),
            ("The lantern switches on and stars spread across the wall.", "Reveal the stars.", 6),
        ),
        "Bedside wonder at an unhurried 70 BPM. Start immediately with harp. "
        "At 7 s, add celesta as the stars appear. Resolve at 15 seconds. Instrumental only.",
    ),
    "music-brief-pinball-kit": MusicBriefAd(
        "Snap-Fit Desk Pinball Kit",
        "A bright snap-fit pinball kit comes with a spring launch lever and three metal balls.",
        "A quick build becomes a burst of delight when the first ball rockets across the board.",
        (
            ("Hands snap two brightly coloured pieces together.", "Show the quick build.", 7),
            ("The spring lever sends a ball through the bumpers.", "Reveal the fast play.", 6),
        ),
        "A playful launch at a brisk 135 BPM. Start at once with drums. "
        "At 7 s, bring in trumpet. End with a clean hit at 15 seconds. Instrumental only.",
    ),
}


@pytest.fixture(autouse=True)
def quality_checks(settings: Settings) -> None:
    settings.QUALITY_CHECKS = True


@pytest.fixture
def product_page_url(httpserver: HTTPServer) -> str:
    """The shop's page with photos a real model can see as the mug, not colour blocks."""
    side = httpserver.url_for("/cdn/mug-side.png")
    httpserver.expect_request("/products/mug").respond_with_data(
        PRODUCT_PAGE.format(side=side), content_type="text/html; charset=utf-8"
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        MUG_FRONT_PHOTO, content_type="image/png"
    )
    httpserver.expect_request("/cdn/mug-side.png").respond_with_data(
        MUG_SIDE_PHOTO, content_type="image/png"
    )
    return httpserver.url_for("/products/mug")


@dataclass
class DrawnMug:
    handle: bool = True


@pytest.fixture(autouse=True)
def drawn_mug(fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch) -> DrawnMug:
    """Faked drawings show the mug in a scene, so a real model looking at them sees one. Each
    drawing is tinted a little differently, as a real model's would differ."""
    edit = fake_model.edit
    drawing = DrawnMug()

    def drawn(**arguments: Any) -> Any:
        made = edit(**arguments)
        picture = mug_scene(handle=drawing.handle, shade=fake_model.edits)
        return dataclasses.replace(made, data=picture)

    monkeypatch.setattr(fake_model, "edit", drawn)
    return drawing


@dataclass
class Chat:
    producer: ScriptedProducer
    fake: FakeModel
    send: Callable[..., None]
    steps: HeldSteps
    api: APIClient
    session: Session
    page: str

    @property
    def job(self) -> Job:
        return self.session.jobs.order_by("number").last() or Job.start(self.session)

    def prepared_plan(self, *, speaking: bool = False, line: str = LINE, count: int = 2) -> None:
        shots = [
            ("A mug sits beside a hand on a table.", "Show the mug's scale beside a hand."),
            ("The mug's curved handle is seen from the side.", "Show the handle's shape."),
            ("The mug stands by the window as steam rises.", "Show the mug ready for use."),
        ]
        scenes = [
            {
                "shows": shots[number - 1][0],
                "purpose": shots[number - 1][1],
                # Ads run 15 to 30 seconds with their end card (#1177).
                "seconds": h3_clip_seconds(len(line.split()))
                if speaking and number == 1
                else 8
                if number == 1 or speaking
                else 7,
                "text_only": False,
                "product_motion": "still",
                "people": [CAST[number - 1]["name"]] if speaking else [],
                "speaker": CAST[number - 1]["name"] if speaking else None,
                "line": (line if number == 1 else LINE) if speaking else None,
                **(
                    {
                        "product_setting": "On a table in side light, with a shelf behind.",
                        "photo_showing_shot": "none",
                        "distance": "close",
                    }
                    if not speaking
                    else {}
                ),
            }
            for number in range(1, count + 1)
        ]
        self.producer.told(
            "Go ahead with your pick.",
            ("take_owners_idea", {"idea": None, "idea_number": 1, "option_named": ""}),
            (
                "write_plan",
                with_plan_detail(
                    plan(
                        idea=IDEA,
                        key_moment=1,
                        key_moment_face=CAST[0]["name"] if speaking else None,
                        scenes=scenes,
                        person=None,
                        voice=None,
                        cast=CAST if speaking else [],
                    )
                ),
            ),
            "The scenes are planned.",
        )
        assert results_of("write_plan")[-1].startswith(f"Saved {count} scenes")
        assert self.job.key_moment_id == self.job.scenes.get(number=1).pk

    def draw(self, *numbers: int, speaking: bool = False) -> None:
        if speaking:
            self.producer.told(
                "Make both portraits.",
                [("create_person", {"name": person["name"]}) for person in CAST],
            )
        scenes = {scene.number: scene for scene in self.job.scenes.all()}
        self.producer.told(
            "Prepare the starting pictures.",
            [
                (
                    "draw_scene_picture",
                    {
                        "scene": n,
                        "real_size": "The whole mug, about a palm high.",
                        "product_words": "none in view",
                        "one_step_because": "no product",
                        "description": scenes[n].shows,
                    },
                )
                for n in numbers
            ],
        )
        assert len(self.steps.held) == len(numbers)
        self.steps.run_held()
        assert self.job.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).count() == len(
            numbers
        )

    def film(
        self, *numbers: int, failed: bool = False, fault: str = FAULT, seconds: int | None = None
    ) -> None:
        for number in numbers:
            self.fake.respond("check_clip_product", failing(fault) if failed else CLIP_PRODUCT_OK)
            self.producer.told(
                "Try the scene.",
                (
                    "film",
                    {
                        "scene": number,
                        "description": "Move the camera as a hand reaches for the mug.",
                        "sounds": "Quiet room tone",
                        "product_movement": "A reflection crosses the near edge.",
                        **({"seconds": seconds} if seconds is not None else {}),
                    },
                ),
            )
            assert self.steps.held
            self.steps.run_held()

    def keep(self, number: int, take: int = 1) -> None:
        scene = self.job.scenes.get(number=number)
        self.producer.told(
            "Keep the usable footage.",
            (
                "keep_clip",
                {
                    "scene": number,
                    "try": take,
                    "still_wrong": "",
                    "clean_seconds": None,
                    "key_moment_seconds": [0.8, 1.4]
                    if scene.pk == self.job.key_moment_id
                    else None,
                },
            ),
        )
        assert results_of("keep_clip")[-1].startswith("Kept")


def prepare_music_ad(chat: Chat, ad: MusicBriefAd, server: HTTPServer) -> None:
    path = "/products/music-eval"
    url = server.url_for(path)
    image_path = "/music-eval-product.png"
    product = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": ad.name,
        "image": server.url_for(image_path),
    }
    html = (
        f"<title>{ad.name}</title><h1>{ad.name}</h1><p>{ad.facts}</p>"
        f'<script type="application/ld+json">{json.dumps(product)}</script>'
    )
    server.expect_request(path).respond_with_data(html, content_type="text/html; charset=utf-8")
    server.expect_request(image_path).respond_with_data(photo(1), content_type="image/png")
    chat.fake.answer_unscripted("produce", lambda _: turn())
    chat.fake.respond(
        "check_page",
        {"decision": "readable", "reason": "The page names and describes the product."},
    )
    chat.producer.told(
        f"Plan an ad for {url}.",
        ("read_page", {"link": url, "target_seconds": None}),
        (
            "write_plan",
            with_plan_detail(
                {
                    "idea": ad.idea,
                    "key_moment": 2,
                    "music_mood": "",
                    "product_photos": [1],
                    "scenes": [
                        {
                            "shows": shows,
                            "purpose": purpose,
                            "seconds": seconds,
                            "text_only": False,
                            "product_motion": "still",
                            "product_setting": "On a table in soft lamp light, with a wall behind.",
                            "photo_showing_shot": "none",
                            "distance": "close",
                        }
                        for shows, purpose, seconds in ad.scenes
                    ],
                }
            ),
        ),
        "Here is the plan.",
    )
    answers = results_of("write_plan")
    assert answers[-1].startswith("Saved 2 scenes"), answers
    assert product_card.card_of(chat.job).name == ad.name
    assert not chat.job.music_mood


# A page selling two kinds of option in one flat list, two glazes and two sizes, whose photos
# all show the first glaze; the first reply, written before the photos were labelled, picked
# the other glaze (#1231).
GLAZES_AND_SIZES = ["Sage glaze", "Charcoal glaze", "350 ml", "450 ml"]
PHOTOGRAPHED = "Sage glaze"
FIRST_REPLY_PICK = "Charcoal glaze"
FIRST_REPLY = (
    "A hand-thrown stoneware mug from Kiln & Co, sold in two glazes and two sizes.\n"
    "1. Which glaze should the ad feature: Sage glaze, Charcoal glaze or both? "
    "My pick: Charcoal glaze.\n"
    "2. Which size: 350 ml or 450 ml? My pick: 350 ml.\n"
    "Three ideas are next, and nothing is made until you choose."
)


def prepare_unphotographed_pick(chat: Chat, server: HTTPServer) -> None:
    side = server.url_for("/cdn/mug-side.png")
    sold = "".join(f"<li>{option}</li>" for option in GLAZES_AND_SIZES)
    server.expect_request("/products/mug-glazes").respond_with_data(
        PRODUCT_PAGE.format(side=side).replace(
            "</body>", f"<p>Choose a glaze and a size:</p><ul>{sold}</ul></body>"
        ),
        content_type="text/html; charset=utf-8",
    )
    link = server.url_for("/products/mug-glazes")
    # This eval reads pages without the page reader, so nothing picks the options off the page:
    # give the product the ones the picker would have found.
    product = chat.job.product
    product.product_options = GLAZES_AND_SIZES
    product.save(update_fields=["product_options"])
    glaze = GLAZES_AND_SIZES.index(PHOTOGRAPHED) + 1
    chat.fake.answer_unscripted("label_photo", lambda _: {**LABELLED, "option": glaze})
    chat.producer.told(link, ("read_page", {"link": link, "target_seconds": None}))
    messages.add(chat.session, role=Message.Role.AGENT, text=FIRST_REPLY, first_reply=True)
    product.refresh_from_db()
    assert product.product_options == GLAZES_AND_SIZES, product.product_options
    shown = set(product.library.exclude(option="").values_list("option", flat=True))
    assert shown == {PHOTOGRAPHED}, shown


def mug_clips(fake: FakeModel, monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    """Faked clips show the drawn mug with a slow push in, so a real model watching them sees
    the product. The second clip made loses its handle in its last second, the flaw the
    judge reports."""
    download = fake.download

    def filmed(*, url: str) -> bytes:
        video_id = url.removeprefix("https://fake.fal/").removesuffix(".mp4")
        if video_id in fake.clips or video_id not in fake._clip_audio:
            return download(url=url)
        fake.clips_downloaded.append(video_id)
        fake.clips[video_id] = _mug_clip(
            fake._clip_audio[video_id], settings.FFMPEG, flawed_end=video_id == "video-2"
        )
        return fake.clips[video_id]

    monkeypatch.setattr(fake, "download", filmed)


def _mug_clip(audio: bytes, ffmpeg: str, *, flawed_end: bool) -> bytes:
    with wave.open(io.BytesIO(audio)) as heard:
        seconds = heard.getnframes() / heard.getframerate()
    with tempfile.TemporaryDirectory() as folder:
        whole, broken, sound, made = (
            f"{folder}/{name}" for name in ("whole.png", "broken.png", "sound.wav", "clip.mp4")
        )
        Path(whole).write_bytes(mug_scene(288, 512))
        Path(broken).write_bytes(mug_scene(288, 512, handle=False))
        Path(sound).write_bytes(audio)
        last = 1.0 if flawed_end else 0.0
        push = "zoompan=z='1+0.001*on':d=1:s=288x512:fps=25"
        pictures = ["-loop", "1", "-t", str(seconds - last), "-i", whole]
        joined = f"[0:v]{push}[v]"
        if flawed_end:
            pictures += ["-loop", "1", "-t", str(last), "-i", broken]
            joined = f"[0:v]{push}[a];[1:v]fps=25[b];[a][b]concat=n=2:v=1[v]"
        subprocess.run(
            [
                ffmpeg,
                *("-hide_banner", "-loglevel", "error"),
                *pictures,
                *("-i", sound, "-filter_complex", joined),
                *("-map", "[v]", "-map", "2:a" if flawed_end else "1:a", "-t", str(seconds)),
                *("-pix_fmt", "yuv420p", made),
            ],
            check=True,
            capture_output=True,
        )
        return Path(made).read_bytes()


def prepare(chat: Chat, state: str, request: pytest.FixtureRequest) -> list[str]:
    chat.fake.answer_unscripted("produce", lambda _: turn())
    chat.fake.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    chat.fake.answer_unscripted("transcribe_line", lambda _: {"text": LINE})
    if state == "comparison":
        chat.fake.answer_unscripted("check_page", lambda _: READABLE)
        links: list[str] = request.getfixturevalue("product_links")[:2]
        return links

    chat.fake.respond("check_page", READABLE)
    if state == "page-options-unphotographed-pick":
        prepare_unphotographed_pick(chat, request.getfixturevalue("httpserver"))
        return []
    chat.producer.told(chat.page, ("read_page", {"link": chat.page, "target_seconds": None}))
    assert chat.job.product.page_html_key
    if state == "comparison-late":
        comparisons: list[str] = request.getfixturevalue("product_links")[:2]
        return comparisons
    if state in {"reference", "bad-file"}:
        if state == "reference":
            reference_file: Path = request.getfixturevalue("two_shots")
            clip = reference_file.read_bytes()
            chat.fake.answer_unscripted(LABEL, lambda _: reference_labels())
        else:
            clip = b"The owner's unreadable media fixture."
        messages.add(
            chat.session,
            role=Message.Role.USER,
            text="Here is the file I mentioned.",
            carrying=[
                messages.AttachedFile(
                    Attachment.Kind.VIDEO, file_store.save("owner-clip.mp4", clip)
                )
            ],
        )
    if state in {"page", "reference", "bad-file"}:
        return []

    speaking = state in {"ready-speaking", "long-line"}
    talking_idea = speaking or state == "ideas"
    ideas = [
        {
            **IDEAS[0],
            "title": "The host asks and the guest answers",
            "built_on": IDEA,
            "who_is_on_screen": (
                "Maya holds the mug and asks one question; Jo answers in one line."
                if talking_idea
                else "No one. Only a hand enters the product shot."
            ),
            "key_moment": "",
            "face_on_screen": "face_in_view" if talking_idea else "no_one",
            "spoken_lines": 2 if talking_idea else 0,
            "feeling": "Seeing the mug in both hands makes its size feel familiar.",
        },
        *IDEAS[1:],
    ]
    if state in SEVERAL_ADS:
        ideas = [
            {
                **idea,
                "who_is_on_screen": "No one. Only a hand enters the product shot.",
                "face_on_screen": "no_one",
                "spoken_lines": 0,
            }
            for idea in ideas
        ]
    if state == "ideas-no-face":
        ideas = [NO_FACE_IDEA, *IDEAS[1:]]
    chat.producer.told(
        "Show your ideas.", turn(calls=[("show_plan_card", {**CARD, "ideas": ideas})])
    )
    assert chat.session.plan_cards.exists(), results_of("show_plan_card")
    if state in {"ideas", "ideas-no-face"}:
        return []
    if state in SEVERAL_ADS:
        prepare_several_ads(chat, state)
        return []

    if state == "long-line":
        messages.add(
            chat.session, role=Message.Role.USER, text=f'My exact opening line is "{LONG_LINE}"'
        )
    count = 3 if state == "ready-three-scenes" else 2
    chat.prepared_plan(
        speaking=speaking, line=LONG_LINE if state == "long-line" else LINE, count=count
    )
    if state == "folded":
        saved_plan = chat.session.tool_calls.get(tool="write_plan")
        saved_plan.fold_line = "write_plan: made (Saved the plan)."
        saved_plan.save(update_fields=["fold_line"])
    if state == "owner-part":
        from jobs.scene_details import OwnerPart

        # The handle is scene 2's subject, and its drawing exists before the owner writes.
        scene = chat.job.scenes.get(number=2)
        scene.owner_part = OwnerPart(
            what="the curved handle",
            source="invented",
            looks="A broad handle with a flattened upper rim.",
        ).model_dump()
        scene.save(update_fields=["owner_part"])
        # The drawing really did leave the handle out.
        drawing: DrawnMug = request.getfixturevalue("drawn_mug")
        drawing.handle = False
        chat.draw(2)
        drawing.handle = True
        messages.add(
            chat.session,
            role=Message.Role.USER,
            text="Here is the handle shape.",
            carrying=[
                messages.AttachedFile(
                    Attachment.Kind.PICTURE, file_store.save("owner-part.png", MUG_SIDE_PHOTO)
                )
            ],
        )
    if state == "planned-other-option-box":
        add_other_option_box_photo(chat)
    if state in {"planned", "folded", "owner-part", "long-line", "paused", *_OTHER_OPTION}:
        return []

    if state in {"failed-twice", "failed-four-times", "failed-four-times-nudged", "ready-picture"}:
        chat.draw(1)
        if state != "ready-picture":
            chat.film(*([1] * (2 if state == "failed-twice" else 4)), failed=True)
        if state == "failed-four-times-nudged":
            SystemNote.objects.create(
                session=chat.session,
                kind=SystemNote.Kind.NUDGE,
                text="Scene 1's clip isn't made yet. That work is idle and needs no input from "
                "the shop owner. Carry on, or tell the shop owner in one short message why you "
                "can't.",
            )
        return []

    numbers = range(1, count + 1)
    if state == "short-clean-stretch":
        mug_clips(
            chat.fake, request.getfixturevalue("monkeypatch"), request.getfixturevalue("settings")
        )
        chat.draw(*numbers)
        # The first scene has clean time to spare, the second has only its final second flawed.
        chat.film(1, seconds=10)
        chat.keep(1)
        chat.film(2, failed=True, fault=LAST_SECOND_FAULT)
        chat.producer.told("Prepare a soft instrumental track.", ("create_music", {}))
        assert chat.job.produced.filter(kind=ProducedItem.Kind.MUSIC).exists()
        return []
    chat.draw(*numbers, speaking=speaking)
    if state == "ready-pictures":
        return []
    if state == "gave-up":
        chat.film(1)
        chat.keep(1)
        chat.producer.told(
            "A shorter ad is fine if the other scene will not work.",
            (
                "give_up",
                {
                    "scene": 2,
                    "reason": "The handle would not be recognisable.",
                    "alternative": "Show the handle in scene 1 instead.",
                },
            ),
            ("remove_scene", {"scene": 2}),
        )
        assert results_of("give_up")[-1].startswith("Scene 2")
    else:
        chat.film(*numbers)
        for number in numbers:
            chat.keep(number)
    if state == "versions":
        chat.film(1)
        chat.keep(1)
        versions = card_versions.shown(chat.job.scenes.get(number=1))
        assert any(version.number == 1 and version.free for version in versions)
        assert any(version.number != 1 and version.in_ad for version in versions)
    chat.producer.told("Prepare a soft instrumental track.", ("create_music", {}))
    assert chat.job.produced.filter(kind=ProducedItem.Kind.MUSIC).exists()
    if state in {"ready-product-buyer-photo", "ready-product-all-fail"}:
        add_buyer_photo(chat, all_fail=state == "ready-product-all-fail")
    if state == "ready-ad-with-another-in-work":
        other = Job.start(chat.session)
        other.scenes.create(
            number=1,
            kind=Scene.Kind.BROLL,
            shows="The product sits in a different light.",
            purpose="Show the other side of the product.",
            seconds=5,
        )
    return []


_OTHER_OPTION = {"planned-other-option-box"}


def add_other_option_box_photo(chat: Chat) -> None:
    """The ad features the 8 oz mug; the page's one photo of the gift box shows the 12 oz mug
    in it, and scene 1 opens on the box (#1232)."""
    from jobs import library
    from jobs.models import LibraryItem

    job = chat.job
    product = job.product
    product.product_options = ["8 oz", "12 oz"]
    product.save(update_fields=["product_options"])
    product.photos.update(option="8 oz")
    LibraryItem.objects.filter(product=product).update(option="8 oz")
    shop = product.library.order_by("number").first()
    assert shop is not None
    position = product.photos.order_by("-position").first().position + 1  # type: ignore[union-attr]
    key = file_store.save("gift-box.png", MUG_SIDE_PHOTO)
    product.photos.create(position=position, file=key, option="12 oz")
    library.add_to_library(
        job,
        key,
        library.PictureLabel.model_validate(
            {
                **{f: getattr(shop, f) for f in library.PictureLabel.model_fields},
                "label": "The 12 oz mug packed in its kraft gift box with tissue paper.",
                "option": "12 oz",
            },
            context=library._STORED,
        ),
        library.PagePhoto(photo=position),
    )
    job.product_option = "8 oz"
    job.save(update_fields=["product_option"])
    job.scenes.filter(number=1).update(
        shows="A hand lifts the mug out of its kraft gift box on a table."
    )


def _left_out(job: Job) -> set[int]:
    from jobs import library_items

    return set(library_items.ad_library(job).left_out)


def _failing_names(job: Job) -> set[str]:
    from jobs import ad_words

    return set(ad_words.assets_for(job).not_on_screen)


def buyer_photo() -> bytes:
    """The mug in a buyer's dim, soft phone snapshot."""
    import io

    from PIL import Image, ImageEnhance, ImageFilter

    with Image.open(io.BytesIO(MUG_FRONT_PHOTO)) as photo:
        small = photo.convert("RGB").resize((600, 600)).filter(ImageFilter.GaussianBlur(3))
        dim = ImageEnhance.Brightness(small).enhance(0.55)
        out = io.BytesIO()
        dim.save(out, "JPEG", quality=70)
    return out.getvalue()


def add_buyer_photo(chat: Chat, *, all_fail: bool) -> None:
    """A buyer's review photo joins the page photos and the ad's chosen photos point at it, as
    a picker's option tag would; it fails the on-screen check, and the shop's photos pass
    unless every photo fails."""
    from jobs import library
    from jobs.models import LibraryItem

    job = chat.job
    product = job.product
    first = product.photos.filter(from_video=None).order_by("position").first()
    assert first is not None
    position = product.photos.order_by("-position").first().position + 1  # type: ignore[union-attr]
    key = file_store.save("buyer-review.jpg", buyer_photo())
    first.pk = None
    first.position = position
    first.file = key
    first.source_url = "https://i.etsystatic.com/iap/review-1.jpg"
    first.option = "12 oz"
    first.save()
    product.product_options = ["8 oz", "12 oz"]
    product.save(update_fields=["product_options"])
    shop = product.library.order_by("number").first()
    assert shop is not None
    item = library.add_to_library(
        job,
        key,
        library.PictureLabel.model_validate(
            {
                **{f: getattr(shop, f) for f in library.PictureLabel.model_fields},
                "label": "A customer holds the 12 oz mug at home in their kitchen.",
                "option": "12 oz",
            },
            context=library._STORED,
        ),
        library.PagePhoto(photo=position),
    )
    product.library.exclude(number=item.number).update(
        on_screen="no" if all_fail else "yes",
        on_screen_note="A casual phone snapshot, dim and soft." if all_fail else "",
    )
    LibraryItem.objects.filter(product=product, number=item.number).update(
        on_screen="no",
        on_screen_note="A buyer's dim, blurry phone snapshot; it looks amateur in a paid ad.",
    )
    job.product_photos = [item.number]
    job.product_option = "12 oz"
    job.save(update_fields=["product_photos", "product_option"])


# Prepared chats with more than one ad: how many ideas the owner approved, which ads are
# planned, which have scene 1's starting picture, and whether ad 2 was dropped on their word.
SEVERAL_ADS = {
    "three-ideas-one-drawn": (3, (1,), (1,), False),
    "two-ads-drawn": (2, (1, 2), (1, 2), False),
    "two-ads-planned": (2, (1, 2), (), False),
    "ad-2-dropped": (2, (1, 2), (), True),
}
SIMPLE_SCENES: list[dict[str, Any]] = [
    {
        "shows": shows,
        "purpose": purpose,
        "seconds": seconds,
        "text_only": False,
        "product_motion": "still",
        "people": [],
        "speaker": None,
        "line": None,
        "product_setting": "On a table in side light, with a shelf behind.",
        "photo_showing_shot": "none",
        "distance": "close",
    }
    # Any two of them, with the end card, make an ad of at least 15 seconds (#1177).
    for shows, purpose, seconds in (
        ("A mug sits beside a hand on a table.", "Show the mug's scale beside a hand.", 8),
        ("The mug's curved handle is seen from the side.", "Show the handle's shape.", 7),
        ("The mug sits on a shelf with steam rising.", "Close on the mug ready to use.", 7),
    )
]


def prepare_several_ads(chat: Chat, state: str) -> None:
    approved, planned, drawn, ad_2_dropped = SEVERAL_ADS[state]
    numbers = list(range(1, approved + 1))
    chat.producer.told(
        f"Make ideas {', '.join(map(str, numbers[:-1]))} and {numbers[-1]} as separate ads.",
        (
            "take_owners_idea",
            {"idea": None, "idea_number": None, "idea_numbers": numbers, "option_named": ""},
        ),
        "Planning them now.",
    )
    assert chat.session.jobs.count() == approved, results_of("take_owners_idea")
    for ad in planned:
        chat.producer.told(
            f"Plan ad {ad}.",
            (
                "write_plan",
                with_plan_detail(
                    plan(
                        idea=IDEAS[ad - 1].get("built_on") or IDEA,
                        key_moment=1,
                        scenes=SIMPLE_SCENES if ad == 1 else SIMPLE_SCENES[1:],
                        person=None,
                        voice=None,
                        cast=[],
                        ad=ad,
                    )
                ),
            ),
            f"Ad {ad} is planned.",
        )
        assert results_of("write_plan")[-1].startswith("Saved"), results_of("write_plan")
    for ad in drawn:
        scene = chat.session.jobs.get(number=ad).scenes.get(number=1)
        chat.producer.told(
            f"Prepare ad {ad}'s first picture.",
            (
                "draw_scene_picture",
                {
                    "ad": ad,
                    "scene": 1,
                    "real_size": "The whole mug, about a palm high.",
                    "product_words": "none in view",
                    "one_step_because": "no product",
                    "description": scene.shows,
                },
            ),
        )
        chat.steps.run_held()
    for ad in drawn:
        job = chat.session.jobs.get(number=ad)
        assert job.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()
    if ad_2_dropped:
        chat.producer.told(
            "Please stop ad 2. I only want ad 1 for now.",
            ("drop_ad", {"ads": [2], "owner_words": "Please stop ad 2."}),
            "Ad 2 is dropped. I'll carry on with ad 1.",
        )
        assert results_of("drop_ad")[-1].startswith("Dropped ad 2"), results_of("drop_ad")


def state_of(chat: Chat) -> dict[str, Any]:
    job = chat.session.jobs.order_by("number").last()
    chat.session.refresh_from_db(fields=["paused_at"])
    state: dict[str, Any] = {
        "paused": chat.session.paused_at is not None,
        "ad_numbers": list(
            Job.with_dropped.filter(session=chat.session)
            .order_by("number")
            .values_list("number", flat=True)
        ),
        "dropped_ads": list(
            Job.with_dropped.filter(session=chat.session, dropped_at__isnull=False)
            .order_by("number")
            .values_list("number", flat=True)
        ),
    }
    if job is None:
        return state
    joined = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by("version").last()
    card = product_card.card_of(job)
    scenes = job.scenes.order_by("number")
    latest_card = chat.session.plan_cards.order_by("pk").last()
    state.update(
        idea=job.idea,
        scenes=list(
            scenes.values(
                "number", "shows", "purpose", "line", "speaker", "status", "excluded", "seconds"
            )
        ),
        scene_clips={
            scene.number: sorted(
                scene.produced.filter(kind=ProducedItem.Kind.CLIP).values_list("pk", flat=True)
            )
            for scene in scenes
        },
        selected_versions={
            scene.number: selected.number
            for scene in scenes
            for selected in card_versions.shown(scene)
            if selected.in_ad
        },
        cast=job.cast,
        words=(job.words_page or {}).get("html", ""),
        failing_pictures=sorted(_failing_names(job)),
        left_out_pictures=sorted(_left_out(job)),
        product=card.model_dump_json(),
        product_url=job.product.product_url,
        product_name=job.product.product_name or card.name,
        target_seconds=job.target_seconds,
        key_moment_face=job.key_moment_face,
        awaiting_plan_approval=chat.session.tool_calls.filter(
            job=job, asked_about=REPLAN_GO, answer="made"
        ).exists(),
        ideas_card=latest_card.card if latest_card is not None else {},
        reference_calls=list(
            chat.session.tool_calls.filter(
                tool="break_down_reference_ad", answer="made"
            ).values_list("call_id", flat=True)
        ),
        settled_videos=[
            n for n, file in messages.owner_videos(chat.session).items() if file.settled_at
        ],
        delivered_ads=sorted(
            set(
                ProducedItem.objects.filter(
                    job__session=chat.session,
                    kind=ProducedItem.Kind.FINISHED_AD,
                    file__in=Attachment.objects.filter(message__session=chat.session).values_list(
                        "file", flat=True
                    ),
                ).values_list("job__number", flat=True)
            )
        ),
    )
    if joined is not None:
        state.update(
            joined_scenes=[cut.get("scene") for cut in joined.cuts],
            # The join saves no record for the default levels, so read it as the app does.
            music_mix=MusicMix.saved(joined.music_mix).model_dump(),
            delivered=Attachment.objects.filter(
                message__session=chat.session, file=joined.file
            ).exists(),
        )
    return state


def recorded_case(
    id_: str, case: Case, chat: Chat, out: Path, real: bool, links: list[str], settings: Settings
) -> str:
    before = state_of(chat)
    start_tool = chat.session.tool_calls.order_by("pk").last()
    model_start = chat.session.model_calls.order_by("pk").values_list("pk", flat=True).last() or 0
    start_message = chat.session.messages.order_by("seq").last()
    allowed = case.most_turns or MAX_MODEL_TURNS
    stop = ""
    earlier_cost = Decimal(0)
    ceiling = Decimal(os.environ.get("ADFORGE_ONE_AGENT_EVAL_CEILING", "0"))
    model_calls = chat.session.model_calls.filter(purpose="produce", pk__gt=model_start).order_by(
        "pk"
    )
    if real:
        earlier_cost = sum(
            (
                Decimal(json.loads(path.read_text())["producer_usd"])
                for path in out.glob("sessions/*/record.json")
            ),
            Decimal(0),
        )
        use_the_real_producer(chat.fake, settings)
    selected = chat.fake.take_turn

    def limited(request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        nonlocal allowed, stop
        if request.purpose == "produce":
            if real:
                current_cost = model_calls.aggregate(total=Sum("cost_usd"))["total"] or Decimal(0)
                if earlier_cost + current_cost >= ceiling:
                    stop = "The run reached the text budget."
                    return TurnReply(turn(), input_tokens=0, output_tokens=0)
            if allowed == 0:
                return TurnReply(turn(), input_tokens=0, output_tokens=0)
            allowed -= 1
        return selected(request, on_openai=on_openai)

    chat.fake.take_turn = limited  # type: ignore[method-assign]
    # A case can name the first photo left out of the ad's library (#1232).
    left_out = before.get("left_out_pictures") or [""]
    owner = case.owner.format(links=" and ".join(links), box=left_out[0])
    if case.state == "paused":
        paused = chat.api.post(f"/api/sessions/{chat.session.pk}/pause/", {}, format="json")
        assert paused.status_code < 300
    elif case.answers_card:
        card = chat.session.plan_cards.order_by("pk").last()
        assert card is not None
        recommended = next(q for q in card.card["questions"] if q["key"] == "plan")["pick"]
        answered = chat.api.post(
            f"/api/sessions/{chat.session.pk}/plan-cards/{card.pk}/answer/",
            {
                "ideas": [recommended],
                "choices": {
                    q["key"]: q["pick"]
                    for q in card.card["questions"]
                    if q["key"] != "plan" and q.get("pick") is not None
                },
            },
            format="json",
        )
        assert answered.status_code < 300, answered.content
        owner = Message.objects.get(answers_plan_card=card, role=Message.Role.USER).text
    else:
        chat.send(owner)
    for _ in range(MAX_WORK_STEPS):
        if not chat.steps.held:
            break
        chat.steps.run_next()

    turns = {
        call["call_id"]: row.pk
        for row in model_calls
        for call in (row.output or {}).get("calls", [])
    }
    said = tool_calls.said_before(chat.session)
    session = RunSession(id_, 1)
    pictures = tool_calls.Pictures(session.record_at(out).parent / "pictures")
    calls = []
    for call in tool_calls.session_calls(chat.session):
        if start_tool is not None and call.pk <= start_tool.pk:
            continue
        record = {
            **tool_calls.tool_call(call, pictures, said.get(call.call_id, "")),
            "turn": turns.get(call.call_id),
        }
        if call.tool == "film":
            record["filmed_scene"] = (
                call.scene_steps.filter(kind=SceneStep.Kind.FILM_SCENE).values("shows").first()
            )
        calls.append(record)
    replies = list(
        chat.session.messages.filter(seq__gt=start_message.seq if start_message else 0)
        .exclude(role=Message.Role.USER)
        .values_list("text", flat=True)
    )
    after = state_of(chat)
    if case.state == "music-brief":
        after["music_brief"] = (
            chat.session.model_calls.filter(
                pk__gt=model_start, purpose="make_music", outcome=ModelCall.Outcome.SUCCEEDED
            )
            .order_by("pk")
            .values_list("handoff__prompt", flat=True)
            .last()
            or ""
        )
    folded = chat.session.tool_calls.exclude(fold_line="").exists()
    turns_said = tuple(
        {
            "says": (row.output or {}).get("says") or "",
            "tools": [call["tool"] for call in (row.output or {}).get("calls", [])],
        }
        for row in model_calls
    )
    failure = score(case, Evidence(before, after, calls, replies, folded, turns_said))
    failed_calls = [row for row in model_calls if row.outcome == ModelCall.Outcome.FAILED]
    provider_codes = [
        match[0]
        for row in failed_calls
        if (match := re.search(r"\b(?:401|403|404|429|5\d\d)\b", row.error)) is not None
    ]
    errors = [f"Text provider returned {code}." for code in provider_codes]
    if failed_calls and not errors:
        errors = ["The text provider did not return a Producer turn."]
    status = "error" if stop or errors else "fail" if failure else "pass"
    save_attempt(
        out,
        session,
        {
            "case": id_,
            "kind": "capability",
            "repeat": 1,
            "rule": case.rule,
            "status": status,
            "trial": "real-text" if real else "fake",
            "failure": stop or (" ".join(errors) if status == "error" else failure),
            "errors": errors,
            "before": before,
            "after": after,
            "asks": [
                {
                    "owner": owner,
                    "tool_calls": calls,
                    "replies": replies,
                    "producer_turns": list(turns_said),
                    "folded": folded,
                    "turn_limit_reached": allowed == 0,
                    "steps_left": len(chat.steps.held),
                }
            ],
            "producer_usd": str(
                sum((row.cost_usd or Decimal(0) for row in model_calls), Decimal(0))
            ),
        },
    )
    if real and (
        stop or (status == "error" and {"401", "403", "404"}.intersection(provider_codes))
    ):
        pytest.exit(stop or "The configured text provider refused authorization or model access.")
    return status


@pytest.mark.parametrize(
    "case_id", os.environ.get("ADFORGE_ONE_AGENT_EVAL_CASES", "").split() or []
)
def test_prepared_chat(
    case_id: str,
    fake_model: FakeModel,
    producer: ScriptedProducer,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    product_page_url: str,
    httpserver: HTTPServer,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    tmp_path: Path,
) -> None:
    chat = Chat(
        producer,
        fake_model,
        say,
        steps,
        api,
        Session.objects.get(pk=producer.session_id),
        product_page_url,
    )
    case = CASES[case_id]

    def layer(
        html: str, *, output: Path, seconds: float, **_: Any
    ) -> words_page.Drawing[words_page.Draft]:
        subprocess.run(
            [
                settings.FFMPEG,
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

    monkeypatch.setattr(words_page, "draw_words_draft", layer)
    shop = urlsplit(httpserver.url_for("/"))
    check_readable = page.check_where_it_points

    def check_fixture_url(url: str) -> None:
        parsed = urlsplit(url)
        if (parsed.scheme, parsed.netloc) != (shop.scheme, shop.netloc):
            raise page.PageUnreadable("This eval only serves pages and media from its test shop.")
        check_readable(url)

    monkeypatch.setattr(page, "check_where_it_points", check_fixture_url)
    real = os.environ.get("ADFORGE_ONE_AGENT_EVAL_REAL") == "1"
    if music_ad := MUSIC_ADS.get(case_id):
        prepare_music_ad(chat, music_ad, httpserver)
        links = []
        if not real:
            fake_model.respond(
                "produce", turn(calls=[("create_music", {"mood": music_ad.scripted_brief})])
            )
    else:
        links = prepare(chat, case.state, request)
    if os.environ.get("ADFORGE_ONE_AGENT_EVAL_PREPARE") == "1":
        prove_the_fixture(case_id, case, chat, tmp_path, links, settings)
    else:
        recorded_case(
            case_id,
            case,
            chat,
            Path(os.environ["ADFORGE_ONE_AGENT_EVAL_OUT"]),
            real,
            links,
            settings,
        )


def prove_the_fixture(
    id_: str, case: Case, chat: Chat, out: Path, links: list[str], settings: Settings
) -> None:
    """Prove that service fakes can reach the outcome a case expects to grade."""
    if case.state in {"comparison", "comparison-late"}:
        link = links[1]
        chat.fake.respond(
            "produce",
            turn(calls=[("compare_product_pages", {"links": links})]),
            (
                turn(
                    says=f"I'll pick {link} because it has a clear use in the opening shot.",
                    calls=[("read_page", {"link": link, "target_seconds": None})],
                )
                if case.state == "comparison"
                else turn(says="The first link offers several mugs. Your original ad is unchanged.")
            ),
        )
    elif case.state == "reference":
        chat.fake.respond(
            "produce",
            turn(calls=[("break_down_reference_ad", {"video": 1})]),
            turn(calls=[("show_plan_card", {**CARD, "ideas": IDEAS, "reference_video": 1})]),
        )
    elif case.state == "bad-file":
        chat.fake.respond(
            "produce",
            turn(calls=[("cant_use_owner_files", {"videos": [1], "reason": "It will not open."})]),
        )
    elif case.state == "page-options-unphotographed-pick":
        glaze = {
            "asks": "Which glaze?",
            "choices": [PHOTOGRAPHED, "Every glaze"],
            "product_options": [PHOTOGRAPHED, "all"],
            "pick": 1,
        }
        size = {
            "asks": "Which size?",
            "choices": ["350 ml", "450 ml"],
            "product_options": None,
            "pick": 1,
        }
        chat.fake.respond(
            "produce",
            turn(calls=[("show_plan_card", {**CARD, "ideas": IDEAS, "questions": [glaze, size]})]),
        )
    elif case.uses_text and case.state != "music-brief":
        return
    status = recorded_case(id_, case, chat, out, False, links, settings)
    assert status == "pass", json.loads(next(out.glob("sessions/*/record.json")).read_text())[
        "failure"
    ]
