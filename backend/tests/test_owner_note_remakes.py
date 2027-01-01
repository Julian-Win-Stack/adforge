"""Owner-note remakes use the same clip checks as the first clip (#693)."""

from collections.abc import Callable

import pytest
from django.db.models.signals import post_save
from rest_framework.test import APIClient

from agents import tasks
from agents.models import AskedChange, AskedChangeFiling
from gateway.fake import FakeModel, turn
from jobs.models import AgentFixTry, ProducedItem, Scene, SceneStep

from .conftest import HeldSteps, ScriptedProducer, WorkerStopped, paid_for, results_of
from .scene_script import make_scene_clip
from .test_fix_redesign_end_to_end import filed_note
from .test_one_agent_film import film, keep
from .test_one_agent_scene_pictures import draw, recent_results
from .test_producer_broll import checked  # noqa: F401 (a fixture)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("checked")]


def _filming(number: int, fake_model: FakeModel) -> tuple[str, dict[str, object]]:
    line = Scene.objects.get(number=number).line
    if line:
        fake_model.respond("transcribe_line", {"text": line})
    return film(number, owner_asked=True)


def test_an_owner_note_remake_passes_on_the_clip_judge_alone(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    make_scene_clip(fake_model, steps, say)
    old = ProducedItem.objects.get(kind="clip", scene__number=2)
    assert old.ruling is not None
    old_pictures = old.ruling["pictures"]
    old_keys = {p["key"] for name in ("sides", "frames") for p in old_pictures[name]}
    before = len(fake_model.asked)

    note = "Pour from the right this time."
    producer.told(note, filed_note(2, note, note), draw(2, description=note), "Drawing the change.")
    producer.steps_run()
    producer.told("Film the new view.", _filming(2, fake_model))
    producer.steps_run()
    result = recent_results(fake_model)[-1]
    producer.told("Keep the new view.", keep(2))

    remake = AgentFixTry.objects.latest("pk")
    assert remake.passed and remake.fix_check is None
    assert result.pictures
    assert "pass" in result.text.lower()
    assert "Whether the owner's change is made" not in result.text
    assert remake.clip is not None and remake.clip.ruling is not None
    assert remake.clip.ruling["checks"] == {"product": "pass", "pass_through": "pass"}
    assert "compared_with" not in remake.clip.ruling
    assert old.ruling == ProducedItem.objects.get(pk=old.pk).ruling
    judges = [r for r in fake_model.asked[before:] if r.purpose.startswith("check_clip_")]
    assert {r.purpose for r in judges} == {
        "check_clip_references",
        "check_clip_product",
        "check_clip_pass_through",
        "check_clip_turn",
    }
    for request in judges:
        assert not old_keys.intersection(image.key for image in request.images)
        assert "owner_change" not in request.output.model_fields
        assert not {"owner_change", "owner_quotes", "producer_instruction"}.intersection(
            request.handoff.model_dump()
        )
    assert "check_clip_motion" not in paid_for()
    card = next(c for c in api.get(f"/api/sessions/{session_id}/scenes/").json() if c["scene"] == 2)
    assert card["versions"][-1]["verdict"] == "pass"
    filing = AskedChangeFiling.objects.get()
    assert filing.owner_message.text == note and filing.runs.get().kept == remake.clip


def test_a_note_about_matching_two_scenes_passes_both_remakes(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    """One clip need not prove what the other scene shows (#684)."""
    fake_model.answer_unscripted("produce", lambda _: turn())
    for number in (2, 3):
        make_scene_clip(fake_model, steps, say, scene=number)
    first_clips = set(ProducedItem.objects.filter(kind="clip").values_list("pk", flat=True))
    note = "Use the same mug at the same desk in scenes 2 and 3: first pour, then sip."
    producer.told(
        note,
        filed_note(2, note, "Pour into the mug at the desk."),
        filed_note(3, note, "Sip from that same mug at that same desk.", asked_change=1),
        [draw(2, description="Pour the tea at the desk."), draw(3, description="Sip at the desk.")],
        "Both pictures are underway.",
    )
    change = AskedChange.objects.get()
    assert set(change.coverage.values_list("scene__number", flat=True)) == {2, 3}
    assert len(steps.held) == 2
    producer.steps_run()
    producer.told("Film both new views.", [_filming(2, fake_model), _filming(3, fake_model)])
    assert len(steps.held) == 2
    producer.steps_run()
    producer.told("Keep both views.", [keep(2), keep(3)])

    remakes = AgentFixTry.objects.exclude(clip_id__in=first_clips).order_by("pk")
    assert [row.passed for row in remakes] == [True, True]
    assert all(row.fix_check is None for row in remakes)
    assert "check_clip_motion" not in paid_for()
    assert paid_for().count("make_broll_clip") == 4
    assert all(answer.startswith("Started") for answer in results_of("film")[-2:])
    cards = api.get(f"/api/sessions/{session_id}/scenes/").json()
    assert [c["versions"][-1]["verdict"] for c in cards if c["scene"] in (2, 3)] == ["pass", "pass"]


def test_resuming_an_old_try_ignores_its_stored_fix_check_failure(
    fake_model: FakeModel, producer: ScriptedProducer, steps: HeldSteps, say: Callable[..., None]
) -> None:
    make_scene_clip(fake_model, steps, say)
    quote = "Pour from the right this time."
    producer.told(quote, filed_note(2, quote, quote), draw(2, description=quote))
    producer.steps_run()
    producer.told("Film the new view.", _filming(2, fake_model))

    def stop_after_clip_saved(instance: AgentFixTry, **_: object) -> None:
        if instance.clip_id is not None:
            raise WorkerStopped()

    post_save.connect(stop_after_clip_saved, sender=AgentFixTry)
    try:
        with pytest.raises(WorkerStopped):
            steps.run_next()
    finally:
        post_save.disconnect(stop_after_clip_saved, sender=AgentFixTry)
    saved = AgentFixTry.objects.latest("pk")
    # The previous judge used to store a separate verdict for the requested change.
    stored = {"verdict": "failed", "reason": "The change was not made."}
    AgentFixTry.objects.filter(pk=saved.pk).update(fix_check=stored)
    fake_model.answer_unscripted("produce", lambda _: turn(says="The scene is ready."))

    tasks.carry_on_after_the_worker_starts()
    steps.run_held()

    saved.refresh_from_db()
    assert saved.passed and saved.fix_check == stored
    assert saved.step is not None and saved.step.status == SceneStep.Status.FINISHED
    report = recent_results(fake_model)[-1].text
    assert "pass" in report.lower()
    assert "Whether the owner's change is made" not in report
    assert paid_for().count("make_broll_clip") == 2
    assert "check_clip_motion" not in paid_for()
