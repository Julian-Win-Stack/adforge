"""Owner facts, shared-scene changes, and short scripts through the chat (#550)."""

from collections.abc import Callable
from typing import Any

import pytest
from rest_framework.test import APIClient

from gateway.fake import FakeModel, turn
from jobs.models import ProducedItem, Scene
from jobs.pace import h3_clip_seconds
from jobs.plan_edits import scene_plan

from .conftest import HeldSteps, facts_ok, handoffs, results_of
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_owner_steering import saved_line
from .test_producer_broll import calling, checked, run  # noqa: F401
from .test_producer_fixes import shown  # noqa: F401
from .test_producer_plan_edits import owner_says
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import free_scene_from

pytestmark = pytest.mark.django_db(transaction=True)


def _plan_for(number: int, **changes: object) -> dict[str, Any]:
    return free_scene_from(scene_plan(Scene.objects.get(number=number)).model_dump() | changes)


def film_note(
    fake_model: FakeModel, steps: HeldSteps, say: Callable[..., None], scene: int
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    row = Scene.objects.get(number=scene)
    calling(fake_model, say, draw(scene, description=row.shows))
    run(fake_model, steps)
    fake_model.respond("transcribe_line", {"text": row.line})
    calling(fake_model, say, film(scene, seconds=5, description=row.shows, owner_asked=True))
    run(fake_model, steps)


def note(scene: int, words: str) -> tuple[str, dict[str, Any]]:
    return (
        "file_scene_change",
        {"scene": scene, "instruction": words, "quotes": [words], "new_asked_change": words},
    )


def test_an_earlier_owner_correction_reaches_the_scene_fact_check_during_a_later_note(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
) -> None:
    correction = "The mug holds 500 ml, not the 350 ml on our page."
    fake_model.respond("produce", turn(says="I’ll use your corrected size."))
    say(correction)
    later = "Have scene 2 say the corrected size."
    line = "The mug holds five hundred millilitres of your favourite tea at home."
    fake_model.respond("fact_check", facts_ok(2))
    owner_says(
        fake_model,
        say,
        later,
        note(2, later),
        ("edit_scene", {"scene": 2, "scene_plan": _plan_for(2, line=line), "owner_asked": True}),
        ("run_planning_checks", {}),
    )

    assert not results_of("edit_scene")[-1].startswith("Refused:")
    given = handoffs("fact_check")[-1]
    owner_messages = [entry["text"] for entry in given["conversation"] if entry["by"] == "user"]
    assert correction in owner_messages and later in owner_messages
    assert given["lines"][0]["line"] == line
    assert Scene.objects.get(number=2).line == line
    assert not handoffs("rewrite_line")


def test_the_producer_can_read_both_scenes_during_a_shared_change(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
) -> None:
    old = "She sets the mug on a wooden workbench."
    owner_says(
        fake_model,
        say,
        "Put the mug on the wooden workbench in scene 3.",
        ("edit_scene", {"scene": 3, "scene_plan": _plan_for(3, shows=old), "owner_asked": True}),
    )
    words = "In scenes 2 and 3, set the mug on a tile instead of the wooden workbench."
    new = "A hand sets the mug on a tile."
    owner_says(
        fake_model,
        say,
        words,
        note(2, words),
        ("edit_scene", {"scene": 2, "scene_plan": _plan_for(2, shows=new), "owner_asked": True}),
        ("read_ad", {"scene": None}),
    )

    assert words in str(handoffs("produce")[-1])
    assert not results_of("edit_scene")[-1].startswith("Refused:")
    assert all(action in results_of("read_ad")[-1] for action in (old, new))
    assert Scene.objects.get(number=2).shows == new
    assert Scene.objects.get(number=3).shows == old


@pytest.mark.parametrize("number", [2, 3], ids=["broll", "talking"])
def test_an_exact_owner_short_line_passes_planning_change_and_filming_at_the_shortest_clip(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    number: int,
) -> None:
    from .conftest import NO_CHOICES
    from .test_producer_plan_edits import answer_of

    line = "Meet our mug for everyday morning tea."
    owner_says(
        fake_model,
        say,
        f'Scene {number} must say exactly "{line}".',
        (
            "edit_scene",
            {"scene": number, "scene_plan": _plan_for(number, line=line), "owner_asked": True},
        ),
    )
    fake_model.respond("fact_check", facts_ok(number))
    owner_says(fake_model, say, "Check that line.", ("run_planning_checks", NO_CHOICES))
    assert answer_of("run_planning_checks").startswith("The checks passed."), answer_of(
        "run_planning_checks"
    )
    assert not handoffs("lengthen_line")
    words = "Film that exact line."
    owner_says(fake_model, say, words, note(number, words))
    film_note(fake_model, steps, say, number)

    assert Scene.objects.get(number=number).line == line
    assert handoffs("make_broll_clip")[-1]["seconds"] == 5
    assert f"<d>[English] {line}</d>" in handoffs("make_broll_clip")[-1]["prompt"]
    assert not any(answer.startswith("Refused:") for answer in results_of("film"))


def test_checking_an_expanded_ad_keeps_the_owners_exact_short_line(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
) -> None:
    from .conftest import NO_CHOICES
    from .test_producer_plan_edits import answer_of

    own = "Meet our mug for everyday morning tea."
    long = " ".join(["A mug from Kiln & Co for your favourite drink at home."] * 2)
    expanded = {"line": long, "seconds": h3_clip_seconds(len(long.split()))}
    owner_says(
        fake_model,
        say,
        f'Scene 2 says exactly "{own}". Add another product view and expand the other lines.',
        ("edit_scene", {"scene": 1, "scene_plan": _plan_for(1, **expanded), "owner_asked": True}),
        ("edit_scene", {"scene": 2, "scene_plan": _plan_for(2, line=own), "owner_asked": True}),
        ("edit_scene", {"scene": 3, "scene_plan": _plan_for(3, **expanded), "owner_asked": True}),
        (
            "add_scene",
            {
                "at": 4,
                "scene_plan": _plan_for(
                    2,
                    purpose="Show the mug's shape from the side.",
                    shows="The mug rests on a display shelf.",
                    **expanded,
                ),
                "owner_asked": True,
            },
        ),
    )
    assert answer_of("add_scene").startswith("Changed the plan:"), answer_of("add_scene")
    fake_model.answer_unscripted(
        "fact_check", lambda request: facts_ok(*(line.scene for line in request.handoff.lines))
    )
    owner_says(fake_model, say, "Check the expanded ad.", ("run_planning_checks", NO_CHOICES))
    assert answer_of("run_planning_checks").startswith("The checks passed."), answer_of(
        "run_planning_checks"
    )
    assert list(Scene.objects.values_list("line", flat=True)) == [long, own, long, long]
    assert not handoffs("lengthen_line")
    assert not handoffs("shorten_script")


def test_a_short_line_the_app_wrote_after_the_first_ad_is_reported_unchanged(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
) -> None:
    from .conftest import NO_CHOICES

    app_line = "A lovely mug for your morning tea."
    owner_says(
        fake_model,
        say,
        "Make scene 2 more welcoming.",
        (
            "edit_scene",
            {"scene": 2, "scene_plan": _plan_for(2, line=app_line), "owner_asked": True},
        ),
    )
    assert Scene.objects.get(number=2).line == app_line
    fake_model.respond("fact_check", facts_ok(2))
    owner_says(fake_model, say, "Check it.", ("run_planning_checks", NO_CHOICES))
    assert "Scene 2's line takes about" in results_of("run_planning_checks")[-1]
    assert "4 seconds of speech" in results_of("run_planning_checks")[-1]
    assert not handoffs("lengthen_line")
    assert Scene.objects.get(number=2).line == app_line


def test_a_producer_clip_limit_rewrite_keeps_the_owner_script_and_explains_the_change(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    from .conftest import NO_CHOICES, chat
    from .test_producer_checks import failing
    from .test_producer_plan_edits import answer_of

    original = " ".join(["Our mug holds your tea"] * 12) + "."
    replacement = "This mug costs nineteen dollars and holds your favourite tea every morning."
    reason = "your script is longer than the video model can speak in one 15-second clip."
    fake_model.respond("produce", turn(says="I have your exact line."))
    say(f'Scene 2 must say exactly "{original}".')
    saved_line(Scene.objects.get(number=2), original)
    replacement_plan = _plan_for(2, line=replacement)
    owner_says(
        fake_model,
        say,
        "Fit it into one clip while keeping my point.",
        ("edit_scene", {"scene": 2, "scene_plan": replacement_plan, "owner_asked": True}),
        (
            "edit_scene",
            {
                "scene": 2,
                "scene_plan": replacement_plan,
                "owner_asked": True,
                "line_change_reason": reason,
            },
        ),
    )
    assert results_of("edit_scene")[-2].startswith("Refused:")
    assert "line_change_reason" in results_of("edit_scene")[-2]
    assert not answer_of("edit_scene").startswith("Refused:"), answer_of("edit_scene")
    visible = " ".join(text for _, text in chat(api, session_id))
    assert replacement in visible and reason in visible
    problem = "The generated price contradicts the page."
    fake_model.respond("fact_check", failing(2, problem))
    owner_says(fake_model, say, "Check it.", ("run_planning_checks", NO_CHOICES))
    assert problem in results_of("run_planning_checks")[-1]
    assert Scene.objects.get(number=2).line == replacement
    assert handoffs("fact_check")[-1]["lines"][0]["line"] == replacement


def test_a_checked_new_owner_script_replaces_the_old_script_without_a_rewrite_notice(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: APIClient,
    session_id: str,
) -> None:
    from .conftest import NO_CHOICES, chat

    old = "Our mug holds your tea for happy mornings at home every single day."
    new = "Meet our mug for everyday morning tea."
    for line in (old, new):
        owner_says(
            fake_model,
            say,
            f'Scene 2 must say exactly "{line}".',
            (
                "edit_scene",
                {"scene": 2, "scene_plan": _plan_for(2, line=line), "owner_asked": True},
            ),
        )
    fake_model.respond("fact_check", facts_ok(2))
    owner_says(fake_model, say, "Check my new line.", ("run_planning_checks", NO_CHOICES))
    words = "Film the new words."
    owner_says(fake_model, say, words, note(2, words))
    film_note(fake_model, steps, say, 2)
    prompt = handoffs("make_broll_clip")[-1]["prompt"]
    assert new in prompt and old not in prompt
    assert not any("I changed" in text or "I left out" in text for _, text in chat(api, session_id))
