"""The stored presenter gender reaches the model boundaries through the owner's chat."""

import pytest

from gateway.fake import FakeModel, turn
from gateway.models import ModelCall

from .conftest import ScriptedProducer, handoffs
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import MIXED_SCENES, write_through_chat
from .test_write_plan import plan as checked_plan


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("gender", ["man", "woman"])
def test_saved_presenter_words_reach_the_video_model_and_clip_judge(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    gender: str,
) -> None:
    from agents.scene_prompts import LIP_SYNC_LINE
    from jobs.presenter_words import presenter_words

    line = "She gave me this mug, and I love her taste in things for the kitchen."
    plan = checked_plan(
        scenes=[{**MIXED_SCENES[0], "line": line, "seconds": 8}],
        person={"looks": "A presenter with short brown hair.", "gender": gender},
    )
    write_through_chat(producer, fake_model, product_page_url, plan)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("transcribe_line", {"text": line})

    producer.told("Draw the presenter.", ("create_person", {}), "The portrait is ready.")
    producer.told("Draw the opening picture.", draw(), "I’m making the starting picture.")
    producer.steps.run_held()
    producer.told("Film with the saved line.", film(), "The film is underway.")
    producer.steps.run_held()

    [video] = handoffs("make_broll_clip")
    assert presenter_words(gender).render(LIP_SYNC_LINE) in video["prompt"]
    assert f"<d>[English] {line}</d>" in video["prompt"]
    assert any(request.purpose == "check_clip_product" for request in fake_model.asked)
    # Saving a presenter does not change the Producer's cached tools or instructions.
    assert (
        len(
            set(
                ModelCall.objects.filter(purpose="produce").values_list(
                    "system_prompt_id", flat=True
                )
            )
        )
        == 1
    )


def test_mans_words_render_authored_grammar_without_changing_the_template() -> None:
    from jobs.presenter_words import presenter_words

    template = (
        "She holds her cup close to her, then tell her to look at the woman herself. "
        "The phone is held by her at eye level, with her using it on herself. "
        "A result on her where it touched; a result on her that her free hand shows. "
        "The curtain behind her sways. Go to her with it. Her, at the desk."
    )
    words = presenter_words("man")
    assert (words.subject, words.object, words.possessive, words.person) == (
        "he",
        "him",
        "his",
        "the man",
    )
    assert words.render(template) == (
        "He holds his cup close to him, then tell him to look at the man himself. "
        "The phone is held by him at eye level, with him using it on himself. "
        "A result on him where it touched; a result on him that his free hand shows. "
        "The curtain behind him sways. Go to him with it. Him, at the desk."
    )
    assert presenter_words("woman").render(template) == template
    assert presenter_words("").render(template) == template
