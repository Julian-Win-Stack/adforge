"""Play a repeated-ask eval case with the One Agent producer."""

from dataclasses import replace

import pytest
from pytest_django import Settings

from evals.repeated_asks.cases import ASKED_CHANGES_CASES_FILE, load_cases
from evals.repeated_asks.per_ask import summarize
from gateway.fake import turn
from gateway.types import Turn
from jobs.models import SceneStep

from .test_one_agent_film import film, keep
from .test_repeated_asks_eval import Playing, playing  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.ONE_AGENT = True


def test_a_broken_film_does_not_spend_one_of_the_three_owner_tries(playing: Playing) -> None:  # noqa: F811
    cases = load_cases(ASKED_CHANGES_CASES_FILE)
    full = cases["breaks-08-lens"]
    case = replace(full, messages=full.messages[:5])
    turns: list[list[Turn]] = []
    for number, message in enumerate(case.messages):
        filing = (
            "file_scene_change",
            {
                "scene": 2,
                "instruction": message.say,
                "quotes": [message.say],
                **({"asked_change": 1} if number else {"new_asked_change": message.say}),
            },
        )
        batch = [turn(calls=[filing])]
        if number in (2, 3):
            batch.append(turn(calls=[filing]))
        if number < 4:
            batch.extend(
                [turn(calls=[film(2, owner_asked=True)]), turn(says="I'm trying the shot.")]
            )
            turns.append(batch)
            batch = [turn(calls=[keep(2, **{"try": 0})])]
        turns.append([*batch, turn(says="I'll keep the earlier shot.")])

    record = playing(case, turns)
    assert not record["error"], record
    assert record["one_agent"] is True
    assert not SceneStep.objects.filter(kind=SceneStep.Kind.SCENE_AGENT).exists()
    changes = record["asked_changes"]
    (change,) = changes
    (scene,) = change["scenes"]
    assert [ask["tried"] for ask in scene["asks"]] == [False, True, True, True, False]
    assert scene["asks"][0]["runs"][0]["try_number"] is None
    assert not record["asks"][0]["runs"][0]["filmed"]
    failed = SceneStep.objects.get(kind=SceneStep.Kind.FILM_SCENE, status=SceneStep.Status.FAILED)
    assert case.messages[0].reason in failed.reason
    assert scene["closed"]
    summary = summarize([record], {case.id: case})
    assert summary["groups"][case.group]["scoring"]["tries_per_change"] == {3: 1}
