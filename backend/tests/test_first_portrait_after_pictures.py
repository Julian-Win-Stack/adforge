"""A shop photo can be pasted into a scene with a person before that person has a portrait.
Saving the person's first portrait afterwards keeps those pictures, and the Producer is told
which scenes have one. Replacing the portrait still makes them out of date. Outside services
are faked."""

import pytest

from agents import loop, reusable_media
from agents.one_agent_filming import FILM_PICTURE_HELP
from agents.producer_person import MADE_BEFORE
from gateway.fake import FakeModel
from jobs import scene_pictures, work
from jobs.models import Job, ProducedItem, Scene

from .conftest import ScriptedProducer, results_of
from .test_one_agent_film import film
from .test_real_product_in_scene import NECK, ON, in_chat, made, picture_of, used
from .test_use_shop_photo_new_place import PLACE, plain_photo

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

SAVED = 'Showed the portrait of "Mia" in the chat and saved library item '


def without_portrait(
    producer: ScriptedProducer, fake_model: FakeModel, link: str, scenes: list[int]
) -> Job:
    """A chat whose cast member Mia is in `scenes` and has no portrait yet."""
    job = in_chat(producer, fake_model, link, plain_photo(), person=False)
    job.cast = [{"name": "Mia", "looks": "Short dark hair.", "gender": "woman", "voice": ""}]
    job.save(update_fields=["cast"])
    job.scenes.filter(number__in=scenes).update(people=["Mia"])
    return Job.objects.get()


def pasted(producer: ScriptedProducer, fake_model: FakeModel, scene: int) -> ProducedItem:
    told, _ = made(
        producer, fake_model, scene=scene, place_and_light=NECK if scene == 1 else PLACE, **ON
    )
    assert told.startswith("Started"), told
    picture = picture_of(scene)
    assert scene_pictures.current(Scene.objects.get(number=scene)) == picture
    return picture


def first_portrait(producer: ScriptedProducer) -> str:
    producer.told("Make Mia's picture.", ("create_person", {"name": "Mia"}), "Saved.")
    return results_of("create_person")[-1]


def scene(number: int) -> Scene:
    return Scene.objects.get(number=number)


def test_a_picture_pasted_before_the_first_portrait_stays_current_and_the_producer_is_told(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    without_portrait(producer, fake_model, product_page_url, [1, 2])
    picture = pasted(producer, fake_model, 2)

    answer = first_portrait(producer)

    assert answer.startswith(SAVED)
    assert answer.endswith(" " + MADE_BEFORE.format(name="Mia", scenes="2"))
    assert scene_pictures.mismatch(picture, scene(2)) == ""
    assert scene_pictures.current(scene(2)) == picture
    # Another scene may match it, and editing or filming it isn't refused as out of date.
    matched = used(producer, place_and_light=NECK, match_scenes=[2], **ON)
    assert not matched.startswith("Refused"), matched
    producer.steps.run_held()
    producer.told(
        "Move the product closer.",
        ("edit_scene_picture", {"scene": 2, "change": "Move it closer.", "keep": []}),
        "Editing.",
    )
    assert "out of date" not in results_of("edit_scene_picture")[-1]
    producer.told("Film scene 2.", film(2), "Filming.")
    assert "out of date" not in results_of("film")[-1]


def test_two_scenes_pasted_before_the_first_portrait_are_named_in_order(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    without_portrait(producer, fake_model, product_page_url, [1, 2])
    pasted(producer, fake_model, 2)
    pasted(producer, fake_model, 1)

    answer = first_portrait(producer)

    assert answer.endswith(" " + MADE_BEFORE.format(name="Mia", scenes="1, 2"))


def test_a_first_portrait_with_no_earlier_picture_adds_nothing(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    without_portrait(producer, fake_model, product_page_url, [1])

    answer = first_portrait(producer)

    assert answer.startswith(SAVED)
    assert answer.removeprefix(SAVED).rstrip(".").isdigit()


def test_showing_a_saved_portrait_again_adds_nothing(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    without_portrait(producer, fake_model, product_page_url, [1, 2])
    pasted(producer, fake_model, 2)
    first_portrait(producer)

    again = first_portrait(producer)

    assert again.removeprefix(SAVED).rstrip(".").isdigit()


def test_replacing_the_portrait_makes_the_earlier_picture_out_of_date(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    without_portrait(producer, fake_model, product_page_url, [1, 2])
    picture = pasted(producer, fake_model, 2)
    first_portrait(producer)

    producer.told(
        "Make Mia older.",
        ("remake_person", {"name": "Mia", "remake": "look", "age": "late fifties"}),
        "Remade.",
    )
    assert not results_of("remake_person")[-1].startswith("Refused"), results_of("remake_person")[
        -1
    ]

    assert scene_pictures.mismatch(picture, scene(2)) == (
        "a person's portrait in the scene changed since it was made"
    )


def test_a_person_added_to_the_scene_after_the_picture_makes_it_out_of_date(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = without_portrait(producer, fake_model, product_page_url, [1, 2])
    picture = pasted(producer, fake_model, 2)
    job.cast = [*(job.cast or []), {"name": "Kai", "looks": "Grey beard.", "gender": "man"}]
    job.save(update_fields=["cast"])
    job.scenes.filter(number=2).update(people=["Mia", "Kai"])

    assert scene_pictures.mismatch(picture, scene(2)) == (
        "a person's portrait in the scene changed since it was made"
    )


def test_another_scene_of_the_same_people_may_reuse_the_picture(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = without_portrait(producer, fake_model, product_page_url, [1, 2])
    picture = pasted(producer, fake_model, 2)
    first_portrait(producer)

    reusable_media.check_picture_presenter(scene(1), picture)

    job.cast = [*(job.cast or []), {"name": "Kai", "looks": "Grey beard.", "gender": "man"}]
    job.save(update_fields=["cast"])
    job.scenes.filter(number=1).update(people=["Kai"])
    job.produced.create(
        kind=ProducedItem.Kind.PORTRAIT, cast_name="Kai", file=picture.file, version=2
    )
    with pytest.raises(loop.Refused, match="doesn't show scene 1's saved cast"):
        reusable_media.check_picture_presenter(scene(1), picture)


def test_a_picture_of_two_people_is_not_reused_for_a_scene_of_one_after_a_first_portrait(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    without_portrait(producer, fake_model, product_page_url, [1, 2])
    picture = pasted(producer, fake_model, 2)
    assert picture.step is not None
    # As if scene 2 had shown Mia and Kai when it was pasted, before any portrait.
    picture.step.plan_choices["people"] = ["Mia", "Kai"]
    picture.step.save(update_fields=["plan_choices"])
    first_portrait(producer)

    with pytest.raises(loop.Refused, match="doesn't show scene 1's saved cast"):
        reusable_media.check_picture_presenter(scene(1), picture)


def filmed_from(picture: ProducedItem) -> ProducedItem:
    """A clip whose step recorded the scene's people and portraits as the picture's did."""
    assert picture.step is not None
    return ProducedItem.objects.create(
        job=picture.job,
        scene=picture.scene,
        step=picture.step,
        kind=ProducedItem.Kind.CLIP,
        file=picture.file,
        picture=picture,
        version=1,
    )


def test_a_clip_filmed_before_the_first_portrait_stays_current_until_it_is_replaced(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    without_portrait(producer, fake_model, product_page_url, [1, 2])
    clip = filmed_from(pasted(producer, fake_model, 2))
    assert work.clip_presenter_is_current(scene(2), clip)

    first_portrait(producer)
    assert work.clip_presenter_is_current(scene(2), clip)

    producer.told(
        "Make Mia older.",
        ("remake_person", {"name": "Mia", "remake": "look", "age": "late fifties"}),
        "Remade.",
    )
    assert not work.clip_presenter_is_current(scene(2), clip), results_of("remake_person")


def test_a_clip_filmed_before_the_first_portrait_may_be_reused_for_the_same_person(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    job = without_portrait(producer, fake_model, product_page_url, [1, 2])
    clip = filmed_from(pasted(producer, fake_model, 2))
    first_portrait(producer)

    reusable_media._check_clip_people(scene(1), clip)

    job.scenes.filter(number=1).update(people=["Kai"])
    job.cast = [*(job.cast or []), {"name": "Kai", "looks": "Grey beard.", "gender": "man"}]
    job.save(update_fields=["cast"])
    job.produced.create(kind=ProducedItem.Kind.PORTRAIT, cast_name="Kai", file=clip.file, version=2)
    with pytest.raises(loop.Refused, match="doesn't show scene 1's saved cast"):
        reusable_media._check_clip_people(scene(1), clip)


def test_frozen_texts() -> None:
    assert MADE_BEFORE == (
        'These scenes already have a starting picture that shows "{name}", made before this '
        "portrait: {scenes}. They are not out of date. Look at each one: make it again only if "
        '"{name}" looks different from the portrait.'
    )
    assert (
        "is out of date: draw or fit a new one. A person's first portrait, saved after the "
        "picture was made, does not make it out of date. Reuse only"
    ) in FILM_PICTURE_HELP
