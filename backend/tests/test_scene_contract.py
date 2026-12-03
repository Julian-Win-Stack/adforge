"""A new Producer can accept owner media in an archived scene conversation."""

from collections.abc import Callable

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from agents import tasks
from gateway.fake import FakeModel, turn
from jobs.library import LookFrame, OwnerPhoto, library_of
from jobs.models import SceneStep

from .conftest import LABELLED, NOTHING_WATCHED, HeldSteps, handoffs, paid_for, picture
from .legacy_records import historical_question, post_historical_question
from .sent_lists import piece
from .test_producer_broll import checked  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("video_answer", [False, True], ids=["photo", "video"])
def test_an_answer_to_an_archived_question_reaches_the_producer_and_product_library(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
    video_answer: bool,
    api: APIClient,
) -> None:
    question = historical_question(session_id)
    post_historical_question(question)
    scene = question.scene
    assert scene.job.session is not None
    before = {item.number for item in library_of(scene.job)}
    if video_answer:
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
        turn(
            calls=[
                (
                    "add_to_library",
                    {
                        "photos": [] if video_answer else [{"photo": 1, "shows": "the mug"}],
                        "videos": [1] if video_answer else [],
                    },
                )
            ]
        ),
        turn(says="Thanks, I saved that view."),
    )

    text = "Here is the missing view."
    if video_answer:
        sent = api.post(
            f"/api/sessions/{session_id}/messages/",
            {
                "text": text,
                "videos": [SimpleUploadedFile("view.mp4", piece(3.0), "video/mp4")],
            },
            format="multipart",
        )
        assert sent.status_code == 201, sent.json()
    else:
        say(text, ("view.png", picture(40, 30, (30, 90, 30))))

    handoff = str(handoffs("produce")[-1])
    assert text in handoff and question.question in handoff
    assert "add_to_library" in handoff
    assert "call pass_note" not in handoff
    [new] = [item for item in library_of(scene.job) if item.number not in before]
    assert isinstance(new.source, LookFrame if video_answer else OwnerPhoto)
    assert not steps.held
    historical_step = question.agent_fix.step
    paid = paid_for()
    tasks.run_scene_step(historical_step.pk)
    assert paid_for() == paid
    historical_step.refresh_from_db()
    assert historical_step.status == SceneStep.Status.FINISHED
