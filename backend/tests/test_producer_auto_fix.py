"""The Producer judges and selects clips, and archived fixing records stay readable."""

from collections.abc import Callable
from typing import Any

import pytest
from pytest_django import Settings
from rest_framework.test import APIClient

from agents import tasks
from chat.models import Message
from gateway.fake import FakeModel, turn
from gateway.types import ClipFailed
from jobs import notices, work
from jobs.models import ProducedItem, Scene, SceneStep
from jobs.notices import post_notice

from .conftest import (
    CLIP_PRODUCT_OK,
    HeldSteps,
    ScriptedProducer,
    WorkerStopped,
    chat,
    paid_for,
    recorded,
    results_of,
)
from .legacy_records import (
    legacy_assemble_through_the_chat as legacy_assemble_through_the_chat,
)  # noqa: F401
from .legacy_records import (
    legacy_clip_of_scene_2 as legacy_clip_of_scene_2,
)
from .legacy_records import seed_legacy_fix
from .test_producer_broll import checked  # noqa: F401 (historical fixture)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

FLOATS = "The teapot rises at 1.2 s with no hand on it. A real one stays on the bench."
SPINS = "The mug spins at 2 s and shows its back. A real one keeps its front to the camera."
REMADE = "A hand tips the teapot and tea pours into the mug while the teapot stays in the hand."
REMADE_AGAIN = "A hand holds the teapot by its handle and pours tea into the mug."


def failing(problem: str) -> dict[str, Any]:
    """PRODUCT's answer when it sees a fault."""
    return {**CLIP_PRODUCT_OK, "verdict": "fail", "fault": problem}


def clip_of_scene_2(fake_model: FakeModel, steps: HeldSteps, say: Callable[..., None]) -> SceneStep:
    """Compatibility name for the explicitly historical scene-2 clip fixture."""
    return legacy_clip_of_scene_2(fake_model, steps, say)


def labels() -> list[str]:
    return [version.label for version in work.versions(Scene.objects.get(number=2))]


@pytest.fixture
def direct_plan(producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str) -> None:
    from .test_scene_pictures import PICTURE_PASSES
    from .test_write_plan import plan, write_through_chat

    write_through_chat(producer, fake_model, product_page_url, plan())
    producer.told("Make the portrait.", ("create_person", {"name": "presenter"}), "Portrait ready.")
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


def queue_direct_clip(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    *,
    scene: int = 2,
    description: str = "The camera tracks the hand as the product comes into view.",
) -> None:
    """Tell the Producer to draw a fresh picture and start filming it."""
    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw

    line = Scene.objects.get(number=scene).line
    fake_model.answer_unscripted("transcribe_line", lambda _: {"text": line})
    producer.told("Draw the scene.", draw(scene, description=description), "Drawing the scene.")
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    producer.steps.run_next()
    producer.told(
        "Film the scene from that picture.", film(scene, description=description), "Filming."
    )
    assert results_of("film")[-1].startswith("Started")


def keep_direct_clip(producer: ScriptedProducer, scene: int, attempt: int) -> None:
    from .test_one_agent_film import keep

    producer.told("Keep this take.", keep(scene, **{"try": attempt}), "I kept the clip.")
    assert results_of("keep_clip")[-1].startswith(f"Kept try {attempt}")


# Historical fixing-agent fixtures imported by old-record card and round tests.
def historical_ruling(problem: str | None = None) -> dict[str, Any]:
    """An already-stored ruling from before #350, never re-settled by today's judge."""
    from .test_clip_judge import motion

    answer = motion(real_motion=problem) if problem else motion()
    return {
        "verdict": "fail" if problem else "pass",
        "checks": {
            "product": "pass",
            **{
                key: answer[key]["verdict"]
                for key in ("real_motion", "sudden_change", "does_what_was_ordered")
            },
        },
        "failed_answers": 1 if problem else 0,
        "failures": [{"check": "motion", "ask": 1, "problems": [problem], "answer": answer}]
        if problem
        else [],
        "answers": {"product": [CLIP_PRODUCT_OK], "motion": [answer]},
    }


@pytest.fixture
def remade_once(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> SceneStep:
    """A recorded historical failed first clip and one successful old-agent try."""
    step = legacy_clip_of_scene_2(fake_model, steps, say)
    seed_legacy_fix(
        step,
        prompts=[REMADE],
        rulings=[historical_ruling()],
        first_ruling=historical_ruling(FLOATS),
    )
    return step


@pytest.fixture
def remade_twice(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> SceneStep:
    """Recorded historical failed tries, with the last kept and first marked as its pick."""
    step = legacy_clip_of_scene_2(fake_model, steps, say)
    seed_legacy_fix(
        step,
        tries=2,
        prompts=[REMADE, REMADE_AGAIN],
        rulings=[historical_ruling(SPINS), historical_ruling(SPINS)],
        first_ruling=historical_ruling(FLOATS),
        picked=1,
        reason="Every try kept the same fault.",
    )
    return step


def test_a_failed_take_and_its_replacement_each_keep_their_picture_and_judge_result(
    direct_plan: None,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    api: APIClient,
) -> None:
    from .test_one_agent_scene_pictures import recent_results

    fake_model.respond("check_clip_product", failing(FLOATS))
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    first = recent_results(fake_model)[-1]
    assert FLOATS in first.text and first.pictures
    assert "cost" not in first.text.lower()
    queue_direct_clip(producer, fake_model, description=REMADE)
    producer.steps.run_next()
    keep_direct_clip(producer, 2, 2)

    card = next(
        row
        for row in api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
        if row["scene"] == 2
    )
    assert [each["verdict"] for each in card["versions"]] == ["fail", "pass"]
    assert [each["in_ad"] for each in card["versions"]] == [False, True]
    assert len({each["picture"] for each in card["versions"]}) == 2
    assert all(each["sent"]["mode"] == "start_frame" for each in card["versions"])
    assert all(each["sent"]["pictures"] == [] for each in card["versions"])
    assert paid_for().count("draw_scene_picture") == 2
    assert paid_for().count("make_broll_clip") == 2
    assert not {"rewrite_clip_prompt", "remake_clip_prompt", "fix_scene"} & set(paid_for())


@pytest.mark.parametrize("checks", [True, False], ids=["checks on", "checks off"])
def test_a_talking_take_is_transcribed_and_can_be_kept_without_a_second_film(
    direct_plan: None,
    producer: ScriptedProducer,
    fake_model: FakeModel,
    settings: Settings,
    checks: bool,
) -> None:
    settings.QUALITY_CHECKS = checks
    queue_direct_clip(producer, fake_model, scene=1)
    producer.steps.run_next()
    keep_direct_clip(producer, 1, 1)
    paid = paid_for()
    assert paid.count("draw_scene_picture") == paid.count("make_broll_clip") == 1
    assert paid.count("transcribe_line") == 1
    assert ("check_clip_pass_through" in paid) is checks
    assert ("check_scene_picture" in paid) is checks


def test_giving_up_keeps_the_failed_take_on_its_card_without_asking_for_a_photo(
    direct_plan: None, producer: ScriptedProducer, fake_model: FakeModel, api: APIClient
) -> None:
    from .test_one_agent_film import film

    alternative = "Draw a different view from the same photo."
    fake_model.respond("check_clip_product", failing(FLOATS))
    queue_direct_clip(producer, fake_model)
    producer.steps.run_next()
    fake_model.respond("make_clip", ClipFailed("No clip came back for the second take."))
    producer.told("Film another take.", film(2), turn())
    producer.steps.run_next()
    producer.told(
        "Can you use another shot?",
        ("give_up", {"scene": 2, "reason": "A needed side is unseen.", "alternative": alternative}),
        "I'll try a different view.",
    )
    result = results_of("give_up")[-1]
    assert alternative in result and "ended without a new clip" in result
    assert "send a photo" not in str(chat(api, producer.session_id))
    assert any("ended without a new clip" in text for _, text in recorded(api, producer.session_id))
    card = next(
        row
        for row in api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
        if row["scene"] == 2
    )
    [version] = card["versions"]
    assert version["verdict"] == "fail" and not version["in_ad"]


def test_restart_reads_the_judge_finding_before_the_producer_films_again(
    direct_plan: None, producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    from .test_one_agent_scene_pictures import recent_results

    fake_model.respond("check_clip_product", WorkerStopped(), failing(FLOATS))
    queue_direct_clip(producer, fake_model)
    with pytest.raises(WorkerStopped):
        producer.steps.run_next()
    assert paid_for().count("make_broll_clip") == 1

    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()
    assert paid_for().count("make_broll_clip") == 1
    assert FLOATS in recent_results(fake_model)[-1].text

    queue_direct_clip(producer, fake_model, description=REMADE)
    producer.steps.run_next()
    keep_direct_clip(producer, 2, 2)
    assert paid_for().count("make_broll_clip") == 2


# --- Jobs made before the fixing agent: the old auto-fix's remakes -------------------------

FAILED = {"verdict": "fail", "failed_answers": 2, "failures": [], "checks": {}, "answers": {}}
PASSED = {**FAILED, "verdict": "pass", "failed_answers": 0}


def old_remakes(*rulings: dict[str, Any]) -> list[ProducedItem]:
    """Scene 2's clip, made before the fixing agent: the judge failed it, and the old
    auto-fix (#155) remade it once for each of `rulings`, each remake kept in the clip's own
    step. Gives the first clip and each remake."""
    first = ProducedItem.objects.get(kind="clip", scene__number=2)
    ProducedItem.objects.filter(pk=first.pk).update(ruling=FAILED)
    assert first.scene is not None
    remakes = [
        ProducedItem.objects.create(
            job=first.job,
            scene=first.scene,
            step=first.step,
            kind=ProducedItem.Kind.CLIP,
            version=work._next_version(first.scene, ProducedItem.Kind.CLIP),
            file=first.file,
            seconds=first.seconds,
            made_from=first.made_from,
            picture=first.picture,
            remake=number,
            ruling=ruling,
        )
        for number, ruling in enumerate(rulings, start=1)
    ]
    first.refresh_from_db()
    return [first, *remakes]


def test_an_old_jobs_remakes_are_no_versions_but_the_one_kept(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    clip_of_scene_2(fake_model, steps, say)
    *_, kept = old_remakes(FAILED, PASSED)

    assert labels() == ["v1 first version"]
    assert [version.clip for version in work.versions(Scene.objects.get(number=2))] == [kept]


def test_an_old_jobs_remakes_shown_to_pick_from_are_each_a_version(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    step = clip_of_scene_2(fake_model, steps, say)
    made = old_remakes(FAILED, FAILED)
    post_notice(
        step.scene.job, notices.TRIES_TO_PICK, "Watch them.", Message.Level.INFO, tries_of=step.pk
    )

    assert [version.clip for version in work.versions(Scene.objects.get(number=2))] == made
