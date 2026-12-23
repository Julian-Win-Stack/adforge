"""A person plan may name whose face shows the feeling at the key moment."""

from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.plan_card import FACE_KINDS, FaceOnScreen, OneAgentIdea, face_kind
from agents.plan_tools import FACE_LEFT_OUT
from agents.scene_agent.draw_starting_picture import KEY_MOMENT_FACE_LINE
from gateway.fake import FakeModel, turn
from jobs.models import Job, PlanCard, ProducedItem

from .conftest import ScriptedProducer, given_to_the_producer, handoffs, results_of
from .test_free_scene_plan import free_plan, free_scene
from .test_idea_feeling import _directions
from .test_one_agent_cast import CAST
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_plan_card import CARD, _answer, _card_shown, _the_card

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

PERSON_IDEA = "A shopper takes out a card and hands it to a cashier."
ELI = CAST[0] | {"name": "Eli"}
# The owner fixes 15 seconds, so these short plans are not held to their own length.
OWNERS_15 = 1


def _face_from(who: str) -> str | None:
    return face_kind({"who_is_on_screen": who})


def _offer_ideas(
    producer: ScriptedProducer, link: str, who: str, *, face: str | None = None, **options: Any
) -> None:
    ideas = _directions()
    ideas[0]["who_is_on_screen"] = who
    ideas[0]["face_on_screen"] = face or _face_from(who)
    for idea in ideas:
        idea["longer_adds"] = "You would also see it used again the next day."
    _card_shown(producer, link, card={**CARD, "ideas": ideas, **options})


def _pick_idea(
    producer: ScriptedProducer,
    api: APIClient,
    link: str,
    who: str,
    *,
    face: str | None = None,
    without_the_box: bool = False,
    **options: Any,
) -> None:
    _offer_ideas(producer, link, who, face=face, **options)
    if without_the_box:
        # A card saved before ideas had the face box.
        saved = PlanCard.objects.get()
        for idea in saved.card["questions"][0]["choices"]:
            del idea["face_on_screen"]
        saved.save(update_fields=["card"])
    card = _the_card(api, producer.session_id)
    producer.fake_model.respond("produce", turn(says="I'll plan your choice."))
    response = _answer(
        api, producer.session_id, card["id"], choices={"plan": 0, "length": OWNERS_15}
    )
    assert response.status_code == 201, response.content


@pytest.mark.parametrize(
    ("face", "text_only", "finding"),
    [
        ("Stranger", False, "is not a cast member"),
        ("Eli", False, "does not list 'Eli' in its people"),
        ("Eli", True, "key-moment scene is text-only"),
    ],
)
def test_only_a_visible_cast_member_can_be_the_face_at_the_key_moment(
    producer: ScriptedProducer,
    api: APIClient,
    product_page_url: str,
    face: str,
    text_only: bool,
    finding: str,
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA)
    opening = free_scene(people=["Eli"])
    closing = free_scene(shows="The product is on the counter.", text_only=text_only)
    producer.told(
        "Plan my choice.",
        ("write_plan", free_plan(opening, closing, cast=[ELI], key_moment=2, key_moment_face=face)),
        "The plan is ready.",
    )

    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 2 scenes")
    assert finding in next(line for line in saved.splitlines() if line.startswith("Code changed:"))
    job = Job.objects.get()
    assert job.key_moment_id == job.scenes.get(number=2).pk
    assert job.key_moment_face == ""


@pytest.mark.parametrize("without_the_box", [False, True])
@pytest.mark.parametrize(
    "who", ["No one; product only.", "no one", "No one.", " NO ONE; close-ups"]
)
def test_a_product_idea_has_no_named_face(
    producer: ScriptedProducer,
    api: APIClient,
    product_page_url: str,
    who: str,
    without_the_box: bool,
) -> None:
    _pick_idea(producer, api, product_page_url, who, without_the_box=without_the_box)
    shot = free_scene(shows="Hands briefly enter to set the product on a counter.")
    producer.told(
        "Plan the idea I picked.",
        ("write_plan", free_plan(shot, key_moment_face="Eli")),
        "The plan is ready.",
    )

    (saved,) = results_of("write_plan")
    assert saved.startswith("Saved 1 scene")
    assert FACE_LEFT_OUT in saved
    assert Job.objects.get().key_moment_face == ""


PEOPLE_WITHOUT_FACE = "A wearer appears only from the shoulders down, holding the product."


def test_an_idea_with_people_but_no_face_is_planned_without_a_face(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(producer, api, product_page_url, PEOPLE_WITHOUT_FACE, face="people_without_face")
    detail = free_scene(shows="Light crosses the product on a table.")
    worn = free_scene(shows="The product is held, framed below the chin.", people=["Eli"])
    producer.told(
        "Plan the idea I picked.",
        ("write_plan", free_plan(detail, worn, cast=[ELI], key_moment=2)),
        "The plan is ready.",
    )

    (saved,) = results_of("write_plan")
    assert saved.startswith("Saved 2 scenes")
    assert FACE_LEFT_OUT not in saved
    job = Job.objects.get()
    assert job.key_moment_id == job.scenes.get(number=2).pk
    assert job.key_moment_face == ""


def test_a_face_given_for_an_idea_without_one_is_left_out_not_refused(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(producer, api, product_page_url, PEOPLE_WITHOUT_FACE, face="people_without_face")
    worn = free_scene(shows="The product is held, framed below the chin.", people=["Eli"])
    producer.told(
        "Plan the idea I picked.",
        ("write_plan", free_plan(worn, cast=[ELI], key_moment_face="Eli")),
        "The plan is ready.",
    )

    (saved,) = results_of("write_plan")
    assert saved.startswith("Saved 1 scene")
    assert FACE_LEFT_OUT in saved
    assert Job.objects.get().key_moment_face == ""


def test_the_face_box_wins_over_words_that_do_not_say_no_one(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(producer, api, product_page_url, "Only the product is seen.", face="no_one")
    producer.told(
        "Plan the idea I picked.",
        ("write_plan", free_plan(free_scene())),
        "The plan is ready.",
    )

    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert Job.objects.get().key_moment_face == ""


def test_an_older_person_idea_can_be_planned_without_a_key_moment_face(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA, without_the_box=True)
    producer.told(
        "Plan the idea I picked.",
        ("write_plan", free_plan(free_scene(people=["Eli"]), cast=[ELI])),
        "I saved the plan.",
    )

    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 1 scene")
    assert Job.objects.get().key_moment_face == ""


@pytest.mark.parametrize("face", list(FACE_KINDS))
def test_the_go_tells_the_producer_the_ideas_face_kind(
    producer: ScriptedProducer, api: APIClient, product_page_url: str, face: FaceOnScreen
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA, face=face)

    accepted = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert FACE_KINDS[face] in accepted
    assert "in write_plan" not in accepted
    description = OneAgentIdea.model_json_schema()["properties"]["face_on_screen"]["description"]
    assert "the plan" not in description


def test_the_owners_screen_does_not_get_the_face_box(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _offer_ideas(producer, product_page_url, PEOPLE_WITHOUT_FACE, face="people_without_face")

    card = _the_card(api, producer.session_id)
    assert all("face_on_screen" not in idea for idea in card["questions"][0]["choices"])
    saved = PlanCard.objects.get().card["questions"][0]["choices"][0]
    assert saved["face_on_screen"] == "people_without_face"


def test_replanning_keeps_a_face_when_the_same_scene_and_person_are_kept(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA)
    opening = free_scene(shows="The product is introduced on a counter.")
    payoff = free_scene(shows="Eli breaks into a smile as they use it.", people=["Eli"])
    producer.told(
        "Plan the idea I picked.",
        ("write_plan", free_plan(opening, payoff, cast=[ELI], key_moment=2, key_moment_face="Eli")),
        "The plan is ready.",
    )
    job = Job.objects.get()
    scene_id = job.key_moment_id
    producer.told(
        "Lead with the payoff.",
        (
            "write_plan",
            free_plan(
                dict(payoff, same_as=2, purpose=None),
                dict(opening, same_as=1, purpose=None),
                cast=[ELI],
                key_moment=None,
                key_moment_face=None,
            ),
        ),
        "The payoff opens the ad now.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")
    job.refresh_from_db()
    assert job.scenes.get(number=1).pk == scene_id == job.key_moment_id
    assert job.key_moment_face == ELI["name"]
    assert job.key_moment_action == _directions()[0]["key_moment"]
    saved = results_of("write_plan")[-1]
    assert "Key moment: scene 1" in saved
    assert job.key_moment_action.rstrip(".") in saved

    producer.told(
        "Use the other scene as the key moment.",
        ("write_plan", free_plan(payoff, opening, cast=[ELI], key_moment=2)),
        (
            "write_plan",
            free_plan(
                dict(payoff, people=[], photo_showing_shot="none"),
                opening,
                cast=[ELI],
                key_moment_face="Eli",
            ),
        ),
        "I changed the key moment.",
    )
    moved, removed = results_of("write_plan")[-2:]
    assert moved.startswith("Saved 2 scenes")
    assert removed.startswith("Saved 2 scenes") and "does not list 'Eli'" in removed
    job.refresh_from_db()
    assert job.key_moment_id == job.scenes.get(number=1).pk and job.key_moment_face == ""


@pytest.mark.parametrize(
    "words", ["Please keep Eli’s face hidden.", "I don’t want any faces.", "No people."]
)
def test_an_explicit_owner_request_can_keep_faces_or_people_out(
    producer: ScriptedProducer, api: APIClient, product_page_url: str, words: str
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA)
    producer.told(
        words,
        ("write_plan", free_plan(free_scene())),
        "The plan is ready.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert Job.objects.get().key_moment_face == ""


def test_the_action_and_face_reach_only_the_key_moments_starting_picture(
    producer: ScriptedProducer,
    api: APIClient,
    product_page_url: str,
    settings: Settings,
    fake_model: FakeModel,
) -> None:
    settings.QUALITY_CHECKS = False
    _pick_idea(producer, api, product_page_url, PERSON_IDEA)
    launch = free_scene(shows="The product waits on the counter.")
    payoff = free_scene(shows="Eli smiles as their hands reach for the product.", people=["Eli"])
    action = "Eli presses the lid down until it clicks in place."
    producer.told(
        "Plan my choice.",
        (
            "write_plan",
            free_plan(
                launch,
                payoff,
                cast=[ELI],
                key_moment=2,
                key_moment_action=action,
                key_moment_face="Eli",
            ),
        ),
        ("create_person", {"name": "Eli"}),
        "The cast portrait is ready.",
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    producer.told(
        "Make the starting pictures.",
        [draw(1, description=launch["shows"]), draw(2, description=payoff["shows"])],
    )
    producer.steps.run_held()
    first, key = handoffs("draw_scene_picture")
    face_line = KEY_MOMENT_FACE_LINE.format(person="Eli")
    assert action not in first["prompt"] and face_line not in first["prompt"]
    lines = key["prompt"].splitlines()
    action_line = next(line for line in lines if action in line)
    assert lines.index(payoff["shows"]) < lines.index(action_line) < lines.index(face_line)

    producer.told("Film the payoff.", film(2, description="Eli smiles and lifts the product."))
    producer.steps.run_held()
    clip = Job.objects.get().scenes.get(number=2).produced.get(kind=ProducedItem.Kind.CLIP)
    assert face_line not in (clip.sent or {})["prompt"]


def test_a_custom_idea_typed_in_chat_can_still_be_planned_without_a_face(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    _offer_ideas(producer, product_page_url, PERSON_IDEA)
    own_idea = {
        **{
            key: value
            for key, value in _directions()[0].items()
            if key not in {"who_is_on_screen", "feeling", "shots"}
        },
        "seconds": 15,
    }
    producer.told(
        "My idea is a shopkeeper's hands wrapping a gift.",
        ("take_owners_idea", {"idea": own_idea, "idea_number": None, "option_named": ""}),
        (
            "write_plan",
            free_plan(
                free_scene(seconds=7),
                free_scene(seconds=7, shows="The product is on the counter."),
            ),
        ),
        "I planned your idea.",
    )

    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")
    job = Job.objects.get()
    assert (job.chosen_plan or {}).get(
        "owner_idea"
    ) == "My idea is a shopkeeper's hands wrapping a gift."
    assert job.key_moment_face == ""


def test_each_ad_follows_its_own_idea_when_the_owner_picks_several(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _offer_ideas(producer, product_page_url, PERSON_IDEA)
    card = _the_card(api, producer.session_id)
    producer.fake_model.respond("produce", turn())
    response = _answer(
        api, producer.session_id, card["id"], ideas=[0, 1], choices={"length": OWNERS_15}
    )
    assert response.status_code == 201, response.content
    producer.told(
        "Plan both choices.",
        (
            "write_plan",
            free_plan(free_scene(people=["Eli"]), ad=1, cast=[ELI], key_moment_face="Eli"),
        ),
        ("write_plan", free_plan(free_scene(), ad=2)),
        "Both ideas are ready.",
    )

    person, product = results_of("write_plan")
    assert person.startswith("Saved 1 scene")
    assert product.startswith("Saved 1 scene")
    assert Job.objects.get(number=1).key_moment_face == "Eli"
    assert Job.objects.get(number=2).key_moment_face == ""
