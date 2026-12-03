"""Starting pictures through the chat, with only external models scripted."""

from collections.abc import Callable
from typing import Any

import pytest

from gateway.fake import FakeModel, turn
from jobs import scene_pictures
from jobs.models import Job, ProducedItem, Product, Scene

from .conftest import HeldSteps, handoffs, paid_for, plan_for_scenes
from .test_producer_broll import BROLL_PLAN, calling, check_broll_plan, checked, run  # noqa: F401
from .test_scene_agent import scene_agent_ready  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)
PICTURE_FORM: dict[str, Any] = dict(
    everything_shown=[],
    camera="Phone at chest height",
    person_and_room="Hands at a desk",
    pose="One hand holds the mug",
    inside="not needed here",
    size="A quarter of the frame",
    moment="Pouring halfway through",
    light="Window on the left",
    bodies="Two hands",
    anything_else="not needed here",
    picks=[{"item": 1, "take": "Copy the shape and glaze."}],
)
END_PICTURE_PASSES = {
    "product_same": {"passes": True, "says": "The product matches."},
    "physics": {"passes": True, "says": "Everything is possible."},
}
PICTURE_PASSES = {
    **END_PICTURE_PASSES,
    "product_ready": {"passes": True, "says": "The mug is ready to pour into."},
}


# What the picture check is told of the mug's page photos, beside the agent's lines (#516):
# photo 1 is a pick, and photo 2, unpicked, goes as an extra view in its own colour.
FRONT = "The product from the front, alone on a plain background"
PAGE_SAYS = f" (The page photo shows: {FRONT}, side: front.)"
# The side picker's line on what the photo shows (tests.conftest.every_photo_whole, #525).
VIEW_2 = (
    "Extra view, page photo 2: the product alone. This photo shows "
    "the product in green; it shows the shape only. The ad's product is sage-green."
)


@pytest.fixture
def picture_checked(fake_model: FakeModel) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


@pytest.fixture
def sage_green_plan(fake_model: FakeModel, page_read: str, say: Callable[..., None]) -> None:
    """Save a checked ad for a shade that differs from its green page photos."""
    plan = plan_for_scenes(BROLL_PLAN, product_colour="sage green")
    calling(fake_model, say, ("write_plan", plan))
    # The front photo is the stored colour reference used to match the other photo.
    Job.objects.update(colour_photo_positions=[1])
    check_broll_plan(fake_model, say)


def test_drawn_picture_and_check_share_the_selected_inputs(
    fake_model: FakeModel,
    sage_green_plan: None,
    picture_checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("give_up", {"reason": "Another view is needed."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    made = ProducedItem.objects.get(kind="starting_picture", scene__number=2)
    assert made.sent is not None
    draw = handoffs("draw_scene_picture")[0]
    check = handoffs("check_scene_picture")[0]
    assert draw["pictures"] == [p["file"] for p in made.sent["photos"]]
    # The check gets the same photos, each labelled from the page as well (#516).
    pick, view, room = (p["line"] for p in made.sent["photos"])
    assert check["photos"] == [pick + PAGE_SAYS, VIEW_2, room]
    assert "Copy the shape and glaze." in draw["prompt"]
    assert made.ruling == {"status": "passed", "answers": PICTURE_PASSES}
    assert paid_for().count("draw_scene_picture") == 1
    assert ("draw_scene_picture", "1152x2048") in fake_model.edits_asked
    assert fake_model.picture_qualities[-1] == "high"
    assert set(check) == {
        "product_name",
        "product_colour",
        "page_text",
        "owner_chat",
        "photos",
        "scene_kind",
        "scene_line",
        "scene_action",
    }


def test_failed_picture_is_redrawn_with_answers_in_the_same_scene_chat(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    failure = {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The rim is square."}}
    fake_model.respond("check_scene_picture", failure, PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("draw_starting_picture", {**PICTURE_FORM, "pose": "Round rim visible"})]),
        turn(calls=[("give_up", {"reason": "Need another angle."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show its use.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    requests = handoffs("scene_agent")
    assert "The rim is square." in str(requests[1])
    assert "The rim is square." in str(requests[2])
    assert paid_for().count("draw_scene_picture") == 2
    assert list(
        ProducedItem.objects.filter(kind="starting_picture", scene__number=2)
        .order_by("version")
        .values_list("ruling__status", flat=True)
    ) == ["failed", "passed"]


def test_unavailable_check_keeps_picture_unchecked_and_tells_owner(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    from gateway.types import UnusableReply

    from .conftest import recorded

    fake_model.respond(
        "check_scene_picture", UnusableReply("No answer", input_tokens=0, output_tokens=0)
    )
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("give_up", {"reason": "Need another angle."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show its use.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    made = ProducedItem.objects.get(kind="starting_picture", scene__number=2)
    assert made.ruling == {"status": "unchecked", "answers": None}
    look = "Scene 2's starting picture could not be checked. Please look at it yourself."
    # Counted red in the run report, but shown grey in the chat: the owner only looks.
    assert ("problem", look) in recorded(api, session_id)
    shown = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert [m["level"] for m in shown if m["text"] == look] == ["info"]


def test_failed_picture_can_be_edited_then_checked_with_same_picks(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .conftest import results_of

    failure = {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The rim is square."}}
    edit = {
        "keep": ["the room", "the hand"],
        "change": "Make the rim round",
        "anything_else": "not needed here",
        "picks": PICTURE_FORM["picks"],
    }
    fake_model.respond("check_scene_picture", failure, PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("edit_starting_picture", edit)]),
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("edit_starting_picture", {**edit, "change": ""})]),
        turn(calls=[("edit_starting_picture", edit)]),
        turn(calls=[("give_up", {"reason": "Need a different angle."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show use.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    pictures = list(
        ProducedItem.objects.filter(kind="starting_picture", scene__number=2).order_by("version")
    )
    assert len(pictures) == 2
    draws = handoffs("draw_scene_picture")
    assert draws[1]["pictures"][0] == pictures[0].file
    assert pictures[1].sent is not None
    assert draws[1]["pictures"][1:] == [p["file"] for p in pictures[1].sent["photos"]]
    assert all(part in draws[1]["prompt"] for part in edit["keep"])
    assert edit["change"] in draws[1]["prompt"]
    no_picture, empty_change, _ = results_of("edit_starting_picture")
    assert "There is no starting picture yet" in no_picture
    assert "Write the one change to the picture" in empty_change
    assert pictures[1].ruling == {"status": "passed", "answers": PICTURE_PASSES}
    assert paid_for().count("draw_scene_picture") == 2


@pytest.mark.parametrize("edits", [1, 2])
def test_edited_picture_keeps_earlier_photos_for_its_check_and_clip_judge(
    fake_model: FakeModel,
    sage_green_plan: None,
    picture_checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
    edits: int,
) -> None:
    from gateway.models import ModelCall

    from .test_scene_film import FILM

    fake_model.respond(
        "scene_agent",
        turn(
            calls=[
                (
                    "draw_starting_picture",
                    {
                        **PICTURE_FORM,
                        "picks": [
                            {"item": 1, "take": "Copy the shape."},
                            {"item": 2, "take": "Copy the handle."},
                        ],
                    },
                )
            ]
        ),
        turn(
            calls=[
                (
                    "edit_starting_picture",
                    {
                        "keep": ["The mug, room and hand"],
                        "change": "Show the handle more clearly",
                        "anything_else": "not needed here",
                        "picks": [{"item": 2, "take": "Copy the handle's curve."}],
                    },
                )
            ]
        ),
        *(
            [
                turn(
                    calls=[
                        (
                            "edit_starting_picture",
                            {
                                "keep": ["The mug, room and hand"],
                                "change": "Turn the mug towards the camera",
                                "anything_else": "not needed here",
                                "picks": [{"item": 1, "take": "Copy the round rim."}],
                            },
                        )
                    ]
                )
            ]
            if edits == 2
            else []
        ),
        turn(calls=[("film", FILM)]),
        turn(calls=[("give_up", {"reason": "The clip should pass."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    pictures = list(
        ProducedItem.objects.filter(kind="starting_picture", scene__number=2).order_by("version")
    )
    original, edited = pictures[0], pictures[-1]
    assert original.sent is not None and edited.sent is not None
    a, b, shared = [p["file"] for p in original.sent["photos"]]
    # Each edit sends the chain's earlier product photos too, its own pick replacing the
    # earlier one of the same photo; the room picture stays in image 1 only.
    draws = handoffs("draw_scene_picture")
    assert draws[1]["pictures"] == [original.file, a, b]
    assert "Image 2: Copy the shape. Image 3: Copy the handle's curve." in draws[1]["prompt"]
    assert "Copy the handle." not in draws[1]["prompt"]
    assert [p["library_number"] for p in edited.sent["photos"]] == [1, 2]
    if edits == 2:
        assert draws[2]["pictures"] == [pictures[1].file, a, b]
        assert (
            "Image 2: Copy the round rim. Image 3: Copy the handle's curve." in draws[2]["prompt"]
        )
    check = ModelCall.objects.filter(purpose="check_scene_picture").order_by("created_at", "pk")[
        edits
    ]
    assert [image["key"] for image in check.images] == [edited.file, a, b, shared]
    a_line = "Image 1: Copy the shape." if edits == 1 else "Image 1: Copy the round rim."
    assert check.handoff["photos"] == [
        a_line + PAGE_SAYS,
        # Photo 2 goes recoloured to the ad's colour, and says so.
        f"Image 2: Copy the handle's curve. (The page photo shows: {FRONT}, side: front; sent "
        "recoloured to sage-green.)",
        "Image 3 shows the room alone.",
    ]
    clip = ProducedItem.objects.get(kind="clip", scene__number=2)
    assert clip.sent is not None
    assert [p["library_number"] for p in clip.sent["picture_photos"]] == [1, 2]
    for purpose in ("check_clip_references", "check_clip_product"):
        judges = ModelCall.objects.filter(purpose=purpose)
        assert judges.exists()
        for judge in judges:
            references = judge.handoff["references"]
            assert len(references) == 3
            assert references[0] == "Starting picture: what the video model was given."
            # Each pick says what its page photo shows, then what the agent asked for (#520).
            assert references[1].endswith(
                f"The page photo shows: {FRONT} (side: front). What the agent asked for: "
                + a_line.removeprefix("Image 1: ")
            )
            assert references[2].endswith(
                f"The page photo shows: {FRONT} (side: front); sent recoloured to sage-green. "
                "What the agent asked for: Copy the handle's curve."
            )
            assert [image["key"] for image in judge.images[:3]] == [edited.file, a, b]


@pytest.mark.parametrize("broken_source", ["missing", "other scene", "loop"])
def test_incomplete_edit_chain_keeps_found_photos_and_records_a_developer_notice(
    fake_model: FakeModel,
    sage_green_plan: None,
    picture_checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
    broken_source: str,
) -> None:
    from gateway.fake import meanwhile
    from gateway.models import ModelCall

    from .conftest import chat, recorded

    def damage_source() -> None:
        original = ProducedItem.objects.get(kind="starting_picture", scene__number=2)
        assert original.sent is not None
        if broken_source == "other scene":
            source = ProducedItem.objects.create(
                job=original.job,
                scene=original.job.scenes.get(number=1),
                kind=ProducedItem.Kind.STARTING_PICTURE,
                file=original.file,
                sent={
                    "photos": [
                        {
                            "file": original.file,
                            "line": "Image 1: Wrong scene.",
                            "library_number": 99,
                        }
                    ]
                },
            ).pk
        else:
            source = original.pk if broken_source == "loop" else original.pk + 10000
        original.sent["edited_from"] = source
        original.save(update_fields=["sent"])

    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        meanwhile(
            damage_source,
            turn(
                calls=[
                    (
                        "edit_starting_picture",
                        {
                            "keep": ["The mug, room and hand"],
                            "change": "Show the handle more clearly",
                            "anything_else": "not needed here",
                            "picks": [{"item": 2, "take": "Copy the handle."}],
                        },
                    )
                ]
            ),
        ),
        turn(calls=[("give_up", {"reason": "The edited picture is ready."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    original, edited = ProducedItem.objects.filter(
        kind="starting_picture", scene__number=2
    ).order_by("version")
    assert original.sent is not None and edited.sent is not None
    # Photo 2 went as an extra view first; the edit picks it, so it goes as a pick (#516).
    a, _view, shared = [p["file"] for p in original.sent["photos"]]
    b = next(p["file"] for p in edited.sent["photos"] if p["library_number"] == 2)
    check = ModelCall.objects.filter(purpose="check_scene_picture").order_by("created_at", "pk")[1]
    assert [image["key"] for image in check.images] == [edited.file, a, shared, b]
    assert check.handoff["photos"] == [
        "Image 1: Copy the shape and glaze." + PAGE_SAYS,
        "Image 2 shows the room alone.",
        f"Image 3: Copy the handle. (The page photo shows: {FRONT}, side: front; sent "
        "recoloured to sage-green.)",
    ]
    warning = next(
        row
        for row in api.get(f"/api/sessions/{session_id}/warnings/").json()
        if row["kind"] == "picture_evidence_incomplete"
    )
    assert "only the evidence photos found in the edit chain were kept" in warning["text"]
    assert ("problem", warning["text"]) in recorded(api, session_id)
    assert warning["text"] not in [text for _, text in chat(api, session_id)]


def test_a_cyclic_edit_chain_does_not_match_the_current_scene() -> None:
    job = Job.objects.create(product=Product.objects.create())
    scene = job.scenes.create(number=1)
    original = scene.produced.create(
        job=job, kind=ProducedItem.Kind.STARTING_PICTURE, file="original.png"
    )
    edited = scene.produced.create(
        job=job,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        version=2,
        file="edit.png",
        sent={"edited_from": original.pk},
    )
    assert scene_pictures.matches(edited, scene)

    original.sent = {"edited_from": edited.pk}
    original.save(update_fields=["sent"])
    assert not scene_pictures.matches(edited, scene)

    original.delete()
    assert not scene_pictures.matches(edited, scene)


def test_sixteen_picks_are_refused_before_any_picture_is_paid_for(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    fake_model.respond(
        "scene_agent",
        turn(
            calls=[("draw_starting_picture", {**PICTURE_FORM, "picks": PICTURE_FORM["picks"] * 16})]
        ),
        turn(calls=[("give_up", {"reason": "Choose fewer photos."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show use.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    assert "15 at most" in str(handoffs("scene_agent")[-1])
    assert paid_for().count("draw_scene_picture") == 0


@pytest.mark.parametrize(
    ("item", "take", "excluded", "reason"),
    [
        (99, "Use its handle.", [], "Pick a library photo"),
        (1, "  ", [], "say what to take from it"),
        (1, "Use its handle.", [1], "An owner-excluded photo"),
    ],
)
def test_a_draw_requires_an_allowed_library_photo_and_a_job_for_it(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    item: int,
    take: str,
    excluded: list[int],
    reason: str,
) -> None:
    from .conftest import results_of

    Scene.objects.filter(number=2).update(excluded=excluded)
    picks = [{"item": item, "take": take}]
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", {**PICTURE_FORM, "picks": picks})]),
        turn(calls=[("give_up", {"reason": "I need to find another photo."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show use.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    (answer,) = results_of("draw_starting_picture")
    assert answer.startswith("Refused:")
    assert reason in answer
    assert not handoffs("draw_scene_picture")


def test_a_provider_safety_refusal_does_not_make_a_starting_picture(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    from gateway.types import BlockedBySafetyFilter

    from .conftest import recorded, results_of

    fake_model.respond("draw_scene_picture", BlockedBySafetyFilter("Refused the reference."))
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("give_up", {"reason": "I need to find another photo."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show use.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    (answer,) = results_of("draw_starting_picture")
    assert answer.startswith("Refused:")
    assert "safety filter refused" in answer
    assert any("no starting picture was drawn" in note for _, note in recorded(api, session_id))
    assert not handoffs("check_scene_picture")
    assert _rulings(2) == []


@pytest.mark.parametrize("fallback", [False, True])
# A pick goes as its redrawn cut-out only when the side picker fails (#524).
@pytest.mark.usefixtures("side_picker_refused")
def test_picked_photo_is_cut_out_and_recoloured_before_draw_and_check(
    fake_model: FakeModel,
    fallback: bool,
    api: Any,
    session_id: str,
    request: pytest.FixtureRequest,
    picture_checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .conftest import LABELLED

    fake_model.answer_unscripted(
        "label_photo",
        lambda request: (
            {**LABELLED, "alone": "no", "colour": "black"}
            if request.handoff.model_dump()["photo"].endswith("/mug-side.png")
            else LABELLED
        ),
    )
    request.getfixturevalue("sage_green_plan")
    fake_model.respond(
        "scene_agent",
        turn(
            calls=[
                (
                    "draw_starting_picture",
                    {**PICTURE_FORM, "picks": [{"item": 2, "take": "Copy the handle."}]},
                )
            ]
        ),
        turn(calls=[("give_up", {"reason": "Need another angle."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show use.", "quotes": ["go on"]}),
    )
    if fallback:
        from gateway.types import BlockedBySafetyFilter

        fake_model.respond(
            "recolour_picture", BlockedBySafetyFilter("refused"), BlockedBySafetyFilter("refused")
        )
    run(fake_model, steps)
    made = ProducedItem.objects.get(kind="starting_picture", scene__number=2)
    assert made.sent is not None
    photos = made.sent["photos"]
    assert photos[0]["file"] != photos[0]["original_file"]
    assert paid_for().count("make_product_only") == 1
    assert paid_for().count("recolour_picture") == (2 if fallback else 1)
    if fallback:
        from .conftest import recorded

        assert "refused to paint it" in str(recorded(api, session_id)).lower()
    assert handoffs("draw_scene_picture")[0]["pictures"] == [p["file"] for p in photos]
    # The check tells the pick's page label, and that it went recoloured unless the paint
    # was refused; photo 1, unpicked, goes as an extra view (#516).
    pick, _view, room = (p["line"] for p in photos)
    sent_as = "" if fallback else "; sent recoloured to sage-green"
    assert handoffs("check_scene_picture")[0]["photos"] == [
        f"{pick} (The page photo shows: {FRONT}, side: front{sent_as}.)",
        # The picker refused, so the view is labelled from the library alone (#525 fallback).
        VIEW_2.replace("page photo 2: the product alone", f"page photo 1: {FRONT} (side: front)"),
        room,
    ]


def test_six_failed_pictures_keep_agent_alive_but_refuse_a_seventh_draw(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    failed = {**PICTURE_PASSES, "physics": {"passes": False, "says": "The object floats."}}
    fake_model.answer_unscripted("check_scene_picture", lambda _: failed)
    fake_model.respond(
        "scene_agent",
        *[turn(calls=[("draw_starting_picture", PICTURE_FORM)]) for _ in range(7)],
        turn(calls=[("give_up", {"reason": "Need a different view."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show use.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)
    assert paid_for().count("draw_scene_picture") == 6
    assert "All 6 starting-picture tries of this run have been used" in str(
        handoffs("scene_agent")[-1]
    )
    assert ProducedItem.objects.filter(kind="starting_picture", scene__number=2).count() == 6


def _check_requests(fake_model: FakeModel) -> list[Any]:
    return [r for r in fake_model.asked if r.purpose == "check_scene_picture"]


def _draw_twice_then_give_up(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, scene: int
) -> None:
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("draw_starting_picture", {**PICTURE_FORM, "pose": "Drawn again"})]),
        turn(calls=[("give_up", {"reason": "Enough for this test."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": scene, "instruction": "Go on.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)


def _rulings(scene: int) -> list[Any]:
    return list(
        ProducedItem.objects.filter(kind="starting_picture", scene__number=scene)
        .order_by("version")
        .values_list("ruling", flat=True)
    )


def test_a_plausible_part_unseen_in_the_photos_does_not_fail_the_picture(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    finding = "A pump no photo shows is drawn."
    unseen = {"passes": False, "says": finding}
    fake_model.respond(
        "check_scene_picture", {**PICTURE_PASSES, "only_seen_parts": unseen}, PICTURE_PASSES
    )
    _draw_twice_then_give_up(fake_model, say, steps, scene=2)

    assert _rulings(2) == [{"status": "passed", "answers": PICTURE_PASSES}] * 2
    assert finding not in str(handoffs("scene_agent")[1])
    assert paid_for().count("draw_scene_picture") == 2


def test_a_label_facing_the_camera_passes_at_any_size(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    """Ticket #427: the check never asks about a label's size, so a small facing label
    passes when the other questions pass."""
    small = {"faces_camera": True, "product_height_percent": 10, "says": "A small label."}
    # A reply in the old shape, with a label answer, still reads.
    fake_model.respond("check_scene_picture", {**PICTURE_PASSES, "label": small})
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", {**PICTURE_FORM, "size": "A tenth of the height"})]),
        turn(calls=[("give_up", {"reason": "Enough for this test."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Go on.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    [ruling] = _rulings(2)
    assert ruling["status"] == "passed"
    assert "label_rule" not in ruling
    assert "label" not in ruling["answers"]


def test_the_check_is_told_the_scene_and_asks_no_hook_question(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    # The hook question never failed a picture in round 12: deleted, and the scene agent is
    # told it instead (Julian, Nov 9 2026, rules review).
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond(
        "scene_agent",
        turn(calls=[("draw_starting_picture", PICTURE_FORM)]),
        turn(calls=[("give_up", {"reason": "Enough for this test."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 1, "instruction": "Go on.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    [ruling] = _rulings(1)
    assert ruling["status"] == "passed"
    assert "hook" not in ruling["answers"]
    first = _check_requests(fake_model)[0]
    assert first.handoff.scene_kind == "Talking"
    assert Scene.objects.get(number=1).shows in first.handoff.scene_action


def test_a_talking_scenes_action_says_how_she_is_filmed() -> None:
    from agents.scene_agent.picture_check import scene_action

    talking = Scene(
        kind="talking",
        shows="",
        talking_style="selfie",
        product_state="out of the box",
        shows_to_lens=True,
    )
    assert scene_action(talking) == (
        "The presenter says the line to camera; talking style: selfie; "
        "the product: out of the box; she only shows the product to the lens"
    )
    assert scene_action(Scene(kind="broll", shows="", talking_style="selfie")) == "Not written"
    assert scene_action(Scene(kind="broll", shows="A hand pours")) == "A hand pours"


@pytest.mark.parametrize("case", ["no picks", "over the cap"])
def test_an_edit_sends_the_earlier_product_photos_without_new_picks(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    picture_checked: None,
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
    case: str,
) -> None:
    from gateway.fake import meanwhile

    from .conftest import chat, recorded

    def change_the_draw() -> None:
        original = ProducedItem.objects.get(kind="starting_picture", scene__number=2)
        assert original.sent is not None
        if case == "over the cap":
            a, b, room = original.sent["photos"]
            more = [
                {**a, "line": f"Image {n}: Copy detail {n}.", "library_number": n}
                for n in range(3, 18)
            ]
            original.sent["photos"] = [a, b, *more, room]
            original.save(update_fields=["sent"])

    fake_model.respond(
        "scene_agent",
        turn(
            calls=[
                (
                    "draw_starting_picture",
                    {
                        **PICTURE_FORM,
                        "picks": [
                            {"item": 1, "take": "Copy the shape."},
                            {"item": 2, "take": "Copy the handle."},
                        ],
                    },
                )
            ]
        ),
        meanwhile(
            change_the_draw,
            turn(
                calls=[
                    (
                        "edit_starting_picture",
                        {
                            "keep": ["The mug, room and hand"],
                            "change": "Tilt the mug a little",
                            "anything_else": "not needed here",
                            "picks": [],
                        },
                    )
                ]
            ),
        ),
        turn(calls=[("give_up", {"reason": "The edited picture is ready."})]),
    )
    calling(
        fake_model,
        say,
        ("start_scene_agent", {"scene": 2, "instruction": "Show the pour.", "quotes": ["go on"]}),
    )
    run(fake_model, steps)

    original, edited = ProducedItem.objects.filter(
        kind="starting_picture", scene__number=2
    ).order_by("version")
    assert original.sent is not None and edited.sent is not None
    a, b = [p["file"] for p in original.sent["photos"][:2]]
    edit = handoffs("draw_scene_picture")[1]
    sent = [p["library_number"] for p in edited.sent["photos"]]
    warnings = [
        row
        for row in api.get(f"/api/sessions/{session_id}/warnings/").json()
        if row["kind"] == "too_many_pictures"
    ]
    if case == "no picks":
        assert edit["pictures"] == [original.file, a, b]
        assert "Image 2: Copy the shape. Image 3: Copy the handle." in edit["prompt"]
        assert "same look and light" not in edit["prompt"]
        assert sent == [1, 2] and warnings == []
    if case == "over the cap":
        # 17 earlier photos, 15 sent: the oldest two are left out, with a developer notice.
        assert len(edit["pictures"]) == 16
        assert sent == list(range(3, 18))
        assert "Image 2: Copy detail 3." in edit["prompt"]
        assert "Image 16: Copy detail 17." in edit["prompt"]
        [warning] = warnings
        assert "earlier library photos 1, 2 were left out" in warning["text"]
        assert ("problem", warning["text"]) in recorded(api, session_id)
        assert warning["text"] not in [text for _, text in chat(api, session_id)]
