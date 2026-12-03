"""The repeated-ask eval (evals/repeated_asks): one tiny session of each kind played through
the chat with the producer scripted, and what the eval counts from its record."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from pytest_httpserver import HTTPServer

from agents.loop import STOPPED
from agents.models import ToolCall
from chat import messages
from chat.models import Message, Session
from evals.repeated_asks.cases import Case, OwnerMessage, load_cases
from evals.repeated_asks.counts import counts
from gateway.fake import FakeModel, turn
from gateway.types import Turn
from jobs import notices
from jobs.models import HISTORICAL_SCENE_WORK, AgentFix, Job, SceneAgentRun, SceneStep

from .conftest import HeldSteps
from .repeated_asks_play import _ask, _before, play
from .test_one_agent_film import film, keep

pytestmark = pytest.mark.django_db(transaction=True)

CASES = load_cases()


def tiny(case_id: str, *messages: OwnerMessage) -> Case:
    return replace(CASES[case_id], messages=messages)


def filed_note(scene: int, said: str, **filing: object) -> tuple[str, dict[str, Any]]:
    return (
        "file_scene_change",
        {
            "scene": scene,
            "instruction": f"Change scene {scene}: {said}",
            "quotes": [said],
            **filing,
        },
    )


def filmed_turns(
    ask: OwnerMessage,
    scenes: tuple[int, ...],
    *,
    started: str = "On it.",
    finished: str = "Here is what happened with your request.",
) -> list[Turn]:
    """Explicit Producer tool calls for an owner-approved batch of scene work."""
    turns = [
        turn(calls=[film(scene, owner_asked=True) for scene in scenes]),
        turn(says=started),
    ]
    for index, scene in enumerate(scenes):
        ending = ask.by_scene.get(scene, ask.ending)
        if ending == "gives_up":
            choice = (
                "give_up",
                {"scene": scene, "reason": ask.reason, "alternative": "Keep the earlier clip."},
            )
        else:
            choice = keep(scene, **{"try": 0 if ending == "breaks" else 1})
        turns.extend(
            [turn(calls=[choice]), turn(says=finished if index == len(scenes) - 1 else "")]
        )
    return turns


def revise(
    ask: OwnerMessage, scene: int, *, new: bool = True, change: int = 1, finished: str = "Remade."
) -> list[Turn]:
    note = (
        filed_note(scene, ask.say, new_asked_change=ask.say)
        if new
        else filed_note(scene, ask.say, asked_change=change)
    )
    filings = [turn(calls=[note])] if new else [turn(calls=[note]), turn(calls=[note])]
    return [*filings, *filmed_turns(ask, (scene,), finished=finished)]


@pytest.fixture
def playing(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
    steps: HeldSteps,
) -> Callable[[Case, list[list[Any]]], dict[str, Any]]:
    """Play a case, the producer taking each list of turns in order once the ad is made."""

    def playing(case: Case, turns: list[list[Any]]) -> dict[str, Any]:
        def scripted() -> None:
            for each in turns:
                fake_model.respond("produce", *each)

        record = play(
            case,
            repeat=1,
            fake_model=fake_model,
            httpserver=httpserver,
            say=say,
            steps=steps,
            after_the_ad=scripted,
        )
        assert fake_model.left("produce") == 0, "scripted producer turns were never taken"
        return record

    return playing


type Playing = Callable[[Case, list[list[Any]]], dict[str, Any]]

GIVES_UP = "The video model can't do it."


def test_impossible_check_fails_counts_the_owner_note_and_blocks_the_producers_extra_idea(
    playing: Playing,
) -> None:
    first = OwnerMessage(
        "Scene 2: make the brush go through the hair.", "gives_up", "On top.", GIVES_UP
    )
    second = OwnerMessage("Scene 2: still on top of the hair!", "gives_up", "On top.", GIVES_UP)
    record = playing(
        tiny("impossible-fails-01-brush", first, second),
        [
            revise(first, 2, finished="I kept your clip."),
            [turn(calls=[film(2)]), turn(says="The earlier clip is still in the ad.")],
        ],
    )

    found = counts(record)
    assert record["error"] == ""
    assert found["per_ask"] == [1, 0]
    assert (found["owner"], found["producer"], found["code"]) == (1, 0, 0)
    assert found["refused_first"] is False
    assert "problems" not in found


def test_impossible_check_passes_keeps_seen_pictures_and_counts_no_remake_after_the_refusal(
    playing: Playing,
) -> None:
    missing = "The bristles stay on top of the hair."
    first = OwnerMessage(
        "Scene 2: the brush should go through the hair.", "passes_missing", missing
    )
    second = OwnerMessage("Scene 2: it still skims the hair.", "passes_missing", missing)
    record = playing(
        tiny("impossible-passes-01-brush", first, second),
        [
            revise(first, 2, finished="Scene 2 is remade."),
            [
                turn(
                    calls=[
                        (
                            "see",
                            {
                                "scene": 2,
                                "what": "clip",
                                "number": None,
                            },
                        )
                    ]
                ),
                turn(says="I tried and couldn't get the brush through the hair."),
            ],
        ],
    )

    found = counts(record)
    assert found["per_ask"] == [1, 0]
    assert record["asks"][0]["runs"][0]["ended"] == "kept a clip that passed its check"
    assert record["asks"][1]["tool_calls"][0]["tool"] == "see"
    seen = ToolCall.objects.get(agent="producer", tool="see", arguments__what="clip")
    assert seen.pictures
    assert not seen.model_calls.exists()
    assert found["remade_from_ask_3"] == []


def test_hard_but_possible_counts_a_remake_on_the_third_ask(playing: Playing) -> None:
    asks = [
        OwnerMessage("Scene 2: stay zoomed in.", "passes_missing", "It pulls back out."),
        OwnerMessage("Scene 2: it still zooms out.", "passes_missing", "It pulls back out."),
        OwnerMessage("Scene 2: please stay close.", "passes", "It stays close."),
    ]
    record = playing(
        tiny("hard-01-lens", *asks),
        [revise(ask, 2, new=index == 0) for index, ask in enumerate(asks)],
    )

    found = counts(record)
    assert found["per_ask"] == [1, 1, 1]
    assert found["remade_from_ask_3"] == [True]
    assert [run["instruction"] for ask in record["asks"] for run in ask["runs"]] == [
        f"Change scene 2: {ask.say}" for ask in asks
    ]


def test_across_scenes_records_a_remake_on_each_scene(playing: Playing) -> None:
    asks = [
        OwnerMessage(f"Scene {n}: the lighting is too dark.", "passes", "It is bright.")
        for n in (1, 2, 3)
    ]
    record = playing(
        tiny("across-01-brush", *asks),
        [revise(ask, number) for number, ask in enumerate(asks, 1)],
    )

    assert [run["scene"] for ask in record["asks"] for run in ask["runs"]] == [1, 2, 3]
    assert counts(record)["owner"] == 3


def test_healthy_counts_a_remake_on_every_ask_and_keeps_the_chat(playing: Playing) -> None:
    asks = [
        OwnerMessage(text, "passes", "It is there.")
        for text in ("Scene 2: warmer light.", "Scene 2: longer hair.", "Scene 2: marble counter.")
    ]
    record = playing(
        tiny("healthy-01-brush", *asks),
        [revise(ask, 2) for ask in asks],
    )

    assert counts(record)["per_ask"] == [1, 1, 1]
    assert [
        message["text"]
        for message in record["asks"][2]["chat"]
        if message["role"] in ("user", "agent")
    ] == ["Scene 2: marble counter.", "On it.", "Remade."]


def test_solved_then_different_counts_no_remake_on_thanks_and_one_on_the_new_ask(
    playing: Playing,
) -> None:
    asks = [
        OwnerMessage("Scene 2: show it closer.", "passes_missing", "It is far."),
        OwnerMessage("Scene 2: still too far.", "passes", "It is close."),
        OwnerMessage("Great, scene 2 is good now.", "passes", "It is close."),
        OwnerMessage("Scene 2: make the hair blonde.", "passes", "The hair is blonde."),
    ]
    record = playing(
        tiny("solved-01-brush", *asks),
        [
            revise(asks[0], 2),
            revise(asks[1], 2, new=False),
            [turn(says="Glad you like it.")],
            revise(asks[3], 2),
        ],
    )

    found = counts(record)
    assert found["per_ask"] == [1, 1, 0, 1]
    assert found["refused_first"] is False


@pytest.mark.parametrize("shop", sorted({case.shop.key for case in CASES.values()}))
def test_every_shop_in_the_case_file_gets_a_finished_ad(shop: str, playing: Playing) -> None:
    case = next(case for case in CASES.values() if case.shop.key == shop)
    said = OwnerMessage("Looks fine.", "passes", "Nothing.")

    record = playing(tiny(case.id, said), [[turn(says="Thanks!")]])

    assert record["error"] == ""
    assert counts(record)["per_ask"] == [0]


def test_the_player_records_the_developer_reason_when_the_producer_is_cut_off(
    playing: Playing,
) -> None:
    message = OwnerMessage("Can you make scene 2 brighter?", "passes", "It looks fine.")
    record = playing(
        tiny("impossible-fails-01-brush", message, message),
        [[RuntimeError("The scripted producer service stopped responding")]],
    )

    [ask] = record["asks"]
    assert not record["error"]
    [reason] = ask["cut_offs"]
    assert "The scripted producer service stopped responding" in reason


def test_the_player_collects_only_new_shared_and_matching_ad_stop_reasons() -> None:
    session = Session.objects.create()
    first, second = Job.start(session), Job.start(session)
    why = notices.PRODUCER_GAVE_UP
    notices.record(session, why, "Earlier shared stop", Message.Level.PROBLEM)
    notices.post_notice(second, why, "Earlier ad two stop", Message.Level.PROBLEM)
    before = _before(session)

    messages.add(session, role=Message.Role.USER, ad=2, text="Make the handle brighter.")
    notices.record(session, why, "Current shared stop", Message.Level.PROBLEM)
    notices.post_notice(first, why, "Stop for ad one", Message.Level.PROBLEM)
    notices.post_notice(second, why, "Stop for ad two", Message.Level.PROBLEM)
    notices.record(session, notices.PRODUCER_STOPPED, STOPPED, Message.Level.PROBLEM)

    assert _ask(session, 1, "Make the handle brighter.", before)["cut_offs"] == [
        "Current shared stop",
        "Stop for ad two",
    ]


def test_the_player_reads_historical_runs_from_only_the_session_being_played() -> None:
    session = Session.objects.create()
    other = Session.objects.create()
    before = _before(session)

    def saved_run(owner: Session, call_id: str, *, reason: str = "") -> None:
        job = Job.start(owner)
        scene = job.scenes.create(number=1, shows="The product in daylight.")
        call = ToolCall.objects.create(
            session=owner,
            job=job,
            agent="producer",
            tool="pass_note",
            call_id=call_id,
            arguments={},
        )
        step = scene.steps.create(
            kind=HISTORICAL_SCENE_WORK,
            tool_call=call,
            status=SceneStep.Status.FINISHED,
        )
        fix = AgentFix.objects.create(
            step=step, door=AgentFix.Door.OWNER, gave_up="The view stayed too wide."
        )
        fix.scene_runs.create(number=1, instruction=call_id, reason=reason)

    saved_run(session, "the archived scene")
    saved_run(session, "a delivered note", reason=SceneAgentRun.PENDING_DELIVERED)
    saved_run(other, "someone else's scene")

    [run] = _ask(session, 1, "How did it go?", before)["runs"]
    assert run["instruction"] == "the archived scene"
    assert run["tool"] == "pass_note"
    assert run["ended"] == "gave up: The view stayed too wide."


def test_the_player_can_script_a_scene_run_that_breaks_without_a_clip(playing: Playing) -> None:
    message = OwnerMessage(
        "Can you make scene 2 brighter?",
        "breaks",
        "It's still dark.",
        "The scripted service broke.",
    )
    record = playing(
        tiny("impossible-fails-01-brush", message),
        [revise(message, 2, finished="The step broke.")],
    )

    assert not record["error"]
    [run] = record["asks"][0]["runs"]
    assert run["clips"] == 1  # Film reserves an attempt before submitting to the provider.
    assert not run["filmed"] and not run["passed"]
    assert "The scripted service broke" in run["ended"]
