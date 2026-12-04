import importlib.util

import pytest

from agents.loop import settle
from agents.models import ToolCall
from agents.producer import PRODUCER
from chat.models import Session
from gateway.catalog import MODEL_FOR_PURPOSE
from gateway.fake import FakeModel

RETIRED = {"plan_ad", "choose_ad_style", "plan_product_shots", "make_up_a_person"}


def test_producer_has_no_old_planner_tools_or_model() -> None:
    assert RETIRED.isdisjoint(tool.name for tool in PRODUCER.tools)
    assert "plan_ad" not in MODEL_FOR_PURPOSE


@pytest.mark.parametrize(
    "module", ["agents.routing", "agents.run_plan", "agents.decider", "jobs.fix_plans"]
)
def test_the_old_paths_code_is_gone_not_skipped(module: str) -> None:
    assert importlib.util.find_spec(module) is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "next_tool"),
    [(name, "write_plan") for name in sorted(RETIRED)]
    + [("start_scene_agent", "file_scene_change"), ("pass_note", "file_scene_change")],
)
def test_restarting_an_unfinished_retired_call_finishes_without_running_it(
    name: str, next_tool: str, fake_model: FakeModel
) -> None:
    session = Session.objects.create()
    call = ToolCall.objects.create(
        session=session, agent=PRODUCER.name, tool=name, call_id="prior-call", arguments={}
    )

    settle(PRODUCER, call, restarted=True)

    call.refresh_from_db()
    assert call.finished and call.answer == "cant"
    assert next_tool in call.result
    assert not fake_model.asked


@pytest.mark.django_db
def test_restarting_a_committed_retired_call_keeps_the_previous_result() -> None:
    session = Session.objects.create()
    call = ToolCall.objects.create(
        session=session,
        agent=PRODUCER.name,
        tool="plan_ad",
        call_id="prior-call",
        arguments={},
        answer="made",
        result="Prior plan was saved.",
    )

    settle(PRODUCER, call, restarted=True)

    call.refresh_from_db()
    assert call.finished and call.answer == "made"
    assert call.result == "Prior plan was saved."
