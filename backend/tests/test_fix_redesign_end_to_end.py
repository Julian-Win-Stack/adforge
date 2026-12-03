"""The Producer files owner notes, remakes the requested scene and restores earlier versions."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from agents.models import AskedChangeFiling, SystemNote, ToolCall
from chat.models import Attachment, Message, Session
from gateway.fake import FakeModel
from jobs import work
from jobs.library import OwnerPhoto, library_of
from jobs.models import Job, Scene, SceneStep

from .archived_cards import checked_cards, edit_scene_fields, made_card_ad  # noqa: F401 (fixtures)
from .conftest import (
    ScriptedProducer,
    facts_ok,
    given_to_the_producer,
    handoffs,
    paid_for,
    picture,
    producer_turns,
    results_of,
)
from .legacy_records import INSTRUCTION, NOTE, WITH_IT
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_auto_fix import FLOATS, failing
from .test_producer_picture_then_clip import ads, clip

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("made_card_ad")]


def filed_note(
    scene: int, quote: str, instruction: str, *, asked_change: int | None = None
) -> tuple[str, dict[str, Any]]:
    result = {"new_asked_change": quote} if asked_change is None else {"asked_change": asked_change}
    return "file_scene_change", {
        "scene": scene,
        "quotes": [quote],
        "instruction": instruction,
        **result,
    }


def _scene() -> Scene:
    return Scene.objects.get(number=2)


def _owner_note(producer: ScriptedProducer) -> AskedChangeFiling:
    producer.told(
        NOTE,
        ("see", {"scene": 2, "what": "clip", "number": None}),
        filed_note(2, NOTE, INSTRUCTION),
        "I'll make that change.",
    )
    assert results_of("file_scene_change")[-1].startswith("Filed the owner's change")
    return AskedChangeFiling.objects.latest("pk")


def _draw_remake(producer: ScriptedProducer, **details: Any) -> None:
    producer.told("Prepare the new picture.", draw(2, **details), "The picture is underway.")
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    producer.steps.run_held()


def _start_film(producer: ScriptedProducer, fake_model: FakeModel, **details: Any) -> SceneStep:
    fake_model.respond("transcribe_line", {"text": _scene().line})
    producer.told("Film the scene.", film(2, owner_asked=True, **details), "The clip is underway.")
    answer = results_of("film")[-1]
    assert answer.startswith("Started"), answer
    return _scene().steps.filter(kind=SceneStep.Kind.FILM_SCENE).latest("pk")


def test_a_clip_note_is_fixed_by_the_producer_then_gone_back_for_nothing(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    first = work.versions(_scene())[0]
    filing = _owner_note(producer)
    _draw_remake(producer, description=INSTRUCTION)
    step = _start_film(producer, fake_model, description=INSTRUCTION)
    assert producer.steps.held == [step.pk]
    producer.steps.run_held()
    producer.told("Use that revision.", keep(2), ("assemble_ad", {}), "Here is the revision.")
    run = filing.runs.get()
    assert run.kept == clip(2)
    assert len(ads()) == 2
    assert [cut["clip"] for cut in ads()[-1].cuts if cut["scene"] == 2] == [run.kept_id]
    assert "cost" not in results_of("assemble_ad")[-1].lower()
    paid = paid_for()

    producer.told("I liked the first one better.", ("use_version", {"scene": 2, "version": 1}))

    assert paid_for() == paid
    assert first.clip is not None and clip(2).file == first.clip.file
    assert len(ads()) == 3


def test_a_question_while_a_scene_runs_is_the_producers_and_the_scene_carries_on(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    filing = _owner_note(producer)
    _draw_remake(producer, description=INSTRUCTION)
    step = _start_film(producer, fake_model)
    question = "How is scene 2 coming along?"
    producer.told(question, "Scene 2 is still working.")
    assert question in str(fake_model.turns_taken[-1].handoff)
    assert ToolCall.objects.filter(tool="file_scene_change").count() == 1
    assert producer.steps.held == [step.pk]
    producer.steps.run_held()
    producer.told("Keep the new take.", keep(2))
    assert filing.runs.get().kept == clip(2)


def test_a_failed_clip_is_fixed_by_changing_the_scene_in_the_same_chat(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    filing = _owner_note(producer)
    _draw_remake(producer)
    fake_model.respond("check_clip_product", failing(FLOATS))
    _start_film(producer, fake_model)
    producer.steps.run_held()
    assert FLOATS in recent_results(fake_model)[-1].text
    new_line = "This mug holds three hundred and fifty millilitres of tea every day."
    action = "Tea is stirred in the mug with a spoon."
    revised = edit_scene_fields(_scene(), line=new_line, shows=action)
    fake_model.respond("fact_check", facts_ok(2))
    producer.told(
        "Make the action clearer.",
        ("edit_scene", {"scene": 2, "scene_plan": revised, "owner_asked": True}),
        ("run_planning_checks", {}),
        "I'll show the stirring.",
    )
    assert results_of("edit_scene")[-1].startswith("Changed the plan")
    _draw_remake(producer, description=action)
    _start_film(producer, fake_model, description=action)
    producer.steps.run_held()
    producer.told("Keep the revision.", keep(2, **{"try": 2}), ("assemble_ad", {}))
    assert (_scene().line, _scene().shows) == (new_line, action)
    assert new_line in handoffs("make_broll_clip")[-1]["prompt"]
    assert filing.runs.get().kept == clip(2)
    assert [cut["clip"] for cut in ads()[-1].cuts if cut["scene"] == 2] == [clip(2).pk]


def test_the_note_is_seen_with_its_starting_picture_and_filed_in_exact_words(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    noted = clip(2)
    paid = len(paid_for())
    filing = _owner_note(producer)
    [answer] = [
        each
        for each in given_to_the_producer(producer_turns())
        if each.get("tool") == "see" and each["arguments"]["what"] == "clip"
    ]
    assert noted.picture is not None
    assert answer["pictures"][0]["key"] == noted.picture.file
    assert "starting picture" in answer["pictures"][0]["label"].lower()
    assert paid_for()[paid:] == []
    assert filing.owner_message.text == NOTE
    assert filing.tool_call.arguments["quotes"] == [NOTE]
    assert filing.instruction == INSTRUCTION
    _draw_remake(producer, description=INSTRUCTION)
    _start_film(producer, fake_model, description=INSTRUCTION)
    producer.steps.run_held()
    producer.told("Keep the new take.", keep(2))
    assert filing.runs.get().kept == clip(2)


GREEN_PHOTO = "Here it is, the green one."
PHOTO_QUESTION = "Could you send a photo of the green brush?"


def test_a_volunteered_photo_after_give_up_opens_a_new_run(
    fake_model: FakeModel, producer: ScriptedProducer, api: APIClient, session_id: str
) -> None:
    earlier = clip(2)
    first = _owner_note(producer)
    _draw_remake(producer)
    producer.told(
        "Wait for a better photo.",
        (
            "give_up",
            {
                "scene": 2,
                "reason": "A product view is missing.",
                "alternative": "Keep the earlier clip.",
            },
        ),
    )
    original = first.runs.get()
    assert original.finished_at is not None and original.clips == 0
    assert clip(2) == earlier
    assert not Message.objects.filter(role="notice", text__contains=PHOTO_QUESTION).exists()

    producer.told(
        GREEN_PHOTO,
        (
            "add_to_library",
            {"photos": [{"photo": 1, "shows": "The green brush"}], "videos": []},
        ),
        filed_note(2, GREEN_PHOTO, WITH_IT, asked_change=first.coverage.change.number),
        "Thanks, I'll use that photo.",
        photos=[("green.png", picture(40, 30, (20, 160, 40)))],
    )
    second = AskedChangeFiling.objects.latest("pk")
    assert second.pk != first.pk and second.coverage_id == first.coverage_id
    assert second.owner_message.text == GREEN_PHOTO and second.instruction == WITH_IT
    attachment = Attachment.objects.get(message__text=GREEN_PHOTO)
    item = next(
        each
        for each in library_of(Job.objects.get())
        if each.source == OwnerPhoto(original=attachment.file)
    )
    assert item.file != attachment.file
    _draw_remake(producer, picks=[{"library_item": item.number, "take": "Use the green view."}])
    _start_film(producer, fake_model)
    producer.steps.run_held()
    producer.told("Keep the new take.", keep(2))
    assert second.runs.get().kept == clip(2)
    assert item.file in handoffs("draw_scene_picture")[-1]["pictures"]
    assert work.open_question(_scene()) is None
    cards = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert not [message["question"] for message in cards if message["question"] is not None]


def test_pause_finishes_the_running_try_and_next_message_carries_the_scene_on(
    fake_model: FakeModel, producer: ScriptedProducer, api: APIClient, session_id: str
) -> None:
    filing = _owner_note(producer)
    _draw_remake(producer)
    billed = paid_for().count("make_broll_clip")

    def paused_while_judged() -> dict[str, Any]:
        assert api.post(f"/api/sessions/{session_id}/pause/", {}, format="json").status_code == 200
        return failing(FLOATS)

    fake_model.respond("check_clip_product", paused_while_judged)
    step = _start_film(producer, fake_model)
    producer.told("Also start a new picture for scene 3.", draw(3))
    queued = SceneStep.objects.filter(
        scene__number=3, kind=SceneStep.Kind.DRAW_SCENE_PICTURE
    ).latest("pk")
    producer.steps.run_held()
    step.refresh_from_db()
    queued.refresh_from_db()
    assert step.status == SceneStep.Status.FINISHED
    assert queued.status == SceneStep.Status.CANCELLED
    assert Session.objects.get(pk=session_id).paused_at is not None
    paused = SystemNote.objects.get(kind=SystemNote.Kind.PAUSED).text
    assert "scene 2" in paused and "scene 3" in paused
    assert paid_for().count("make_broll_clip") == billed + 1

    _draw_remake(producer)
    assert Session.objects.get(pk=session_id).paused_at is None
    _start_film(producer, fake_model)
    producer.steps.run_held()
    producer.told("Keep the new take.", keep(2, **{"try": 2}), ("assemble_ad", {}))
    assert paid_for().count("make_broll_clip") == billed + 2
    assert filing.runs.get().kept == clip(2)
    assert _scene().status == Scene.Status.FINISHED
    assert len(ads()) == 2
