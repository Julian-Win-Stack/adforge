"""The shop owner drops an ad from the chat, and brings it back, in their own words (spec
#1192). The Producer drops it with drop_ad, quoting them; code checks the words. A dropped ad
keeps what was made for it, is out of every list of the chat's ads, every tool refuses it,
the Nudge never names it, and its work still finishing is saved without a sound. Driven
through the chat with a scripted Producer and faked paid services."""

from collections.abc import Callable
from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import dropped_ads, tasks
from agents.models import SystemNote, ToolCall
from chat.models import Message, Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter
from jobs.models import Job, ProducedItem, Scene, SceneStep

from .conftest import (
    NO_CHOICES,
    READABLE,
    HeldSteps,
    ScriptedProducer,
    chat,
    checked_plan,
    given_to_the_producer,
    paid_for,
    producer_turns,
    results_of,
)
from .test_page_views_to_pictures import ready  # noqa: F401 (a fixture)
from .test_pause_stops_running_steps import a_draw_that_recolours_first
from .test_plan_card import _answer, _card_shown, _the_card
from .test_producer_broll import calling, checked, instructed  # noqa: F401 (fixtures)
from .test_producer_snapshot import snapshot_given
from .test_scene_pictures import PICTURE_PASSES, picture_checked  # noqa: F401
from .test_write_plan import free_plan_from

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


@pytest.fixture(autouse=True)
def _pictures_pass(fake_model: FakeModel, settings: Settings) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    settings.PRODUCER_MOST_NUDGES = 0


def draw(scene: int, *, ad: int | None = None) -> tuple[str, dict[str, Any]]:
    return (
        "draw_scene_picture",
        {
            "scene": scene,
            "real_size": "The whole mug, about a palm high.",
            "product_words": "none in view",
            "description": f"Scene {scene}'s opening frame.",
            **({"ad": ad} if ad is not None else {}),
        },
    )


@pytest.fixture
def ad_1_planned(producer: ScriptedProducer, product_page_url: str) -> None:
    producer.fake_model.respond("check_page", READABLE)
    producer.told(
        f"Make an ad for {product_page_url}",
        ("read_page", {"link": product_page_url, "target_seconds": None}),
        ("write_plan", free_plan_from(checked_plan())),
        ("create_person", {}),
        ("run_planning_checks", NO_CHOICES),
        "Here's the plan.",
    )


def more_ads(session_id: str, count: int) -> None:
    """The owner accepted more ideas on the card: new ads with nothing planned yet."""
    session = Session.objects.get(pk=session_id)
    for _ in range(count):
        Job.start(session)


def planned_second_ad(session_id: str) -> Job:
    """A second ad with one scene planned, ready to be drawn."""
    job = Job.start(Session.objects.get(pk=session_id))
    job.scenes.create(
        number=1,
        kind=Scene.Kind.BROLL,
        shows="The mug sits on a sunny windowsill.",
        purpose="Show the mug at home.",
        seconds=5,
    )
    return job


def nudges(session_id: str) -> list[str]:
    return list(
        SystemNote.objects.filter(session_id=session_id, kind=SystemNote.Kind.NUDGE).values_list(
            "text", flat=True
        )
    )


def notices_shown(api: APIClient, session_id: str) -> list[str]:
    return [text for role, text in chat(api, session_id) if role == "notice"]


def test_the_owner_drops_two_unwanted_ads_and_the_producer_works_on_only_the_one_left(
    ad_1_planned: None,
    producer: ScriptedProducer,
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    producer.told("Draw scene 1.", draw(1))
    more_ads(session_id, 2)

    producer.told(
        "continue with your work. don't make ad 2 and 3",
        ("drop_ad", {"ads": [2, 3], "owner_words": "don't make ad 2 and 3"}),
        "Ads 2 and 3 are dropped. Ad 1 carries on.",
    )

    assert results_of("drop_ad")[-1].startswith("Dropped ads 2 and 3.")
    assert "Every tool refuses them" in results_of("drop_ad")[-1]
    assert "Ads left in the chat: ad 1." in results_of("drop_ad")[-1]
    assert (
        notices_shown(api, session_id).count(
            "Ads 2 and 3 are dropped. Nothing more is made for them."
        )
        == 1
    )
    # Kept, not deleted.
    assert list(
        Job.with_dropped.filter(session_id=session_id)
        .order_by("number")
        .values_list("number", "dropped_words")
    ) == [(1, ""), (2, "don't make ad 2 and 3"), (3, "don't make ad 2 and 3")]
    # Its next conversation has no section for ads 2 and 3, and the dropped line.
    snapshot = snapshot_given(producer_turns())
    assert dropped_ads.dropped_line(Session.objects.get(pk=session_id)) in snapshot
    assert "Ad 1\n" in snapshot
    assert "Ad 2\n" not in snapshot and "Ad 3\n" not in snapshot


def test_the_nudge_names_only_the_ads_left_and_none_once_the_one_left_is_busy(
    ad_1_planned: None,
    producer: ScriptedProducer,
    steps: HeldSteps,
    session_id: str,
    settings: Settings,
) -> None:
    more_ads(session_id, 2)
    settings.PRODUCER_MOST_NUDGES = 1
    producer.told(
        "don't make ad 2 and 3",
        ("drop_ad", {"ads": [2, 3], "owner_words": "don't make ad 2 and 3"}),
        "Done.",
        # Nudged about ad 1's work, it starts it.
        draw(1),
        "Drawing scene 1.",
    )
    [nudge] = nudges(session_id)
    assert "ad 2" not in nudge and "ad 3" not in nudge

    # With ad 1's work under way and ads 2 and 3 dropped, nothing is idle: no Nudge.
    producer.told("Thanks.", "You're welcome.")
    assert len(nudges(session_id)) == 1


@pytest.mark.parametrize(
    ("words", "refusal"),
    [
        ("make the mug blue", "aren't whole sentences of a message the shop owner typed"),
        ("Plan it", "before"),
        # A fragment can drop what the owner meant: here, "if you can".
        ("the ad", "aren't whole sentences"),
    ],
)
def test_drop_ad_needs_the_owners_own_words_said_after_the_ad_was_started(
    ad_1_planned: None,
    producer: ScriptedProducer,
    session_id: str,
    words: str,
    refusal: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    Message.objects.create(session=session, role=Message.Role.USER, text="Plan it", seq=1000)
    more_ads(session_id, 1)

    producer.told(
        "Finish the ad if you can.",
        ("drop_ad", {"ads": [2], "owner_words": words}),
        "I can't drop it.",
    )

    assert refusal in results_of("drop_ad")[-1]
    assert not Job.with_dropped.filter(dropped_at__isnull=False).exists()


def test_words_from_a_plan_card_answer_do_not_drop_an_ad(
    producer: ScriptedProducer, product_page_url: str, api: APIClient, session_id: str
) -> None:
    _card_shown(producer, product_page_url)
    card = _the_card(api, session_id)["id"]
    producer.fake_model.respond("produce", turn(says="On it."))
    assert _answer(api, session_id, card, ideas=[0, 1]).status_code == 201
    answer = Message.objects.get(answers_plan_card__isnull=False, role=Message.Role.USER)
    words = answer.text.splitlines()[-1]

    producer.told("Thanks.", ("drop_ad", {"ads": [2], "owner_words": words}), "I can't drop it.")

    assert "aren't whole sentences of a message the shop owner typed" in results_of("drop_ad")[-1]
    assert Session.objects.get(pk=session_id).jobs.count() == 2


def test_drop_ad_refuses_an_unknown_ad(
    ad_1_planned: None, producer: ScriptedProducer, session_id: str
) -> None:
    more_ads(session_id, 1)
    producer.told("Drop ad 7.", ("drop_ad", {"ads": [7], "owner_words": "Drop ad 7."}), "Hm.")

    assert results_of("drop_ad")[-1] == "Refused: this chat has no ad 7. Nothing was done."


def test_an_already_dropped_ad_does_not_stop_dropping_another(
    ad_1_planned: None, producer: ScriptedProducer, session_id: str
) -> None:
    more_ads(session_id, 2)
    producer.told("Drop ad 2.", ("drop_ad", {"ads": [2], "owner_words": "Drop ad 2."}), "Done.")
    first_drop = Job.with_dropped.get(session_id=session_id, number=2).dropped_at
    notices = Message.objects.filter(session_id=session_id, role=Message.Role.NOTICE).count()
    producer.told(
        "Which ads are left?",
        ("drop_ad", {"ads": [2, 2], "owner_words": "Words the owner never said."}),
        "Ad 2 is already gone.",
    )
    noop = ToolCall.objects.filter(tool="drop_ad").latest("id")
    assert (noop.answer, noop.result) == ("made", "Ad 2 was dropped already. Nothing changed.")
    assert (
        Message.objects.filter(session_id=session_id, role=Message.Role.NOTICE).count() == notices
    )
    assert Job.with_dropped.get(session_id=session_id, number=2).dropped_at == first_drop

    producer.told(
        "Drop ad 3.",
        ("drop_ad", {"ads": [2, 3], "owner_words": "Drop ad 3."}),
        "Done.",
    )
    assert results_of("drop_ad")[-1].startswith("Ad 2 was dropped already. Dropped ad 3.")
    assert Job.with_dropped.get(session_id=session_id, number=2).dropped_at == first_drop
    assert Job.with_dropped.get(session_id=session_id, number=3).dropped_at is not None


def test_every_tool_refuses_a_dropped_ad_also_from_a_turn_begun_before_the_drop(
    ad_1_planned: None,
    producer: ScriptedProducer,
    steps: HeldSteps,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
) -> None:
    planned_second_ad(session_id)
    producer.told(
        "skip ad 2", ("drop_ad", {"ads": [2], "owner_words": "skip ad 2"}), "Dropped ad 2."
    )
    producer.told("Draw ad 2.", draw(1, ad=2), "I can't.")
    assert "ad 2 was dropped at the shop owner's word" in results_of("draw_scene_picture")[-1]
    assert "bring_back_ad" in results_of("draw_scene_picture")[-1]

    # A turn that began while ad 2 was in the chat lands after it was dropped.
    Job.with_dropped.filter(number=2).update(dropped_at=None, dropped_words="")

    def dropped_meanwhile() -> None:
        Job.with_dropped.filter(number=2).update(
            dropped_at=timezone.now(), dropped_words="skip ad 2"
        )

    fake_model.respond(
        "produce",
        meanwhile(dropped_meanwhile, turn(calls=[draw(1, ad=2)])),
        turn(says="I can't."),
    )
    say("Go on.")

    assert "was dropped" in results_of("draw_scene_picture")[-1]
    assert not SceneStep.objects.filter(scene__job__number=2).exists()
    assert steps.held == []


def test_a_drop_cancels_waiting_steps_and_saves_a_taken_one_silently(
    ad_1_planned: None,
    producer: ScriptedProducer,
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    more_ads(session_id, 1)
    producer.told("Draw scenes 1 and 2.", [draw(1, ad=1), draw(2, ad=1)])
    first, second = SceneStep.objects.order_by("pk")
    now = timezone.now()
    SceneStep.objects.filter(pk=first.pk).update(taken_at=now, seen_at=now)

    producer.told(
        "stop ad 1, I only want ad 2",
        ("drop_ad", {"ads": [1], "owner_words": "stop ad 1, I only want ad 2"}),
        "Ad 1 is dropped.",
    )
    second.refresh_from_db()
    assert second.status == SceneStep.Status.CANCELLED
    assert second.reason == "The shop owner dropped the ad before a worker took it."
    told = results_of("drop_ad")[-1]
    assert "Cancelled 1 step" in told
    assert "Still finishing" in told and "scene 1" in told

    shown = chat(api, session_id)
    turns = producer_turns()
    # The worker that took it stops before its paid drawing, without a sound.
    SceneStep.objects.filter(pk=first.pk).update(taken_at=None)
    steps.run_held()

    first.refresh_from_db()
    assert first.status == SceneStep.Status.CANCELLED
    assert "dropped" in first.reason
    assert "draw_scene_picture" not in paid_for()
    assert chat(api, session_id) == shown
    assert producer_turns() == turns

    producer.told("How is it going?", "Ad 2 is waiting for its plan.")
    given = given_to_the_producer(producer_turns())
    # Only the app's notes of changing facts (#1423), which never wake it.
    assert all(each.get("passive") for each in given if each.get("kind") == "step_finished")

    # Brought back, the result that finished while it was dropped doesn't wake it: it is in
    # its history as read, and the every-turn state shows it from the rows.
    producer.told(
        "Actually, keep ad 1.",
        ("bring_back_ad", {"ad": 1, "owner_words": "Actually, keep ad 1."}),
        "Ad 1 is back.",
    )
    assert results_of("bring_back_ad")[-1].startswith("Ad 1 is back"), results_of("bring_back_ad")
    first.refresh_from_db()
    assert first.producer_read_at is not None
    assert chat(api, session_id)[-2:] == [("notice", "Ad 1 is back."), ("agent", "Ad 1 is back.")]


def test_numbers_of_dropped_ads_are_never_given_again(
    ad_1_planned: None, producer: ScriptedProducer, session_id: str
) -> None:
    more_ads(session_id, 2)
    producer.told(
        "don't make ad 2 and 3",
        ("drop_ad", {"ads": [2, 3], "owner_words": "don't make ad 2 and 3"}),
        "Dropped.",
    )

    assert Job.start(Session.objects.get(pk=session_id)).number == 4


def test_a_dropped_ad_is_brought_back_on_words_said_after_the_drop(
    ad_1_planned: None,
    producer: ScriptedProducer,
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    planned_second_ad(session_id)
    producer.told("skip ad 2", ("drop_ad", {"ads": [2], "owner_words": "skip ad 2"}), "Done.")
    producer.told(
        "actually, make ad 2 after all",
        ("bring_back_ad", {"ad": 2, "owner_words": "skip ad 2"}),
        ("bring_back_ad", {"ad": 1, "owner_words": "actually, make ad 2 after all"}),
        # A fragment of their sentence isn't their words.
        ("bring_back_ad", {"ad": 2, "owner_words": "make ad 2 after all"}),
        ("bring_back_ad", {"ad": 2, "owner_words": "actually, make ad 2 after all"}),
        draw(1, ad=2),
        "Ad 2 is back.",
    )

    first, not_dropped, fragment, back = results_of("bring_back_ad")
    assert "before" in first
    assert not_dropped == "Ad 1 isn't dropped, so there was nothing to bring back."
    assert ToolCall.objects.filter(tool="bring_back_ad", result=not_dropped, answer="made").exists()
    assert Job.with_dropped.get(session_id=session_id, number=1).dropped_at is None
    assert "whole sentences" in fragment
    assert back.startswith("Ad 2 is back as it was.")
    assert "Ad 2 is back." in notices_shown(api, session_id)
    assert SceneStep.objects.filter(scene__job__number=2).exists()
    assert "Ad 2\n" in snapshot_given(producer_turns())
    assert "Dropped at the shop owner's word" not in snapshot_given(producer_turns())


def test_the_owners_word_after_a_pause_drops_the_ad(
    ad_1_planned: None,
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
) -> None:
    more_ads(session_id, 1)
    pressed = api.post(f"/api/sessions/{session_id}/pause/", {}, format="json")
    assert pressed.status_code == 200
    assert Session.objects.get(pk=session_id).paused_at is not None

    # The pause wakes nobody; the owner's next words do, and the drop runs on them.
    producer.told(
        "drop ad 2",
        ("drop_ad", {"ads": [2], "owner_words": "drop ad 2"}),
        "Ad 2 is dropped.",
    )

    assert results_of("drop_ad")[-1].startswith("Dropped ad 2.")


def test_a_worker_restart_does_not_queue_again_a_dropped_ads_step(
    ad_1_planned: None,
    producer: ScriptedProducer,
    steps: HeldSteps,
    session_id: str,
) -> None:
    more_ads(session_id, 1)
    producer.told("Draw scene 1.", draw(1, ad=1))
    assert SceneStep.objects.exists(), results_of("draw_scene_picture")
    [step] = SceneStep.objects.all()
    now = timezone.now()
    SceneStep.objects.filter(pk=step.pk).update(taken_at=now, seen_at=now)
    producer.told("stop ad 1", ("drop_ad", {"ads": [1], "owner_words": "stop ad 1"}), "Done.")
    steps.held.clear()

    tasks.carry_on_after_the_worker_starts()

    step.refresh_from_db()
    assert step.status == SceneStep.Status.CANCELLED
    assert step.reason == "The worker restarted after the shop owner dropped the ad."
    assert steps.held == []


def test_the_poll_names_the_dropped_ads(
    ad_1_planned: None,
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
) -> None:
    def header() -> str:
        polled = api.get(f"/api/sessions/{session_id}/messages/")
        return str(polled.headers["X-Dropped-Ads"])

    more_ads(session_id, 2)
    assert header() == ""
    producer.told(
        "don't make ad 3 and 2",
        ("drop_ad", {"ads": [3, 2], "owner_words": "don't make ad 3 and 2"}),
        "Dropped.",
    )
    assert header() == "2,3"
    producer.told(
        "ok make 2 and 3 again",
        ("bring_back_ad", {"ad": 2, "owner_words": "ok make 2 and 3 again"}),
        ("bring_back_ad", {"ad": 3, "owner_words": "ok make 2 and 3 again"}),
        "Back.",
    )
    assert header() == ""


def test_owner_actions_treat_a_dropped_ad_as_one_the_chat_does_not_have(
    ad_1_planned: None,
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
) -> None:
    planned_second_ad(session_id)
    producer.told("skip ad 2", ("drop_ad", {"ads": [2], "owner_words": "skip ad 2"}), "Done.")

    for sent in (
        {"text": "Brighter, please.", "ad": 2},
        {"text": "Brighter, please.", "photos": [], "photo_ads": [2], "photo_scenes": [1]},
    ):
        answer = api.post(f"/api/sessions/{session_id}/messages/", sent, format="json")
        assert answer.status_code == 400, answer.json()
    used = api.post(f"/api/sessions/{session_id}/scenes/1/use/?ad=2", {"version": 1}, format="json")
    assert used.status_code == 409
    assert used.json()["detail"] == "This ad has no scene 1."


def dropped_while_drawing(
    fake_model: FakeModel, monkeypatch: pytest.MonkeyPatch, *, then: Exception | None = None
) -> None:
    """Ad 1 is dropped while its paid drawing is out (the drop_ad call of another turn), and
    the drawing then lands, or fails with `then`."""
    edit = fake_model.edit

    def drawn(**asked: Any) -> Any:
        Job.with_dropped.filter(number=1).update(
            dropped_at=timezone.now(), dropped_words="stop ad 1"
        )
        if then is not None:
            raise then
        return edit(**asked)

    monkeypatch.setattr(fake_model, "edit", drawn)


@pytest.mark.parametrize("fails", [False, True], ids=["lands", "fails"])
def test_a_paid_drawing_out_at_the_drop_is_saved_or_failed_without_a_sound(
    ad_1_planned: None,
    producer: ScriptedProducer,
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    monkeypatch: pytest.MonkeyPatch,
    fails: bool,
) -> None:
    more_ads(session_id, 1)
    producer.told("Draw scene 1.", draw(1, ad=1))
    [step] = SceneStep.objects.all()
    shown = chat(api, session_id)
    turns = producer_turns()
    dropped_while_drawing(
        fake_model,
        monkeypatch,
        then=BlockedBySafetyFilter("Refused the picture.") if fails else None,
    )

    steps.run_held()

    step.refresh_from_db()
    assert step.status == (SceneStep.Status.FAILED if fails else SceneStep.Status.FINISHED)
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists() != fails
    assert chat(api, session_id) == shown
    assert producer_turns() == turns


def test_a_worker_restart_still_collects_a_dropped_ads_paid_film(
    ad_1_planned: None,
    producer: ScriptedProducer,
    steps: HeldSteps,
    session_id: str,
) -> None:
    more_ads(session_id, 1)
    producer.told(
        "stop ad 1", ("drop_ad", {"ads": [1], "owner_words": "stop ad 1"}), "Ad 1 is dropped."
    )
    scene = Scene.objects.get(job__number=1, number=1)
    call = ToolCall.objects.get(tool="drop_ad")
    now = timezone.now()
    film = SceneStep.objects.create(
        scene=scene,
        kind=SceneStep.Kind.FILM_SCENE,
        tool_call=call,
        line=scene.line,
        taken_at=now,
        seen_at=now,
    )
    ModelCall.objects.create(
        session_id=session_id,
        tool_call=call,
        purpose="make_broll_clip",
        outcome=ModelCall.Outcome.SUCCEEDED,
        output={"video_id": "paid-1"},
        attempt=1,
        handoff={},
        duration_ms=1,
    )

    tasks.carry_on_after_the_worker_starts()

    film.refresh_from_db()
    assert film.status == SceneStep.Status.RUNNING
    assert film.pk in steps.held


def test_the_owners_word_after_a_pause_brings_the_ad_back(
    ad_1_planned: None,
    producer: ScriptedProducer,
    api: APIClient,
    session_id: str,
) -> None:
    more_ads(session_id, 1)
    producer.told("skip ad 2", ("drop_ad", {"ads": [2], "owner_words": "skip ad 2"}), "Done.")
    assert api.post(f"/api/sessions/{session_id}/pause/", {}, format="json").status_code == 200
    assert Session.objects.get(pk=session_id).paused_at is not None

    producer.told(
        "Bring ad 2 back.",
        ("bring_back_ad", {"ad": 2, "owner_words": "Bring ad 2 back."}),
        "Ad 2 is back.",
    )

    assert results_of("bring_back_ad")[-1].startswith("Ad 2 is back")


@pytest.mark.usefixtures("side_picker_refused")
def test_a_running_step_stops_before_its_next_paid_request_once_its_ad_is_dropped(
    api: APIClient,
    fake_model: FakeModel,
    ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    session_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def dropped_meanwhile() -> None:
        # The drop_ad call of another turn, landing while the recolour is out.
        Job.with_dropped.update(dropped_at=timezone.now(), dropped_words="skip it")

    step = a_draw_that_recolours_first(fake_model, say, monkeypatch, dropped_meanwhile)
    shown_before = chat(api, session_id)
    turns = producer_turns()

    steps.run_held()

    step.refresh_from_db()
    assert "recolour_picture" in paid_for()
    assert "draw_scene_picture" not in paid_for()
    assert step.status == SceneStep.Status.CANCELLED
    assert "dropped" in step.reason
    assert chat(api, session_id) == shown_before
    assert producer_turns() == turns


def test_dropping_an_ad_keeps_the_scene_result_already_given_to_the_producer(
    ad_1_planned: None, producer: ScriptedProducer, session_id: str
) -> None:
    more_ads(session_id, 1)
    producer.told("Draw scene 1 of ad 1.", draw(1, ad=1), "I’m making that picture.")
    producer.woken("The picture for ad 1 is ready.")
    before = given_to_the_producer(producer_turns())
    assert any(item["kind"] == "step_finished" and item.get("pictures") for item in before)

    owner_words = "Drop ad 1."
    producer.told(
        owner_words,
        ("drop_ad", {"ads": [1], "owner_words": owner_words}),
        "Ad 1 is dropped.",
    )
    after = given_to_the_producer(producer_turns())
    assert after[: len(before)] == before
