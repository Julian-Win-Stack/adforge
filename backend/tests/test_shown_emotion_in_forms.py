"""The idea and plan forms tell the Producer that shown emotion is where the video model looks
most fake, so an ad shows it as little as its story needs (#1485). Nothing counts or refuses it.
The face choice is named face_in_view; the older word face_shows_feeling still works."""

import re
from typing import Any

import pytest
from rest_framework.test import APIClient

from agents import producer_tips
from agents.plan_card import FACE_KINDS, Shot, face_kind
from agents.plan_tools import FACE_LEFT_OUT
from gateway.fake import turn
from jobs.models import Job, PlanCard

from .conftest import ScriptedProducer, given_to_the_producer, recorded, results_of
from .test_free_scene_plan import free_plan, free_scene
from .test_idea_feeling import _directions
from .test_ideas_card_change import _change, _rewrites
from .test_ideas_card_look import IDEAS, LOOK_CARD
from .test_key_moment_face import ELI, OWNERS_15, PERSON_IDEA
from .test_plan_card import CARD, _answer, _card_shown, _the_card

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

OLD_WORD = "face_shows_feeling"
NEW_WORD = "face_in_view"
ABSOLUTE = re.compile(r"\b(never|always|must|only one|once only)\b", re.IGNORECASE)


def _offered(producer: ScriptedProducer, tool: str) -> dict[str, Any]:
    spec = next(spec for spec in producer.fake_model.turns_taken[-1].tools if spec.name == tool)
    schema: dict[str, Any] = spec.arguments.model_json_schema()
    return schema


def _box(schema: dict[str, Any], model: str | None, box: str) -> dict[str, Any]:
    properties = schema["$defs"][model]["properties"] if model else schema["properties"]
    found: dict[str, Any] = properties[box]
    return found


def _idea_with_people(face: str) -> list[dict[str, Any]]:
    ideas = _directions()
    ideas[0]["who_is_on_screen"] = PERSON_IDEA
    ideas[0]["face_on_screen"] = face
    for idea in ideas:
        idea["longer_adds"] = "You would also see it used again the next day."
    return ideas


def test_the_first_ideas_form_tells_where_shown_emotion_goes_and_why(
    producer: ScriptedProducer, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url)
    form = _offered(producer, "show_plan_card")

    key_moment = _box(form, "OneAgentIdea", "key_moment")["description"]
    assert "video model" in key_moment and "fake" in key_moment
    assert "as little as" in key_moment
    assert "other shots" in key_moment and "product" in key_moment
    assert "owner" in key_moment
    assert not ABSOLUTE.search(key_moment)
    assert not re.search(r"\d", key_moment)

    face = _box(form, "OneAgentIdea", "face_on_screen")
    assert face["enum"] == [NEW_WORD, "people_without_face", "no_one"]
    assert NEW_WORD in face["description"] and OLD_WORD not in face["description"]
    assert OLD_WORD not in str(form)

    seconds = _box(form, "Shot", "seconds")["description"]
    assert "the reaction to it" not in seconds
    assert "slow motion or a held frame" in seconds


def test_the_plan_form_agrees_with_the_ideas_form(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url, card={**CARD, "ideas": _idea_with_people(NEW_WORD)})
    card = _the_card(api, producer.session_id)
    producer.fake_model.respond("produce", turn(says="I'll plan your choice."))
    _answer(api, producer.session_id, card["id"], choices={"plan": 0, "length": OWNERS_15})
    form = _offered(producer, "write_plan")

    action = _box(form, None, "key_moment_action")["description"]
    assert "video model" in action and "as little as" in action
    assert not ABSOLUTE.search(action)
    face = _box(form, None, "key_moment_face")["description"]
    assert NEW_WORD in face and OLD_WORD not in face


def test_a_card_saved_with_the_old_word_still_works_end_to_end(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url, card={**CARD, "ideas": _idea_with_people(NEW_WORD)})
    saved = PlanCard.objects.get()
    saved.card["questions"][0]["choices"][0]["face_on_screen"] = OLD_WORD
    saved.save(update_fields=["card"])

    card = _the_card(api, producer.session_id)
    assert all("face_on_screen" not in idea for idea in card["questions"][0]["choices"])
    producer.fake_model.respond("produce", turn(says="I'll plan your choice."))
    answer = _answer(api, producer.session_id, card["id"], choices={"plan": 0, "length": OWNERS_15})
    assert answer.status_code == 201, answer.content

    job = Job.objects.get()
    assert job.chosen_plan and job.chosen_plan["idea"]["face_on_screen"] == OLD_WORD
    assert face_kind(job.chosen_plan["idea"]) == NEW_WORD
    assert producer_tips._ideas_tips([job.chosen_plan["idea"]]) == ("people",)
    accepted = [part["text"] for part in given_to_the_producer(3) if part.get("by") == "user"][-1]
    assert f"At that moment: {FACE_KINDS[NEW_WORD]}." in accepted

    shot = free_scene(people=["Eli"])
    producer.told(
        "Plan my choice.",
        ("write_plan", free_plan(shot, cast=[ELI], key_moment=1, key_moment_face="Eli")),
        "The plan is ready.",
    )
    [plan] = results_of("write_plan")
    assert plan.startswith("Saved 1 scene") and FACE_LEFT_OUT not in plan
    assert Job.objects.get().key_moment_face == "Eli"


def test_an_ideas_card_sent_with_the_old_word_is_saved_with_the_new_one(
    producer: ScriptedProducer, api: APIClient, product_page_url: str, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card={**CARD, "ideas": _idea_with_people(OLD_WORD)})

    saved = PlanCard.objects.get()
    assert saved.card["questions"][0]["choices"][0]["face_on_screen"] == NEW_WORD
    assert _the_card(api, session_id)["state"] == "open"


def test_a_changed_idea_sent_with_the_old_word_is_saved_with_the_new_one(
    producer: ScriptedProducer, api: APIClient, product_page_url: str, session_id: str
) -> None:
    _card_shown(producer, product_page_url, card=LOOK_CARD)
    old = PlanCard.objects.get()
    rewritten = {**IDEAS[1], "title": "A walker out at night", "face_on_screen": OLD_WORD}
    producer.fake_model.respond("produce", _rewrites((2, rewritten)))

    sent = _change(api, session_id, old.pk, notes={"1": "Make it at night."}, ideas=[0])

    assert sent.status_code == 201, sent.json()
    new = PlanCard.objects.exclude(pk=old.pk).get()
    assert new.card["questions"][0]["choices"][1]["face_on_screen"] == NEW_WORD


def test_an_idea_with_a_hug_and_emotion_in_every_shot_is_saved_as_written(
    producer: ScriptedProducer, api: APIClient, product_page_url: str, session_id: str
) -> None:
    ideas = _idea_with_people(NEW_WORD)
    acted = [
        "Her eyes fill as she opens the box.",
        "She hugs her mother tightly, tears on her cheek.",
        "Her mother beams, a hand to her chest.",
    ]
    ideas[0]["shots"] = [{**ideas[0]["shots"][0], "shows": shows, "seconds": 5} for shows in acted]
    ideas[0]["key_moment"] = acted[1]
    _card_shown(producer, product_page_url, card={**CARD, "ideas": ideas})

    saved = PlanCard.objects.get().card["questions"][0]["choices"][0]
    assert [shot["shows"] for shot in saved["shots"]] == acted
    assert saved["key_moment"] == acted[1]
    # Only the page-read notices of every faked run; nothing about the idea or its acting.
    notices = " ".join(text for _, text in recorded(api, session_id)).casefold()
    assert not any(word in notices for word in ("idea", "shot", "emotion", "hug", "acting"))


def test_shot_seconds_keeps_the_slow_motion_fact_without_asking_for_a_reaction() -> None:
    seconds = Shot.model_json_schema()["properties"]["seconds"]["description"]
    assert "the reaction to it" not in seconds
    assert "slow motion or a held frame" in seconds
