"""The Producer names and follows the one scene the ad is about."""

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.plan_tools import PLAN_QUESTIONS
from gateway.fake import FakeModel, turn
from jobs.models import Job, Scene

from .conftest import READABLE, ScriptedProducer, handoffs, results_of
from .test_free_scene_plan import free_plan, free_scene
from .test_idea_feeling import _directions
from .test_plan_card import CARD, _answer, _card_shown, _the_card
from .test_write_plan import write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.ONE_AGENT = True


def test_the_plan_requires_a_key_moment_from_its_own_scenes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    incomplete = free_plan(free_scene())
    incomplete.pop("key_moment", None)
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Plan an ad for {product_page_url}.",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", incomplete),
        ("write_plan", {**incomplete, "key_moment": 2}),
        "The plan needs a key moment.",
    )

    missing, unknown = results_of("write_plan")
    assert missing.startswith("Refused:") and "choose the key moment" in missing.lower()
    assert unknown.startswith("Refused:") and "choose scene 1" in unknown.lower()
    assert not Job.objects.get().scenes.exists()


def test_the_card_plan_and_note_keep_the_named_moment_in_view(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    _card_shown(producer, product_page_url, card={**CARD, "ideas": _directions()})
    card = _the_card(api, producer.session_id)
    fake_model.respond("produce", turn(says="I will plan that idea."))
    assert _answer(api, producer.session_id, card["id"], choices={"plan": 0}).status_code == 201

    purpose = "Show their shoulders loosen as their task gets easier."
    producer.told(
        "Plan the idea I picked.",
        (
            "write_plan",
            free_plan(
                free_scene(),
                free_scene(purpose=purpose, line="That helps.", saved_person_in_shot=True),
                key_moment=2,
                person={"looks": "A person in a dark shirt", "gender": "woman"},
            ),
        ),
        "The plan is ready.",
    )

    (saved,) = results_of("write_plan")
    warned, questions, answer = saved.partition(PLAN_QUESTIONS)
    assert "Choose a voice" in warned and questions
    (line,) = answer.strip().partition("\n\n")[0].splitlines()
    assert "Key moment: scene 2" in line and purpose in line
    assert "on screen long enough" in line
    note = handoffs("produce")[-1]["snapshot"]
    assert _marked_scene(note) == 2


def _marked_scene(note: str) -> int:
    scenes = note.split("\nSCENES\n", 1)[1]
    (marked,) = [line for line in scenes.splitlines() if "[key moment]" in line]
    return int(marked.split(maxsplit=1)[0])


def test_replanning_keeps_the_same_moment_after_renumbering_or_asks_for_a_replacement(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    opening = free_scene(shows="They set out the things they need.", purpose="Set up the task.")
    payoff = free_scene(shows="They finish the task and lean back.", purpose="Show their relief.")
    write_through_chat(
        producer, fake_model, product_page_url, free_plan(opening, payoff, key_moment=2)
    )
    original = Job.objects.get()
    payoff_id = original.scenes.get(number=2).pk
    opening_id = original.scenes.get(number=1).pk

    producer.told(
        "Open on the payoff this time.",
        (
            "write_plan",
            free_plan(
                dict(payoff, same_as=2, purpose=None),
                dict(opening, same_as=1, purpose=None),
                key_moment=None,
            ),
        ),
        "The payoff opens the ad now.",
    )
    original.refresh_from_db()
    assert original.key_moment_id == payoff_id and original.scenes.get(number=1).pk == payoff_id
    assert "Key moment: scene 1" in results_of("write_plan")[-1]
    assert _marked_scene(handoffs("produce")[-1]["snapshot"]) == 1

    other = free_plan(dict(opening, same_as=2, purpose=None), key_moment=None)
    producer.told("Drop the payoff.", ("write_plan", other), "I need a new key moment.")
    refused = results_of("write_plan")[-1]
    assert refused.startswith("Refused:") and "choose the key moment" in refused.lower()
    original.refresh_from_db()
    assert original.key_moment_id == payoff_id and original.scenes.count() == 2

    producer.told(
        "Make the opening our new key moment.",
        ("write_plan", {**other, "key_moment": 1}),
        "The new plan is ready.",
    )
    original.refresh_from_db()
    assert original.key_moment_id == opening_id and original.scenes.count() == 1
    assert "Set up the task" in results_of("write_plan")[-1].split("Key moment:")[-1]


def test_a_copy_follows_its_own_key_moment_and_removing_one_keeps_the_other(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    plan = free_plan(free_scene(), free_scene(purpose="Show their relief."), key_moment=2)
    write_through_chat(producer, fake_model, product_page_url, plan)
    original = Job.objects.get()
    original_key = original.key_moment_id

    made = api.post(f"/api/sessions/{producer.session_id}/copy/")
    assert made.status_code == 201, made.content
    copied = Job.objects.get(session_id=made.json()["id"])
    copied_key = copied.scenes.get(number=2).pk
    assert copied.key_moment_id == copied_key and copied_key != original_key

    producer.told("Remove the payoff.", ("remove_scene", {"scene": 2}), "I removed that scene.")
    removal = results_of("remove_scene")[-1]
    assert "choose a new key moment" in removal.lower() and "write_plan" in removal
    original.refresh_from_db()
    copied.refresh_from_db()
    assert original.key_moment_id is None and copied.key_moment_id == copied_key
    assert "[key moment]" not in handoffs("produce")[-1]["snapshot"]


def test_removing_a_kept_legacy_key_moment_asks_for_a_replacement(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    fake_model.respond("check_page", READABLE)
    producer.told(
        product_page_url,
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        "I read the product page.",
    )
    job = Job.objects.get()
    job.status = Job.Status.PLANNED
    job.product_colour = "green"
    job.product_photos = [1]
    job.save(update_fields=["status", "product_colour", "product_photos"])
    original = job.scenes.create(
        number=1,
        kind=Scene.Kind.SILENT,
        shows="The product sits ready for the next task.",
        silent={"start": "real photo", "photo": 1, "move": "none", "seconds": 4},
    )
    kept = free_scene(shows=original.shows, seconds=4, start_photo=1, same_as=1)
    producer.told(
        "Keep that scene and add a second shot.",
        (
            "write_plan",
            free_plan(kept, free_scene(), key_moment=1, product_option=None, product_photos=[1]),
        ),
        "The revised plan is ready.",
    )
    assert "kept earlier scene 1" in results_of("write_plan")[-1]
    job.refresh_from_db()
    original.refresh_from_db()
    assert job.key_moment_id == original.pk and original.on_screen == ""

    producer.told("Remove the first scene.", ("remove_scene", {"scene": 1}), "I removed it.")
    job.refresh_from_db()
    original.refresh_from_db()
    assert job.key_moment_id is None and original.removed_at is not None
    assert job.scenes.get().number == 1
    assert not producer.steps.held
    removal = results_of("remove_scene")[-1]
    assert "choose a new key moment" in removal.lower() and "write_plan" in removal
