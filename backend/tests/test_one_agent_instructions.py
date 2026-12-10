import json
from pathlib import Path

import pytest
from django.conf import settings
from rest_framework.test import APIClient

from agents import playbooks
from agents.current_limits import current_limits
from agents.first_reply import INSTRUCTIONS as FIRST_REPLY_INSTRUCTIONS
from agents.first_reply import QUESTION_RULES
from agents.hard_limits import hard_limits
from agents.models import ToolCall
from agents.one_agent_scenes import WEARER_PICK_GUIDANCE
from gateway.fake import FakeModel, meanwhile, turn
from jobs import product_card
from jobs.models import Job, PlanCard, ReferenceAdBreakdown

from .conftest import READABLE, HeldSteps, handoffs, paid_for, results_of, scripted_turns
from .test_compare_product_pages import product_links  # noqa: F401 (a fixture)
from .test_free_scene_plan import free_plan, free_scene
from .test_idea_feeling import _directions
from .test_one_agent_scene_pictures import draw
from .test_owner_video_purpose import send_video
from .test_plan_card import CARD
from .test_product_card import MUG_CARD, _written
from .test_reference_ads import LABEL, answer, two_shots  # noqa: F401 (a fixture)

pytestmark = pytest.mark.django_db(transaction=True)


def test_the_one_agents_chat_turn_has_short_system_instructions(
    api: APIClient, fake_model: FakeModel, session_id: str
) -> None:
    fake_model.respond("produce", turn(says="Send the product page when you're ready."))
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": "I'd like an ad."})
    assert response.status_code == 201, response.json()

    (request,) = fake_model.turns_taken
    limits = f"\n{hard_limits()}\n{current_limits()}"
    assert request.instructions.endswith(limits)
    assert len(request.instructions.removesuffix(limits).split()) <= 700
    references = next(tool for tool in request.tools if tool.name == "set_references")
    assert "pass_note" not in references.description


def test_the_producer_is_told_from_its_first_turn_that_a_clasp_is_filmed_just_fastened(
    api: APIClient, fake_model: FakeModel, session_id: str
) -> None:
    fake_model.respond("produce", turn(says="Send the product page when you're ready."))
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": "I'd like an ad."})
    assert response.status_code == 201, response.json()

    (request,) = fake_model.turns_taken
    [limit] = [
        line
        for line in request.instructions.splitlines()
        if line.startswith("- **Hard limit:**") and "clasp" in line
    ]
    assert "fastened" in limit
    assert "just after" in limit


def test_the_producer_is_told_to_keep_printed_words_and_change_the_shot(
    api: APIClient, fake_model: FakeModel, session_id: str
) -> None:
    fake_model.respond("produce", turn(says="Send the product page when you're ready."))
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": "I'd like an ad."})
    assert response.status_code == 201, response.json()

    (request,) = fake_model.turns_taken
    told = " ".join(request.instructions.split()).casefold()
    assert "cannot spell or write reliably readable words" not in told
    assert "cannot make tiny print or label letters reliably readable" not in told
    assert "writes no words by itself" in told
    assert "product stays still and the last frame is pinned" in told
    assert "never changed to suit the video model" in told
    assert "change the shot instead" in told
    assert "tell the shop owner before filming" in told
    words_page = next(tool for tool in request.tools if tool.name == "write_words_page")
    guidance = " ".join(words_page.description.split()).casefold()
    assert "readable label letters" not in guidance
    assert "on-screen words the owner requests" not in guidance
    assert "the lines you planned" in guidance
    assert "never stands in for words printed on the product" in guidance


def test_every_call_tells_each_instruction_where_the_producer_uses_it(
    api: APIClient, fake_model: FakeModel, session_id: str
) -> None:
    fake_model.respond("produce", turn())
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": "I'd like an ad."})
    assert response.status_code == 201, response.json()

    (request,) = fake_model.turns_taken
    specs = {spec.name: spec for spec in request.tools}
    # A tool's own description, followed by the guidance appended to it for the Producer.
    guidance = {name: spec.description.partition("\n\n")[2] for name, spec in specs.items()}
    schemas = {name: spec.arguments.model_json_schema() for name, spec in specs.items()}
    descriptions = {name: " ".join(spec.description.split()) for name, spec in specs.items()}
    prompt = "\n".join(
        (" ".join(request.instructions.split()), *descriptions.values(), json.dumps(schemas))
    )

    def field(tool: str, name: str) -> str:
        description = schemas[tool]["properties"][name]["description"]
        assert isinstance(description, str)
        return description

    assert (
        request.instructions.count("Every product fact comes from the page or the shop owner.") == 1
    )
    assert "Only a claim the owner never stated" not in request.instructions
    assert "give the ad number in every call" not in request.instructions
    assert "give the ad and scene numbers in every call" not in request.instructions.lower()
    assert "The ad's number in this chat." in field("keep_try", "ad")
    assert "The number of the scene." in field("keep_try", "scene")
    assert "tool calls per owner message" not in request.instructions
    assert f"at most {settings.WATCH_VIDEO_MOST_SECONDS} seconds long." in field(
        "break_down_reference_ad", "video"
    )

    card = guidance["show_plan_card"]
    questions = QUESTION_RULES.splitlines()
    assert questions[1] in card and questions[2] in card
    assert questions[0] not in card and questions[3] not in card
    assert QUESTION_RULES in FIRST_REPLY_INSTRUCTIONS
    assert (
        "Carry forward any still-open questions and picks from your first reply as written." in card
    )
    assert "except an option no photo shows" not in card
    question = schemas["show_plan_card"]["$defs"]["Question"]
    assert "the shop owner's messages do not answer" in question["description"]
    assert "Your pick:" in question["properties"]["pick"]["description"]
    assert (
        "Offer and pick only options the photos show"
        in (question["properties"]["product_options"]["description"])
    )
    assert "Use its exact name from the page" in field("show_plan_card", "option_named")

    assert "A comparison requested later" not in guidance["compare_product_pages"]
    assert (
        descriptions["compare_product_pages"].count(
            "A comparison never replaces the product already read for the ad."
        )
        == 1
    )
    assert "Recorded answers stand." not in guidance["take_owners_idea"]
    assert "Answers already submitted on the card stand." in field(
        "take_owners_idea", "question_answers"
    )
    assert "The answer gives the resulting timeline" not in guidance["set_cut_windows"]
    assert (
        descriptions["set_cut_windows"].count(
            "Choose parts of already filmed clips, then give the ad's timeline."
        )
        == 1
    )
    assert "Joining again shows a words-page change" not in guidance["write_words_page"]
    assert "If an edit the owner requested cannot be made" not in guidance["write_words_page"]
    assert (
        "Save the words and graphics as HTML with inline CSS over the ad."
        in (descriptions["write_words_page"])
    )
    assert descriptions["write_words_page"].count("without filming anything.") == 1
    assert "Ask again only if the work cannot continue at all." in request.instructions
    assert "Report remaining problems with the finished videos." in request.instructions

    plan = guidance["write_plan"]
    assert "Put spoken lines in the plan and visible words on the words page." not in plan
    assert "If something still cannot be made" not in plan
    assert "give same_as and leave its other boxes empty" not in plan
    assert (
        "When several ideas were approved on the card or in chat, give each ad a different "
        "opening shot. Reuse saved pictures or scenes when they serve the idea."
    ) in plan
    scenes = schemas["write_plan"]["$defs"]["OneAgentReplannedScene"]["properties"]
    assert "The words to say, or null for no speech." in scenes["line"]["description"]
    assert "leave the scene's other boxes empty" in scenes["same_as"]["description"]

    assert "When the owner names a clip to keep" not in guidance["keep_try"]
    assert (
        descriptions["keep_try"].count(
            "Keep a clip the shop owner names on the scene card, even if it failed a check."
        )
        == 1
    )
    assert "Use the corrected part in every shot" not in guidance["correct_owner_part"]
    assert (
        "every scene showing it without a clip yet takes the change"
        in (descriptions["correct_owner_part"])
    )
    assert "If a clip is already being filmed" not in guidance["file_scene_change"]
    assert "Draw or film for the filed change only if" not in guidance["file_scene_change"]
    assert (
        guidance["drop_ad"]
        == "Name only the ads they named. After the drop, carry on with the ads left."
    )
    assert "To take one scene out, use remove_scene." in descriptions["drop_ad"]
    assert "The shop owner's exact words" in field("drop_ad", "owner_words")
    assert "Then call again the tools still needed" in descriptions["resume"]
    assert "The shop owner's exact words" in field("resume", "owner_words")
    assert "The owner video's chat number when your pick follows its breakdown." in field(
        "show_plan_card", "reference_video"
    )
    idea = schemas["show_plan_card"]["$defs"]["OneAgentIdea"]["properties"]
    assert (
        "Empty when there is no difference or no reference ad"
        in idea["different_from_video"]["description"]
    )
    assert "A slower playback speed isn't available." in guidance["film"]
    assert WEARER_PICK_GUIDANCE in descriptions["draw_scene_picture"]

    # Scene numbers and the Idea schema recur in the tools that use them. Option guidance
    # applies to both card option boxes. These lines each have one place in the prompt.
    for retained in (
        "Every product fact comes from the page or the shop owner.",
        "A comparison never replaces the product already read for the ad.",
        "Answers already submitted on the card stand.",
        "Choose parts of already filmed clips, then give the ad's timeline.",
        "Replaces this ad's page without filming anything.",
        "To keep it, leave the scene's other boxes empty",
        "Keep a clip the shop owner names on the scene card, even if it failed a check.",
        "every scene showing it without a clip yet takes the change",
        "Name only the ads they named.",
        "Then call again the tools still needed",
        "The owner video's chat number when your pick follows its breakdown.",
        "A slower playback speed isn't available.",
    ):
        assert prompt.count(retained) == 1, retained

    lower_prompt = prompt.casefold()
    for duplicate in (
        "give the ad number in every call about an ad",
        "give the ad and scene numbers in every call about a scene",
        "A comparison requested later can answer a question",
        "except an option no photo shows",
        "Recorded answers stand.",
        "The answer gives the resulting timeline",
        "Joining again shows a words-page change",
        "If an edit the owner requested cannot be made",
        "Put spoken lines in the plan and visible words on the words page.",
        "If something still cannot be made",
        "give same_as and leave its other boxes empty",
        "When the owner names a clip to keep",
        "Use the corrected part in every shot",
        "If a clip is already being filmed",
        "Draw or film for the filed change only if",
        "Use this when the owner asks to stop, cancel, ignore, skip",
    ):
        assert duplicate.casefold() not in lower_prompt, duplicate


@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_shows_ideas_before_it_makes_the_ad(
    api: APIClient, fake_model: FakeModel, session_id: str, product_page_url: str
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("read_page", {"link": product_page_url, "target_seconds": None}),
            turn(
                calls=[
                    (
                        "show_plan_card",
                        {**CARD, "ideas": _directions(), "why": "Present the ideas together."},
                    )
                ]
            ),
        ),
    )
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": product_page_url})
    assert response.status_code == 201, response.json()

    assert PlanCard.objects.get(session_id=session_id).answer is None
    assert not Job.objects.get(session_id=session_id).scenes.exists()

    fake_model.respond(
        "produce", turn(calls=[draw()]), turn(says="The Ideas card can wait for your choice.")
    )
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": "Can I choose tomorrow?"})
    assert response.status_code == 201, response.json()

    (early_draw,) = results_of("draw_scene_picture")
    assert early_draw.startswith("Refused:")
    assert PlanCard.objects.get(session_id=session_id).answer is None
    assert not {"draw_person", "draw_scene_picture", "make_music", "make_broll_clip"} & set(
        paid_for()
    )


@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_saves_the_owners_product_correction_before_checking_work(
    api: APIClient, fake_model: FakeModel, session_id: str, product_page_url: str
) -> None:
    endpoint = f"/api/sessions/{session_id}/messages/"
    fake_model.respond("check_page", READABLE)
    fake_model.respond(product_card.PURPOSE, MUG_CARD)
    fake_model.respond(
        "produce",
        *scripted_turns(("read_page", {"link": product_page_url, "target_seconds": None})),
    )
    response = api.post(endpoint, {"text": product_page_url})
    assert response.status_code == 201, response.json()
    job = _written()

    corrected_size = "380 ml, 12 cm tall"
    correction = f"The mug is {corrected_size}."
    fake_model.respond(
        "produce",
        *scripted_turns(
            (
                "correct_product_card",
                {"line": "real_size", "value": corrected_size, "owner_quote": correction},
            )
        ),
    )
    response = api.post(endpoint, {"text": correction})
    assert response.status_code == 201, response.json()
    job.refresh_from_db()
    assert product_card.card_of(job).size_words == corrected_size

    fake_model.respond(
        "produce",
        *scripted_turns(
            ("write_plan", free_plan(free_scene(line=f"This mug holds {corrected_size}."))),
            ("run_planning_checks", {}),
        ),
    )
    response = api.post(endpoint, {"text": "Go ahead and make the ad."})
    assert response.status_code == 201, response.json()
    assert corrected_size in job.scenes.get().line
    assert corrected_size in str(handoffs("produce")[-1])


@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_starts_no_new_picture_after_the_owner_pauses(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    product_page_url: str,
    steps: HeldSteps,
) -> None:
    endpoint = f"/api/sessions/{session_id}/messages/"
    first = free_scene(line="Take it with you in the morning.")
    second = free_scene(line="Set it down by the window.")
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        *scripted_turns(
            ("read_page", {"link": product_page_url, "target_seconds": None}),
            ("write_plan", free_plan(first, second)),
            ("run_planning_checks", {}),
        ),
    )
    response = api.post(endpoint, {"text": f"Go ahead and make the ad for {product_page_url}."})
    assert response.status_code == 201, response.json()

    def pause() -> None:
        response = api.post(f"/api/sessions/{session_id}/pause/", {})
        assert response.status_code == 200, response.json()

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("produce", turn(calls=[draw()]), meanwhile(pause, turn(calls=[draw(2)])))
    response = api.post(endpoint, {"text": "Draw the scenes."})
    assert response.status_code == 201, response.json()

    # The turn in flight at the pause is cut: its draw never becomes a call.
    [queued] = results_of("draw_scene_picture")
    assert "started" in queued.casefold()
    assert len(steps.held) == 1
    steps.run_held()
    assert not handoffs("draw_scene_picture")


@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_replies_with_its_pick_when_it_starts_reading_the_chosen_page(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    product_links: list[str],  # noqa: F811
) -> None:
    first, _, second = product_links
    pick = "I picked the first mug because the page shows its size clearly."
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("compare_product_pages", {"links": [first, second]})]),
        turn(says=pick, calls=[("read_page", {"link": first, "target_seconds": None})]),
        turn(
            calls=[
                (
                    "show_plan_card",
                    {**CARD, "ideas": _directions(), "why": "Present the ideas together."},
                )
            ]
        ),
    )
    response = api.post(
        f"/api/sessions/{session_id}/messages/",
        {"text": f"Pick a product and make some ideas.\n{first}\n{second}"},
    )
    assert response.status_code == 201, response.json()

    (comparison,) = results_of("compare_product_pages")
    assert first in comparison and second in comparison
    assert Job.objects.get(session_id=session_id).product.product_url == first
    assert PlanCard.objects.filter(session_id=session_id).exists()
    shown = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert any(message["role"] == "agent" and message["text"] == pick for message in shown)

    fake_model.respond(
        "produce",
        *scripted_turns(
            ("compare_product_pages", {"links": [first, second]}),
            "The options differ, and these ideas still use the first mug.",
        ),
    )
    response = api.post(
        f"/api/sessions/{session_id}/messages/",
        {"text": f"How does the first compare with {second}?"},
    )
    assert response.status_code == 201, response.json()
    _, late_comparison = results_of("compare_product_pages")
    assert second in late_comparison and "read_page" not in late_comparison
    assert "Use the comparison to answer their question." in late_comparison
    assert "Keep this chat's ads on the product" not in late_comparison
    assert Job.objects.get(session_id=session_id).product.product_url == first


@pytest.mark.real_ffmpeg
@pytest.mark.usefixtures("producer_starts_page_read")
def test_the_one_agent_uses_an_attached_reference_to_shape_the_ideas_card(
    api: APIClient,
    fake_model: FakeModel,
    session_id: str,
    product_page_url: str,
    two_shots: Path,  # noqa: F811
) -> None:
    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        *scripted_turns(("read_page", {"link": product_page_url, "target_seconds": None})),
    )
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": product_page_url})
    assert response.status_code == 201, response.json()

    fake_model.respond(LABEL, answer())
    fake_model.respond(
        "produce",
        turn(calls=[("break_down_reference_ad", {"video": 1})]),
        turn(calls=[("show_plan_card", {**CARD, "ideas": _directions(), "reference_video": 1})]),
    )
    send_video(api, session_id, "Make an ad like this.", two_shots.read_bytes())

    assert ReferenceAdBreakdown.objects.filter(session_id=session_id).exists()
    card = PlanCard.objects.get(session_id=session_id)
    breakdown = ToolCall.objects.get(session_id=session_id, tool="break_down_reference_ad")
    assert card.card.get("reference_ad") == breakdown.call_id
    assert not Job.objects.get(session_id=session_id).scenes.exists()


def test_the_words_step_says_centered_layouts_sit_on_the_frames_middle(
    api: APIClient, fake_model: FakeModel, session_id: str
) -> None:
    fake_model.respond("produce", turn())
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": "I'd like an ad."})
    assert response.status_code == 201, response.json()

    (request,) = fake_model.turns_taken
    words = next(spec for spec in request.tools if spec.name == "write_words_page")
    told = " ".join(words.description.split())
    assert "middle is 540 pixels across and 960 pixels down" in told
    assert "only need to stay free of words; they do not move the middle" in told
    assert "at most 864 pixels wide (108 to 972)" in told


def test_the_producer_is_told_where_words_may_sit_where_it_writes_them(
    api: APIClient, fake_model: FakeModel, session_id: str
) -> None:
    fake_model.respond("produce", turn())
    response = api.post(f"/api/sessions/{session_id}/messages/", {"text": "I'd like an ad."})
    assert response.status_code == 201, response.json()

    (request,) = fake_model.turns_taken
    words = next(spec for spec in request.tools if spec.name == "write_words_page")
    told = " ".join(words.description.split())
    assert "clear area of each shot" in told
    assert "only when it fills almost the whole frame" in told
    assert "a place the product never reaches" in told

    edit = playbooks.read("edit")
    assert "Place words near the top" not in edit
    assert "- Keep words clear of faces, the product and app controls." in edit
    assert "- Use a soft dark gradient or a pill behind text over busy footage." in edit
    assert "Keep placement consistent across shots." in edit
    assert "where the product and faces are in this shot" in edit
    assert "fills almost the whole frame" in edit
    assert "never reaches while the words are on" in edit
