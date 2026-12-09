"""When a starting picture was drawn with product words listed, `film` asks which kind of shot
it is: a words shot or an action shot. Only a blank is refused; a words shot's clip comes back
with the listed words and the next step if letters slipped (spec #1435, ticket #1438)."""

from typing import Any

import pytest
from pytest_django import Settings

from adforge import file_store
from agents.models import ToolCall
from agents.one_agent_filming import (
    ACTION_SHOT,
    FILM_WORDS_SHOT_BLANK,
    FILM_WORDS_SHOT_HELP,
    WORDS_SHOT,
    FilmScene,
)
from chat.models import Session
from gateway.fake import FakeModel, turn
from jobs import library
from jobs.models import Job, ProducedItem, SceneStep

from .conftest import ScriptedProducer, handoffs, picture, results_of
from .test_one_agent_film import film, product_plan, write_through_chat
from .test_one_agent_scene_pictures import MUG_WORDS, draw, recent_results
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

LISTED = "- the mug: “GOOD MORNING, SUNSHINE”"


@pytest.fixture
def planned(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, settings: Settings
) -> ScriptedProducer:
    settings.QUALITY_CHECKS = False
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    return producer


def drawn(producer: ScriptedProducer, scene: int = 1, **details: Any) -> ProducedItem:
    producer.told("Draw the scene.", draw(scene, **details), "The picture is underway.")
    producer.steps.run_next()
    return ProducedItem.objects.filter(
        scene__number=scene, kind=ProducedItem.Kind.STARTING_PICTURE
    ).latest("pk")


def refused_before_any_work() -> None:
    answer = results_of("film")[-1]
    assert FILM_WORDS_SHOT_BLANK in answer
    assert not SceneStep.objects.filter(kind=SceneStep.Kind.FILM_SCENE).exists()
    assert not handoffs("make_broll_clip")


def test_the_film_form_asks_which_kind_of_shot_with_both_kinds_explained() -> None:
    field = FilmScene.model_fields["product_words_shot"]
    assert field.description == FILM_WORDS_SHOT_HELP
    assert field.default is None
    assert WORDS_SHOT in FILM_WORDS_SHOT_HELP and ACTION_SHOT in FILM_WORDS_SHOT_HELP
    assert "phone" in FILM_WORDS_SHOT_HELP
    assert "every shot" in FILM_WORDS_SHOT_HELP


def test_a_picture_drawn_with_words_needs_the_kind_of_shot_before_any_work(
    planned: ScriptedProducer,
) -> None:
    drawn(planned, product_words=MUG_WORDS)
    planned.told("Film it.", film(), "The clip needs one more answer.")

    refused_before_any_work()
    assert WORDS_SHOT in FILM_WORDS_SHOT_BLANK and ACTION_SHOT in FILM_WORDS_SHOT_BLANK


@pytest.mark.parametrize("kind", [WORDS_SHOT, ACTION_SHOT])
@pytest.mark.parametrize("pinned", [False, True], ids=["free", "end-picture"])
def test_either_kind_of_shot_films_with_or_without_an_end_picture(
    planned: ScriptedProducer, kind: str, pinned: bool
) -> None:
    drawn(planned, product_words=MUG_WORDS)
    details: dict[str, Any] = {"product_words_shot": kind}
    if pinned:
        planned.told(
            "Set the last frame.",
            ("make_end_picture", {"scene": 1, "change": "The mug turns a little.", "keep": []}),
            "The end picture is underway.",
        )
        planned.steps.run_next()
        end = ProducedItem.objects.get(kind=ProducedItem.Kind.END_PICTURE)
        details |= {"end_picture": end.pk, "end_picture_reason": "Keep the words."}
    planned.told("Film it.", film(**details), "The clip is underway.")

    assert results_of("film")[-1].startswith("Started")
    planned.steps.run_next()
    [sent] = handoffs("make_broll_clip")
    assert bool(sent.get("end_picture")) is pinned


def test_a_words_shot_comes_back_with_the_listed_words_and_the_next_step(
    planned: ScriptedProducer, fake_model: FakeModel
) -> None:
    drawn(planned, product_words=MUG_WORDS)
    planned.told("Film the words.", film(product_words_shot=WORDS_SHOT), "Filming.")
    planned.steps.run_next()

    back = recent_results(fake_model)[-1].text
    assert LISTED in back
    assert "starting picture" in back
    assert "closer" in back and "camera still" in back
    assert "never blank" in back


def test_a_words_shot_from_another_scenes_picture_comes_back_with_its_words(
    planned: ScriptedProducer, fake_model: FakeModel
) -> None:
    first = drawn(planned, product_words=MUG_WORDS)
    planned.told(
        "Film scene 2 from it.",
        film(2, picture=first.pk, product_words_shot=WORDS_SHOT),
        "Filming.",
    )
    planned.steps.run_next()

    back = recent_results(fake_model)[-1].text
    assert LISTED in back and "camera still" in back


def test_an_action_shot_comes_back_without_the_words_part(
    planned: ScriptedProducer, fake_model: FakeModel
) -> None:
    drawn(planned, product_words=MUG_WORDS)
    planned.told("Film the action.", film(product_words_shot=ACTION_SHOT), "Filming.")
    planned.steps.run_next()

    back = recent_results(fake_model)[-1].text
    assert "GOOD MORNING, SUNSHINE" not in back
    assert "camera still" not in back


@pytest.mark.parametrize("answer", [None, ACTION_SHOT], ids=["no-answer", "answer-anyway"])
def test_a_picture_drawn_with_no_words_in_view_films_with_or_without_an_answer(
    planned: ScriptedProducer, fake_model: FakeModel, answer: str | None
) -> None:
    drawn(planned)
    planned.told("Film it.", film(product_words_shot=answer), "Filming.")

    assert results_of("film")[-1].startswith("Started")
    planned.steps.run_next()
    assert "camera still" not in recent_results(fake_model)[-1].text


def test_a_draw_saved_before_the_words_box_needs_no_answer(planned: ScriptedProducer) -> None:
    drawn(planned, product_words=MUG_WORDS)
    call = ToolCall.objects.get(tool="draw_scene_picture")
    call.arguments = {key: value for key, value in call.arguments.items() if key != "product_words"}
    call.save(update_fields=["arguments"])
    planned.told("Film it.", film(), "Filming.")

    assert results_of("film")[-1].startswith("Started")


def test_a_fitted_shop_photo_needs_no_answer(planned: ScriptedProducer) -> None:
    job = Job.objects.get()
    source = next(item.source for item in library.library_of(job) if item.number == 2)
    assert isinstance(source, library.PagePhoto)
    native = file_store.save("native-shop-photo.png", picture(2400, 2800, (90, 110, 130)))
    job.product.library.filter(number=2).update(file=native, alone="yes")
    job.product.photos.filter(position=source.photo).update(file=native)
    fit = (
        "use_shop_photo",
        {
            "scene": 1,
            "library_item": 2,
            "method": "extend",
            "continues_above": "Continue the plain wall.",
            "continues_below": "Continue the tabletop.",
        },
    )
    planned.told("Use the shop photo.", fit, "Fitting it.")
    planned.steps.run_next()
    planned.told("Film it.", film(), "Filming.")

    assert results_of("film")[-1].startswith("Started")


def test_filming_from_example_pictures_needs_no_answer(planned: ScriptedProducer) -> None:
    drawn(planned, product_words=MUG_WORDS)
    planned.told("Film from the examples.", film(examples=[1], product_movement=""), "Filming.")

    assert results_of("film")[-1].startswith("Started")


def test_an_edit_of_a_picture_drawn_with_words_still_asks(planned: ScriptedProducer) -> None:
    drawn(planned, product_words=MUG_WORDS)
    planned.told(
        "Straighten the tablecloth.",
        (
            "edit_scene_picture",
            {"scene": 1, "change": "Straighten the tablecloth.", "keep": ["the product"]},
        ),
        "The edit is underway.",
    )
    planned.steps.run_next()
    planned.told("Film the edit.", film(), "The clip needs one more answer.")

    refused_before_any_work()


def test_a_picture_reused_in_another_scene_still_asks(planned: ScriptedProducer) -> None:
    first = drawn(planned, product_words=MUG_WORDS)
    planned.told("Film scene 2 from it.", film(2, picture=first.pk), "One more answer.")
    refused_before_any_work()

    planned.told(
        "Film scene 2 from it.",
        film(2, picture=first.pk, product_words_shot=ACTION_SHOT),
        "Filming.",
    )
    assert results_of("film")[-1].startswith("Started")
    reused = ProducedItem.objects.filter(
        scene__number=2, kind=ProducedItem.Kind.STARTING_PICTURE
    ).get()
    planned.steps.run_next()
    planned.told(
        "Film scene 2 again from its own copy.", film(2, picture=reused.pk), "One more answer."
    )
    assert FILM_WORDS_SHOT_BLANK in results_of("film")[-1]


def test_a_film_saved_before_the_box_still_films_after_a_restart(
    planned: ScriptedProducer,
) -> None:
    drawn(planned, product_words=MUG_WORDS)
    _, arguments = film()
    ToolCall.objects.create(
        session=Session.objects.get(),
        agent="producer",
        tool="film",
        call_id="call-saved-before-the-shot-box",
        arguments=arguments,
        why="Scene 1 opens the ad.",
    )
    planned.told("Carry on.", "Filming.")

    assert results_of("film")[-1].startswith("Started")
    planned.steps.run_next()
    assert handoffs("make_broll_clip")
