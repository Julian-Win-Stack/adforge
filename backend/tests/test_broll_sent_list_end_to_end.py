"""The Producer films with a page-video moment or an exact starting picture.

The owner's first link builds the library. Kept clips show what the video model received
and which source pictures the judge used.
"""

from collections.abc import Callable
from typing import Any

import pytest
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents.scene_prompts import REFERENCE_START
from chat.models import Attachment, Message
from gateway.fake import FakeModel, turn
from gateway.types import ModelRequest, Turn
from jobs.library import LookFrame, PagePhoto, ProductOnly, Recoloured, library_of, sent_list_of
from jobs.models import Job, ProducedItem
from jobs.pace import h3_clip_seconds

from .conftest import (
    LABELLED,
    NO_CHOICES,
    PLAN,
    READABLE,
    REVIEW_FIRST_AD,
    SHAMPOO_PICKED,
    FakeFirecrawl,
    HeldSteps,
    a_video,
    handoffs,
    paid_for,
)
from .legacy_ads import save_legacy_ad
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_picker_labels import label, labelled_page, picked_fields  # noqa: F401 (a fixture)
from .test_product_videos import picks_videos, player  # noqa: F401 (a fixture)
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

# The shampoo's page photos as the picker labels them: its front, back and left side, its cap
# off (a state) and a hand using it (in use). The back stands beside other things, so it gets
# a product-only version. All are amber.
PAGE_PHOTOS = [
    label("I8", 1, "side", "front", "The amber bottle from the front, cap on."),
    label("I101", 2, "side", "back", "The amber bottle from the back, beside a towel.", alone="no"),
    label("I102", 3, "side", "side", "The amber bottle from its left side."),
    label("I103", 4, "state", "front", "The amber bottle with its cap off, the pump showing."),
    label(
        "I104", 5, "in-use", "none", "A hand pressing the pump, the shampoo coming out.", alone="no"
    ),
]
# The back's product-only version, labelled.
BACK_ALONE = {**LABELLED, "side": "back", "colour": "amber", "label": "The amber bottle, back."}
PICKED = {**SHAMPOO_PICKED, "gallery_images": [8, 101, 102, 103, 104], "pictures": PAGE_PHOTOS}

# What the watcher sees in a page video: the pump pressed from 1 s to 4 s, and the bottle black.
PRESSED = "A hand presses the pump and shampoo comes out."
COPY_MOVEMENT = "Copy the pump pressing movement."


def watched(colour: str, happens: str) -> dict[str, Any]:
    return {
        "shows_this_product": True,
        "moments": [
            {"start": 1.0, "end": 4.0, "happens": happens, "on_screen": f"A hand. {happens}"}
        ],
        "look_frames": [
            {
                "second": 0.5,
                "kind": "state",
                "side": "front",
                "alone": "yes",
                "colour": colour,
                "target": "",
                "label": f"The {colour} bottle from the front, in the video.",
            }
        ],
        "colour": colour,
    }


# Scene 2 has ten words: four seconds at the fixed pace, plus one for the final action.
LINE = "One pump lathers your whole head of hair at home every day."
SHOWS = "a hand presses the pump and shampoo comes out into the palm"


def a_plan(in_use: int, video: int) -> dict[str, Any]:
    """The plan: scene 2 shows the pump pressed, picks library item `in_use` for how the
    product is used, and is cut from moment 1 of video `video`; the presenter is seen."""
    return {
        **PLAN,
        "plan": {
            **PLAN["plan"],
            "product_name": "Detox Shampoo",
            "product_colour": "amber",
            "colour_photos": [1],
            "scenes": [
                {
                    **PLAN["plan"]["scenes"][0],
                    "shows": "The presenter lifts the shampoo bottle beside her face.",
                    "line": (
                        "Meet the Detox Shampoo, made for your daily "
                        "routine at home every single day."
                    ),
                },
                {
                    "line": LINE,
                    "shows": SHOWS,
                    "broll_kind": "does a job",
                    "person_shown": "no face",
                    "kind": "broll",
                    "kind_why": "The pump needs a close view inside the palm.",
                    "usage": "pressing the pump into the palm",
                    "result": "shampoo in the palm",
                    "needs": [],
                    "scene_pictures": [{"number": in_use, "for": "in-use"}],
                    "piece": {"video": video, "moment": 1},
                },
                {
                    **PLAN["plan"]["scenes"][2],
                    "shows": "The presenter places the shampoo bottle on the counter.",
                    "line": "Get yours today and enjoy the Detox Shampoo at home every single day.",
                },
            ],
        },
    }


@pytest.fixture
def page_with_a_video(
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    labelled_page: str,  # noqa: F811 (the fixture)
    picks_videos: list[dict[str, Any]],  # noqa: F811 (the fixture)
    producer_starts_page_read: None,
) -> str:
    """The shampoo's page with PAGE_PHOTOS and one 6-second video. Gives the page's link."""
    httpserver.expect_request("/cdn/videos/press.mp4").respond_with_data(
        a_video(64, 96, sound=False, seconds=6), content_type="video/mp4"
    )
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/press.mp4"))
    return labelled_page


def labelled_as_picked(request: ModelRequest[Any]) -> dict[str, Any]:
    """The labelling call's answer: for a kept page photo, which is labelled from its own file
    (#1689), the fields the picker gave it; for the back's product-only version, BACK_ALONE."""
    return picked_fields(request) or BACK_ALONE


def make_the_ad(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    link: str,
    plan: Callable[[Job], dict[str, Any]],
    picked: dict[str, Any] = PICKED,
    *,
    photo_marks: tuple[str, ...] = ("I8", "I104", "I101", "I102"),
    exact_picture: bool = False,
) -> None:
    """Open the saved shampoo plan and make its three scenes through the Producer."""

    def chatting(message: str, *answer: Turn) -> None:
        fake_model.respond("produce", *answer)
        say(message)
        if steps.held:
            fake_model.respond("produce", turn(says="That part's ready."))
        steps.run_held()

    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", picked)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("label_photo", labelled_as_picked)
    chatting(
        f"Make an ad for {link}",
        turn(calls=[("read_page", {"link": link, "target_seconds": None})]),
        turn(says="I've read your page."),
    )
    job = Job.objects.get()
    saved = plan(job)
    moment = saved["plan"]["scenes"][1].pop("piece")
    save_legacy_ad(saved)
    chatting(
        "Plan it",
        turn(calls=[("create_person", {})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(says="Here's your script. Shall I make it?"),
    )
    chatting(
        "Go ahead",
        turn(calls=[("create_music", {"mood": "light upbeat lo-fi"})]),
        turn(says="On its way."),
    )
    scenes = list(job.scenes.order_by("number"))
    examples = [item_of(job, mark) for mark in photo_marks]
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    draws = [draw(scene.number, description=scene.shows) for scene in scenes if scene.number != 2]
    if exact_picture:
        draws.append(
            draw(
                2,
                description=SHOWS,
                picks=[{"library_item": number, "take": "Copy this view."} for number in examples],
            )
        )
    else:
        as_owner_videos()
        chatting(
            "Use the watched movement for scene 2.",
            turn(calls=[("set_references", {"scene": 2, "piece": moment})]),
            turn(says="I picked the movement."),
        )
    chatting(
        "Draw the scenes that need a starting picture.", turn(calls=draws), turn(says="Drawing.")
    )

    fake_model.respond("transcribe_line", *({"text": scene.line} for scene in scenes))
    films = [
        film(
            scene.number, description=scene.shows, seconds=h3_clip_seconds(len(scene.line.split()))
        )
        if scene.number != 2 or exact_picture
        else film(2, description=f"{SHOWS}. {COPY_MOVEMENT}", examples=examples, seconds=5)
        for scene in scenes
    ]
    chatting("Film these scenes.", turn(calls=films), turn(says="Filming."))
    chatting(
        "Keep the clips and put the ad together.",
        turn(calls=[*(keep(scene.number) for scene in scenes), ("assemble_ad", {})]),
        turn(calls=[REVIEW_FIRST_AD]),
        turn(says="Here's your ad!"),
    )


def as_owner_videos() -> None:
    """Treat the chat's watched videos as videos the owner sent, the only videos a scene may
    film its movement from."""
    job = Job.objects.get()
    assert job.session_id is not None
    sent = Message.objects.filter(session_id=job.session_id, role=Message.Role.USER).earliest("seq")
    for position, video in enumerate(job.product.videos.exclude(file=""), 1):
        sent.attachments.create(position=position, kind=Attachment.Kind.VIDEO, file=video.file)


def item_of(job: Job, mark: str) -> int:
    """The library number of the page photo the picker marked `mark`."""
    position = PICKED["gallery_images"].index(int(mark.removeprefix("I"))) + 1
    return next(
        item.number
        for item in library_of(job)
        if isinstance(item.source, PagePhoto) and item.source.photo == position
    )


@pytest.fixture
def ad_from_its_sent_lists(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    page_with_a_video: str,
    request: pytest.FixtureRequest,
) -> None:
    fake_model.answer_unscripted("watch_video", lambda _: watched("black", PRESSED))
    make_the_ad(
        fake_model,
        say,
        steps,
        page_with_a_video,
        lambda job: a_plan(item_of(job, "I104"), 1),
        exact_picture=getattr(request, "param", False),
    )


def shown_sent(api: APIClient, session_id: str) -> dict[str, Any]:
    conversation = api.get(f"/api/sessions/{session_id}/").json()["messages"]
    records: list[dict[str, Any]] = [
        attachment["sent"]
        for message in conversation
        for attachment in message["attachments"]
        if attachment["kind"] == "video" and attachment["scene"] == 2
    ]
    (shown,) = records
    return shown


@pytest.mark.without_end_card_rules
def test_an_owner_video_clip_sends_example_photos_and_its_watched_movement(
    fake_model: FakeModel,
    ad_from_its_sent_lists: None,
    api: APIClient,
    session_id: str,
) -> None:
    job = Job.objects.get()
    clip = job.produced.get(kind="clip", scene__number=2)
    sent = sent_list_of(clip)
    assert sent is not None and sent.mode == "reference"
    assert sent.starting_picture is None and clip.picture is None
    assert sent.picture_photos == []
    examples = [item_of(job, mark) for mark in ("I8", "I104", "I101", "I102")]
    assert [picture.library_number for picture in sent.pictures] == examples
    paints = [item for item in library_of(job) if isinstance(item.source, Recoloured)]
    assert len(paints) == 4
    assert all(paint.colour == "black" for paint in paints)
    assert {picture.file for picture in sent.pictures} == {paint.file for paint in paints}
    (back,) = [item for item in library_of(job) if isinstance(item.source, ProductOnly)]
    assert back.source == ProductOnly(of=item_of(job, "I101"))
    assert back.number in [recolour.of for recolour in sent.recolours]
    (asked,) = [each for each in fake_model.broll_clips_asked if each["prompt"] == sent.prompt]
    assert asked["starting_picture"] is None
    assert asked["example_pictures"] == [file_store.read(picture.file) for picture in sent.pictures]
    (piece,) = asked["reference_videos"]
    assert (piece["start"], piece["end"], piece["trim"]) == (1.0, 4.0, None)
    assert [(p.video, p.moment, p.start, p.end) for p in sent.pieces] == [(1, 1, 1.0, 4.0)]
    assert REFERENCE_START not in sent.prompt and COPY_MOVEMENT in sent.prompt
    assert asked["seconds"] == 5
    (call,) = [each for each in handoffs("make_broll_clip") if each["prompt"] == sent.prompt]
    assert call["prompt_enhancement"] is False

    (judge,) = [
        each
        for each in handoffs("check_clip_references")
        if each["prompt_sent_to_the_video_api"] == sent.prompt
    ]
    assert any(line.startswith("Video 1:") for line in judge["references"])
    assert clip.ruling is not None
    ruling = clip.ruling["pictures"]["references"]
    assert [each["key"] for each in ruling[: len(examples)]] == [
        photo.file for photo in sent.pictures
    ]
    assert ruling[len(examples)]["label"].startswith("Video 1, frames cut from the reference video")

    shown = shown_sent(api, session_id)
    assert shown["mode"] == "reference" and "starting_picture" not in shown
    assert [picture["library_number"] for picture in shown["pictures"]] == examples
    assert [(p["video"], p["start"], p["end"]) for p in shown["pieces"]] == [(1, 1.0, 4.0)]
    assert sorted(
        job.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).values_list(
            "scene__number", flat=True
        )
    ) == [1, 3]
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists()


@pytest.mark.without_end_card_rules
@pytest.mark.parametrize("ad_from_its_sent_lists", [True], indirect=True)
def test_exact_start_keeps_the_checked_picture_and_its_own_judge_evidence(
    ad_from_its_sent_lists: None, api: APIClient, session_id: str
) -> None:
    job = Job.objects.get()
    (clip,) = job.produced.filter(kind="clip", scene__number=2)
    sent = sent_list_of(clip)
    assert sent is not None and sent.mode == "start_frame" and sent.starting_picture is not None
    assert not sent.pictures and not sent.pieces
    picture = clip.picture
    assert picture is not None and picture.sent is not None
    selected = [p for p in picture.sent["photos"] if p.get("library_number")]
    examples = [item_of(job, mark) for mark in ("I8", "I104", "I101", "I102")]
    assert [entry["library_number"] for entry in selected] == examples
    assert [photo.library_number for photo in sent.picture_photos][: len(examples)] == examples
    assert not any(isinstance(item.source, ProductOnly) for item in library_of(job))
    assert sent.starting_picture.file == picture.file
    (call,) = [each for each in handoffs("make_broll_clip") if each["prompt"] == sent.prompt]
    assert call["starting_picture"] == picture.file
    assert call["example_pictures"] == call.get("reference_videos", []) == []
    assert REFERENCE_START in sent.prompt
    judged = handoffs("check_clip_references") + handoffs("check_clip_product")
    assert len([ask for ask in judged if ask["prompt_sent_to_the_video_api"] == sent.prompt]) == 2
    assert clip.ruling is not None
    assert [item["key"] for item in clip.ruling["pictures"]["references"]] == [
        sent.starting_picture.file,
        *[p.file for p in sent.picture_photos],
    ]
    shown = shown_sent(api, session_id)
    assert shown["mode"] == "start_frame" and shown["pictures"] == shown["pieces"] == []
    assert shown["starting_picture"]["file"] == sent.starting_picture.file
    assert [entry["file"] for entry in shown["picture_photos"]] == [
        photo.file for photo in sent.picture_photos
    ]
    # Every scene gets its own starting picture.
    assert sorted(
        job.produced.filter(kind="starting_picture").values_list("scene__number", flat=True)
    ) == [1, 2, 3]
    paid = paid_for()
    assert "check_starting_picture" not in paid
    # The scene starting pictures are checked; paints are not, and a pick is never redrawn
    # as a cut-out (#524).
    assert sorted(
        purpose
        for purpose in paid
        if purpose.startswith("check_") and purpose != "check_page" and "clip" not in purpose
    ) == ["check_scene_picture", "check_scene_picture", "check_scene_picture"]
    # The ad is finished without a question about pictures (US 18).
    assert job.produced.filter(kind="finished_ad").exists()


@pytest.mark.without_end_card_rules
def test_two_videos_in_different_players_are_both_watched_and_the_plan_can_cut_from_either(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    steps: HeldSteps,
    page_with_a_video: str,
    picks_videos: list[dict[str, Any]],  # noqa: F811 (the fixture)
) -> None:
    # A second video, in a player of its own, with sound and controls: the pump in amber.
    httpserver.expect_request("/cdn/videos/how-to.mp4").respond_with_data(
        a_video(96, 64, sound=True, seconds=5), content_type="video/mp4"
    )
    picks_videos.append(
        {**player(2, f"{firecrawl.shop}/cdn/videos/how-to.mp4"), "box": 7, "controls": True}
    )
    twisted = "A hand twists the cap off."

    def watching(request: Any) -> dict[str, Any]:
        seconds = request.handoff.model_dump()["seconds"]
        return watched("black", PRESSED) if seconds > 5.5 else watched("amber", twisted)

    fake_model.answer_unscripted("watch_video", watching)
    # The plan cuts scene 2 from the second video.
    make_the_ad(
        fake_model, say, steps, page_with_a_video, lambda job: a_plan(item_of(job, "I104"), 2)
    )

    job = Job.objects.get()
    assert paid_for().count("watch_video") == 2
    frames = [item.source for item in library_of(job) if isinstance(item.source, LookFrame)]
    assert sorted(frame.video for frame in frames) == [1, 2]
    # The clip is sent the second video's piece, in its own colour: the photos are amber
    # already, so nothing is recoloured.
    (clip,) = job.produced.filter(kind="clip", scene__number=2)
    sent = sent_list_of(clip)
    assert sent is not None
    assert [(p.video, p.moment) for p in sent.pieces] == [(2, 1)]
    assert sent.colour == "amber"
    assert sent.recolours == []
    asked = fake_model.broll_clips_asked[1]
    (piece,) = asked["reference_videos"]
    assert (piece["start"], piece["end"]) == (1.0, 4.0)
