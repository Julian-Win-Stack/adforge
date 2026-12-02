"""Numbered ads sharing one chat and Product."""

from collections.abc import Callable

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents.models import ToolCall
from agents.owner_quotes import check_session_quotes
from agents.tasks import run_scene_step, wake_producer
from chat.models import Message, Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import BlockedBySafetyFilter
from jobs import notices, work
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import READABLE, handoffs

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def _clips(job: Job, line: str) -> tuple[ProducedItem, ProducedItem]:
    scene = job.scenes.create(number=1, line=line, status=Scene.Status.FINISHED)
    assert job.session is not None
    call = ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="producer",
        call_id=f"filmed-ad-{job.number}-scene-1",
        tool="start_scene_agent",
        arguments={"scene": 1},
        finished_at=timezone.now(),
    )
    filmed = scene.steps.create(
        tool_call=call,
        kind=SceneStep.Kind.CLIP,
        status=SceneStep.Status.FINISHED,
        **SceneStep.snapshot(scene),
    )
    made = (
        scene.produced.create(
            job=job,
            step=filmed,
            kind=ProducedItem.Kind.CLIP,
            version=1,
            file=f"ad-{job.number}-first.mp4",
        ),
        scene.produced.create(
            job=job,
            step=filmed,
            kind=ProducedItem.Kind.CLIP,
            version=2,
            file=f"ad-{job.number}-second.mp4",
            ruling={"verdict": "unsure"},
        ),
    )
    return made


def test_a_chat_lists_both_ads_and_uses_the_clip_on_the_named_card(
    api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    session = Session.objects.get(pk=session_id)
    first = Job.start(session)
    second = Job.start(session)
    _, first_clip = _clips(first, "The mug keeps your coffee warm.")
    earlier_second, later_second = _clips(second, "The mug is made from stoneware.")
    path = f"/api/sessions/{session_id}/scenes/"
    rows = api.get(path).json()
    assert [(row["ad"], row["scene"]) for row in rows] == [(1, 1), (2, 1)]
    assert [row["versions"][-1]["clip"] for row in rows] == [first_clip.pk, later_second.pk]
    first_card = rows[0]

    right = {"clip": later_second.pk, "choice": "right"}
    assert api.post(f"{path}1/check/", right, format="json").status_code == 404
    checked = api.post(f"{path}1/check/?ad=2", right, format="json")
    assert checked.status_code == 200, checked.json()
    assert checked.json()["versions"][-1]["owner_check"] == "right"

    fake_model.respond("produce", turn(says="I kept the first clip for ad two."))
    used = api.post(f"{path}1/use/?ad=2", {"version": 1}, format="json")
    assert used.status_code == 200, used.json()
    rows = api.get(path).json()
    assert rows[0] == first_card
    assert [row["clip"] for row in rows[1]["versions"] if row["in_ad"]] == [earlier_second.pk]


def test_the_producer_sees_the_shared_page_and_each_ads_own_plan_and_versions(
    session_id: str, fake_model: FakeModel, say: Callable[..., None]
) -> None:
    session = Session.objects.get(pk=session_id)
    first = Job.start(session)
    second = Job.start(session)
    first.product.page_text = "The shop lists a twelve-ounce stoneware mug."
    first.product.save(update_fields=["page_text"])
    for job, title, line in [
        (first, "Coffee at home", "Meet the mug for your morning coffee."),
        (second, "An afternoon break", "Pour yourself a warm cup of tea."),
    ]:
        job.chosen_plan = {"idea": {"title": title}}
        job.save(update_fields=["chosen_plan"])
        _clips(job, line)
    fake_model.respond("produce", turn(says="Both ads have two versions of scene one."))

    say("What have we made for the two ads?")

    snapshot = handoffs("produce")[-1]["snapshot"]
    assert snapshot.count(first.product.page_text) == 1
    first_ad, second_ad = snapshot.split("Ad 2 (An afternoon break)", 1)
    assert "Ad 1 (Coffee at home)" in first_ad
    assert "Meet the mug for your morning coffee." in first_ad
    assert "Pour yourself a warm cup of tea." in second_ad
    for ad in (first_ad, second_ad):
        assert "v1" in ad and "v2" in ad


def _step(job: Job, session: Session) -> SceneStep:
    scene = job.scenes.create(number=1, line="The mug is made of durable stoneware.")
    call = ToolCall.objects.create(
        session=session,
        job=job,
        agent="producer",
        call_id=f"ad-{job.number}-scene-1",
        tool="start_scene_agent",
        arguments={"scene": 1},
        result="Started the scene agent.",
        finished_at=timezone.now(),
    )
    return scene.steps.create(tool_call=call, kind=SceneStep.Kind.STARTING_PICTURE, line=scene.line)


def test_the_producer_takes_a_turn_when_the_last_step_of_a_different_ad_finishes(
    session_id: str, fake_model: FakeModel, say: Callable[..., None]
) -> None:
    session = Session.objects.get(pk=session_id)
    first = _step(Job.start(session), session)
    second = _step(Job.start(session), session)
    result = "The scene agent made the starting picture."

    def finished() -> None:
        # The finishing worker commits its result while the Producer is taking a turn.
        second.status = SceneStep.Status.FINISHED
        second.finished_at = timezone.now()
        second.result = result
        second.save(update_fields=["status", "finished_at", "result"])
        wake_producer(session_id)

    fake_model.respond(
        "produce",
        meanwhile(finished, turn(says="Both ads are underway.")),
        turn(says="The picture for ad two is ready."),
    )
    say("How are the ads going?")

    seen = handoffs("produce")
    assert len(seen) == 2
    told = [entry["text"] for entry in seen[-1]["conversation"] if entry["kind"] == "step_finished"]
    assert len(told) == 1
    assert "ad 2, scene 1" in told[0].lower() and result in told[0]
    first.refresh_from_db()
    assert first.status == SceneStep.Status.RUNNING


def test_finishing_the_first_ad_does_not_hide_the_second_ads_unmade_scene(
    session_id: str, fake_model: FakeModel, say: Callable[..., None], settings: Settings
) -> None:
    settings.PRODUCER_MOST_NUDGES = 1
    session = Session.objects.get(pk=session_id)
    _clips(Job.start(session), "This mug keeps your coffee warm.")
    Job.start(session).scenes.create(number=1, line="This is the mug for the afternoon.")
    fake_model.respond(
        "produce",
        turn(says="The first ad is ready."),
        turn(says="I have the second ad's first scene left to film."),
    )

    say("How are the ads going?")

    turns = handoffs("produce")
    assert len(turns) == 2
    [left] = [
        entry["text"] for entry in turns[-1]["conversation"] if entry["kind"] == "step_finished"
    ]
    assert "ad 2, scene 1" in left.lower() and "clip" in left.lower()


@pytest.mark.parametrize(
    "barrier", ["running", "ad question", "Product question", "optional Product card"]
)
def test_only_shared_barriers_hold_the_idle_ad(
    barrier: str,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    settings: Settings,
) -> None:
    settings.PRODUCER_MOST_NUDGES = 2
    session = Session.objects.get(pk=session_id)
    first = Job.start(session)
    Job.start(session).scenes.create(number=1, line="A mug for the afternoon.")

    def something_to_wait_for() -> None:
        if barrier in {"running", "optional Product card"}:
            _step(first, session)
            if barrier == "optional Product card":
                notices.post_notice(
                    first.product,
                    notices.PRODUCT_CARD_FAILED,
                    "Scenes will be drawn without a known product size.",
                    Message.Level.PROBLEM,
                )
            return
        first.scenes.create(number=1, line="A mug for the morning.")
        kind = (
            notices.NO_PRODUCT_PHOTO
            if barrier == "Product question"
            else notices.PRODUCT_OPTION_WITHOUT_PHOTO
        )
        notices.post_notice(first, kind, "Could you send another photo?", Message.Level.INFO)

    fake_model.respond(
        "produce",
        meanwhile(something_to_wait_for, turn(says="I am working through the ads.")),
        turn(says="I can work on the second ad's first scene."),
    )
    say("Can you carry on?")

    given = handoffs("produce")
    if barrier == "Product question":
        assert len(given) == 1
        return
    assert len(given) == 2
    [left] = [
        entry["text"] for entry in given[-1]["conversation"] if entry["kind"] == "step_finished"
    ]
    assert "ad 2, scene 1" in left.lower() and "ad 1" not in left.lower()


@pytest.mark.parametrize("ads", [1, 2])
def test_the_producer_gets_explicit_ad_context_without_changing_the_owners_words(
    ads: int, api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    session = Session.objects.get(pk=session_id)
    for _ in range(ads):
        Job.start(session)
    words = "Let the handle face left."
    fake_model.respond("produce", turn(says="I'll change the handle."))

    sent = api.post(
        f"/api/sessions/{session_id}/messages/", {"ad": ads, "text": words}, format="json"
    )

    assert sent.status_code == 201, sent.json()
    conversation = handoffs("produce")[-1]["conversation"]
    assert [each["text"] for each in conversation if each.get("by") == "user"] == [words]
    scoped = [each["text"] for each in conversation if each["kind"] == "step_finished"]
    if ads == 2:
        assert len(scoped) == 1 and "ad 2" in scoped[0].lower()
    else:
        assert not scoped
    [quote] = check_session_quotes(session, [words])
    assert quote.message.text == quote.text == words


def test_a_failed_step_in_the_second_ad_wakes_the_producer_with_its_ad_and_scene(
    api: APIClient, session_id: str, fake_model: FakeModel
) -> None:
    session = Session.objects.get(pk=session_id)
    _step(Job.start(session), session)
    second = _step(Job.start(session), session)
    fake_model.respond("produce", turn(says="I need a different approach for ad two."))

    # This persisted step predates scene agents and is failed by the current worker.
    run_scene_step(second.pk)

    [turn_taken] = handoffs("produce")
    [failure] = [
        entry["text"] for entry in turn_taken["conversation"] if entry["kind"] == "step_finished"
    ]
    assert "background step failed" in failure.lower()
    assert "ad 2, scene 1" in failure.lower()
    rows = api.get(f"/api/sessions/{session_id}/messages/").json()
    [ended] = [row for row in rows if row["step"] is not None]
    assert ended["ad"] == ended["step"]["ad"] == 2


def test_the_ad_number_travels_with_the_work_shown_in_chat(api: APIClient, session_id: str) -> None:
    session = Session.objects.get(pk=session_id)
    Job.start(session)
    second = Job.start(session)
    picture = second.produced.create(kind=ProducedItem.Kind.PERSON_IN_ROOM, file="person.png")

    work.show_once(second, [picture])

    [shown] = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert shown["ad"] == shown["attachments"][0]["ad"] == 2


def test_chat_notices_are_kept_before_it_has_an_ad(
    api: APIClient,
    session_id: str,
    settings: Settings,
    fake_model: FakeModel,
    say: Callable[..., None],
    product_page_url: str,
) -> None:
    settings.PRODUCER_FILTER_RETRY_SECONDS = []
    fake_model.respond("produce", BlockedBySafetyFilter("AI service refused the first turn"))

    say("Can you help me make an ad?")

    path = f"/api/sessions/{session_id}/"
    warnings = api.get(f"{path}warnings/").json()
    by_kind = {warning["kind"]: warning["text"] for warning in warnings}
    visible = [
        item["text"] for item in api.get(f"{path}messages/").json() if item["role"] == "notice"
    ]
    assert by_kind[notices.AD_BLOCKED_BY_FILTER.name] in visible
    assert by_kind[notices.PRODUCER_GAVE_UP.name] not in visible
    assert not Job.objects.exists()

    fake_model.respond("check_page", READABLE)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})]),
        turn(says="I read the product page."),
    )
    say(product_page_url)
    first = Job.objects.get()
    assert first.product.product_url == product_page_url
    assert by_kind[notices.AD_BLOCKED_BY_FILTER.name] in [
        warning["text"] for warning in first.product.warnings
    ]
