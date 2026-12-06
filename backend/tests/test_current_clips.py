"""Clips landing after an owner change stay versions, without finishing stale scenes."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed
from jobs.models import ProducedItem, Scene, SceneStep

from .conftest import HeldSteps, handoffs, paid_for, recorded, results_of
from .legacy_ads import archived_broll_checked  # noqa: F401 (a fixture)
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_pick_from_tries import failed_ad  # noqa: F401
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_scene_pictures import picture_checked  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("change", ["place", "person"])
@pytest.mark.usefixtures("picture_checked")
def test_an_owner_change_while_filming_keeps_the_producer_responsive(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    change: str,
) -> None:
    number = 3 if change == "place" else 1
    words = "Use a kitchen." if change == "place" else "Make her older."
    tool = (
        ("set_place", {"scene": number, "new_place": "A sunny kitchen."})
        if change == "place"
        else ("remake_person", {"remake": "look", "looks": "A woman in her sixties."})
    )

    def change_while_filming() -> dict[str, str]:
        fake_model.respond("produce", turn(calls=[tool]), turn(says="I passed the change on."))
        say(words)
        return {"state": "working"}

    calling(fake_model, say, draw(number))
    run(fake_model, steps)
    if change == "place":
        fake_model.respond("collect_clip", change_while_filming)
    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=number).line})
    calling(fake_model, say, film(number, seconds=7))
    assert results_of("film")[-1].startswith("Started filming"), results_of("film")[-1]
    if change == "person":
        fake_model.respond("produce", turn(calls=[tool]), turn(says="I’ll wait for this clip."))
        say(words)
        assert "finish before changing its cast" in results_of("remake_person")[-1]
    run(fake_model, steps)
    scene = Scene.objects.get(number=number)
    assert scene.status == Scene.Status.PLANNED
    clips = list(scene.produced.filter(kind=ProducedItem.Kind.CLIP))
    assert len(clips) == 1, [event.text for event in recent_results(fake_model)]
    (clip,) = clips
    assert words in str(handoffs("produce"))
    calls = paid_for()
    calling(fake_model, say, keep(number))
    scene.refresh_from_db()
    kept = results_of("keep_clip")[-1]
    if change == "place":
        assert "place changed" in kept
        assert scene.status == Scene.Status.PLANNED
        assert clip.step is not None and clip.step.place != SceneStep.snapshot(scene)["place"]
    else:
        assert kept.startswith("Kept try 1")
        assert scene.status == Scene.Status.FINISHED
    assert paid_for().count("make_broll_clip") == calls.count("make_broll_clip") == 1
    assert not any("tool failed" in text for _, text in recorded(api, session_id))


def test_a_stale_finished_scene_cannot_stop_a_card_swap_or_later_owner_message(
    failed_ad: object,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    from agents.models import SystemNote

    from .conftest import chat
    from .test_pick_from_tries import use_on_card

    # Reproduce an already-bad finished row, before the landing guard was installed.
    Scene.objects.filter(number=1).update(line="The owner changed this line.")
    response = use_on_card(api, session_id, fake_model, 2)
    assert response.status_code == 200
    note = SystemNote.objects.get(kind=SystemNote.Kind.VERSION_USED)
    assert note.assembled
    assert "scene 1 has no up-to-date clip" in note.text.lower()
    assert "Film it again or remove it" in note.text
    fake_model.respond(
        "produce", turn(calls=[("assemble_ad", {})]), turn(says="Scene 1 needs filming again.")
    )
    say("Can you finish the ad?")
    assert "scene 1" in results_of("assemble_ad")[-1].lower()
    assert "Scene 1 needs filming again." in str(chat(api, session_id))
    assert "I had to stop" not in str(chat(api, session_id))
    assert not any("tool failed" in text for _, text in recorded(api, session_id))


@pytest.mark.parametrize("outcome", ["pass", "give_up"])
@pytest.mark.usefixtures("picture_checked")
def test_a_clip_landing_after_an_external_place_change_does_not_finish_the_scene(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    outcome: str,
    sentry_events: list[dict[str, Any]],
) -> None:
    from jobs import work

    from .test_producer_auto_fix import failing

    def concurrent_change() -> dict[str, str]:
        # A place change committed by another worker while this clip was at the provider.
        work.new_scene_place(Scene.objects.get(number=2), "room", "A sunny kitchen.")
        return {"state": "working"}

    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    fake_model.respond("collect_clip", concurrent_change)
    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=2).line})
    if outcome == "give_up":
        fake_model.respond("check_clip_product", failing("The mug has an extra handle."))
    calling(fake_model, say, film(2, seconds=7))
    run(fake_model, steps)
    if outcome == "pass":
        assert "It passes." in recent_results(fake_model)[-1].text
        calling(fake_model, say, keep(2))
        assert "place changed" in results_of("keep_clip")[-1]
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    fake_model.respond("make_clip", ClipFailed("No clip came back for the new place."))
    calling(fake_model, say, film(2, seconds=7))
    run(fake_model, steps)
    calling(
        fake_model,
        say,
        (
            "give_up",
            {"scene": 2, "reason": "The owner moved the scene.", "alternative": "Redraw it."},
        ),
    )
    scene = Scene.objects.get(number=2)
    assert scene.status == Scene.Status.PLANNED
    assert scene.produced.filter(kind="clip").exists()
    assert "ended without a new clip" in results_of("give_up")[-1]
    assert any(
        event["fingerprint"] == ["notice", "scene_clip_not_current"] for event in sentry_events
    )
    assert any(
        "Scene 2 needs filming again" in text and "place changed" in text
        for _, text in recorded(api, session_id)
    )
    assert not any("tool failed" in text for _, text in recorded(api, session_id))


@pytest.mark.usefixtures("picture_checked")
def test_giving_up_cannot_use_a_stale_clip_as_the_earlier_take(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    from jobs import work

    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=2).line})
    calling(fake_model, say, film(2, seconds=7))
    run(fake_model, steps)
    calling(fake_model, say, keep(2))
    assert results_of("keep_clip")[-1].startswith("Kept try 1")

    def move_the_scene() -> dict[str, str]:
        work.new_scene_place(Scene.objects.get(number=2), "room", "A sunny kitchen.")
        return {"state": "working"}

    fake_model.respond("collect_clip", move_the_scene)
    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=2).line})
    calling(fake_model, say, film(2, seconds=7))
    run(fake_model, steps)
    before = recorded(api, session_id)
    calling(
        fake_model,
        say,
        (
            "give_up",
            {"scene": 2, "reason": "The scene moved.", "alternative": "Use the earlier clip."},
        ),
    )

    answer = results_of("give_up")[-1]
    assert "ended without a new clip" in answer
    cards = api.get(f"/api/sessions/{session_id}/scenes/").json()
    card = next(card for card in cards if card["scene"] == 2)
    assert not any(version["in_ad"] for version in card["versions"])
    assert any(
        "ended without a new clip" in line
        for _, line in recorded(api, session_id)
        if (_, line) not in before
    )


def test_legacy_talking_snapshots_stay_usable_until_the_presenter_really_changes(
    failed_ad: object,  # noqa: F811
    fake_model: FakeModel,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    from agents.models import ToolCall

    # Persisted talking plans leave the B-roll face label blank; old snapshots kept no
    # portrait. The existing original file still identifies when its presenter was made.
    shows = "The presenter holds the mug beside her face."
    Scene.objects.filter(number=1).update(shows=shows, person_shown="")
    SceneStep.objects.filter(scene__number=1).update(shows=shows, person_shown="", portrait=None)
    calling(fake_model, say, ("use_version", {"scene": 1, "version": 1}), ("assemble_ad", {}))
    assert not results_of("use_version")[-1].startswith(("Refused:", "Failed:"))
    assert not results_of("assemble_ad")[-1].startswith(("Refused:", "Failed:"))
    cards = api.get(f"/api/sessions/{session_id}/scenes/").json()
    assert any(version["in_ad"] for version in cards[0]["versions"])
    fake_model.respond(
        "produce",
        turn(calls=[("remake_person", {"remake": "look", "looks": "A woman in her sixties."})]),
        turn(says="The new presenter needs new clips."),
    )
    say("Make her older.")
    assert "stale" in ToolCall.objects.filter(tool="remake_person").latest("pk").result
    assert Scene.objects.get(number=1).status == Scene.Status.PLANNED
    calling(fake_model, say, ("use_version", {"scene": 1, "version": 1}))
    assert "old presenter" in results_of("use_version")[-1]
    assert "$" not in results_of("use_version")[-1]
    cards = api.get(f"/api/sessions/{session_id}/scenes/").json()
    assert not any(version["in_ad"] or version["free"] for version in cards[0]["versions"])
    assert not any("tool failed" in text for _, text in recorded(api, session_id))


@pytest.mark.usefixtures("picture_checked")
def test_restoring_a_finished_scene_without_a_clip_records_the_recovery_for_the_developer(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
    sentry_events: list[dict[str, Any]],
) -> None:
    from .conftest import chat

    # An inconsistent old row is restored when a new run gives up before filming.
    Scene.objects.filter(number=2).update(status=Scene.Status.FINISHED)
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    calling(
        fake_model,
        say,
        (
            "give_up",
            {"scene": 2, "reason": "Need another photo.", "alternative": "Use a shop photo."},
        ),
    )
    assert Scene.objects.get(number=2).status == Scene.Status.PLANNED
    warnings = [text for _, text in recorded(api, session_id)]
    recovery = next(text for text in warnings if "restored finished status" in text)
    assert "Scene 2" in recovery and "no clip" in recovery
    assert any(
        event["fingerprint"] == ["notice", "scene_clip_not_current"] for event in sentry_events
    )
    assert recovery not in str(chat(api, session_id))
    assert not any("tool failed" in text for text in warnings)
