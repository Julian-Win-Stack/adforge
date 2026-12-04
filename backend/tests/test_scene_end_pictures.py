"""The Producer makes, checks and films an exact end frame through the chat."""

from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import ToolCall
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ClipFailed, UnusableReply
from jobs.models import AgentFixTry, ProducedItem, Scene, SceneAgentRun, SceneStep

from .conftest import ScriptedProducer, handoffs, recorded, results_of
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw, recent_results
from .test_one_agent_scene_pictures import saved_plan as saved_plan
from .test_producer_auto_fix import failing
from .test_scene_pictures import END_PICTURE_PASSES, PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

# Other tests use this shape to read or build older saved calls.
END_PICTURE = {
    "keep": ["The hand, room and lighting"],
    "change": "The mug is full of tea beneath the pouring spout",
    "anything_else": "not needed here",
}
EXACT_RESULT = "The finished result must match the page where the product touched."


@pytest.fixture(autouse=True)
def direct_scene(saved_plan: None, fake_model: FakeModel, settings: Settings) -> None:
    settings.QUALITY_CHECKS = True
    Scene.objects.filter(number=1).update(seconds=6, line="")
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


def end_picture(scene: int = 1) -> tuple[str, dict[str, Any]]:
    return "make_end_picture", {
        "scene": scene,
        "change": END_PICTURE["change"],
        "keep": END_PICTURE["keep"],
    }


def edit_picture() -> tuple[str, dict[str, Any]]:
    return "edit_scene_picture", {
        "scene": 1,
        "change": "The mug is closer to the camera",
        "keep": ["the product and the table"],
    }


def made(producer: ScriptedProducer, call: tuple[str, dict[str, Any]]) -> None:
    producer.told("Make this for scene 1.", call, turn())
    producer.woken(turn())


def test_an_action_needs_a_reason_to_use_an_exact_end_frame(producer: ScriptedProducer) -> None:
    made(producer, draw())
    made(producer, end_picture())
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)

    producer.told("Film that ending.", film(end_picture=end.pk, end_picture_reason="  "), turn())

    answer = results_of("film")[-1]
    assert answer.startswith("Refused: Scene 1")
    assert all(
        choice in answer
        for choice in ("starting picture alone", "show_close_frame", "end_picture_reason")
    )
    assert "undoing itself" in answer
    assert not producer.steps.held
    assert not handoffs("make_broll_clip")

    made(producer, film(end_picture=end.pk, end_picture_reason=EXACT_RESULT))

    (sent,) = handoffs("make_broll_clip")
    assert sent["end_picture"] == end.file
    attempt = AgentFixTry.objects.get()
    assert attempt.sent is not None and attempt.sent["end_picture_reason"] == EXACT_RESULT
    assert EXACT_RESULT not in sent["prompt"]
    assert EXACT_RESULT in recent_results(producer.fake_model)[-1].text


def test_a_queued_action_with_an_old_end_frame_call_is_still_filmed(
    producer: ScriptedProducer,
) -> None:
    made(producer, draw())
    made(producer, end_picture())
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    producer.told(
        "Film that ending.", film(end_picture=end.pk, end_picture_reason=EXACT_RESULT), turn()
    )
    queued = ToolCall.objects.get(tool="film")
    queued.arguments.pop("end_picture_reason")
    queued.save(update_fields=["arguments"])

    producer.woken(turn())

    (sent,) = handoffs("make_broll_clip")
    assert sent["end_picture"] == end.file


@pytest.mark.parametrize("pinned", [False, True], ids=["without-last-frame", "with-last-frame"])
def test_a_finding_gets_last_frame_advice_only_when_a_frame_was_pinned(
    producer: ScriptedProducer, fake_model: FakeModel, pinned: bool
) -> None:
    made(producer, draw())
    if pinned:
        made(producer, end_picture())
        end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
        request = film(end_picture=end.pk, end_picture_reason=EXACT_RESULT)
    else:
        request = film()
    fake_model.respond("check_clip_product", failing("The product bends near the end."))

    made(producer, request)

    answer = recent_results(fake_model)[-1].text
    assert "The product bends near the end." in answer
    assert "Fix what went wrong" in answer
    for wording in (
        "jumps or rushes",
        "holds still or arrives early",
        "bends or warps",
        "one thing per try",
    ):
        assert (wording in answer) is pinned


@pytest.mark.parametrize("redos", [0, 1])
def test_the_producer_sees_each_end_beside_its_start_and_films_the_chosen_pair(
    producer: ScriptedProducer, fake_model: FakeModel, redos: int
) -> None:
    made(producer, draw(picks=[{"library_item": 1, "take": "Copy the shape and glaze."}]))
    start = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    endings = []
    for _ in range(redos + 1):
        made(producer, end_picture())
        reply = recent_results(fake_model)[-1]
        end = ProducedItem.objects.filter(kind=ProducedItem.Kind.END_PICTURE).latest("pk")
        assert [(image.label, image.key) for image in reply.pictures] == [
            (f"Starting picture {start.pk}", start.file),
            (f"End picture {end.pk}", end.file),
        ]
        assert str(PICTURE_PASSES["product_same"]["says"]) in reply.text
        assert end.made_from_id == start.pk
        endings.append(end)

    edits = handoffs("make_end_picture")
    assert len(edits) == redos + 1
    assert len({end.file for end in endings}) == redos + 1
    for edit in edits:
        assert edit["pictures"][0] == start.file
        assert "Copy the shape and glaze." in edit["prompt"]
    made(producer, film(end_picture=endings[0].pk, end_picture_reason=EXACT_RESULT))
    [sent] = handoffs("make_broll_clip")
    assert (sent["starting_picture"], sent["end_picture"]) == (start.file, endings[0].file)


def test_an_end_picture_check_keeps_the_edited_starting_pictures_page_evidence(
    producer: ScriptedProducer,
) -> None:
    producer.told(
        "Use a wooden table by the window.",
        ("set_place", {"scene": 1, "new_place": "A wooden table by a bright kitchen window."}),
        turn(),
    )
    room = ProducedItem.objects.get(kind=ProducedItem.Kind.SCENE_ROOM)
    made(
        producer,
        draw(
            picks=[
                {"library_item": 1, "take": "Copy the glaze."},
                {"library_item": 2, "take": "Copy the handle."},
                {"picture": room.pk, "take": "Use the setting."},
            ]
        ),
    )
    made(producer, edit_picture())
    made(producer, end_picture())
    original, edited = ProducedItem.objects.filter(
        kind=ProducedItem.Kind.STARTING_PICTURE
    ).order_by("pk")
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    expected = {
        ref["library_number"]: ref["file"]
        for ref in (original.sent or {})["photos"]
        if ref.get("library_number") is not None
    }
    assert set(expected) == {1, 2}
    [edit] = handoffs("make_end_picture")
    assert edit["pictures"][0] == edited.file
    assert set(edit["pictures"][1:]) == set(expected.values())
    assert {ref["library_number"] for ref in (end.sent or {})["photos"]} == {1, 2}
    checked = ModelCall.objects.filter(purpose="check_scene_picture").latest("pk")
    assert [image["key"] for image in checked.images[:2]] == [end.file, edited.file]
    assert {image["key"] for image in checked.images[2:]} == {*expected.values(), room.file}


@pytest.mark.parametrize("edit", [False, True], ids=["draw", "edit"])
def test_a_new_starting_picture_cannot_use_the_old_starting_pictures_end(
    producer: ScriptedProducer, edit: bool
) -> None:
    made(producer, draw())
    made(producer, end_picture())
    old_end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    made(producer, edit_picture() if edit else draw(description="Closer to the mug."))
    new_start = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).latest("pk")
    assert old_end.made_from_id != new_start.pk

    producer.told("Try the earlier ending.", film(end_picture=old_end.pk), turn())
    assert "Choose an end picture made from this starting picture" in results_of("film")[-1]
    assert not producer.steps.held
    assert not handoffs("make_broll_clip")

    made(producer, film())
    [sent] = handoffs("make_broll_clip")
    assert sent["starting_picture"] == new_start.file
    assert sent.get("end_picture") is None


def test_h3_refusal_of_an_end_picture_reaches_the_producer_and_developer(
    producer: ScriptedProducer, fake_model: FakeModel, api: APIClient
) -> None:
    failed = {**END_PICTURE_PASSES, "product_same": {"passes": False, "says": "The label is gone."}}
    fake_model.respond("check_scene_picture", PICTURE_PASSES, failed)
    fake_model.respond("make_clip", ClipFailed("The end image is refused"))
    made(producer, draw())
    made(producer, end_picture())
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    made(producer, film(end_picture=end.pk, end_picture_reason=EXACT_RESULT))

    answer = recent_results(fake_model)[-1].text
    assert "H3 refused" in answer and "Fix what went wrong" in answer
    assert "one thing per try" not in answer
    assert any("H3 refused" in text for _, text in recorded(api, producer.session_id))
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.CLIP).exists()
    assert all(
        warning["kind"] != "failed_end_picture_filmed"
        for warning in api.get(f"/api/sessions/{producer.session_id}/warnings/").json()
    )
    assert not any(
        "H3 refused" in message["text"]
        for message in api.get(f"/api/sessions/{producer.session_id}/messages/").json()
    )


@pytest.mark.parametrize("edit", [False, True], ids=["draw", "edit"])
def test_starting_and_end_pictures_have_independent_six_picture_budgets(
    producer: ScriptedProducer, edit: bool
) -> None:
    made(producer, draw())
    run = SceneAgentRun.objects.get()
    SceneAgentRun.objects.filter(pk=run.pk).update(starting_pictures=5, end_pictures=5)
    made(producer, end_picture())
    producer.told("Try another ending.", end_picture(), turn())
    assert "All 6 end-picture tries" in results_of("make_end_picture")[-1]
    assert len(handoffs("make_end_picture")) == 1

    call = edit_picture() if edit else draw(description="Closer to the mug.")
    made(producer, call)
    producer.told("Try another start.", call, turn())
    assert "All 6 starting-picture tries" in results_of(call[0])[-1]
    assert not producer.steps.held
    run.refresh_from_db()
    assert (run.starting_pictures, run.end_pictures) == (6, 6)


def test_missing_start_and_failed_end_are_explained_and_leave_the_start_available(
    producer: ScriptedProducer, fake_model: FakeModel, api: APIClient
) -> None:
    producer.told("Make the ending now.", end_picture(), turn())
    assert "Draw or fit a starting picture" in results_of("make_end_picture")[-1]
    assert not producer.steps.held

    made(producer, draw())
    start = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    fake_model.respond("make_end_picture", BlockedBySafetyFilter("The edit is refused"))
    made(producer, end_picture())
    assert (
        SceneStep.objects.get(kind=SceneStep.Kind.END_SCENE_PICTURE).status
        == SceneStep.Status.FAILED
    )
    assert "safety filter" in recent_results(fake_model)[-1].text
    assert recorded(api, producer.session_id)
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.END_PICTURE).exists()

    made(producer, film())
    [sent] = handoffs("make_broll_clip")
    assert sent["starting_picture"] == start.file and sent.get("end_picture") is None


def test_an_unchecked_end_is_saved_and_its_notice_names_the_scene(
    producer: ScriptedProducer, fake_model: FakeModel, api: APIClient
) -> None:
    fake_model.respond(
        "check_scene_picture",
        PICTURE_PASSES,
        UnusableReply("No answer", input_tokens=0, output_tokens=0),
    )
    made(producer, draw())
    made(producer, end_picture())
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    assert (end.ruling or {})["status"] == "unchecked"
    assert '"status": "unchecked"' in recent_results(fake_model)[-1].text
    assert any(
        "Scene 1's end picture could not be checked" in text
        for _, text in recorded(api, producer.session_id)
    )


@pytest.mark.parametrize("start", ["passed", "failed", "unchecked"])
def test_end_checks_compare_only_with_a_passed_start_and_ignore_readiness(
    producer: ScriptedProducer, fake_model: FakeModel, start: str
) -> None:
    failed = {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The label is plain."}}
    checks: dict[str, dict[str, Any] | BaseException] = {
        "passed": PICTURE_PASSES,
        "failed": failed,
        "unchecked": UnusableReply("no answer", input_tokens=1, output_tokens=1),
    }
    end_with_readiness = {
        **END_PICTURE_PASSES,
        "product_ready": {"passes": False, "says": "The pack is sealed."},
    }
    fake_model.respond("check_scene_picture", checks[start], end_with_readiness)
    made(producer, draw())
    made(producer, end_picture())
    original = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
    assert (original.ruling or {})["status"] == start
    assert end.ruling == {"status": "passed", "answers": END_PICTURE_PASSES}

    start_request, end_request = [r for r in fake_model.asked if r.purpose == "check_scene_picture"]
    assert start_request.handoff.model_dump()["scene_action"] == Scene.objects.get(number=1).shows
    assert "scene_kind" not in end_request.handoff.model_dump()
    assert set(start_request.output.model_fields) == {"product_same", "physics", "product_ready"}
    assert set(end_request.output.model_fields) == {"product_same", "physics"}
    first_check, end_check = ModelCall.objects.filter(purpose="check_scene_picture").order_by("pk")
    expected = [end.file, original.file] if start == "passed" else [end.file]
    assert [image["key"] for image in end_check.images[: len(expected)]] == expected
    assert {image["key"] for image in end_check.images[len(expected) :]} == {
        image["key"] for image in first_check.images[1:]
    }
