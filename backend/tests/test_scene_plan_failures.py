"""The Producer can handle a failed run without code changing the ad's plan."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pytest_django import Settings as SettingsWrapper
from rest_framework.test import APIClient

from agents.models import SystemNote
from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed, Turn, UnusableReply
from jobs import assembly, clip_judge, words_page
from jobs.models import Job, Scene, SceneAgentRun, SceneStep

from .conftest import (
    REVIEW_FIRST_AD,
    HeldSteps,
    ScriptedProducer,
    ScriptStep,
    chat,
    facts_ok,
    handoffs,
    recorded,
    results_of,
)
from .scene_script import make_scene_clip
from .test_plan_card import _card_shown
from .test_producer_broll import calling, checked  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401
from .test_scene_agent_changes import ACTION, change
from .test_write_plan import MIXED_SCENES, plan

pytestmark = pytest.mark.django_db(transaction=True)
RAW_REASON = "Please send real product-use footage so I can film this accurately."


@pytest.mark.parametrize("review_interrupted", [False, True], ids=["unreadable", "interrupted"])
def test_after_go_two_replacements_then_the_shot_becomes_a_words_page_cut(
    api: APIClient,
    settings: SettingsWrapper,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    producer: ScriptedProducer,
    product_page_url: str,
    review_interrupted: bool,
) -> None:
    go = "Go ahead."
    shot = MIXED_SCENES[2]

    def film(instruction: str) -> tuple[str, dict[str, Any]]:
        return "start_scene_agent", {"scene": 1, "instruction": instruction, "quotes": [go]}

    def edit(**changes: Any) -> tuple[str, dict[str, Any]]:
        return "edit_scene", {"scene": 1, "scene_plan": {**shot, **changes}}

    _card_shown(producer, product_page_url)
    producer.told(
        go,
        ("take_owners_idea", {"idea": None, "idea_number": None, "option_named": ""}),
        ("write_plan", plan(scenes=[shot], person=None, voice=None)),
        ("create_music", {}),
        film("Film the shop photo of the mug in someone's hands."),
        "I’ll make the ad.",
    )
    shot_id = Scene.objects.get().pk
    settings.PRODUCER_MOST_NUDGES = 2

    first = "The hand hid the product in the shop photo."
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": first})]))

    def first_replacement() -> Turn:
        assert first in fake_model.turns_taken[-1].handoff.snapshot
        return turn(calls=[edit(starts_from="drawn", start_photo=None)])

    producer.woken(
        "I’m continuing with the ad.",  # A reply without tools does not park the shot.
        film("Repeat the first idea in the same photo."),
        ("remove_scene", {"scene": 1}),
        first_replacement,
        film("Draw the hands below the product, then film the fingers lifting it."),
        turn(),
    )
    fake_model.respond("scene_agent", ClipFailed("The video service stopped."))

    def second_replacement() -> Turn:
        assert "The video service stopped." in fake_model.turns_taken[-1].handoff.snapshot
        return turn(calls=[edit(on_screen="product", start_photo=1, shows="Steam rises.")])

    producer.woken(second_replacement, film("Film the mug alone with steam rising."), turn())

    drawn: list[tuple[str, list[assembly.Cut]]] = []

    def draft(html: str, *, output: Path, **options: Any) -> words_page.Drawing[words_page.Draft]:
        drawn.append((html, options["cuts"]))
        if html == "<p>End card</p>":
            assert len(options["recoveries"]) == 1
            return words_page.Drawing(None, ("Scene 1 needs a shop product photo.",))
        output.write_bytes(b"the words layer")
        return words_page.Drawing(words_page.Draft(output, {}, ("Take it anywhere",)))

    def ffmpeg(*arguments: str) -> None:
        Path(arguments[-1]).write_bytes(b"the finished ad")

    def no_frames(*args: Any, **kwargs: Any) -> None:
        raise OSError("The saved ad's frames could not be read.")

    monkeypatch.setattr(words_page, "draw_words_draft", draft)
    monkeypatch.setattr(assembly, "_ffmpeg", ffmpeg)
    monkeypatch.setattr(clip_judge, "cut_frames", no_frames)
    last = "The steam blurred the product outline."
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": last})]))

    def fallback() -> Turn:
        assert last in fake_model.turns_taken[-1].handoff.snapshot
        return turn(
            calls=[
                edit(
                    on_screen="text",
                    starts_from="drawn",
                    start_photo=None,
                    shows="Shop library picture 1 with moving words: Take it anywhere.",
                )
            ]
        )

    html = (
        "<style>@keyframes enter {from {opacity: 0} to {opacity: 1}}"
        "p {animation: enter 0.5s both}</style>"
        '<section data-start="cut:1:start" data-end="cut:1:end">'
        '<img src="picture-1.png"><p>Take it anywhere</p></section>'
    )

    def review() -> Turn:
        assert Job.objects.get().produced.filter(kind="finished_ad").count() == 1
        thread = api.get(f"/api/sessions/{producer.session_id}/messages/").json()
        assert not any(item["kind"] == "video" for row in thread for item in row["attachments"])
        assert not any("shop photo with moving words" in row["text"] for row in thread)
        if review_interrupted:
            raise UnusableReply(
                "The Producer's review turn was interrupted.", input_tokens=0, output_tokens=0
            )
        return turn(calls=[REVIEW_FIRST_AD])

    ending: list[ScriptStep] = [review]
    if review_interrupted:
        producer.expect_stop()
    else:
        ending.extend([("write_words_page", {"html": "<p>End card</p>"}), "Here's the ad."])
    producer.woken(
        film("Try one more film version."),
        edit(on_screen="text", starts_from="drawn", start_photo=None, seconds=2.5),
        fallback,
        ("assemble_ad", {}),
        ("write_words_page", {"html": "<p>End card</p>"}),
        ("assemble_ad", {}),
        ("write_words_page", {"html": html}),
        ("assemble_ad", {}),
        *ending,
    )

    scene = Scene.objects.get()
    assert (scene.pk, scene.kind, scene.seconds) == (shot_id, Scene.Kind.TEXT, 3.5)
    assert SceneAgentRun.objects.filter(agent_fix__step__scene=scene).count() == 3
    assert "change" in results_of("start_scene_agent")[1]
    assert "words page" in results_of("start_scene_agent")[-1]
    assert "keep" in results_of("remove_scene")[0].lower()
    assert "3.5" in results_of("edit_scene")[-2]
    [(actual_html, [cut])] = [entry for entry in drawn if entry[0] == html]
    assert actual_html == html
    assert (cut.scene, cut.start, cut.end) == (1, 0, 3.5)
    assert "write the words page" in results_of("assemble_ad")[0]
    assert "write the words page" in results_of("assemble_ad")[1]
    if review_interrupted:
        assert any(
            "The Producer's review turn was interrupted." in text
            for _, text in recorded(api, producer.session_id)
        )
    else:
        assert "shop product photo" in results_of("write_words_page")[-1]
        assert "could not be opened for viewing" in results_of("see")[-1]
    ad = scene.job.produced.get(kind="finished_ad")
    messages = api.get(f"/api/sessions/{producer.session_id}/messages/").json()
    (delivery,) = [
        message["seq"]
        for message in messages
        for item in message["attachments"]
        if ad.file in item["url"] and item["kind"] == "video"
    ]
    (report,) = [
        message["seq"] for message in messages if "shop photo with moving words" in message["text"]
    ]
    assert delivery < report
    producer.told("Thanks.", "You're welcome.")
    assert sum("shop photo with moving words" in line for line in producer.said()) == 1
    assert all(
        "couldn't be filmed as planned" not in text for _, text in chat(api, producer.session_id)
    )
    assert any(
        "couldn't be filmed as planned" in text for _, text in recorded(api, producer.session_id)
    )


def test_a_blocked_second_replacement_preserves_the_exact_owner_words(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: SettingsWrapper,
) -> None:
    settings.PRODUCER_MOST_NUDGES = 0
    exact = "Bring your coffee along."
    go = f'Go ahead. Use this exact script: "{exact}"'
    shot = {**MIXED_SCENES[1], "line": exact}

    def film(instruction: str) -> tuple[str, dict[str, Any]]:
        return "start_scene_agent", {"scene": 1, "instruction": instruction, "quotes": [go]}

    def edit(**changes: Any) -> tuple[str, dict[str, Any]]:
        return "edit_scene", {"scene": 1, "scene_plan": shot | changes}

    _card_shown(producer, product_page_url)
    producer.told(
        go,
        ("take_owners_idea", {"idea": None, "idea_number": None, "option_named": ""}),
        ("write_plan", plan(scenes=[shot], person=None)),
        film("Film the product by the window."),
        "I'll make the ad.",
    )
    original = Scene.objects.get()
    assert original.line == exact
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": "The glaze is wrong."})]))
    producer.woken(edit(shows="The mug on a shelf."), film("Show the mug on a shelf."), turn())
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": "The handle is bent."})]))
    presenter = {
        "on_screen": "talking",
        "sound": "speaking",
        "saved_person_in_shot": True,
        "shows": "The presenter lifts the mug.",
    }
    second = edit(**presenter)
    second[1]["person"] = {"looks": "Short dark hair", "gender": "woman"}
    producer.woken(
        second,
        film("Film the presenter lifting the mug."),
        edit(on_screen="text", sound="music", line=None, shows="The shop photo of the mug."),
        turn(),
    )

    original.refresh_from_db()
    assert original.kind == Scene.Kind.TEXT
    assert original.seconds == shot["seconds"]
    assert original.owner_words == [exact]
    assert original.line == ""
    assert original.steps.filter(kind=SceneStep.Kind.SCENE_AGENT).count() == 3
    assert SceneAgentRun.objects.filter(agent_fix__step__scene=original).count() == 2
    assert "owner_line_changed" not in {warning["kind"] for warning in original.job.ad_warnings}


def test_failed_scene_stays_in_the_plan_and_blocks_assembly(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    for number in (1, 3):
        make_scene_clip(fake_model, steps, say, scene=number)
    calling(fake_model, say, ("create_music", {"mood": "light upbeat"}))
    planned = Scene.objects.get(number=2)
    cards_url = f"/api/sessions/{session_id}/scenes/"
    original = api.get(cards_url).json()
    fake_model.answer_unscripted(
        "scene_agent", lambda _: turn(calls=[("give_up", {"reason": RAW_REASON})])
    )
    fake_model.respond(
        "produce",
        turn(
            calls=[
                (
                    "start_scene_agent",
                    {"scene": 2, "instruction": "Film the planned use.", "quotes": ["Go on"]},
                )
            ]
        ),
        turn(says="Making the planned scene."),
        turn(
            calls=[
                (
                    "pass_note",
                    {
                        "scenes": [
                            {
                                "scene": 2,
                                "instruction": "Film the same action from a simpler angle.",
                                "quotes": ["Go on"],
                                "owner_asked": False,
                            }
                        ]
                    },
                )
            ]
        ),
        turn(says="I am trying a simpler angle."),
        turn(calls=[("assemble_ad", {})]),
        turn(says="I couldn't film scene 2 as planned."),
    )
    say("Go on")
    steps.run_held()

    cards = api.get(cards_url).json()
    assert [card["scene"] for card in cards] == [card["scene"] for card in original]
    scene = Scene.objects.get(number=2)
    assert (scene.pk, scene.kind, scene.line, scene.shows) == (
        planned.pk,
        planned.kind,
        planned.line,
        planned.shows,
    )
    assert SceneAgentRun.objects.filter(agent_fix__step__scene=scene).count() == 2
    assert RAW_REASON in str(handoffs("produce")[-1])
    assert any("Scene 2" in text and RAW_REASON in text for _, text in recorded(api, session_id))
    (refusal,) = results_of("assemble_ad")
    assert "scene 2 isn't finished" in refusal
    assert "film it again" in refusal.lower() and "remove it" in refusal
    assert not Job.objects.get().produced.filter(kind="finished_ad").exists()


@pytest.mark.parametrize("has_clip", [False, True], ids=["planned", "previously-filmed"])
def test_an_interrupted_scene_edit_restores_the_plan_and_keeps_the_owners_overlay(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    has_clip: bool,
) -> None:
    if has_clip:
        make_scene_clip(fake_model, steps, say, scene=2)
    planned = Scene.objects.get(number=2)
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the use.", "quotes": ["Go on"]}),
    )

    def fail_after_change() -> Turn:
        assert Scene.objects.get(pk=planned.pk).shows == ACTION
        calling(fake_model, say, ("edit_scene", {"scene": 2, "overlay": "Dishwasher safe"}))
        fake_model.respond("produce", turn(says="The scene agent was interrupted."))
        raise ClipFailed("The video service stopped.")

    fake_model.respond("fact_check", facts_ok(2))
    fake_model.respond(
        "scene_agent", turn(calls=[change()]), turn(calls=[change()]), fail_after_change
    )
    steps.run_next()

    assert not results_of("edit_scene")[-1].startswith("Refused")
    scene = Scene.objects.get(pk=planned.pk)
    assert scene.shows == planned.shows
    assert scene.overlay == "Dishwasher safe"
    assert scene.status == planned.status
    assert "The video service stopped" in str(handoffs("produce")[-1])


def test_assembly_reports_the_failed_scene_and_the_scene_still_filming(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    make_scene_clip(fake_model, steps, say, scene=1)
    calling(
        fake_model,
        say,
        *[
            (
                "start_scene_agent",
                {"scene": number, "instruction": "Film the plan.", "quotes": ["Go on"]},
            )
            for number in (2, 3)
        ],
    )
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": RAW_REASON})]))
    steps.run_next()
    calling(fake_model, say, ("assemble_ad", {}))

    (refusal,) = results_of("assemble_ad")
    assert "scene 2 isn't finished" in refusal and "remove it" in refusal
    assert "scene 3's clip is still being made" in refusal


def test_the_producer_can_wait_for_the_owner_after_explaining_a_failed_scene(
    settings: SettingsWrapper,
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    for number in (1, 3):
        make_scene_clip(fake_model, steps, say, scene=number)
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Film the plan.", "quotes": ["Go on"]}),
    )
    settings.PRODUCER_MOST_NUDGES = 2
    fake_model.respond("scene_agent", turn(calls=[("give_up", {"reason": RAW_REASON})]))
    fake_model.respond("produce", turn(says="Scene 2 couldn't be filmed. Remake it or remove it?"))
    steps.run_next()
    assert not SystemNote.objects.filter(kind=SystemNote.Kind.NUDGE).exists()

    # Old code added this instruction to the Producer's background results. Keep its record.
    step = SceneStep.objects.get(scene__number=2, kind=SceneStep.Kind.SCENE_AGENT)
    directive = (
        " Give this scene one different idea through pass_note, owner_asked false; "
        "after its one extra run, finish with the clip or the automatic talking recovery."
    )
    step.result = f"Background step finished: scene 2's agent gave up: {RAW_REASON}{directive}"
    step.save(update_fields=["result"])
    settings.PRODUCER_MOST_NUDGES = 0
    fake_model.respond("produce", turn(says="We can decide what works for the ad."))
    say("What happened to scene 2?")
    reread = str(handoffs("produce")[-1]["conversation"])
    assert RAW_REASON in reread
    assert "automatic talking recovery" not in reread
    assert directive in SceneStep.objects.get(pk=step.pk).result
