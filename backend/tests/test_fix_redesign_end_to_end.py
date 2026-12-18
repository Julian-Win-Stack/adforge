"""The Producer files owner notes, remakes the requested scene and restores earlier versions."""

from typing import Any

import pytest

from agents.loop import SHOWN_EARLIER
from agents.models import AskedChangeFiling
from gateway.fake import FakeModel
from jobs import frame_words, product_edges, work
from jobs.models import Scene, SceneStep

from .archived_cards import checked_cards, edit_scene_fields, made_card_ad  # noqa: F401 (fixtures)
from .conftest import (
    ScriptedProducer,
    given_to_the_producer,
    paid_for,
    producer_turns,
    results_of,
)
from .legacy_records import INSTRUCTION, NOTE
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw
from .test_producer_picture_then_clip import ads, clip

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("made_card_ad")]


def filed_note(
    scene: int, quote: str, instruction: str, *, asked_change: int | None = None
) -> tuple[str, dict[str, Any]]:
    result = {"new_asked_change": quote} if asked_change is None else {"asked_change": asked_change}
    return "file_scene_change", {
        "product_looks_wrong": False,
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


def test_the_note_is_seen_with_its_starting_picture_and_filed_in_exact_words(
    fake_model: FakeModel, producer: ScriptedProducer
) -> None:
    noted = clip(2)
    paid = len(paid_for())
    filing = _owner_note(producer)
    conversation = given_to_the_producer(producer_turns())
    [answer] = [
        each
        for each in conversation
        if each.get("tool") == "see" and each["arguments"]["what"] == "clip"
    ]
    assert noted.picture is not None
    assert [
        picture["label"]
        for each in conversation[: conversation.index(answer)]
        for picture in each.get("pictures", [])
        if picture["key"] == noted.picture.file
    ] == [f"Starting picture {noted.picture.pk} (chat picture 3)"]
    assert all(picture["key"] != noted.picture.file for picture in answer["pictures"])
    assert any(
        "starting picture" in line.lower() and line.endswith(SHOWN_EARLIER)
        for line in answer["result"].splitlines()
    )
    assert paid_for()[paid:] == [
        frame_words.PHOTO_PURPOSE,
        product_edges.PURPOSE,
        product_edges.PURPOSE,
    ]
    assert filing.owner_message.text == NOTE
    assert filing.tool_call.arguments["quotes"] == [NOTE]
    assert filing.instruction == INSTRUCTION
    _draw_remake(producer, description=INSTRUCTION)
    _start_film(producer, fake_model, description=INSTRUCTION)
    producer.steps.run_held()
    producer.told("Keep the new take.", keep(2))
    assert filing.runs.get().kept == clip(2)
