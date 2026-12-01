"""Long lines and fact findings stay visible together, including on a worker restart."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel
from jobs.models import Job

from .conftest import facts_ok, paid_for, results_of
from .test_h3_planning import h3_plan, script_historical_plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("historical_planning_tools"),
]

LONG = " ".join(["mug"] * 40)


def test_a_long_line_and_an_unsupported_claim_are_both_reported(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    from .test_producer_checks import failing

    plan = h3_plan()
    plan["plan"]["scenes"][1]["line"] = LONG
    script_historical_plan(fake_model, product_page_url, plan, checks=True)
    fake_model.respond("fact_check", failing(2, "The page gives no such claim.", passing=(1, 3)))

    say(product_page_url)

    assert paid_for().count("fact_check") == 1
    assert "rewrite_line" not in paid_for()
    assert "make_broll_clip" not in paid_for()
    assert Job.objects.get().scenes.get(number=2).line == LONG
    result = results_of("run_planning_checks")[-1]
    assert "The page gives no such claim." in result
    assert "more than 14 seconds to say" in result


def test_an_interrupted_fact_check_resumes_and_reports_the_original_long_line(
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    from agents.tasks import restart_dead_producers

    from .test_producer_restarts import WorkerStopped, the_producer_died

    plan = h3_plan()
    plan["plan"]["scenes"][1]["line"] = LONG
    script_historical_plan(fake_model, product_page_url, plan, checks=True)
    fake_model.respond("fact_check", WorkerStopped(), facts_ok(1, 2, 3))

    with pytest.raises(WorkerStopped):
        say(product_page_url)

    assert Job.objects.get().scenes.get(number=2).line == LONG
    the_producer_died(session_id)
    restart_dead_producers()

    assert "shorten_line" not in {request.purpose for request in fake_model.asked}
    assert Job.objects.get().scenes.get(number=2).fact_checked
    assert "more than 14 seconds to say" in results_of("run_planning_checks")[-1]
    assert "make_broll_clip" not in paid_for()
