"""An approved person idea names whose face shows the feeling at the key moment."""

from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.plan_card import FACE_KINDS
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


def _face_from(who: str) -> str:
    return "no_one" if who.strip().casefold().startswith("no one") else "face_shows_feeling"


def _offer_ideas(
    producer: ScriptedProducer, link: str, who: str, *, face: str | None = None, **options: Any
) -> None:
    ideas = _directions()
    ideas[0]["who_is_on_screen"] = who
    ideas[0]["face_on_screen"] = face or _face_from(who)
    for idea in ideas:
        idea["length_reason"] = "One moment is enough to tell the story."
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


def test_a_person_idea_with_no_cast_says_how_to_fix_the_plan(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA)
    producer.told(
        "Plan the idea I picked.",
        ("write_plan", free_plan(free_scene())),
        "This plan needs a cast member.",
    )

    (refusal,) = results_of("write_plan")
    assert refusal.startswith("Refused:")
    assert "cast" in refusal and "face" in refusal and "key moment" in refusal
    assert "new Ideas card" in refusal and "face_on_screen" in refusal
    assert not Job.objects.get().scenes.exists()


def test_only_a_visible_cast_member_can_be_the_face_at_the_key_moment(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA)
    text = "Show the closing scene as text only."
    opening = free_scene(people=["Eli"])
    closing = free_scene(shows="The product is on the counter.")
    producer.told(
        text,
        ("write_plan", free_plan(opening, closing, cast=[ELI], key_moment_face="Stranger")),
        (
            "write_plan",
            free_plan(opening, closing, cast=[ELI], key_moment=2, key_moment_face="Eli"),
        ),
        (
            "write_plan",
            free_plan(
                opening,
                free_scene(text_only=True, owner_text_only_quote=text),
                cast=[ELI],
                key_moment=2,
                key_moment_face="Eli",
            ),
        ),
        ("write_plan", free_plan(opening, closing, cast=[ELI], key_moment_face="Eli")),
        "The plan is ready.",
    )

    unknown, outside, words_only, saved = results_of("write_plan")
    assert unknown.startswith("Refused:") and "not a cast member" in unknown
    assert outside.startswith("Refused:") and "does not list 'Eli'" in outside
    assert words_only.startswith("Refused:") and "key-moment scene is text-only" in words_only
    assert saved.startswith("Saved 2 scenes")
    job = Job.objects.get()
    assert job.key_moment_id == job.scenes.get(number=1).pk
    assert job.key_moment_face == "Eli"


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


def test_an_older_person_idea_without_the_box_still_needs_a_face(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA, without_the_box=True)
    producer.told(
        "Plan the idea I picked.",
        ("write_plan", free_plan(free_scene(people=["Eli"]), cast=[ELI])),
        "A face is needed.",
    )

    (refused,) = results_of("write_plan")
    assert refused.startswith("Refused:") and "whose face" in refused
    assert not Job.objects.get().scenes.exists()


@pytest.mark.parametrize(
    ("face", "told"),
    [
        ("face_shows_feeling", "name the key-moment face"),
        ("people_without_face", "leave the key-moment face empty"),
        ("no_one", "leave the key-moment face empty"),
    ],
)
def test_the_go_tells_the_producer_the_ideas_face_kind_and_what_the_plan_needs(
    producer: ScriptedProducer, api: APIClient, product_page_url: str, face: str, told: str
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA, face=face)

    accepted = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert FACE_KINDS[face] in accepted
    assert told in accepted.casefold()


def test_the_owners_screen_does_not_get_the_face_box(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _offer_ideas(producer, product_page_url, PEOPLE_WITHOUT_FACE, face="people_without_face")

    card = _the_card(api, producer.session_id)
    assert all("face_on_screen" not in idea for idea in card["questions"][0]["choices"])
    saved = PlanCard.objects.get().card["questions"][0]["choices"][0]
    assert saved["face_on_screen"] == "people_without_face"


def test_only_a_complete_hands_only_request_the_owner_typed_can_waive_the_face(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(
        producer,
        api,
        product_page_url,
        PERSON_IDEA,
        questions=[
            {
                "asks": "Which view?",
                "choices": ["A close view.", "A wide view."],
                "pick": 1,
                "product_options": None,
            },
            {
                "asks": "Use",
                "choices": ["hands only.", "a face."],
                "pick": 1,
                "product_options": None,
            },
        ],
    )
    words = "Use hands only."
    without_face = free_plan(free_scene(), owner_no_face_quote=words)
    producer.told("Plan the choice.", ("write_plan", without_face), "I need your request.")
    producer.told(
        "Do not make this scene hands only.",
        ("write_plan", {**without_face, "owner_no_face_quote": "Make this scene hands only."}),
        (
            "write_plan",
            {**without_face, "owner_no_face_quote": "Do not make this scene hands only."},
        ),
        "A face is still needed.",
    )
    producer.told(words, ("write_plan", without_face), "I'll use hands only.")

    synthetic, cropped, negated, saved = results_of("write_plan")
    assert all(refused.startswith("Refused:") for refused in (synthetic, cropped, negated))
    assert saved.startswith("Saved 1 scene")
    assert Job.objects.get().key_moment_face == ""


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
    assert job.key_moment_face == "Eli"
    assert "1 [key moment, face: Eli]" in handoffs("produce")[-1]["snapshot"]

    producer.told(
        "Use the other scene as the key moment.",
        ("write_plan", free_plan(payoff, opening, cast=[ELI], key_moment=2)),
        (
            "write_plan",
            free_plan(dict(payoff, people=[]), opening, cast=[ELI], key_moment_face="Eli"),
        ),
        "Changing the key moment needs a face.",
    )
    moved, removed = results_of("write_plan")[-2:]
    assert moved.startswith("Refused:") and "whose face" in moved
    assert removed.startswith("Refused:") and "does not list 'Eli'" in removed
    job.refresh_from_db()
    assert job.key_moment_id == scene_id and job.key_moment_face == "Eli"


@pytest.mark.parametrize(
    "words", ["Please keep Eli’s face hidden.", "I don’t want any faces.", "No people."]
)
def test_an_explicit_owner_request_can_keep_faces_or_people_out(
    producer: ScriptedProducer, api: APIClient, product_page_url: str, words: str
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA)
    producer.told(
        words,
        ("write_plan", free_plan(free_scene(), owner_no_face_quote=words)),
        "The plan is ready.",
    )
    assert results_of("write_plan")[-1].startswith("Saved 1 scene")
    assert Job.objects.get().key_moment_face == ""


def test_an_opening_shot_request_cannot_waive_the_faces_in_a_different_key_moment(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA)
    words = "No faces in the opening shot."
    opening = free_scene(shows="A hand sets the product on the counter.")
    payoff = free_scene(shows="A pair of hands takes the product off the counter.")
    plan = free_plan(opening, payoff, owner_no_face_quote=words)
    producer.told(
        words,
        ("write_plan", {**plan, "key_moment": 2}),
        ("write_plan", plan),
        "The opening is hands only.",
    )
    wrong, right = results_of("write_plan")
    assert wrong.startswith("Refused:")
    assert right.startswith("Saved 2 scenes")

    producer.told(
        "Close on the new key moment.",
        ("write_plan", {**plan, "key_moment": 2}),
        (
            "write_plan",
            free_plan(
                dict(payoff, same_as=2, purpose=None),
                dict(opening, same_as=1, purpose=None),
                key_moment=2,
                owner_no_face_quote=words,
            ),
        ),
        "The original opening is now the last shot.",
    )
    wrong, right = results_of("write_plan")[-2:]
    assert wrong.startswith("Refused:")
    assert right.startswith("Saved 2 scenes")


def test_only_an_owner_request_for_this_ad_can_waive_its_face(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _offer_ideas(producer, product_page_url, PERSON_IDEA)
    card = _the_card(api, producer.session_id)
    producer.fake_model.respond("produce", turn())
    response = _answer(
        api, producer.session_id, card["id"], ideas=[0, 1], choices={"length": OWNERS_15}
    )
    assert response.status_code == 201, response.content

    for words, quote in (
        ("For the other ad, use hands only.", "For the other ad, use hands only."),
        ("For the other ad. Use hands only.", "Use hands only."),
        ("No faces in ad 2.", "No faces in ad 2."),
        ("For ad 1, use hands only.", "For ad 1, use hands only."),
    ):
        producer.told(
            words,
            ("write_plan", free_plan(free_scene(), ad=1, owner_no_face_quote=quote)),
            "I considered that instruction for ad 1.",
        )
    other, split, numbered, current = results_of("write_plan")
    assert all(result.startswith("Refused:") for result in (other, split, numbered))
    assert current.startswith("Saved 1 scene")


def test_the_face_direction_reaches_only_the_key_moments_starting_picture(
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
    producer.told(
        "Plan my choice.",
        ("write_plan", free_plan(launch, payoff, cast=[ELI], key_moment=2, key_moment_face="Eli")),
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
    assert face_line not in first["prompt"]
    lines = key["prompt"].splitlines()
    assert lines.index(face_line) > lines.index(payoff["shows"])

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
        ("write_plan", free_plan(free_scene(), ad=1)),
        ("write_plan", free_plan(free_scene(), ad=2)),
        "The product idea is ready.",
    )

    person, product = results_of("write_plan")
    assert person.startswith("Refused:") and "named cast member" in person
    assert product.startswith("Saved 1 scene")
