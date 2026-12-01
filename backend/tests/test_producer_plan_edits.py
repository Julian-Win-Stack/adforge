"""The producer edits the plan itself (spec #247 points 5 and 9; ticket #254): any field of
any scene, a scene added, removed or moved. Code marks the steps the edit made stale and
says so in the tool's answer; nothing is made again until the producer calls the scene
tools, and a scene tool asked for a step whose inputs are unchanged hands back what exists.
Driven through the chat from an ad already shown; the producer is scripted and every model
faked at the gateway; the clips are real tiny videos."""

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.db.models import Sum
from django.utils import timezone

from agents import tasks
from agents.models import ToolCall
from chat.models import Attachment
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from jobs import plan_edits, stale
from jobs.models import AgentFix, ProducedItem, Scene, SceneStep

from .conftest import NO_CHOICES, HeldSteps, facts_ok, paid_for
from .legacy_ads import archived_broll_checked as checked  # noqa: F401 (a fixture)
from .scene_script import script_scene_agents
from .test_producer_broll import (
    assemble_through_the_chat,
    run,
)
from .test_producer_fixes import shown  # noqa: F401 (a fixture)

pytestmark = [pytest.mark.django_db(transaction=True)]

Say = Callable[..., None]

AS_BROLL: dict[str, Any] = {
    "kind": "broll",
    "kind_why": "This detail needs a close view of the product.",
    "broll_kind": "showcase",
    "person_shown": "no face",
    "usage": None,
    "result": None,
}
SHOWS_1 = "The mug on a sunny windowsill, steam rising from it."


def answer_of(tool: str) -> str:
    """What the newest call of `tool` handed back."""
    call = ToolCall.objects.filter(tool=tool).last()
    assert call is not None, f"{tool} was called"
    return call.result


def owner_says(fake_model: FakeModel, say: Say, text: str, *calls: tuple[str, Any]) -> None:
    """The shop owner sends `text`; the producer makes `calls` in one turn, then replies."""
    fake_model.respond("produce", turn(calls=list(calls)), turn(says="Done."))
    say(text)


def test_the_legacy_opening_can_show_the_product_without_refilming(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> None:
    scene = Scene.objects.get(number=1)
    Scene.objects.filter(pk=scene.pk).update(on_screen="")
    old_clip = scene.produced.get(kind=ProducedItem.Kind.CLIP)
    paid_before = paid_for()

    owner_says(
        fake_model,
        say,
        "Make the first scene show the mug instead of her.",
        ("edit_scene", {"scene": 1, "shows": SHOWS_1, **AS_BROLL}),
    )

    assert not answer_of("edit_scene").startswith("Refused:")
    scene.refresh_from_db()
    assert (scene.kind, scene.shows) == (Scene.Kind.BROLL, SHOWS_1)
    assert scene.produced.filter(pk=old_clip.pk, file=old_clip.file).exists()
    assert paid_for() == paid_before
    assert steps.held == []


@pytest.fixture
def archived_shown(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> ProducedItem:
    return assemble_through_the_chat(fake_model, steps, say)


SHOWS_3 = "The mug beside its price tag on a shop shelf."
LINE_1 = "Meet the Stoneware Mug, hand-thrown by Kiln & Co at home every single day."
LINE_2 = "Hand-thrown and holds 350 ml, it looks great on any shop shelf too."


def test_a_broll_scene_given_a_new_action_marks_only_its_clip_stale_and_makes_a_new_ad(
    fake_model: FakeModel,
    archived_shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> None:
    owner_says(
        fake_model,
        say,
        "Show the mug on a shop shelf instead.",
        ("edit_scene", {"scene": 2, "line": LINE_2, "shows": SHOWS_3, **AS_BROLL}),
    )
    assert list(Scene.objects.order_by("number").values_list("kind", flat=True)) == [
        "talking",
        "broll",
        "talking",
    ]
    assert "Scene 2's starting picture and clip are stale" in answer_of("edit_scene")
    assert [stale.stale_steps(scene) for scene in Scene.objects.order_by("number")] == [
        [],
        ["starting_picture", "clip"],
        [],
    ]
    paid_before = len(paid_for())

    # The scripted producer has them checked and made again, then assembles.
    fake_model.respond("fact_check", facts_ok(2))
    owner_says(fake_model, say, "Go on", ("run_planning_checks", NO_CHOICES))
    script_scene_agents(fake_model, scenes=1)
    owner_says(
        fake_model,
        say,
        "Go on",
        *[
            (
                "start_scene_agent",
                {
                    "scene": number,
                    "instruction": "Show this scene's planned B-roll action.",
                    "quotes": ["Show the mug on a shop shelf instead"],
                },
            )
            for number in (2,)
        ],
    )
    run(fake_model, steps)
    owner_says(fake_model, say, "Go on", ("assemble_ad", {}))

    # Only the changed scene was made again.
    paid = paid_for()[paid_before:]
    assert (paid.count("speak_line"), paid.count("make_broll_clip")) == (0, 1)
    assert "make_talking_clip" not in paid
    ad = ProducedItem.objects.filter(kind="finished_ad").order_by("version").last()
    assert ad is not None and ad.version == 2
    assert [cut["clip"] for cut in ad.cuts][2] == archived_shown.cuts[2]["clip"]
    # The refilm is recorded for accounting but its amount stays out of the chat handoff.
    spent = ModelCall.objects.filter(
        created_at__gt=archived_shown.created_at, created_at__lt=ad.created_at
    ).aggregate(cost=Sum("cost_usd"))["cost"]
    # Drawing, filming, and explicitly keeping the new take each need a scene-agent turn.
    assert paid.count("scene_agent") == 3
    assert spent == Decimal("0.539268")
    assert "cost" not in answer_of("assemble_ad").lower()
    # The shop owner is shown the new ad.
    assert Attachment.objects.filter(file=ad.file).exists()


SHORT_3 = "Get your Stoneware Mug from Kiln & Co for $24.00 today and enjoy."


def test_a_shorter_line_makes_only_that_scenes_picture_and_clip_stale(
    fake_model: FakeModel,
    archived_shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> None:
    owner_says(fake_model, say, "Make it shorter.", ("edit_scene", {"scene": 3, "line": SHORT_3}))

    # A changed line invalidates its picture and clip together.
    assert [stale.stale_steps(scene) for scene in Scene.objects.order_by("number")] == [
        [],
        [],
        ["starting_picture", "clip"],
    ]
    assert "Scene 3's starting picture and clip are stale" in answer_of("edit_scene")
    paid_before = len(paid_for())

    fake_model.respond("fact_check", facts_ok(3))
    owner_says(fake_model, say, "Go on", ("run_planning_checks", NO_CHOICES))
    script_scene_agents(fake_model)
    owner_says(
        fake_model,
        say,
        "Go on",
        (
            "start_scene_agent",
            {"scene": 3, "instruction": "Film the planned action.", "quotes": ["Go on"]},
        ),
    )
    run(fake_model, steps)
    owner_says(fake_model, say, "Go on", ("assemble_ad", {}))

    paid = paid_for()[paid_before:]
    assert paid.count("fact_check") == 1
    assert paid.count("make_broll_clip") == 1
    assert paid.count("transcribe_line") == 1
    assert "speak_line" not in paid
    # The scene agent made a new picture for the new line.
    clip = ProducedItem.objects.filter(kind="clip", scene__number=3).order_by("version").last()
    assert clip is not None and clip.picture is not None and clip.picture.version == 2
    ad = ProducedItem.objects.get(kind="finished_ad", version=2)
    assert ad.cuts[0]["clip"] == archived_shown.cuts[0]["clip"]
    assert ad.cuts[1]["clip"] == archived_shown.cuts[1]["clip"]


def test_an_edit_of_a_scenes_style_keeps_its_other_fields_and_makes_nothing_stale(
    fake_model: FakeModel,
    archived_shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    before = Scene.objects.get(number=3)
    owner_says(
        fake_model,
        say,
        "Film the last scene while she uses it.",
        (
            "edit_scene",
            {"scene": 3, "talking_style": "talking while doing it"},
        ),
    )

    scene = Scene.objects.get(number=3)
    assert scene.talking_style == "talking while doing it"
    assert (scene.product_state, scene.shows_to_lens, scene.packaging_photo, scene.line) == (
        before.product_state,
        before.shows_to_lens,
        before.packaging_photo,
        before.line,
    )
    assert [stale.stale_steps(each) for each in Scene.objects.order_by("number")] == [[], [], []]


def test_make_it_shorter_by_removing_a_scene_pays_for_nothing(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> None:
    # Removing this B-roll leaves the fixture's two talking scenes.
    removed_clip = ProducedItem.objects.get(kind="clip", scene__number=2).file
    owner_says(fake_model, say, "Make it shorter.", ("remove_scene", {"scene": 2}))

    assert list(Scene.objects.order_by("number").values_list("number", "line")) == [
        (1, "Meet the Stoneware Mug from Kiln & Co for your favourite tea."),
        (2, "Yours for $24.00, get your Stoneware Mug from Kiln & Co today."),
    ]
    answer = answer_of("remove_scene")
    assert "scene 2 removed" in answer
    assert "Nothing made for the ad is stale." in answer
    # The removed scene's files in the chat are on no card.
    shown_clips = Attachment.objects.filter(kind="video", scene__isnull=False)
    assert set(shown_clips.values_list("scene", flat=True)) == {1, 2}
    assert Attachment.objects.get(file=removed_clip).scene is None
    paid_before = len(paid_for())

    owner_says(fake_model, say, "Go on", ("assemble_ad", {}))

    ad = ProducedItem.objects.get(kind="finished_ad", version=2)
    assert [cut["clip"] for cut in ad.cuts] == [shown.cuts[0]["clip"], shown.cuts[2]["clip"]]
    assert paid_for()[paid_before:] == []
    assert "Assembled the ad" in answer_of("assemble_ad")


@pytest.mark.parametrize("kind", ["talking", "broll"])
def test_a_missing_packaging_reference_is_still_refused(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
    kind: str,
) -> None:
    Scene.objects.filter(number=1).update(on_screen="")
    owner_says(
        fake_model,
        say,
        "Show the package.",
        ("edit_scene", {"scene": 1, "kind": kind, "packaging_photo": 40}),
    )
    answer = answer_of("edit_scene")
    assert answer.startswith("Refused: ")
    assert "the library has no such picture" in answer
    assert Scene.objects.get(number=1).packaging_photo != 40


def test_a_legacy_product_scene_may_show_the_product_to_the_lens(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    Scene.objects.filter(number=2).update(on_screen="")
    owner_says(
        fake_model,
        say,
        "Just show the mug to the camera in the middle.",
        ("edit_scene", {"scene": 2, "shows_to_lens": True}),
    )

    assert not answer_of("edit_scene").startswith("Refused: ")
    assert Scene.objects.get(number=2).shows_to_lens is True


def test_the_last_scene_can_be_turned_into_broll(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    owner_says(
        fake_model,
        say,
        "Show the mug on the table at the end instead.",
        (
            "edit_scene",
            {
                "scene": 3,
                "kind": "broll",
                "kind_why": "The mug on the table cannot be shown at arm's length.",
                "shows": "A hand sets the mug down on the table",
                "broll_kind": "showcase",
            },
        ),
    )

    answer = " ".join(answer_of("edit_scene").split())
    assert "Refused:" not in answer
    assert Scene.objects.get(number=3).kind == Scene.Kind.BROLL


def test_a_kind_edit_keeps_the_archived_talking_metadata() -> None:
    scene = Scene(
        number=2,
        line="A line.",
        kind=Scene.Kind.TALKING,
        talking_style="selfie",
        product_state="in use",
        packaging_photo=2,
    )

    plan_edits._apply(
        scene,
        {
            "kind": "broll",
            "kind_why": "The mug on the table cannot be shown at arm's length.",
            "shows": "A hand sets the mug down on the table",
            "broll_kind": "showcase",
        },
    )

    assert (scene.kind, scene.talking_style, scene.product_state, scene.packaging_photo) == (
        Scene.Kind.BROLL,
        "selfie",
        "in use",
        2,
    )


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        pytest.param(
            "edit_scene",
            {"scene": 3, "line": "Yours for $24.00, get your Stoneware Mug from us today."},
            id="a new last line",
        ),
        pytest.param("reorder_scenes", {"order": [3, 2, 1]}, id="a scene moved to the end"),
    ],
)
def test_the_legacy_last_line_can_drop_the_brand(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
    tool: str,
    arguments: dict[str, Any],
) -> None:
    Scene.objects.update(on_screen="")
    Scene.objects.filter(number=1).update(
        line="Meet the Stoneware Mug, hand-thrown for your favourite tea every day."
    )

    owner_says(fake_model, say, "Change the end.", (tool, arguments))

    assert not answer_of(tool).startswith("Refused: ")
    last = Scene.objects.order_by("number").last()
    assert last is not None and "Kiln & Co" not in last.line


def test_scenes_moved_keep_what_was_made_for_them_and_their_chat_cards(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    before = {scene.line: scene.pk for scene in Scene.objects.order_by("number")}
    clip_of = {
        scene.pk: ProducedItem.objects.filter(kind="clip", scene=scene).get().file
        for scene in Scene.objects.all()
    }

    owner_says(fake_model, say, "Open on the price.", ("reorder_scenes", {"order": [3, 2, 1]}))

    order = list(Scene.objects.order_by("number").values_list("pk", flat=True))
    assert order == [*before.values()][::-1]
    assert "Nothing made for the ad is stale." in answer_of("reorder_scenes")
    # Each scene's card shows its own clip under its new number.
    for number, pk in enumerate(order, start=1):
        assert Attachment.objects.get(file=clip_of[pk]).scene == number

    owner_says(fake_model, say, "Go on", ("assemble_ad", {}))
    ad = ProducedItem.objects.get(kind="finished_ad", version=2)
    assert [cut["clip"] for cut in ad.cuts] == [shown.cuts[i]["clip"] for i in (2, 1, 0)]


def test_an_order_that_misses_a_scene_is_refused_and_changes_nothing(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    owner_says(fake_model, say, "Swap the first two.", ("reorder_scenes", {"order": [2, 1]}))

    assert answer_of("reorder_scenes").startswith("Refused: the new order names each scene once")
    assert list(Scene.objects.order_by("number").values_list("number", flat=True)) == [1, 2, 3]


def test_an_added_scene_can_start_before_its_facts_are_checked(
    fake_model: FakeModel,
    archived_shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> None:
    line = "It keeps your tea hot for a whole hour at home, every day."
    owner_says(
        fake_model,
        say,
        "Add a scene about keeping tea hot.",
        (
            "add_scene",
            {
                "at": 2,
                "line": line,
                "kind": "talking",
                "shows": "The presenter lifts the steaming mug.",
                "talking_style": "talking while doing it",
                "product_state": "beside its box",
                "packaging_photo": 1,
            },
        ),
    )

    assert list(Scene.objects.order_by("number").values_list("number", "line")) == [
        (1, "Meet the Stoneware Mug from Kiln & Co for your favourite tea."),
        (2, line),
        (3, "Hand-thrown, holds 350 ml, and dishwasher safe too. At home, every day."),
        (4, "Yours for $24.00, get your Stoneware Mug from Kiln & Co today."),
    ]
    added = Scene.objects.get(number=2)
    assert (added.fact_checked, added.status) == (False, "planned")
    answer = answer_of("add_scene")
    assert "scene 2 added" in answer
    assert "Run the planning checks to review the claims in scene 2" in answer
    start = (
        "start_scene_agent",
        {"scene": 2, "instruction": "Film its planned action.", "quotes": ["Go on"]},
    )
    script_scene_agents(fake_model)
    owner_says(fake_model, say, "Go on", start)
    assert answer_of("start_scene_agent").startswith("Started scene 2")
    assert steps.held
    added.refresh_from_db()
    assert not added.fact_checked

    fake_model.respond("fact_check", facts_ok(2))
    owner_says(fake_model, say, "Go on", ("run_planning_checks", NO_CHOICES))
    run(fake_model, steps)
    owner_says(fake_model, say, "Go on", ("assemble_ad", {}))

    ad = ProducedItem.objects.get(kind="finished_ad", version=2)
    assert [cut["scene"] for cut in ad.cuts] == [1, 2, 3, 4]
    assert [ad.cuts[i]["clip"] for i in (0, 2, 3)] == [cut["clip"] for cut in archived_shown.cuts]


def test_a_legacy_broll_edit_needs_no_creative_justification(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    Scene.objects.filter(number=3).update(on_screen="")
    owner_says(
        fake_model,
        say,
        "Show the presenter and her mug in scene 3, with voice-over.",
        (
            "edit_scene",
            {
                "scene": 3,
                "kind": "broll",
                "kind_why": "",
                "shows": "The presenter lifts the mug.",
                "person_shown": "has face",
                "broll_kind": "detail",
                "result": "The rim is visible.",
            },
        ),
    )

    answer = answer_of("edit_scene")
    assert not answer.startswith("Refused:")
    scene = Scene.objects.get(number=3)
    assert (scene.kind, scene.kind_why, scene.shows, scene.person_shown) == (
        Scene.Kind.BROLL,
        "",
        "The presenter lifts the mug.",
        Scene.PersonShown.HAS_FACE,
    )
    assert (scene.broll_kind, scene.result) == ("detail", "The rim is visible.")


def test_an_edit_taken_back_hands_back_what_was_made_and_pays_for_nothing(
    fake_model: FakeModel,
    archived_shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    line = Scene.objects.get(number=3).line
    owner_says(fake_model, say, "Make it shorter.", ("edit_scene", {"scene": 3, "line": SHORT_3}))
    paid_before = len(paid_for())

    fake_model.respond("fact_check", facts_ok(3))
    owner_says(
        fake_model,
        say,
        "No, keep it as it was.",
        ("edit_scene", {"scene": 3, "line": line}),
        ("run_planning_checks", NO_CHOICES),
        ("assemble_ad", {}),
    )

    assert "Nothing made for the ad is stale." in answer_of("edit_scene")
    assert stale.stale_steps(Scene.objects.get(number=3)) == []
    # The previous ad is shown again after checking its line.
    assert answer_of("assemble_ad").startswith("The ad was already assembled")
    assert paid_for()[paid_before:] == ["fact_check"]


def test_an_edit_while_the_scene_agent_films_is_refused_and_the_clip_finishes_current(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Say,
) -> None:
    owner_says(fake_model, say, "Make it shorter.", ("edit_scene", {"scene": 3, "line": SHORT_3}))
    fake_model.respond("fact_check", facts_ok(3))
    owner_says(fake_model, say, "Go on", ("run_planning_checks", NO_CHOICES))
    script_scene_agents(fake_model)
    owner_says(
        fake_model,
        say,
        "Go on",
        (
            "start_scene_agent",
            {"scene": 3, "instruction": "Film the current line.", "quotes": ["Go on"]},
        ),
    )
    assert len(steps.held) == 1
    owner_says(
        fake_model,
        say,
        "Say it's on sale.",
        (
            "edit_scene",
            {
                "scene": 3,
                "line": (
                    "On sale now, get your favourite Stoneware Mug from our shop every single day."
                ),
            },
        ),
    )
    assert answer_of("edit_scene").startswith("Refused:")
    assert Scene.objects.get(number=3).line == SHORT_3
    run(fake_model, steps)
    scene = Scene.objects.get(number=3)
    assert scene.status == "finished"
    assert stale.stale_steps(scene) == []


def test_an_edit_while_the_fixing_agent_films_the_scene_again_is_refused_and_changes_nothing(
    fake_model: FakeModel,
    archived_shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    scene = Scene.objects.get(number=2)
    made = scene.steps.filter(kind=SceneStep.Kind.CLIP).last()
    assert made is not None
    step = SceneStep.objects.create(
        scene=scene,
        kind=SceneStep.Kind.CLIP,
        status=SceneStep.Status.RUNNING,
        tool_call=made.tool_call,
    )
    AgentFix.objects.create(step=step, door=AgentFix.Door.JUDGE)
    line = scene.line
    owner_says(
        fake_model,
        say,
        "Make scene 2 say it's microwave safe.",
        ("edit_scene", {"scene": 2, "line": "Hand-thrown, and microwave safe too."}),
    )

    answer = answer_of("edit_scene")
    assert answer.startswith("Refused: the fixing agent is filming scene 2 again")
    assert Scene.objects.get(number=2).line == line


def test_new_music_once_the_ad_is_shown_is_put_in_when_the_ad_is_assembled_again(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    # Nothing locks once the ad has clips (spec #247 point 5; ticket #259): the music is made
    # again at any step, and the producer assembles the ad with it.
    job = shown.job
    first = job.produced.filter(kind="music").latest("version")
    owner_says(
        fake_model,
        say,
        "Calmer music, please.",
        ("create_music", {"mood": "calm piano"}),
        ("assemble_ad", {}),
    )

    music = job.produced.filter(kind="music").latest("version")
    assert (music.version, music.text.startswith("Calm piano.")) == (first.version + 1, True)
    assert answer_of("create_music").startswith(f"Made the music (version {music.version}")
    ad = job.produced.filter(kind="finished_ad").latest("version")
    assert (ad.version, ad.made_from) == (shown.version + 1, music)
    assert "Assembled the ad" in answer_of("assemble_ad")


def test_two_music_changes_make_new_ads_without_disclosing_the_work_amounts(
    fake_model: FakeModel,
    shown: ProducedItem,  # noqa: F811
    say: Say,
) -> None:
    for mood in ("calm piano", "soft strings"):
        owner_says(
            fake_model,
            say,
            "Other music, please.",
            ("create_music", {"mood": mood}),
            ("assemble_ad", {}),
        )

    second, third = shown.job.produced.filter(kind="finished_ad").order_by("version")[1:]
    spent = ModelCall.objects.filter(
        created_at__gt=second.created_at, created_at__lt=third.created_at
    ).aggregate(cost=Sum("cost_usd"))["cost"]
    first, *_, last = ToolCall.objects.filter(tool="assemble_ad").order_by("id")
    assert spent > 0
    assert "cost" not in last.result.lower()
    # The first ad also omits work amounts.
    assert "The changes since" not in first.result


@pytest.mark.parametrize("edited", [False, True], ids=["clip current", "clip stale"])
def test_a_dead_step_offers_to_keep_the_scenes_clip_only_while_it_is_current(
    fake_model: FakeModel,
    archived_shown: ProducedItem,  # noqa: F811
    steps: HeldSteps,
    say: Say,
    edited: bool,
) -> None:
    if edited:
        owner_says(fake_model, say, "Shorter.", ("edit_scene", {"scene": 3, "line": SHORT_3}))
        fake_model.respond("fact_check", facts_ok(3))
        owner_says(fake_model, say, "Go on", ("run_planning_checks", NO_CHOICES))
    owner_says(
        fake_model,
        say,
        "Make it brighter.",
        (
            "start_scene_agent",
            {"scene": 3, "instruction": "A brighter workshop.", "quotes": ["Make it brighter"]},
        ),
    )
    (step_id,) = steps.held
    steps.held.clear()
    long_ago = timezone.now() - timedelta(minutes=6)
    SceneStep.objects.filter(pk=step_id).update(taken_at=long_ago, seen_at=long_ago)

    fake_model.respond("produce", turn(says="Scene 3's picture stopped."))
    tasks.fail_dead_steps()

    result = SceneStep.objects.get(pk=step_id).result
    keeps = "or skip it: scene 3 keeps the clip it has."
    owner_choice = "Offer to film it again or remove it, and wait for the owner's choice."
    assert (keeps in result, owner_choice in result) == (not edited, edited)


@pytest.mark.parametrize("changed_scene", [2, 3])
def test_a_legacy_kind_edit_keeps_the_archived_second_state(
    fake_model: FakeModel,
    checked: None,  # noqa: F811
    say: Say,
    changed_scene: int,
) -> None:
    Scene.objects.update(on_screen="")
    # The archived plan labelled scene 3 as a second state.
    Scene.objects.filter(number=3).update(
        kind=Scene.Kind.BROLL,
        kind_why="The mug's inside needs a close view away from her face.",
        broll_kind="showcase",
        person_shown=Scene.PersonShown.NO_FACE,
        second_state=True,
    )

    owner_says(
        fake_model,
        say,
        "Have her show it while speaking.",
        (
            "edit_scene",
            {
                "scene": changed_scene,
                "kind": "talking",
                # A middle scene talks only while she uses the mug (ticket #403).
                **(
                    {"talking_style": "talking while doing it", "product_state": "in use"}
                    if changed_scene == 2
                    else {}
                ),
            },
        ),
    )

    assert not answer_of("edit_scene").startswith("Refused:")
    assert Scene.objects.get(number=changed_scene).kind == Scene.Kind.TALKING
    assert Scene.objects.get(number=3).second_state
