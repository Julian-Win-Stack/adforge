"""Owner media reaches the Producer through the product library and scene tools."""

from collections.abc import Callable

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.signals import post_save
from rest_framework.test import APIClient

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents import tasks
from agents.models import ToolCall
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs.library import LookFrame, OwnerPhoto, library_of, watch_of
from jobs.models import Job, LibraryItem, ProductVideo
from jobs.reference_photos import clean_photo_of

from .archived_cards import edit_scene_fields
from .conftest import (
    LABELLED,
    NOTHING_WATCHED,
    HeldSteps,
    chat,
    handoffs,
    picture,
    recorded,
    results_of,
)
from .legacy_records import historical_question, post_historical_question
from .sent_lists import piece
from .test_one_agent_scene_pictures import draw
from .test_one_agent_scene_pictures import saved_plan as saved_plan
from .test_producer_restarts import WorkerStopped, the_worker_stops
from .test_product_only import failing as cut_out_failing

pytestmark = pytest.mark.django_db(transaction=True)
WORDS = "Here is the missing view."
SHOWS = "the mug's handle from the side"


@pytest.fixture(autouse=True)
def checked_product(saved_plan: None) -> None:
    job = Job.objects.get()
    job.product.page_html_key = file_store.save("product.html", b"<h1>Stoneware mug</h1>")
    job.product.page_text = "A stoneware mug with a handle."
    job.product.save(update_fields=["page_html_key", "page_text"])
    job.scenes.update(seconds=6)


def send_photo(fake_model: FakeModel, say: Callable[..., None]) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("add_to_library", {"photos": [{"photo": 1, "shows": SHOWS}], "videos": []})]),
        turn(says="Thanks."),
    )
    say(WORDS, ("view.png", picture(40, 30, (20, 120, 40))))


def test_owner_photo_is_cleaned_labelled_and_used_by_the_producer(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    job = Job.objects.get()
    before = {item.number for item in library_of(job)}
    fake_model.respond("label_photo", LABELLED)
    send_photo(fake_model, say)
    [item] = [item for item in library_of(job) if item.number not in before]
    assert isinstance(item.source, OwnerPhoto)
    assert item.file != item.source.original
    [drawn] = ModelCall.objects.filter(purpose="make_reference_photo_picture")
    assert drawn.handoff["pictures"] == [item.source.original]
    assert drawn.handoff["prompt"] == clean_photo_of(SHOWS)
    assert drawn.output == {"file": item.file}
    [label] = handoffs("label_photo")
    assert label["shows"] == SHOWS
    assert f"library item {item.number}" in results_of("add_to_library")[-1]
    assert WORDS in str(handoffs("produce")[-1])

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond(
        "produce",
        turn(calls=[draw(2, picks=[{"library_item": item.number, "take": "Match the handle."}])]),
        turn(),
    )
    say("Use the saved view for scene 2.")
    steps.run_held()
    [request] = handoffs("draw_scene_picture")
    assert item.file in request["pictures"]
    assert item.source.original not in request["pictures"]
    assert not handoffs("fix_scene")


def test_a_words_only_change_is_saved_while_an_archived_media_question_is_open(
    fake_model: FakeModel, say: Callable[..., None], session_id: str
) -> None:
    question = historical_question(session_id)
    post_historical_question(question)
    scene = question.scene
    before = library_of(scene.job)
    words = "The mug's handle faces the camera."
    fake_model.respond(
        "produce",
        turn(
            calls=[
                ("edit_scene", {"scene": 2, "scene_plan": edit_scene_fields(scene, shows=words)})
            ]
        ),
        turn(says="I changed the angle."),
    )
    say(words)
    scene.refresh_from_db()
    question.refresh_from_db()
    assert scene.shows == words
    assert question.answered_at is None
    assert library_of(scene.job) == before
    assert not handoffs("make_reference_photo_picture")
    assert not handoffs("label_photo")


def test_a_photo_that_cannot_be_cleaned_is_reported_once_and_left_out(
    fake_model: FakeModel, say: Callable[..., None], session_id: str, api: APIClient
) -> None:
    before = library_of(Job.objects.get())
    fake_model.respond(
        "check_cut_out",
        *(
            cut_out_failing(problem)
            for problem in (
                "A hand is still in it.",
                "The lid is changed.",
                "The handle is missing.",
            )
        ),
    )
    send_photo(fake_model, say)
    assert library_of(Job.objects.get()) == before
    assert not handoffs("label_photo")
    result = results_of("add_to_library")[-1]
    assert "photo isn't in the library: all 3 tries failed" in result
    assert len(handoffs("make_reference_photo_picture")) == 3
    [notice] = [
        text.lower()
        for role, text in chat(api, session_id)
        if role == "notice" and "photo" in text.lower() and "without" in text.lower()
    ]
    assert "couldn't" in notice
    assert "send" not in notice and "attach" not in notice and "?" not in notice


def test_an_unavailable_clean_picture_check_keeps_the_photo_unchecked_and_records_the_problem(
    fake_model: FakeModel, say: Callable[..., None], session_id: str, api: APIClient
) -> None:
    before = {item.number for item in library_of(Job.objects.get())}
    fake_model.respond(
        "check_cut_out", *[OutsideServiceDown("the vision service answered 503")] * 3
    )
    fake_model.respond("label_photo", LABELLED)
    send_photo(fake_model, say)
    [item] = [item for item in library_of(Job.objects.get()) if item.number not in before]
    assert isinstance(item.source, OwnerPhoto)
    assert item.file != item.source.original
    assert any(
        level == "problem" and SHOWS in text and "kept unchecked" in text
        for level, text in recorded(api, session_id)
    )


def test_only_the_uploaded_video_is_watched_and_its_moment_can_be_selected_for_the_scene(
    fake_model: FakeModel, say: Callable[..., None], session_id: str, api: APIClient
) -> None:
    job = Job.objects.get()
    unwatched = ProductVideo.objects.create(
        product=job.product,
        position=9,
        kind="video",
        file=file_store.save("unwatched.mp4", piece(2.0)),
        duration=2.0,
    )
    before = {item.number for item in library_of(job)}
    fake_model.respond(
        "watch_video",
        {
            **NOTHING_WATCHED,
            "moments": [
                {
                    "start": 0.0,
                    "end": 2.5,
                    "happens": "The lid is screwed on.",
                    "on_screen": "A mug.",
                }
            ],
            "look_frames": [{**LABELLED, "kind": "state", "second": 1.0}],
        },
    )
    fake_model.respond(
        "produce",
        turn(calls=[("add_to_library", {"photos": [], "videos": [1]})]),
        turn(says="Thanks."),
    )
    sent = api.post(
        f"/api/sessions/{session_id}/messages/",
        {"text": WORDS, "videos": [SimpleUploadedFile("answer.mp4", piece(3.0), "video/mp4")]},
        format="multipart",
    )
    assert sent.status_code == 201, sent.json()
    assert len(handoffs("watch_video")) == 1
    unwatched.refresh_from_db()
    assert watch_of(unwatched) is None
    watched = job.product.videos.exclude(pk=unwatched.pk).get()
    watch = watch_of(watched)
    assert watch is not None and [moment.number for moment in watch.moments] == [1]
    [frame] = [item for item in library_of(job) if item.number not in before]
    assert isinstance(frame.source, LookFrame)
    assert (frame.source.video, frame.source.second) == (watched.position, 1.0)
    result = results_of("add_to_library")[-1]
    assert "watched: moments 1 to 1" in result and f"library items {frame.number}" in result

    moment = {"video": watched.position, "moment": 1}
    fake_model.respond(
        "produce",
        turn(calls=[("set_references", {"scene": 2, "piece": moment})]),
        turn(says="I saved the movement reference."),
    )
    say("Use the watched movement for scene 2.")
    assert job.scenes.get(number=2).piece == moment


def test_recovering_the_library_call_does_not_clean_or_label_a_saved_photo_twice(
    fake_model: FakeModel, say: Callable[..., None], session_id: str
) -> None:
    job = Job.objects.get()
    before = {item.number for item in library_of(job)}
    fake_model.respond("label_photo", LABELLED)
    stopped_after_saving = the_worker_stops(
        post_save,
        LibraryItem,
        when=lambda item: item.source.get("came_from") == "owner_photo",
        after_commit=True,
    )
    with stopped_after_saving, pytest.raises(WorkerStopped):
        send_photo(fake_model, say)
    checkpoint = ToolCall.objects.get(session_id=session_id, tool="add_to_library")
    assert checkpoint.finished_at is None
    [saved] = [item for item in library_of(job) if item.number not in before]
    assert isinstance(saved.source, OwnerPhoto)

    tasks.carry_on_after_the_worker_starts()

    checkpoint.refresh_from_db()
    assert checkpoint.finished_at is not None and checkpoint.answer == "made"
    assert f"library item {saved.number}" in checkpoint.result
    assert [item for item in library_of(job) if item.number not in before] == [saved]
    assert len(handoffs("make_reference_photo_picture")) == 1
    assert len(handoffs("label_photo")) == 1
