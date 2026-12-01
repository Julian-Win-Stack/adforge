"""A producer whose worker stopped, started again. A worker can stop at any moment, and
the producer started again carries on from what was written down, without anything being
produced or paid for twice. A test stops the worker at one moment with WorkerStopped, which
nothing catches, as nothing runs after a killed worker."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from django.db import connection, transaction
from django.db.models import Model
from django.db.models.signals import ModelSignal, post_save, pre_save
from rest_framework.test import APIClient

from adforge import file_store
from agents import execution_boundary, tasks
from agents.models import ToolCall
from agents.producer import PRODUCER
from agents.tasks import restart_dead_producers
from chat import messages
from chat.models import Message, Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs.models import Job, ProducedItem, ProductPhoto, Scene
from jobs.work import NO_FIRECRAWL

from .conftest import (
    MISSING_SHOP_LOGO,
    MUG_FRONT,
    MUG_SIDE,
    NO_CHOICES,
    PLAN,
    READABLE,
    a_producer_last_beat,
    chat,
    given_to_the_producer,
    handoffs,
    labelled_by_the_call,
    plan_for_scenes,
    producer_turns,
    recorded,
    results_of,
)

pytestmark = [pytest.mark.django_db(transaction=True)]


class WorkerStopped(BaseException):
    """The worker running the producer was killed."""


@contextmanager
def the_worker_stops(
    signal: ModelSignal,
    sender: type[Model],
    *,
    when: Callable[[Any], bool],
    after_commit: bool = False,
) -> Iterator[None]:
    """Kill the worker the first time `signal` is sent for a `sender` row that `when` picks:
    pre_save to stop it just before the row is written, post_save just after. With
    after_commit, stop once the surrounding transaction commits the row."""

    def die() -> None:
        raise WorkerStopped

    def stop(instance: Any, **_: Any) -> None:
        if when(instance):
            signal.disconnect(stop, sender=sender)
            if after_commit:
                transaction.on_commit(die)
            else:
                die()

    signal.connect(stop, sender=sender, weak=False)
    try:
        yield
    finally:
        signal.disconnect(stop, sender=sender)


def the_producer_died(session_id: str) -> None:
    """The producer's heartbeat has stopped long enough for it to count as dead."""
    a_producer_last_beat(session_id, seconds_before_it_counts_as_dead=-1)


def times_paid_for(purpose: str) -> int:
    """How many calls for `purpose` were paid for, over every producer that ran."""
    return ModelCall.objects.filter(purpose=purpose, outcome=ModelCall.Outcome.SUCCEEDED).count()


@pytest.mark.usefixtures("historical_planning_tools")
def test_a_saved_legacy_planner_checkpoint_reuses_its_paid_answer(
    fake_model: FakeModel,
    page_read: str,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_model.respond("produce", turn(calls=[("plan_ad", {})]))
    fake_model.respond("plan_ad", PLAN)
    with (
        the_worker_stops(
            post_save, ModelCall, when=lambda call: call.purpose == "plan_ad" and call.output
        ),
        pytest.raises(WorkerStopped),
    ):
        say("Plan the ad.")
    checkpoint = ToolCall.objects.get(tool="plan_ad")
    assert checkpoint.finished_at is None
    assert not Job.objects.get().scenes.exists()
    assert times_paid_for("plan_ad") == 1

    messages.add(
        checkpoint.session, role=Message.Role.USER, text="Tell me when the saved plan is ready."
    )
    monkeypatch.setattr(tasks, "PRODUCER", PRODUCER)
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="The saved plan is ready."))
    restart_dead_producers()

    checkpoint.refresh_from_db()
    assert checkpoint.finished and checkpoint.result.startswith("Planned 3 scenes.")
    assert Job.objects.get().scenes.count() == 3
    assert times_paid_for("plan_ad") == 1
    assert "plan_ad" not in {tool.name for tool in fake_model.turns_taken[-1].tools}


def test_an_unoffered_legacy_call_cannot_run_after_a_restart(
    fake_model: FakeModel,
    page_read: str,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def stopped(*args: Any) -> None:
        raise WorkerStopped()

    fake_model.respond("produce", turn(calls=[("plan_ad", {})]))
    with monkeypatch.context() as during_call, pytest.raises(WorkerStopped):
        during_call.setattr(execution_boundary, "before_tool", stopped)
        say("Plan the ad.")
    checkpoint = ToolCall.objects.get(tool="plan_ad")
    assert checkpoint.finished_at is None
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="I'll use the checked plan form."))
    restart_dead_producers()

    checkpoint.refresh_from_db()
    assert checkpoint.finished and checkpoint.answer == "cant"
    assert not Job.objects.get().scenes.exists()
    assert times_paid_for("plan_ad") == 0


def test_a_producer_that_replied_then_died_is_started_again_takes_no_turn_and_stops(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="What would you like an ad for?"))
    say("Hi")
    # It died after replying, before it turned its flag off.
    the_producer_died(session_id)
    # What it would say again, were it wrongly given a turn.
    fake_model.respond("produce", turn(says="What would you like an ad for?"))

    restart_dead_producers()

    assert producer_turns() == 1
    assert chat(api, session_id) == [("user", "Hi"), ("agent", "What would you like an ad for?")]
    assert not Session.objects.get(pk=session_id).producer_running


def test_a_message_sent_as_a_producer_started_again_finds_nothing_to_do_is_answered(
    api: APIClient, fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn(says="What would you like an ad for?"))
    say("Hi")
    the_producer_died(session_id)
    sent = False

    def the_user_sends_a_message_as_it_decides(
        execute: Callable[..., Any], sql: str, *args: Any
    ) -> Any:
        # Just after the producer started again looks up its last turn, to see whether
        # anything has come since: it has read the conversation without this message.
        nonlocal sent
        done = execute(sql, *args)
        if not sent and sql.startswith("SELECT") and '"gateway_modelcall"' in sql:
            sent = True
            say("A mug")
        return done

    fake_model.respond("produce", turn(says="A mug: send me its page."))

    with connection.execute_wrapper(the_user_sends_a_message_as_it_decides):
        restart_dead_producers()

    assert sent
    assert producer_turns() == 2
    assert chat(api, session_id)[-2:] == [
        ("user", "A mug"),
        ("agent", "A mug: send me its page."),
    ]
    assert not Session.objects.get(pk=session_id).producer_running


def test_a_producer_that_died_after_its_tools_finished_takes_the_turn_it_had_left(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})]),
        WorkerStopped(),
    )
    fake_model.respond("check_page", READABLE)
    with pytest.raises(WorkerStopped):
        say(f"Make an ad for {product_page_url}")
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="I read your mug's page."))

    restart_dead_producers()

    assert producer_turns() == 2
    assert times_paid_for("check_page") == 1
    assert chat(api, session_id)[-1] == ("agent", "I read your mug's page.")
    assert not Session.objects.get(pk=session_id).producer_running


def test_a_turn_paid_for_when_the_worker_stopped_is_taken_again_without_paying(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    read_page = ("read_page", {"link": product_page_url, "target_seconds": None})
    fake_model.respond("produce", turn(says="I'll read your mug's page.", calls=[read_page]))
    producer_turn_recorded = the_worker_stops(
        post_save, ModelCall, when=lambda call: call.purpose == "produce"
    )
    with producer_turn_recorded, pytest.raises(WorkerStopped):
        say(f"Make an ad for {product_page_url}")
    the_producer_died(session_id)
    fake_model.respond("check_page", READABLE)
    # Only the turn after it is scripted: paying for the stopped turn again would take this.
    fake_model.respond("produce", turn(says="I read your mug's page."))

    restart_dead_producers()

    # The turn paid for before the worker stopped, and the one after it: paid for as usual.
    assert producer_turns() == 2
    assert times_paid_for("check_page") == 1
    given = given_to_the_producer(2)[-1]
    assert (given["kind"], given["tool"]) == ("tool_use", "read_page")
    assert ToolCall.objects.get().tool == "read_page"
    assert chat(api, session_id) == [
        ("user", f"Make an ad for {product_page_url}"),
        ("agent", "I'll read your mug's page."),
        ("agent", "I read your mug's page."),
    ]
    # What fell back as the page was read is recorded, once each (spec #272).
    assert [text for _, text in recorded(api, session_id)] == [
        NO_FIRECRAWL,
        labelled_by_the_call(2),
        MISSING_SHOP_LOGO[1],
    ]


def test_a_tool_the_worker_stopped_halfway_through_is_finished_without_paying_twice(
    api: APIClient,
    fake_model: FakeModel,
    planned: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond("produce", turn(calls=[("create_person", {})]))
    not_kept = the_worker_stops(pre_save, ProducedItem, when=lambda item: item.kind == "portrait")
    with not_kept, pytest.raises(WorkerStopped):
        say("Make the person")
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="Meet your presenter!"))
    restart_dead_producers()
    assert times_paid_for("draw_person") == 1
    assert times_paid_for("design_voice") == times_paid_for("measure_voice") == 0
    assert ToolCall.objects.get(tool="create_person").finished
    assert list(Job.objects.get().produced.values_list("kind", "version")) == [("portrait", 1)]
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert len([message for message in messages if message["attachments"]]) == 1
    assert chat(api, session_id)[-1] == ("agent", "Meet your presenter!")


def test_a_page_the_worker_stopped_keeping_the_photos_of_is_read_again_without_paying_twice(
    api: APIClient,
    fake_model: FakeModel,
    product_page_url: str,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "produce", turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})])
    )
    # A second check, were the page wrongly paid for again.
    fake_model.respond("check_page", READABLE, READABLE)
    first_photo_kept = the_worker_stops(
        post_save, ProductPhoto, when=lambda photo: True, after_commit=True
    )
    with first_photo_kept, pytest.raises(WorkerStopped):
        say(f"Make an ad for {product_page_url}")
    assert Job.objects.get().photos.count() == 1
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="I read your mug's page."))

    restart_dead_producers()

    assert times_paid_for("check_page") == 1
    # The photo kept before the worker stopped isn't kept a second time.
    photos = Job.objects.get().photos.all()
    assert [(photo.position, file_store.read(photo.file)) for photo in photos] == [
        (1, MUG_FRONT),
        (2, MUG_SIDE),
    ]
    assert results_of("read_page")[-1].endswith("Kept 2 product photos.")
    assert chat(api, session_id)[-1] == ("agent", "I read your mug's page.")


def test_the_portrait_paid_for_but_not_kept_when_the_worker_stopped_is_reused(
    fake_model: FakeModel,
    planned: None,
    session_id: str,
    say: Callable[..., None],
) -> None:
    fake_model.respond("produce", turn(calls=[("create_person", {})]))
    not_kept = the_worker_stops(pre_save, ProducedItem, when=lambda item: item.kind == "portrait")
    with not_kept, pytest.raises(WorkerStopped):
        say("Make the person")
    (paid_for,) = ModelCall.objects.filter(purpose="draw_person").values_list("output", flat=True)
    assert paid_for is not None
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="Meet your presenter!"))
    restart_dead_producers()
    assert times_paid_for("draw_person") == 1
    item = Job.objects.get().produced.get(kind="portrait")
    assert item.file == paid_for["file"]
    assert ToolCall.objects.get(tool="create_person").result.endswith(
        "Their voice will be heard in the clips."
    )


def test_a_fact_check_batch_is_saved_together_and_replayed_after_a_worker_stops(
    fake_model: FakeModel, page_read: str, session_id: str, say: Callable[..., None]
) -> None:
    from .test_h3_planning import h3_plan
    from .test_producer_checks import failing

    plan = h3_plan()
    line = plan["plan"]["scenes"][2]["line"]
    problem = "The price is wrong."
    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", plan_for_scenes(plan))]),
        turn(calls=[("create_person", {})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
    )
    fake_model.respond("fact_check", failing(3, problem, passing=(1, 2)))
    with (
        the_worker_stops(
            post_save, Scene, when=lambda scene: scene.number == 2 and scene.fact_checked
        ),
        pytest.raises(WorkerStopped),
    ):
        say("Plan it and check it")

    assert not Scene.objects.filter(fact_checked=True).exists()
    assert times_paid_for("fact_check") == 1
    the_producer_died(session_id)
    fake_model.respond("produce", turn(says="The last scene's price needs a change."))
    restart_dead_producers()

    (finding,) = results_of("run_planning_checks")
    assert f"Scene 3: {problem}" in finding
    assert Job.objects.get().scenes.get(number=3).line == line
    assert set(Scene.objects.filter(fact_checked=True).values_list("number", flat=True)) == {1, 2}
    (checked,) = handoffs("fact_check")
    assert [given["scene"] for given in checked["lines"]] == [1, 2, 3]
