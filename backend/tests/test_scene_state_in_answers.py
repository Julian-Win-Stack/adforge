"""Each scene's state reaches the Producer in the answers that change it and in read_ad, so
the conversation holds it without the status note (spec #1419, ticket #1422)."""

import pytest
from pytest_django import Settings

from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed, StepFinished, ToolUse
from jobs.models import ProducedItem, Scene

from .conftest import CLIP_PRODUCT_OK, ScriptedProducer, results_of
from .test_one_agent_film import film, keep, product_plan, write_through_chat
from .test_one_agent_scene_pictures import draw
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def conversation(fake_model: FakeModel) -> list[str]:
    """The Producer's conversation as it was last sent, without the status note."""
    told = []
    for each in fake_model.turns_taken[-1].handoff.conversation:
        if isinstance(each, ToolUse):
            told.append(each.result)
        elif isinstance(each, StepFinished):
            told.append(each.text)
    return told


def test_scene_state_rides_in_film_and_keep_answers_and_in_read_ad(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = True
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("check_clip_product", lambda _: CLIP_PRODUCT_OK)
    producer.told("Draw the starting pictures.", [draw(), draw(2)], "The pictures are underway.")
    producer.steps.run_held()

    fake_model.respond("make_clip", ClipFailed("The render did not finish."))
    producer.told("Film the opening.", film(), "The clip is underway.")
    producer.steps.run_next()
    producer.told("Try the opening again.", film(), "Filming it again.")
    failed = next(text for text in conversation(fake_model) if "couldn't be made" in text)
    assert "Scene 1 now:" in failed
    assert "Tries: 1/4. Next: the scene as written, try 2 of 2." in failed

    producer.steps.run_next()
    producer.told("Keep it.", keep(1, **{"try": 2}), "Kept.")
    clip = ProducedItem.objects.get(kind=ProducedItem.Kind.CLIP)
    filmed = next(text for text in conversation(fake_model) if text.startswith("Scene 1. Try 2"))
    assert f"Clip {clip.pk}." in filmed and "s long." in filmed
    assert "Tries: 2/4. Next: a different scene with the same purpose, try 1 of 2." in filmed
    kept = results_of("keep_clip")[-1]
    assert kept.startswith("Kept try 2 for scene 1.")
    for fact in ("Scene 1 now: Kept try 2.", "Check: clean.", f"Clip {clip.pk}.", "s long."):
        assert fact in kept, (fact, kept)

    producer.told("Where does the ad stand?", ("read_ad", {"scene": None}), "Here it is.")
    whole = results_of("read_ad")[-1]
    second = Scene.objects.get(number=2).current_picture()
    assert second is not None
    for fact in (
        "Now: Kept try 2.",
        f"Clip {clip.pk}.",
        "Check: clean.",
        f"Now: Picture {second.pk}. Picture check: passed.",
        "Tries: 0/4. Next: the scene as written, try 1 of 2.",
    ):
        assert fact in whole, (fact, whole)
    producer.told("And scene 2?", ("read_ad", {"scene": 2}), "Here it is.")
    assert "Tries: 0/4. Next: the scene as written, try 1 of 2." in results_of("read_ad")[-1]
