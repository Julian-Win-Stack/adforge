"""Owner steering through chat, with only outside services faked (#550)."""

from collections.abc import Callable
from typing import Any

import pytest

from gateway.fake import FakeModel, turn
from jobs.models import ProducedItem, Scene
from jobs.owner_direction import remember_line
from jobs.pace import h3_clip_seconds
from jobs.plan_edits import scene_plan

from .conftest import HeldSteps, paid_for
from .legacy_ads import archived_broll_checked  # noqa: F401
from .test_producer_broll import assemble_through_the_chat, checked  # noqa: F401
from .test_producer_fixes import shown  # noqa: F401
from .test_producer_plan_edits import answer_of, owner_says
from .test_write_plan import MIXED_SCENES, free_scene_from

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def archived_shown(
    fake_model: FakeModel,
    archived_broll_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> ProducedItem:
    """The first ad joined with its saved historical scene fields."""
    return assemble_through_the_chat(fake_model, steps, say)


@pytest.mark.parametrize(
    ("tool", "arguments", "kind_order"),
    [
        (
            "edit_scene",
            {
                "scene": 1,
                "scene_plan": {
                    "on_screen": "product",
                    "sound": "voice_over",
                    "saved_person_in_shot": False,
                    "shows": "The mug sits on a windowsill.",
                },
            },
            ["silent", "silent", "talking"],
        ),
        ("remove_scene", {"scene": 3}, ["talking", "silent"]),
        ("remove_scene", {"scene": 1}, ["silent", "talking"]),
        ("reorder_scenes", {"order": [2, 1, 3]}, ["silent", "talking", "talking"]),
        (
            "edit_scene",
            {
                "scene": 3,
                "scene_plan": {
                    "line": "Pick up your mug from our shop today and enjoy every sip.",
                },
            },
            ["talking", "silent", "talking"],
        ),
    ],
)
def test_an_owner_requested_plan_change_after_the_ad_is_shown_is_kept_without_spending(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    tool: str,
    arguments: dict[str, Any],
    kind_order: list[str],
) -> None:
    before = paid_for()
    if tool == "edit_scene":
        previous = scene_plan(Scene.objects.get(number=arguments["scene"])).model_dump()
        arguments = {**arguments, "scene_plan": free_scene_from(previous | arguments["scene_plan"])}
    owner_says(
        fake_model, say, "Change my ad this way.", (tool, {**arguments, "owner_asked": True})
    )
    assert not answer_of(tool).startswith("Refused:"), answer_of(tool)
    assert list(Scene.objects.order_by("number").values_list("kind", flat=True)) == kind_order
    assert paid_for() == before
    assert steps.held == []


# An owner's exact line too long for one clip: 14 times "Our mug holds tea", about 20 s.
LONG_OWNER_LINE = " ".join(["Our mug holds tea"] * 14) + "."


def saved_line(scene: Scene, line: str) -> None:
    """Seed an earlier saved script so the advisory checks can report on it."""
    scene.change_line(line)
    remember_line(scene)
    scene.fact_checked = False
    scene.fact_check_input = ""
    scene.save(
        update_fields=[
            "line",
            "shortened_from",
            "status",
            "owner_words",
            "fact_checked",
            "fact_check_input",
        ]
    )


def owner_line_too_long(fake_model: FakeModel, say: Callable[..., None]) -> None:
    """Check a saved scene that still carries the owner's unsplit line."""
    from .conftest import NO_CHOICES, facts_ok

    fake_model.respond("produce", turn(says="I have your exact line."))
    say(f'Scene 2 must say exactly: "{LONG_OWNER_LINE}"')
    saved_line(Scene.objects.get(number=2), LONG_OWNER_LINE)
    fake_model.respond("fact_check", facts_ok(2))
    owner_says(fake_model, say, "Go on.", ("run_planning_checks", NO_CHOICES))


def test_an_owners_too_long_line_is_never_cut_and_the_owner_is_asked(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
) -> None:
    owner_line_too_long(fake_model, say)

    assert "shorten_line" not in paid_for()
    assert Scene.objects.get(number=2).line == LONG_OWNER_LINE
    told = answer_of("run_planning_checks")
    assert not told.startswith("The checks passed")
    assert LONG_OWNER_LINE in told
    assert "Split it into two scenes" in told and "shorten_owner_line" in told


def test_an_owner_who_chooses_shorten_gets_the_line_shortened_and_is_told(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    from .conftest import chat, handoffs

    owner_line_too_long(fake_model, say)
    shorter = "Our mug holds your favourite morning tea, hot and ready."
    fake_model.respond("shorten_line", {"line": shorter})

    owner_says(fake_model, say, "Shorten it.", ("shorten_owner_line", {"scene": 2}))

    assert Scene.objects.get(number=2).line == shorter
    assert LONG_OWNER_LINE in handoffs("shorten_line")[-1]["owner_words"]
    visible = " ".join(text for _, text in chat(api, session_id))
    assert LONG_OWNER_LINE in visible and shorter in visible


@pytest.mark.parametrize("still_too_long", [False, True], ids=["fits", "split-after-three"])
def test_owner_approved_shortening_can_drop_its_earlier_brand_and_price(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
    api: Any,
    session_id: str,
    still_too_long: bool,
) -> None:
    from jobs.checks import SHORTEN_LINE_INSTRUCTIONS

    from .conftest import chat

    scene = Scene.objects.get(number=3)
    product = scene.job.product
    product.brand = "Kiln & Co"
    product.save(update_fields=["brand"])
    old_line = f"From Kiln & Co for $24.00. {LONG_OWNER_LINE}"
    scene.line = old_line
    scene.owner_words = []
    scene.save(update_fields=["line", "owner_words"])
    fake_model.respond("produce", turn(says="I have your exact line."))
    say(old_line)
    shorter = (
        " ".join(["Our mug holds tea"] * 10) + "."
        if still_too_long
        else "Our mug holds your favourite morning tea."
    )
    fake_model.answer_unscripted("shorten_line", lambda _: {"line": shorter})
    assert "shorten_line" not in paid_for()

    owner_says(fake_model, say, "Shorten it.", ("shorten_owner_line", {"scene": 3}))

    scene.refresh_from_db()
    assert scene.line == shorter, answer_of("shorten_owner_line")
    assert old_line in scene.owner_words
    assert paid_for().count("shorten_line") == (3 if still_too_long else 1)
    for request in fake_model.asked:
        if request.purpose == "shorten_line":
            assert request.instructions == SHORTEN_LINE_INSTRUCTIONS
    if still_too_long:
        assert "split it" in answer_of("shorten_owner_line")
    visible = " ".join(text for _, text in chat(api, session_id))
    assert old_line in visible and shorter in visible


def test_an_owner_who_chooses_split_keeps_every_word_across_two_scenes(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
) -> None:
    from .conftest import NO_CHOICES, facts_ok

    owner_line_too_long(fake_model, say)
    original = Scene.objects.get(number=2)
    old_plan = scene_plan(original).model_dump()
    words = LONG_OWNER_LINE.split()
    first, second = " ".join(words[:28]), " ".join(words[28:])
    first_plan = {**old_plan, "line": first, "seconds": h3_clip_seconds(len(first.split()))}
    second_plan = {
        **old_plan,
        "line": second,
        "purpose": "Show the mug in use while finishing the owner's script.",
        "seconds": h3_clip_seconds(len(second.split())),
        "shows": "A hand lifts the mug from the table.",
    }
    before = paid_for()
    fake_model.respond("fact_check", facts_ok(2, 3))

    owner_says(
        fake_model,
        say,
        "Split it.",
        (
            "edit_scene",
            {"scene": 2, "scene_plan": free_scene_from(first_plan), "owner_asked": True},
        ),
        ("add_scene", {"at": 3, "scene_plan": free_scene_from(second_plan), "owner_asked": True}),
        ("run_planning_checks", NO_CHOICES),
    )

    assert answer_of("edit_scene").startswith("Changed the plan")
    assert answer_of("add_scene").startswith("Changed the plan")
    first_scene, second_scene = Scene.objects.filter(number__in=(2, 3)).order_by("number")
    assert first_scene.pk == original.pk
    assert " ".join((first_scene.line, second_scene.line)) == LONG_OWNER_LINE
    assert first_scene.owner_words == [first] and second_scene.owner_words == [second]
    assert paid_for() == [*before, "fact_check"]
    assert answer_of("run_planning_checks").startswith("The checks passed")


def test_shortening_an_owner_line_that_already_fits_changes_nothing(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
) -> None:
    scene = Scene.objects.get(number=2)
    line = scene.line
    owner_says(
        fake_model,
        say,
        f'Scene 2 must say exactly: "{line}"',
        (
            "edit_scene",
            {
                "scene": 2,
                "scene_plan": free_scene_from(scene_plan(scene).model_dump()),
                "owner_asked": True,
            },
        ),
        ("shorten_owner_line", {"scene": 2}),
    )

    assert (
        answer_of("shorten_owner_line")
        == "Scene 2's line already fits one clip, so nothing changed."
    )
    assert "shorten_line" not in paid_for()
    assert Scene.objects.get(number=2).line == line


def test_an_owner_line_still_too_long_after_shortening_is_handed_back_to_split(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    from .conftest import recorded

    owner_line_too_long(fake_model, say)
    still_long = " ".join(["Our mug holds hot tea"] * 10) + "."
    fake_model.respond("shorten_line", *[{"line": still_long}] * 3)

    owner_says(fake_model, say, "Shorten it.", ("shorten_owner_line", {"scene": 2}))

    assert "split it" in answer_of("shorten_owner_line")
    assert any("still takes too long to say" in text for _, text in recorded(api, session_id))


def test_an_owner_can_choose_the_opening_before_the_first_ad(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    say: Callable[..., None],
) -> None:
    before = paid_for()
    line = "Meet our mug."
    opening = {**MIXED_SCENES[1], "shows": "The mug sits on a windowsill.", "line": line}
    owner_says(
        fake_model,
        say,
        f'Open on the mug and say exactly "{line}".',
        (
            "edit_scene",
            {
                "scene": 1,
                "scene_plan": free_scene_from(opening),
                "owner_asked": True,
            },
        ),
    )
    assert not answer_of("edit_scene").startswith("Refused:"), answer_of("edit_scene")
    scene = Scene.objects.get(number=1)
    assert (scene.kind, scene.on_screen, scene.sound, scene.line) == (
        Scene.Kind.SILENT,
        "product",
        "voice_over",
        line,
    )
    owner_says(
        fake_model,
        say,
        "Keep the opening words and change the angle.",
        (
            "edit_scene",
            {
                "scene": 1,
                "scene_plan": free_scene_from(
                    {
                        **opening,
                        "shows": "A low angle of the mug on the windowsill.",
                        "line": "Our stoneware mug is ready for your warm morning tea at home.",
                    }
                ),
            },
        ),
    )
    assert "line_change_reason" in answer_of("edit_scene")
    scene.refresh_from_db()
    assert scene.line == line
    assert scene.owner_words == [line]
    owner_says(
        fake_model,
        say,
        "Keep the opening and swap the last two scenes.",
        ("reorder_scenes", {"order": [1, 3, 2]}),
    )
    assert answer_of("reorder_scenes").startswith("Changed the plan:")
    assert paid_for() == before


def test_owner_steering_keeps_the_picture_evidence_checks(
    fake_model: FakeModel,
    archived_shown: ProducedItem,
    say: Callable[..., None],
) -> None:
    scene = Scene.objects.get(number=1)
    original = free_scene_from(scene_plan(scene).model_dump())
    owner_says(
        fake_model,
        say,
        "Show its box.",
        (
            "edit_scene",
            {
                "scene": 1,
                "scene_plan": {**original, "start_photo": 400},
                "owner_asked": True,
            },
        ),
    )
    assert answer_of("edit_scene").startswith("Refused:")
    assert "400" in answer_of("edit_scene")
    assert Scene.objects.get(number=1).start_photo != 400


def test_a_legacy_reorder_can_move_a_talking_scene_to_the_middle(
    fake_model: FakeModel,
    archived_shown: ProducedItem,
    say: Callable[..., None],
) -> None:
    Scene.objects.update(on_screen="")
    before = list(Scene.objects.order_by("number").values_list("pk", flat=True))
    owner_says(
        fake_model,
        say,
        "Open on the mug and move her opening line second.",
        ("reorder_scenes", {"order": [2, 1, 3], "owner_asked": True}),
    )
    assert not answer_of("reorder_scenes").startswith("Refused:")
    assert list(Scene.objects.order_by("number").values_list("pk", flat=True)) == [
        before[1],
        before[0],
        before[2],
    ]


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_target_finding_preserves_the_owners_scene_and_paid_history(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    steps: HeldSteps,
    api: Any,
    session_id: str,
) -> None:
    from .conftest import NO_CHOICES, facts_ok
    from .test_h3_planning import script_historical_plan
    from .test_producer_broll import BROLL_PLAN, assemble_through_the_chat

    script_historical_plan(fake_model, product_page_url, BROLL_PLAN, target=12, checks=True)
    fake_model.respond("fact_check", facts_ok(1, 2, 3))
    say(f"Make a 12 second ad for {product_page_url}")
    owner_says(fake_model, say, "Make the presenter.", ("create_person", {}))
    assemble_through_the_chat(fake_model, steps, say)
    removed = Scene.objects.get(number=2)
    kept_last = Scene.objects.get(number=3)
    old_clip = ProducedItem.objects.filter(scene=removed, kind="clip").latest("version")
    last_clip = ProducedItem.objects.filter(scene=kept_last, kind="clip").latest("version")
    original = "The mug holds your favourite hot drink at home today and every day."
    owner_says(
        fake_model,
        say,
        f'Scene 2 must say exactly "{original}".',
        (
            "edit_scene",
            {
                "scene": 2,
                "scene_plan": free_scene_from(
                    scene_plan(removed).model_dump() | {"line": original}
                ),
                "owner_asked": True,
            },
        ),
    )
    fake_model.respond("fact_check", facts_ok(2))
    owner_says(fake_model, say, "Go on.", ("run_planning_checks", NO_CHOICES))

    assert "12-second target" in answer_of("run_planning_checks")
    assert "shorten_script" not in paid_for()
    assert Scene.objects.get(number=2).line == original
    assert Scene.objects.get(number=2).pk == removed.pk
    assert Scene.objects.get(number=3).pk == kept_last.pk
    old_clip.refresh_from_db()
    last_clip.refresh_from_db()
    assert old_clip.scene_id == removed.pk
    assert last_clip.scene_id == kept_last.pk

    from chat.models import Attachment

    assert Attachment.objects.get(file=old_clip.file).scene == 2
    assert Attachment.objects.get(file=last_clip.file).scene == 3
