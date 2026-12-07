"""The Producer names and follows the one scene the ad is about."""

import pytest
from rest_framework.test import APIClient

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


def test_the_plan_supplies_a_missing_key_moment_and_refuses_an_unknown_one(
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
        "The first plan is ready.",
    )

    missing, unknown = results_of("write_plan")
    assert missing.startswith("Saved 1 scene")
    assert "Code changed: No key moment was given, so scene 1, the last filmed scene" in missing
    assert unknown.startswith("Refused:") and "choose scene 1" in unknown.lower()
    job = Job.objects.get()
    assert job.key_moment_id == job.scenes.get(number=1).pk


def test_the_card_plan_and_note_keep_the_named_moment_in_view(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    ideas = _directions()
    _card_shown(producer, product_page_url, card={**CARD, "ideas": ideas})
    card = _the_card(api, producer.session_id)
    fake_model.respond("produce", turn(says="I will plan that idea."))
    assert (
        _answer(api, producer.session_id, card["id"], choices={"plan": 0, "length": 1}).status_code
        == 201
    )

    purpose = "Show their shoulders loosen as their task gets easier."
    producer.told(
        "Plan the idea I picked.",
        (
            "write_plan",
            free_plan(
                free_scene(),
                free_scene(purpose=purpose, line="That helps.", saved_person_in_shot=True),
                key_moment=2,
                key_moment_face="presenter",
                person={"looks": "A person in a dark shirt", "gender": "woman"},
            ),
        ),
        "The plan is ready.",
    )

    (saved,) = results_of("write_plan")
    warned, key_moment, rest = saved.partition("\nKey moment:")
    assert "Choose a voice" in warned and key_moment
    line = rest.splitlines()[0]
    assert "scene 2" in line and purpose in line
    assert "on screen long enough" in line
    note = handoffs("produce")[-1]["snapshot"]
    assert _marked_scene(note) == 2
    [marked] = [line for line in note.splitlines() if line.startswith("2 [key moment")]
    assert ideas[0]["key_moment"].rstrip(".") in marked


def _marked_scene(note: str) -> int:
    scenes = note.split("\nSCENES\n", 1)[1]
    (marked,) = [line for line in scenes.splitlines() if "[key moment" in line]
    return int(marked.split(maxsplit=1)[0])


def test_replanning_keeps_the_moment_after_renumbering_and_replaces_it_if_removed(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    opening = free_scene(shows="They set out the things they need.", purpose="Set up the task.")
    payoff = free_scene(shows="They finish the task and lean back.", purpose="Show their relief.")
    action = "The customer sets the finished object down and releases their grip."
    write_through_chat(
        producer,
        fake_model,
        product_page_url,
        free_plan(opening, payoff, key_moment=2, key_moment_action=action),
    )
    assert f"What happens: {action}" in results_of("write_plan")[-1]
    original = Job.objects.get()
    payoff_id = original.scenes.get(number=2).pk
    opening_id = original.scenes.get(number=1).pk
    assert original.key_moment_action == action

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
    saved = results_of("write_plan")[-1]
    assert "Key moment: scene 1" in saved and action in saved
    assert original.key_moment_action == action
    assert _marked_scene(handoffs("produce")[-1]["snapshot"]) == 1

    other = free_plan(dict(opening, same_as=2, purpose=None), key_moment=None)
    producer.told("Drop the payoff.", ("write_plan", other), "The new plan is ready.")
    saved = results_of("write_plan")[-1]
    assert saved.startswith("Saved 1 scene")
    assert "Code changed: No key moment was given, so scene 1, the last filmed scene" in saved
    original.refresh_from_db()
    assert original.key_moment_id == opening_id and original.scenes.count() == 1
    assert "Set up the task" in saved.split("Key moment:")[-1]
    assert _marked_scene(handoffs("produce")[-1]["snapshot"]) == 1


def test_a_copy_follows_its_own_key_moment_and_removing_one_keeps_the_other(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    action = "The pieces click into place as the customer sets down the last one."
    plan = free_plan(
        free_scene(),
        free_scene(purpose="Show their relief."),
        key_moment=2,
        key_moment_action=action,
    )
    write_through_chat(producer, fake_model, product_page_url, plan)
    original = Job.objects.get()
    original_key = original.key_moment_id

    made = api.post(f"/api/sessions/{producer.session_id}/copy/")
    assert made.status_code == 201, made.content
    copied = Job.objects.get(session_id=made.json()["id"])
    copied_key = copied.scenes.get(number=2).pk
    assert copied.key_moment_id == copied_key and copied_key != original_key
    assert copied.key_moment_action == action

    producer.told("Remove the payoff.", ("remove_scene", {"scene": 2}), "I removed that scene.")
    removal = results_of("remove_scene")[-1]
    assert "choose a new key moment" in removal.lower() and "write_plan" in removal
    original.refresh_from_db()
    copied.refresh_from_db()
    assert original.key_moment_id is None and copied.key_moment_id == copied_key
    assert original.key_moment_action == "" and copied.key_moment_action == action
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
