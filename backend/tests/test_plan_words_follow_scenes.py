"""Each scene's planned words stay with it when the Producer adds, removes or moves scenes."""

from typing import Any

import pytest

from agents.models import PLAN_DETAIL
from agents.plan_words import ROOM_CHECK, ROOM_FOR_WORDS, planned_lines, room_check
from gateway.fake import FakeModel
from jobs.models import Job

from .conftest import READABLE, ScriptedProducer, results_of
from .test_producer_plan_edits import scene_plan
from .test_write_plan import free_plan_from, plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

FIRST = "Every quiet morning"
THIRD = "Warm hands, slow start"
ADDED = "Steam you can see"
ADDED_LINE = "It keeps your tea hot for a whole hour at home, every day."


def plan_with_words(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    link: str,
    words: tuple[str, ...] = (FIRST, "none", THIRD),
) -> Job:
    """Plan the three test scenes through the chat, with the given words on each."""
    arguments = free_plan_from(plan())
    for scene, line in zip(arguments["scenes"], words, strict=True):
        scene["words_on_screen"] = line
    fake_model.respond("check_page", READABLE)
    producer.told(
        f"Plan an ad for {link}",
        ("read_page", {"link": link, "target_seconds": None}),
        ("write_plan", arguments),
        "Here is the plan.",
    )
    return Job.objects.get()


def chosen(job: Job) -> dict[str, Any]:
    job.refresh_from_db()
    return job.chosen_plan or {}


def saved_words(job: Job) -> list[str]:
    return [scene["words_on_screen"] for scene in chosen(job)[PLAN_DETAIL]["scenes"]]


def checks(job: Job) -> list[str]:
    return [room_check(job, number) for number in range(1, job.scenes.count() + 1)]


def check_for(line: str) -> str:
    return ROOM_CHECK.format(line=line)


@pytest.fixture
def planned(producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str) -> Job:
    return plan_with_words(producer, fake_model, product_page_url)


def test_a_removed_scene_takes_its_words_with_it(producer: ScriptedProducer, planned: Job) -> None:
    producer.told("Drop the second scene.", ("remove_scene", {"scene": 2}), "Done.")

    assert saved_words(planned) == [FIRST, THIRD]
    assert checks(planned) == [check_for(FIRST), check_for(THIRD)]


def test_moved_scenes_keep_their_own_words_under_their_new_numbers(
    producer: ScriptedProducer, planned: Job
) -> None:
    producer.told("Open with the hands.", ("reorder_scenes", {"order": [3, 1, 2]}), "Done.")

    assert saved_words(planned) == [THIRD, FIRST, "none"]
    assert checks(planned) == [check_for(THIRD), check_for(FIRST), ""]
    lines = planned_lines(planned).splitlines()
    assert [line for line in lines if THIRD in line] == [
        line for line in lines if "cut:1:start" in line
    ]
    assert [line for line in lines if FIRST in line] == [
        line for line in lines if "cut:2:start" in line
    ]
    assert not any("cut:3:" in line for line in lines)


def test_an_added_scene_with_words_gets_their_room_check_and_note(
    producer: ScriptedProducer, planned: Job
) -> None:
    producer.told(
        "Add a scene about keeping tea hot.",
        (
            "add_scene",
            {"at": 2, "scene_plan": scene_plan(1, line=ADDED_LINE, seconds=6), "overlay": ADDED},
        ),
        "Done.",
    )

    assert saved_words(planned) == [FIRST, ADDED, "none", THIRD]
    assert checks(planned) == [check_for(FIRST), check_for(ADDED), "", check_for(THIRD)]
    added = chosen(planned)[PLAN_DETAIL]["scenes"][1]
    assert added == {"hands": "", "words_on_screen": ADDED, "carries": ""}
    answer = results_of("add_scene")[-1]
    assert ADDED in answer.split(ROOM_FOR_WORDS)[0]
    assert ROOM_FOR_WORDS in answer


def test_an_added_scene_without_words_gets_no_room_check(
    producer: ScriptedProducer, planned: Job
) -> None:
    producer.told(
        "Add a scene about keeping tea hot.",
        ("add_scene", {"at": 2, "scene_plan": scene_plan(1, line=ADDED_LINE, seconds=6)}),
        "Done.",
    )

    assert saved_words(planned) == [FIRST, "", "none", THIRD]
    assert checks(planned) == [check_for(FIRST), "", "", check_for(THIRD)]
    assert ROOM_FOR_WORDS not in results_of("add_scene")[-1]


def test_new_words_given_to_a_scene_replace_its_planned_words(
    producer: ScriptedProducer, planned: Job
) -> None:
    producer.told(
        "Say something about the steam on scene 2.",
        ("edit_scene", {"scene": 2, "overlay": ADDED}),
        "Done.",
    )

    assert saved_words(planned) == [FIRST, ADDED, THIRD]
    assert checks(planned) == [check_for(FIRST), check_for(ADDED), check_for(THIRD)]
    answer = results_of("edit_scene")[-1]
    assert ADDED in answer.split(ROOM_FOR_WORDS)[0]
    assert ROOM_FOR_WORDS in answer


def test_blank_words_given_to_a_scene_clear_its_planned_words(
    producer: ScriptedProducer, planned: Job
) -> None:
    producer.told(
        "No words on the first scene.", ("edit_scene", {"scene": 1, "overlay": ""}), "Done."
    )

    assert saved_words(planned) == ["", "none", THIRD]
    assert checks(planned) == ["", "", check_for(THIRD)]
    answer = results_of("edit_scene")[-1]
    assert answer.startswith("Changed the plan")
    assert ROOM_FOR_WORDS not in answer


Edit = tuple[str, dict[str, Any]]
EDITS: list[Edit] = [
    ("add_scene", {"at": 2, "scene_plan": scene_plan(1, line=ADDED_LINE, seconds=6)}),
    ("edit_scene", {"scene": 1, "overlay": ADDED}),
    ("reorder_scenes", {"order": [3, 1, 2]}),
    ("remove_scene", {"scene": 2}),
]


@pytest.mark.parametrize("edit", EDITS, ids=[tool for tool, _ in EDITS])
def test_an_ad_planned_without_detail_can_be_edited_and_gets_none(
    producer: ScriptedProducer, planned: Job, edit: Edit
) -> None:
    planned.chosen_plan = {
        key: value for key, value in chosen(planned).items() if key != PLAN_DETAIL
    }
    planned.save(update_fields=["chosen_plan"])

    producer.told("Change the plan.", edit, "Done.")

    assert results_of(edit[0])[-1].startswith("Changed the plan")
    assert PLAN_DETAIL not in chosen(planned)
    assert not any(checks(planned))


@pytest.mark.parametrize("edit", EDITS, ids=[tool for tool, _ in EDITS])
def test_words_that_already_disagree_with_the_scenes_are_left_alone(
    producer: ScriptedProducer, planned: Job, edit: Edit
) -> None:
    plan_now = chosen(planned)
    detail = plan_now[PLAN_DETAIL]
    stale = [*detail["scenes"], *detail["scenes"][:2]]
    planned.chosen_plan = plan_now | {PLAN_DETAIL: detail | {"scenes": stale}}
    planned.save(update_fields=["chosen_plan"])

    producer.told("Change the plan.", edit, "Done.")

    assert results_of(edit[0])[-1].startswith("Changed the plan")
    assert chosen(planned)[PLAN_DETAIL]["scenes"] == stale
    assert not any(checks(planned))
