"""Prototype fixes 4 and 5 (design thread "Get drawn products right in custom ads"): the first
product flag on a shot tells the Producer to try a more exact way; from the second, another
drawing or edit of the product for the shot is refused before anything is paid, filming a flagged
picture needs check_wrong_proof, and changing the shot with edit_scene starts the count again.
Through the chat, outside services faked."""

from collections.abc import Callable

import pytest
from rest_framework.test import APIClient

from agents.scene_agent import product_flags
from gateway.fake import FakeModel, turn
from jobs import notices
from jobs.models import ProducedItem, Scene, SceneStep

from .archived_cards import edit_scene_fields
from .conftest import HeldSteps, handoffs, recorded, results_of
from .test_bare_first_told_where_it_draws import PRODUCT_FAILS, answer_after
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw, saved_plan  # noqa: F401
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.usefixtures("saved_plan")
def test_two_product_flags_then_a_third_drawing_is_refused_until_the_shot_changes(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PRODUCT_FAILS)

    fake_model.respond("produce", turn(calls=[draw()]))
    first = answer_after(fake_model, say, steps)
    print("\nFIRST FLAG ANSWER:", first)
    assert product_flags.FIRST_FLAG_FACT in first
    assert "Real pictures of this product, by library number:" in first
    assert "SECOND" not in first

    fake_model.respond("produce", turn(calls=[draw()]))
    second = answer_after(fake_model, say, steps)
    print("\nSECOND FLAG ANSWER:", second)
    assert product_flags.SECOND_FLAG_FACT.format(count=2) in second
    assert product_flags.FIRST_FLAG_FACT not in second

    drawings = len(handoffs("draw_scene_picture"))
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw it again.")
    third = results_of("draw_scene_picture")[-1]
    print("\nTHIRD DRAW:", third)
    assert third.startswith("Refused:") and "Not drawn, nothing was charged" in third

    edit = ("edit_scene_picture", {"scene": 1, "change": "Turn the handle.", "keep": ["table"]})
    fake_model.respond("produce", turn(calls=[edit]))
    say("Edit it.")
    edited = results_of("edit_scene_picture")[-1]
    print("\nEDIT:", edited)
    assert edited.startswith("Refused:")
    assert len(handoffs("draw_scene_picture")) == drawings
    assert not steps.held

    fake_model.respond("produce", turn(calls=[film()]))
    say("Film it.")
    blank = results_of("film")[-1]
    print("\nFILM, NO PROOF:", blank)
    assert "check_wrong_proof" in blank and blank.startswith("Refused:")

    proof = "Library photo 1 shows the handle on the right, as drawn."
    fake_model.respond("produce", turn(calls=[film(check_wrong_proof=proof)]))
    say("Film it with the proof.")
    filmed = results_of("film")[-1]
    print("\nFILM WITH PROOF:", filmed)
    assert filmed.startswith("Started filming")
    assert not SceneStep.objects.filter(
        kind=SceneStep.Kind.FILM_SCENE, status=SceneStep.Status.FINISHED
    ).exists()
    proofs = recorded(api, session_id, kind=notices.FLAGGED_PICTURE_FILMED_WITH_PROOF.name)
    refusals = recorded(api, session_id, kind=notices.THIRD_PRODUCT_DRAWING_REFUSED.name)
    print("\nNOTICES:", proofs, refusals)
    assert len(proofs) == 1 and len(refusals) == 2


@pytest.mark.usefixtures("saved_plan")
def test_changing_the_shot_starts_the_count_again(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond("check_scene_picture", PRODUCT_FAILS, PRODUCT_FAILS, PICTURE_PASSES)
    for _ in range(2):
        fake_model.respond("produce", turn(calls=[draw()]))
        answer_after(fake_model, say, steps)
    scene = Scene.objects.get(number=1)
    changed = edit_scene_fields(scene, shows="The mug, small on a wide windowsill at dawn.")
    fake_model.respond("produce", turn(calls=[("edit_scene", {"scene": 1, "scene_plan": changed})]))
    say("Change the shot.")
    print("\nEDIT_SCENE:", results_of("edit_scene")[-1][:300])

    fake_model.respond("produce", turn(calls=[draw()]))
    answer = answer_after(fake_model, say, steps)
    print("\nDRAW AFTER THE CHANGE:", results_of("draw_scene_picture")[-1])
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).count() == 3
    assert "Not drawn" not in answer
