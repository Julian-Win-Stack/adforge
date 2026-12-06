"""A video the owner sent gives a scene its movement; the shop's own page videos never reach
filming."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.scene_prompts import REFERENCE_START
from chat.models import Attachment
from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed
from jobs.models import Job, Scene

from .conftest import (
    NO_CHOICES,
    READABLE,
    HeldSteps,
    facts_ok,
    handoffs,
    paid_for,
    recorded,
    results_of,
)
from .legacy_ads import save_legacy_ad
from .test_broll_sent_list_end_to_end import (
    PICKED,
    PRESSED,
    a_plan,
    as_owner_videos,
    item_of,
    page_with_a_video,  # noqa: F401
    watched,
)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_picker_labels import labelled_page  # noqa: F401
from .test_producer_broll import calling
from .test_product_videos import picks_videos  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture
def video_scene_ready(
    fake_model: FakeModel,
    page_with_a_video: str,  # noqa: F811
    say: Callable[..., None],
    request: pytest.FixtureRequest,
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond("pick_photos", PICKED)
    watch = watched("black", PRESSED)
    scenario = getattr(request, "param", False)
    if scenario is True:
        watch["moments"][0].update(start=5.8, end=6.0)
    if scenario == "colours":
        from .conftest import a_video
        from .test_product_videos import player

        httpserver = request.getfixturevalue("httpserver")
        firecrawl = request.getfixturevalue("firecrawl")
        httpserver.expect_request("/cdn/videos/blue.mp4").respond_with_data(
            a_video(96, 64, sound=True, seconds=5), content_type="video/mp4"
        )
        request.getfixturevalue("picks_videos").append(
            {**player(2, f"{firecrawl.shop}/cdn/videos/blue.mp4"), "box": 7, "controls": True}
        )
        fake_model.answer_unscripted(
            "watch_video",
            lambda request: watched(
                "red" if request.handoff.model_dump()["seconds"] > 5.5 else "blue", PRESSED
            ),
        )
    else:
        fake_model.answer_unscripted("watch_video", lambda _: watch)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": page_with_a_video, "target_seconds": None})]),
        turn(says="The page is read."),
    )
    say(page_with_a_video)
    save_legacy_ad(a_plan(item_of(Job.objects.get(), "I104"), 1))
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    calling(fake_model, say, ("create_person", {}), ("run_planning_checks", NO_CHOICES))
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("produce", lambda _: turn())
    if scenario != "page":
        as_owner_videos()


@pytest.mark.parametrize("video_scene_ready", ["page"], indirect=True)
@pytest.mark.without_end_card_rules
def test_a_page_video_moment_is_never_sent_to_filming(
    fake_model: FakeModel,
    video_scene_ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    # The archived plan gave scene 2 a page-video moment before page videos were barred.
    _make(fake_model, steps, say, draw(2))
    _make(fake_model, steps, say, _film(2))
    answer = results_of("film")[-1]
    assert answer.startswith("Started filming")
    assert "Code films without the scene's page-video moment" in answer
    assert any("page video 1" in text for _, text in recorded(api, session_id))

    calling(fake_model, say, ("set_references", {"scene": 3, "piece": {"video": 1, "moment": 1}}))
    assert (
        "Code changed: page video 1 is the shop's own footage" in results_of("set_references")[-1]
    )
    assert Scene.objects.get(number=3).piece is None

    (sent,) = handoffs("make_broll_clip")
    assert (
        sent["starting_picture"]
        == Scene.objects.get(number=2).produced.filter(kind="starting_picture").latest("pk").file
    )
    assert not sent.get("reference_videos")


@pytest.mark.parametrize("video_scene_ready", ["colours"], indirect=True)
def test_a_page_video_reference_keeps_the_earlier_owner_video_moment(
    fake_model: FakeModel, video_scene_ready: None, say: Callable[..., None]
) -> None:
    job = Job.objects.get()
    page_video = job.product.videos.get(position=2)
    Attachment.objects.filter(kind=Attachment.Kind.VIDEO, file=page_video.file).delete()
    scene = job.scenes.get(number=2)
    previous = scene.piece
    assert previous == {"video": 1, "moment": 1}

    calling(fake_model, say, ("set_references", {"scene": 2, "piece": {"video": 2, "moment": 1}}))

    [answer] = results_of("set_references")
    assert "Code changed: page video 2 is the shop's own footage" in answer
    assert "the earlier video moment was kept" in answer
    scene.refresh_from_db()
    assert scene.piece == previous


@pytest.mark.without_end_card_rules
def test_a_film_queued_with_a_page_video_moment_leaves_the_moment_out_with_a_notice(
    fake_model: FakeModel,
    video_scene_ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    calling(fake_model, say, _film(2, examples=[_example()]))
    assert results_of("film")[-1].startswith("Started")
    # The film was queued before page videos were barred: the video counts as the shop's now.
    Attachment.objects.filter(kind=Attachment.Kind.VIDEO).delete()
    steps.run_held()

    (sent,) = handoffs("make_broll_clip")
    assert len(sent["example_pictures"]) == 1
    assert not sent.get("reference_videos")
    assert any("page video 1" in text for _, text in recorded(api, session_id))


REFERENCE_MOVE = "Copy the pump pressing movement."


def _make(
    fake_model: FakeModel,
    steps: HeldSteps,
    say: Callable[..., None],
    call: tuple[str, dict[str, Any]],
) -> None:
    calling(fake_model, say, call)
    assert results_of(call[0])[-1].startswith("Started"), results_of(call[0])
    steps.run_held()


def _example() -> int:
    return item_of(Job.objects.get(), "I104")


def _film(scene: int, **details: Any) -> tuple[str, dict[str, Any]]:
    # These archived plans predate the stored clip length.
    return film(scene, seconds=6, **details)


@pytest.mark.parametrize("remove_piece", [False, True])
@pytest.mark.parametrize("legacy", [False, True], ids=["current-talking", "legacy-talking"])
@pytest.mark.without_end_card_rules
def test_a_talking_scene_can_take_and_remove_a_video_moment_before_filming(
    fake_model: FakeModel,
    video_scene_ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
    remove_piece: bool,
    legacy: bool,
    api: APIClient,
    session_id: str,
) -> None:
    if legacy:
        # Earlier talking scenes have no stored action; the kind still says talking.
        Scene.objects.filter(number=3).update(shows="")
        calling(fake_model, say, ("set_references", {"scene": 3, "exclude": [1]}))
        assert "exclude was ignored" in results_of("set_references")[-1]
        assert Scene.objects.get(number=3).excluded == []
    calling(fake_model, say, ("set_references", {"scene": 3, "piece": {"video": 1, "moment": 1}}))
    assert "Video moment: video 1, moment 1." in results_of("set_references")[-1]
    if remove_piece:
        calling(fake_model, say, ("set_references", {"scene": 3, "no_piece": True}))
        assert "No video moment." in results_of("set_references")[-1]
        _make(fake_model, steps, say, draw(3))
        _make(fake_model, steps, say, _film(3))
    else:
        _make(fake_model, steps, say, _film(3, examples=[_example()]))
    calling(fake_model, say, keep(3))

    assert paid_for().count("make_broll_clip") == 1, results_of("film")
    (sent,) = handoffs("make_broll_clip")
    card = next(
        row for row in api.get(f"/api/sessions/{session_id}/scenes/").json() if row["scene"] == 3
    )
    shown = card["versions"][-1]["sent"]
    if remove_piece:
        assert shown["mode"] == "start_frame"
        assert shown["pieces"] == []
        assert sent["starting_picture"]
        assert sent["example_pictures"] == []
        assert not sent.get("reference_videos")
    else:
        assert shown["mode"] == "reference"
        assert [(piece["video"], piece["moment"]) for piece in shown["pieces"]] == [(1, 1)]
        assert sent["starting_picture"] is None
        assert len(sent["example_pictures"]) == 1
        assert len(sent["reference_videos"]) == 1


@pytest.mark.parametrize("refused", [False, True])
@pytest.mark.without_end_card_rules
def test_an_owner_video_scene_uses_an_example_with_its_watched_moment(
    fake_model: FakeModel,
    video_scene_ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
    refused: bool,
) -> None:
    _make(fake_model, steps, say, draw(2))
    example = _example()
    if refused:
        fake_model.respond("make_clip", ClipFailed("H3 rejected the example and movement"))
    _make(fake_model, steps, say, _film(2, examples=[example], description=REFERENCE_MOVE))

    (sent,) = handoffs("make_broll_clip")
    assert sent["starting_picture"] is None
    assert len(sent["example_pictures"]) == 1
    assert len(sent["reference_videos"]) == 1
    assert REFERENCE_START not in sent["prompt"]
    assert REFERENCE_MOVE in sent["prompt"]
    assert sent["prompt_enhancement"] is False
    assert "black" in handoffs("draw_scene_picture")[-1]["prompt"]
    assert handoffs("check_scene_picture")[-1]["product_colour"] == "black"
    if refused:
        assert not Scene.objects.get(number=2).produced.filter(kind="clip").exists()
        assert "H3 rejected the example and movement" in recent_results(fake_model)[-1].text
    else:
        clip = Scene.objects.get(number=2).produced.get(kind="clip")
        assert clip.sent is not None
        assert [picture["library_number"] for picture in clip.sent["pictures"]] == [example]
        assert [(piece["video"], piece["moment"]) for piece in clip.sent["pieces"]] == [(1, 1)]


@pytest.mark.parametrize("with_examples", [False, True])
@pytest.mark.without_end_card_rules
def test_a_watched_moment_cannot_be_combined_with_exact_end_frames(
    fake_model: FakeModel,
    video_scene_ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
    with_examples: bool,
) -> None:
    _make(fake_model, steps, say, draw(2))
    _make(
        fake_model,
        steps,
        say,
        ("make_end_picture", {"scene": 2, "change": "Press the pump down", "keep": ["the bottle"]}),
    )
    end = Scene.objects.get(number=2).produced.get(kind="end_picture")
    before = paid_for().count("make_broll_clip")

    examples = [_example()] if with_examples else []
    calling(fake_model, say, _film(2, end_picture=end.pk, examples=examples))

    answer = results_of("film")[-1]
    assert answer.startswith("Refused:")
    needed = "either example pictures" if with_examples else "remove the video reference"
    assert needed in answer
    assert paid_for().count("make_broll_clip") == before
    assert not steps.held


@pytest.mark.parametrize("video_scene_ready", [True], indirect=True)
@pytest.mark.without_end_card_rules
def test_a_piece_too_short_to_send_is_left_out_of_reference_filming_with_a_notice(
    fake_model: FakeModel,
    video_scene_ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    _make(fake_model, steps, say, _film(2, examples=[_example()], description=REFERENCE_MOVE))

    (sent,) = handoffs("make_broll_clip")
    assert sent["starting_picture"] is None
    assert len(sent["example_pictures"]) == 1
    assert sent.get("reference_videos", []) == []
    assert REFERENCE_START not in sent["prompt"]
    assert any(
        "isn't sent" in text and "piece of video 1" in text for _, text in recorded(api, session_id)
    )


@pytest.mark.without_end_card_rules
def test_an_owner_video_film_uses_the_planned_piece_without_a_look_or_video_purpose(
    fake_model: FakeModel,
    video_scene_ready: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    _make(fake_model, steps, say, _film(2, examples=[_example()]))

    assert paid_for().count("make_broll_clip") == 1
    (sent,) = handoffs("make_broll_clip")
    assert sent["starting_picture"] is None
    assert len(sent["example_pictures"]) == 1
    assert len(sent["reference_videos"]) == 1
    assert REFERENCE_START not in sent["prompt"]


@pytest.mark.parametrize("video_scene_ready", ["colours"], indirect=True)
@pytest.mark.parametrize("remove_piece", [False, True])
@pytest.mark.without_end_card_rules
def test_changing_the_planned_video_colour_requires_a_new_current_colour_picture(
    fake_model: FakeModel,
    video_scene_ready: None,
    remove_piece: bool,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    _make(fake_model, steps, say, draw(2))
    _make(fake_model, steps, say, _film(2, examples=[_example()]))
    calling(fake_model, say, keep(2))
    assert handoffs("check_scene_picture")[-1]["product_colour"] == "red"
    update = {"no_piece": True} if remove_piece else {"piece": {"video": 2, "moment": 1}}
    calling(fake_model, say, ("set_references", {"scene": 2, **update}))
    assert "starting picture and clip are stale" in results_of("set_references")[-1]
    before = paid_for().count("make_broll_clip")

    calling(
        fake_model,
        say,
        (
            "edit_scene_picture",
            {"scene": 2, "keep": ["the room"], "change": "Match the new colour"},
        ),
    )
    assert "out of date" in results_of("edit_scene_picture")[-1]
    _make(fake_model, steps, say, draw(2, description="Show the new product colour"))
    _make(fake_model, steps, say, _film(2, examples=[] if remove_piece else [_example()]))

    assert paid_for().count("make_broll_clip") == before + 1
    colour = "amber" if remove_piece else "blue"
    assert handoffs("check_scene_picture")[-1]["product_colour"] == colour
    picture = Scene.objects.get(number=2).produced.filter(kind="starting_picture").latest("pk")
    assert picture.sent is not None
    assert picture.sent["planned_colour"] == colour
    sent = handoffs("make_broll_clip")[-1]
    if remove_piece:
        assert sent["starting_picture"] == picture.file
        assert not sent.get("reference_videos")
    else:
        assert sent["starting_picture"] is None
        assert len(sent["example_pictures"]) == 1
        assert len(sent["reference_videos"]) == 1
