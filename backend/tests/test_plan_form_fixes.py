"""The Producer accepts fixable plan arguments and explains the saved result."""

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from jobs import pace, plan_form
from jobs.models import Job, Scene

from .conftest import ScriptedProducer, facts_ok, results_of
from .test_free_scene_plan import free_plan, free_scene
from .test_key_moment_face import ELI, PERSON_IDEA, _pick_idea
from .test_plan_card import _answer, _card_shown, _the_card
from .test_producer_checks import failing
from .test_write_plan import write_through_chat

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_a_person_plan_fills_blank_idea_and_purpose_and_picks_the_last_filmed_scene(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _pick_idea(producer, api, product_page_url, PERSON_IDEA)
    opening = free_scene(people=["Eli"], purpose=None, product_motion=None)
    closing = free_scene(shows="The product is on the counter.")
    text = free_scene(text_only=True, seconds=2)
    producer.told(
        "Plan the idea I picked.",
        (
            "write_plan",
            free_plan(
                opening, closing, text, idea=" ", key_moment=None, cast=[ELI | {"age": "28"}]
            ),
        ),
        "The plan is ready.",
    )

    [saved] = results_of("write_plan")
    assert saved.startswith("Saved 3 scenes")
    [changed] = [line for line in saved.splitlines() if line.startswith("Code changed:")]
    assert "taken from the chosen idea" in changed
    assert "Scene 1 had no purpose" in changed
    assert '"Eli" is late twenties, from the age 28.' in changed
    assert "scene 2, the last filmed scene" in changed
    job = Job.objects.get()
    assert job.chosen_plan is not None
    idea = job.chosen_plan["idea"]
    assert job.idea == f"{idea['title']}: {idea['built_on']}"
    assert job.scenes.get(number=1).purpose == opening["shows"]
    assert job.key_moment_id == job.scenes.get(number=2).id
    assert job.key_moment_face == ""


def test_the_ads_own_length_is_saved_outside_the_usual_band(
    producer: ScriptedProducer, api: APIClient, product_page_url: str
) -> None:
    _card_shown(producer, product_page_url)
    card = _the_card(api, producer.session_id)
    first = free_scene(seconds=15)
    second = free_scene(seconds=14, shows="A hand sets down the mug.")
    producer.fake_model.respond(
        "produce",
        turn(calls=[("write_plan", free_plan(first, second, ad="1", key_moment="2"))]),
        turn(says="The plan is ready."),
    )
    assert _answer(api, producer.session_id, card["id"], use_picks=True).status_code == 201

    [saved] = results_of("write_plan")
    assert "The ad runs 32 seconds" in saved
    assert "32 seconds, over 30" in saved.split("These findings are advice")[1]
    job = Job.objects.get()
    assert job.target_seconds == 32
    assert job.key_moment_id == job.scenes.get(number=2).id

    producer.told(
        "Make both actions quicker.",
        ("edit_scene", {"scene": 1, "scene_plan": first | {"seconds": 5}}),
        ("edit_scene", {"scene": 2, "scene_plan": second | {"seconds": 5}}),
        "I shortened the shots.",
    )
    changed = results_of("edit_scene")[-1]
    assert changed.startswith("Changed the plan:")
    assert "under 15" in changed.split("These findings are advice")[1]
    job.refresh_from_db()
    assert job.target_seconds == 12

    impossible = free_scene(text_only=True, seconds=32_767)
    producer.told(
        "Check this much longer text scene.",
        ("edit_scene", {"scene": 2, "scene_plan": impossible}),
        ("write_plan", free_plan(impossible)),
        "That duration cannot be saved.",
    )
    for tool in ("edit_scene", "write_plan"):
        refused = results_of(tool)[-1]
        assert refused.startswith("Refused:") and "32,767 seconds" in refused
    job.refresh_from_db()
    assert job.target_seconds == 12
    assert list(job.scenes.order_by("number").values_list("seconds", flat=True)) == [5, 5]


def test_add_clamps_and_fills_a_new_text_cut_while_edit_keeps_the_existing_purpose(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    shot = free_scene()
    text = free_scene(text_only=True, seconds=2, purpose=" ")
    write_through_chat(producer, fake_model, product_page_url, free_plan(shot))
    producer.told(
        "Update the plan.",
        ("add_scene", {"at": 99, "scene_plan": text}),
        ("edit_scene", {"scene": 1, "scene_plan": shot | {"purpose": None, "seconds": 4}}),
        ("edit_scene", {"scene": 1}),
        "I updated the plan.",
    )

    [added] = results_of("add_scene")
    assert "Code changed: scene number 99 is outside the plan, so it is 2." in added
    assert "Scene 2 had no purpose" in added
    assert results_of("edit_scene")[-1] == "No scene_plan or overlay was given, so nothing changed."
    first, second = Job.objects.get().scenes.order_by("number")
    assert (first.seconds, first.purpose) == (4, shot["purpose"])
    assert (second.kind, second.purpose) == (Scene.Kind.TEXT, text["shows"])


@pytest.mark.parametrize("matches_page", [True, False])
def test_words_page_check_without_one_checks_the_script_without_saving_the_review(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, matches_page: bool
) -> None:
    shot = free_scene(line="This mug is safe in every oven.")
    write_through_chat(producer, fake_model, product_page_url, free_plan(shot))
    job = Job.objects.get()
    scene_values = job.scenes.values("line", "fact_checked", "fact_check_input", "fact_problems")
    original = scene_values.get()
    problem = "The page gives no oven temperature."
    fake_model.respond("fact_check", facts_ok(1) if matches_page else failing(1, problem))
    producer.told("What do the checks say?", ("run_planning_checks", {"words_page": True}), "Done.")

    [answer] = results_of("run_planning_checks")
    assert answer.startswith("This ad has no words page yet, so the script was checked.")
    assert "Planned length with the end card" in answer
    assert (problem in answer) is not matches_page
    job.refresh_from_db()
    assert job.status == Job.Status.PLANNED and job.words_page is None
    assert scene_values.get() == original


def test_the_producer_receives_the_speech_budget_and_no_plan_quote_boxes(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, free_plan(free_scene()))
    tools = {tool.name: tool for model_turn in fake_model.turns_taken for tool in model_turn.tools}
    for tool, scene in (
        ("write_plan", "OneAgentReplannedScene"),
        ("edit_scene", "FreeScenePlan"),
        ("add_scene", "NewFreeScenePlan"),
    ):
        schema = tools[tool].arguments.model_json_schema()
        assert "owner_no_face_quote" not in schema["properties"]
        fields = schema["$defs"][scene]["properties"]
        assert not {"owner_text_only_quote", "owner_shot_quote"} & fields.keys()
        description = fields["line"]["description"]
        assert "Speech is planned at 2.8 words a second" in description
        assert "about 14 words in a 5-second scene" in description


def test_the_pace_sentence_uses_the_current_constants(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pace, "FIXED_WORDS_PER_SECOND", 3.0)
    assert "Speech is planned at 3 words a second" in plan_form.speech_budget()
    assert "about 15 words in a 5-second scene" in plan_form.speech_budget()
