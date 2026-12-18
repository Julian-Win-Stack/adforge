"""An owner's opening direction holds through further edits and filming (#550, #563, #567)."""

import pytest

from agents import tasks
from gateway.fake import FakeModel
from jobs import frame_words, product_edges, stale
from jobs.models import ProducedItem, Scene
from jobs.pace import h3_clip_seconds

from .archived_cards import archived_card_ad, edit_scene_fields, file_change  # noqa: F401
from .conftest import NO_CHOICES, ScriptedProducer, WorkerStopped, handoffs, paid_for
from .legacy_ads import archived_broll_checked  # noqa: F401
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_fixes import shown  # noqa: F401
from .test_producer_plan_edits import answer_of
from .test_scene_pictures import PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)
OWNER_NOTE = "Make the opening a close view of the product instead of her talking."
PLANNED = "The mug sits on a sunny windowsill."
AUTOMATIC = "A hand rests the mug on a folded cloth."


def choose_product_opening(producer: ScriptedProducer) -> None:
    opening = Scene.objects.get(number=1)
    assert opening.kind == Scene.Kind.TALKING
    producer.told(
        OWNER_NOTE,
        file_change(1, OWNER_NOTE),
        (
            "edit_scene",
            {
                "scene": 1,
                "scene_plan": edit_scene_fields(
                    opening,
                    shows=PLANNED,
                    people=[],
                    speaker="presenter",
                    distance="close",
                    product_setting="Sunlight on the painted sill, with the room behind it.",
                    photo_showing_shot="none",
                ),
                "owner_asked": True,
            },
        ),
        "I'll open on the mug.",
    )
    assert answer_of("file_scene_change").startswith("Filed the owner's change for scene 1")
    assert answer_of("edit_scene").startswith("Changed the plan")


def adjust_the_action(producer: ScriptedProducer) -> Scene:
    opening = Scene.objects.get(number=1)
    assert opening.shows == PLANNED
    producer.told(
        "Carry on.",
        (
            "edit_scene",
            {
                "scene": 1,
                "scene_plan": edit_scene_fields(
                    opening,
                    shows=AUTOMATIC,
                    product_setting="Light from the window falls on a cloth on the kitchen table.",
                    photo_showing_shot="none",
                ),
            },
        ),
        "I'll show the mug on a cloth.",
    )
    assert answer_of("edit_scene").startswith("Changed the plan")
    opening.refresh_from_db()
    assert (opening.on_screen, opening.kind, opening.shows) == (
        "product",
        Scene.Kind.SILENT,
        AUTOMATIC,
    )
    assert (opening.people, opening.speaker, opening.sound) == ([], "presenter", "voice_over")
    return opening


def test_a_later_producer_action_edit_keeps_the_owner_chosen_opening_kind(
    shown: ProducedItem,  # noqa: F811
    producer: ScriptedProducer,
) -> None:
    before = paid_for()
    choose_product_opening(producer)
    adjust_the_action(producer)
    assert paid_for() == [
        *before,
        frame_words.PHOTO_PURPOSE,
        product_edges.PURPOSE,
        product_edges.PURPOSE,
    ]
    assert not producer.steps.held


@pytest.mark.parametrize("restart", [False, True], ids=["normal", "recovered"])
def test_a_saved_talking_opening_can_be_remade_with_the_owners_product_direction(
    archived_card_ad: ProducedItem,  # noqa: F811
    fake_model: FakeModel,
    producer: ScriptedProducer,
    restart: bool,
) -> None:
    paid = paid_for().count("make_broll_clip")
    original = archived_card_ad.job.scenes.get(number=1)
    line = original.line
    old_clip = original.produced.get(kind=ProducedItem.Kind.CLIP)
    choose_product_opening(producer)
    opening = adjust_the_action(producer)
    assert opening.line == line

    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("transcribe_line", {"text": line})
    producer.told(
        "Prepare the new opening.",
        ("run_planning_checks", NO_CHOICES),
        draw(1, description=AUTOMATIC),
        "I started the new picture.",
    )
    assert not answer_of("run_planning_checks").startswith(("Failed:", "Refused:"))
    producer.steps_run()
    if restart:
        fake_model.respond("collect_clip", WorkerStopped())
    producer.told(
        "Film the new opening.",
        film(
            1, description=AUTOMATIC, seconds=h3_clip_seconds(len(line.split())), owner_asked=True
        ),
        "I started the new clip.",
    )
    if restart:
        with pytest.raises(WorkerStopped):
            producer.steps.run_next()
        assert paid_for().count("make_broll_clip") == paid + 1
        tasks.carry_on_after_the_worker_starts()
    producer.steps_run()
    assert "They match the planned line" in recent_results(fake_model)[-1].text
    producer.told("Use the new opening.", keep(1), "I kept the new opening.")

    opening.refresh_from_db()
    assert (opening.on_screen, opening.kind, opening.shows) == (
        "product",
        Scene.Kind.SILENT,
        AUTOMATIC,
    )
    assert (opening.line, opening.people, opening.speaker) == (line, [], "presenter")
    kept = stale.current_clip(opening)
    assert kept is not None and kept.file != old_clip.file
    assert AUTOMATIC in handoffs("make_broll_clip")[-1]["prompt"]
    assert paid_for().count("make_broll_clip") == paid + 1
