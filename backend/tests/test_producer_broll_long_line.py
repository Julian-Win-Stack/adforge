"""Planning timing findings through the chat, without a paid review."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel, turn
from jobs.models import Job

from .conftest import paid_for, results_of
from .test_h3_planning import h3_plan, script_historical_plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_an_overlong_line_and_a_plan_shorter_than_the_target_are_both_reported(
    fake_model: FakeModel, product_page_url: str, say: Callable[..., None]
) -> None:
    long_line = " ".join(["mug"] * 40)
    plan = h3_plan()
    plan["plan"]["scenes"][1]["line"] = long_line
    script_historical_plan(fake_model, product_page_url, plan, target=60)
    say(f"Make a 60 second ad for {product_page_url}")
    scene = Job.objects.get().scenes.get(number=2)
    scene.seconds = 5
    scene.save(update_fields=["seconds"])

    fake_model.respond(
        "produce",
        turn(calls=[("run_planning_checks", {})]),
        turn(says="Here is where the timing stands."),
    )
    say("Check the timing.")

    result = results_of("run_planning_checks")[-1]
    assert "more than 14 seconds to say" in result
    assert "short of the 60-second target" in result
    assert all(request.purpose != "fact_check" for request in fake_model.asked)
    assert "rewrite_line" not in paid_for()
    scene.refresh_from_db()
    assert scene.line == long_line
