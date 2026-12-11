"""The Producer files new owner words while a film runs and sees each render result."""

from collections.abc import Callable
from typing import Any

import pytest

from gateway.fake import FakeModel, turn
from jobs.models import AgentFixTry, Scene, SceneAgentRun

from .conftest import CLIP_PRODUCT_OK, HeldSteps, handoffs, paid_for, results_of
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_pictures import picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("retries, later_note", [(False, False), (True, False), (False, True)])
def test_notes_during_render_are_filed_with_the_owner_words_before_the_next_film(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    retries: bool,
    later_note: bool,
) -> None:
    scene = Scene.objects.get(number=2)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("transcribe_line", lambda _: {"text": scene.line})

    def note_during_render(words: str, instruction: str) -> dict[str, Any]:
        fake_model.respond(
            "produce",
            turn(
                calls=[
                    (
                        "file_scene_change",
                        {
                            "product_looks_wrong": False,
                            "scene": 2,
                            "instruction": instruction,
                            "quotes": [words],
                            "new_asked_change": words,
                        },
                    )
                ]
            ),
            turn(),
        )
        say(words)
        return {"state": "working"}

    first_words = "Show its handle."
    first_instruction = "Keep the handle in view."
    new_words = "Show its rim."
    new_instruction = "Frame the rim closely."
    fake_model.respond("collect_clip", lambda: note_during_render(first_words, first_instruction))
    if retries:
        fake_model.respond(
            "check_clip_product",
            CLIP_PRODUCT_OK,
            {**CLIP_PRODUCT_OK, "verdict": "fail", "fault": "The mug's handle changes shape."},
        )
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(fake_model, say, film(2))
    run(fake_model, steps)
    calling(fake_model, say, keep(2))

    if later_note:
        fake_model.respond("collect_clip", lambda: note_during_render(new_words, new_instruction))
    calling(fake_model, say, draw(2, description=first_instruction))
    run(fake_model, steps)
    calling(fake_model, say, film(2, description=first_instruction, owner_asked=True))
    run(fake_model, steps)
    if retries:
        assert "handle changes shape" in recent_results(fake_model)[-1].text
        calling(fake_model, say, draw(2, description="Frame the handle from above."))
        run(fake_model, steps)
        calling(fake_model, say, film(2, description=first_instruction, owner_asked=True))
        run(fake_model, steps)
        calling(fake_model, say, keep(2, **{"try": 2}))
    else:
        calling(fake_model, say, keep(2))
        if later_note:
            calling(fake_model, say, draw(2, description=new_instruction))
            run(fake_model, steps)
            calling(fake_model, say, film(2, description=new_instruction, owner_asked=True))
            run(fake_model, steps)
            calling(fake_model, say, keep(2))

    count = 3 if retries or later_note else 2
    assert paid_for().count("make_broll_clip") == count, results_of("film")
    assert len(handoffs("collect_broll_clip")) == count
    assert len(handoffs("check_clip_product")) == count
    assert len(handoffs("check_clip_pass_through")) == count
    assert "check_clip_motion" not in paid_for()
    runs = list(SceneAgentRun.objects.filter(asked_filing__isnull=False).order_by("pk"))
    quotes = [first_words, new_words] if later_note else [first_words]
    assert [[quote["text"] for quote in run.quotes] for run in runs] == [[word] for word in quotes]
    assert [run.instruction for run in runs] == (
        [first_instruction, new_instruction] if later_note else [first_instruction]
    )
    if retries:
        assert list(AgentFixTry.objects.order_by("pk").values_list("passed", flat=True)) == [
            True,
            False,
            True,
        ]
    assert "Kept try" in results_of("keep_clip")[-1]
