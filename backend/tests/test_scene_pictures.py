"""Starting pictures through the chat, with only external models scripted."""

from collections.abc import Callable
from typing import Any

import pytest

from agents.one_agent_scenes import DEFAULT_TAKE
from gateway.fake import FakeModel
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


@pytest.fixture
def picture_checked(fake_model: FakeModel) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)


@pytest.fixture
def sage_green_plan(fake_model: FakeModel, page_read: str, say: Callable[..., None]) -> None:
    """Save a checked ad for a shade that differs from its green page photos."""
    from .test_write_plan import free_plan_from

    plan = free_plan_from(plan_for_scenes(BROLL_PLAN, product_colour="sage green"))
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
    from gateway.models import ModelCall

    from .test_one_agent_scene_pictures import draw

    calling(
        fake_model,
        say,
        draw(2, picks=[{"library_item": 1, "take": "Copy the shape and glaze."}]),
    )
    run(fake_model, steps)

    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=2)
    assert made.sent is not None
    [drawing] = handoffs("draw_scene_picture")
    check = ModelCall.objects.get(purpose="check_scene_picture")
    files = [photo["file"] for photo in made.sent["photos"]]
    assert drawing["pictures"] == files
    assert [image["key"] for image in check.images] == [made.file, *files]
    assert "Copy the shape and glaze." in drawing["prompt"]
    assert made.ruling == {"status": "passed", "answers": PICTURE_PASSES}
    assert paid_for().count("draw_scene_picture") == 1
    assert ("draw_scene_picture", "1152x2048") in fake_model.edits_asked
    assert fake_model.picture_qualities[-1] == "high"


def test_the_producer_redraws_a_failed_picture_with_its_check_result(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .test_one_agent_scene_pictures import draw, recent_results

    failure = {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The rim is square."}}
    # Still flagged after code redraws the product (agents/scene_agent/product_redraw.py).
    fake_model.respond("check_scene_picture", failure, failure, PICTURE_PASSES)
    calling(fake_model, say, draw(2))
    run(fake_model, steps)
    assert "The rim is square." in recent_results(fake_model)[-1].text

    calling(fake_model, say, draw(2, description="The round rim is visible from above."))
    run(fake_model, steps)

    assert paid_for().count("draw_scene_picture") == 2
    assert list(
        ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=2)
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
    from .test_one_agent_scene_pictures import draw

    fake_model.respond(
        "check_scene_picture", UnusableReply("No answer", input_tokens=0, output_tokens=0)
    )
    calling(fake_model, say, draw(2))
    run(fake_model, steps)

    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=2)
    assert made.ruling == {"status": "unchecked", "answers": None}
    look = "Scene 2's starting picture could not be checked. Please look at it yourself."
    assert ("problem", look) in recorded(api, session_id)
    shown = api.get(f"/api/sessions/{session_id}/messages/").json()
    assert [message["level"] for message in shown if message["text"] == look] == ["info"]


def test_failed_picture_can_be_edited_then_checked_with_the_same_product_photo(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .conftest import results_of
    from .test_one_agent_scene_pictures import draw

    failure = {**PICTURE_PASSES, "product_same": {"passes": False, "says": "The rim is square."}}
    edit = (
        "edit_scene_picture",
        {"scene": 2, "change": "Make the rim round", "keep": ["the grip"]},
    )
    # Still flagged after code redraws the product (agents/scene_agent/product_redraw.py).
    fake_model.respond("check_scene_picture", failure, failure, PICTURE_PASSES)
    calling(fake_model, say, edit, draw(2, picks=[{"library_item": 1, "take": "Copy the glaze."}]))
    run(fake_model, steps)
    calling(fake_model, say, (edit[0], {**edit[1], "change": ""}), edit)
    run(fake_model, steps)

    old, new = ProducedItem.objects.filter(
        kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=2
    ).order_by("version")
    assert old.sent is not None and new.sent is not None
    [_, edited] = handoffs("draw_scene_picture")
    assert edited["pictures"][0] == old.file
    assert old.sent["photos"][0]["file"] in edited["pictures"][1:]
    assert new.sent["edited_from"] == old.pk
    assert new.ruling == {"status": "passed", "answers": PICTURE_PASSES}
    assert len(results_of("edit_scene_picture")) == 3
    assert all("Refused" in result for result in results_of("edit_scene_picture")[:2])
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

    from .test_one_agent_film import film
    from .test_one_agent_scene_pictures import draw

    calling(
        fake_model,
        say,
        draw(
            2,
            picks=[
                {"library_item": 1, "take": "Copy the shape."},
                {"library_item": 2, "take": "Copy the handle."},
            ],
        ),
    )
    run(fake_model, steps)
    for number in range(edits):
        calling(
            fake_model,
            say,
            (
                "edit_scene_picture",
                {
                    "scene": 2,
                    "keep": ["The mug and hand"],
                    "change": f"Move the handle {number + 1} inches closer to the lens.",
                },
            ),
        )
        run(fake_model, steps)
    fake_model.respond("transcribe_line", {"text": Scene.objects.get(number=2).line})
    calling(fake_model, say, film(2))
    run(fake_model, steps)

    originals = list(
        ProducedItem.objects.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=2
        ).order_by("version")
    )
    first, edited = originals[0], originals[-1]
    assert first.sent is not None and edited.sent is not None
    product_photos = {
        photo["file"] for photo in first.sent["photos"] if photo.get("library_number")
    }
    assert len(product_photos) == 2 and len(originals) == edits + 1
    check = ModelCall.objects.filter(purpose="check_scene_picture").order_by("pk").last()
    assert check is not None
    assert product_photos | {edited.file} <= {image["key"] for image in check.images}
    clip = ProducedItem.objects.get(kind=ProducedItem.Kind.CLIP, scene__number=2)
    assert clip.sent is not None
    assert {photo["library_number"] for photo in clip.sent["picture_photos"]} == {1, 2}
    for purpose in ("check_clip_references", "check_clip_product"):
        judge = ModelCall.objects.filter(purpose=purpose).first()
        assert judge is not None
        assert product_photos | {edited.file} <= {image["key"] for image in judge.images}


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
    from agents.scene_agent.photos import evidence_photos

    from .conftest import chat, recorded, results_of
    from .test_one_agent_scene_pictures import draw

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

    calling(
        fake_model,
        say,
        draw(2, picks=[{"library_item": 1, "take": "Copy the shape and glaze."}]),
    )
    run(fake_model, steps)
    damage_source()
    original = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=2)
    assert original.sent is not None
    assert [photo.file for photo in evidence_photos(original)] == [
        photo["file"] for photo in original.sent["photos"] if not photo.get("page_view")
    ]
    calling(
        fake_model,
        say,
        ("edit_scene_picture", {"scene": 2, "change": "Show the handle.", "keep": ["The mug"]}),
    )
    assert "starting picture is out of date" in results_of("edit_scene_picture")[-1]
    assert not steps.held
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


def test_seventeen_picks_are_refused_before_any_picture_is_paid_for(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    say: Callable[..., None],
) -> None:
    from .conftest import results_of
    from .test_one_agent_scene_pictures import draw

    calling(
        fake_model,
        say,
        draw(2, picks=[{"library_item": 1, "take": "Copy the shape and glaze."}] * 17),
    )
    [result] = results_of("draw_scene_picture")
    assert "at most 16 reference photos" in result
    assert paid_for().count("draw_scene_picture") == 0


@pytest.mark.parametrize(
    ("item", "take", "excluded", "reason"),
    [
        (99, "Use its handle.", [], "no picture 99"),
        (1, "Use its handle.", [1], "The owner excluded a picked photo"),
    ],
)
def test_a_draw_requires_an_allowed_library_photo_and_a_job_for_it(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    say: Callable[..., None],
    item: int,
    take: str,
    excluded: list[int],
    reason: str,
) -> None:
    from .conftest import results_of
    from .test_one_agent_scene_pictures import draw

    Scene.objects.filter(number=2).update(excluded=excluded)
    calling(fake_model, say, draw(2, picks=[{"library_item": item, "take": take}]))

    (answer,) = results_of("draw_scene_picture")
    assert answer.startswith("Refused:")
    assert reason in answer
    assert not handoffs("draw_scene_picture")


def test_a_draw_supplies_a_take_for_a_reference_left_blank(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    say: Callable[..., None],
    steps: HeldSteps,
    picture_checked: None,
) -> None:
    from .conftest import results_of
    from .test_one_agent_scene_pictures import draw

    calling(fake_model, say, draw(2, picks=[{"library_item": 1, "take": "  "}]))

    (answer,) = results_of("draw_scene_picture")
    assert answer.startswith("Started")
    assert "Code used the take 'Match this picture.'" in answer
    run(fake_model, steps)
    (request,) = handoffs("draw_scene_picture")
    assert DEFAULT_TAKE in request["prompt"]


def test_a_provider_safety_refusal_does_not_make_a_starting_picture(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
    api: Any,
    session_id: str,
) -> None:
    from gateway.types import BlockedBySafetyFilter

    from .conftest import recorded
    from .test_one_agent_scene_pictures import draw, recent_results

    fake_model.respond("draw_scene_picture", BlockedBySafetyFilter("Refused the reference."))
    calling(fake_model, say, draw(2))
    run(fake_model, steps)

    [answer] = recent_results(fake_model)
    assert "safety filter refused" in answer.text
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
    from .test_one_agent_scene_pictures import draw

    fake_model.answer_unscripted(
        "label_photo",
        lambda request: (
            {**LABELLED, "alone": "no", "colour": "black"}
            if request.handoff.model_dump()["photo"].endswith("/mug-side.png")
            else LABELLED
        ),
    )
    request.getfixturevalue("sage_green_plan")
    calling(
        fake_model,
        say,
        draw(2, picks=[{"library_item": 2, "take": "Copy the handle."}]),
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
    [check] = handoffs("check_scene_picture")
    assert "Copy the handle." in check["photos"][0]
    assert "The page photo shows:" in check["photos"][0]
    assert ("sent recoloured to sage-green" in check["photos"][0]) is not fallback


def test_six_failed_pictures_refuse_a_seventh_draw_in_the_same_run(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    from .conftest import results_of
    from .test_one_agent_scene_pictures import draw

    failed = {**PICTURE_PASSES, "physics": {"passes": False, "says": "The object floats."}}
    fake_model.answer_unscripted("check_scene_picture", lambda _: failed)
    for _ in range(7):
        calling(fake_model, say, draw(2))
        run(fake_model, steps)
    assert paid_for().count("draw_scene_picture") == 6
    assert (
        "All 6 starting-picture tries of this run have been used"
        in results_of("draw_scene_picture")[-1]
    )
    assert ProducedItem.objects.filter(kind="starting_picture", scene__number=2).count() == 6


def _check_requests(fake_model: FakeModel) -> list[Any]:
    return [r for r in fake_model.asked if r.purpose == "check_scene_picture"]


def _draw_twice(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, scene: int
) -> None:
    from .test_one_agent_scene_pictures import draw

    calling(fake_model, say, draw(scene))
    run(fake_model, steps)
    calling(fake_model, say, draw(scene, description="Frame the product at a different angle."))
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
    from .test_one_agent_scene_pictures import recent_results

    finding = "A pump no photo shows is drawn."
    unseen = {"passes": False, "says": finding}
    fake_model.respond(
        "check_scene_picture", {**PICTURE_PASSES, "only_seen_parts": unseen}, PICTURE_PASSES
    )
    _draw_twice(fake_model, say, steps, scene=2)

    assert _rulings(2) == [{"status": "passed", "answers": PICTURE_PASSES}] * 2
    assert all(finding not in result.text for result in recent_results(fake_model))
    assert paid_for().count("draw_scene_picture") == 2


def test_a_label_facing_the_camera_passes_at_any_size(
    fake_model: FakeModel,
    scene_agent_ready: None,  # noqa: F811
    steps: HeldSteps,
    say: Callable[..., None],
) -> None:
    """Ticket #427: the check never asks about a label's size, so a small facing label
    passes when the other questions pass."""
    from .test_one_agent_scene_pictures import draw

    small = {"faces_camera": True, "product_height_percent": 10, "says": "A small label."}
    # A reply in the old shape, with a label answer, still reads.
    fake_model.respond("check_scene_picture", {**PICTURE_PASSES, "label": small})
    calling(fake_model, say, draw(2, description="Frame the mug's label at a tenth of the height."))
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
    from .test_one_agent_scene_pictures import draw

    # The hook question never failed a picture in round 12: deleted, and the scene agent is
    # told it instead (Julian, Nov 9 2026, rules review).
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    calling(fake_model, say, draw())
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
    from jobs.library import Made, PictureLabel, add_to_library

    from .conftest import LABELLED, chat, recorded
    from .test_one_agent_scene_pictures import draw

    def change_the_draw() -> None:
        original = ProducedItem.objects.get(kind="starting_picture", scene__number=2)
        assert original.sent is not None
        if case == "over the cap":
            a, b, *other = original.sent["photos"]
            more = []
            label = PictureLabel.model_validate(LABELLED)
            for _ in range(15):
                item = add_to_library(original.job, a["original_file"], label, Made(references=[1]))
                more.append(
                    {
                        **a,
                        "line": f"Image {item.number}: Copy detail {item.number}.",
                        "library_number": item.number,
                    }
                )
            original.sent["photos"] = [a, b, *more, *other]
            original.save(update_fields=["sent"])

    calling(
        fake_model,
        say,
        draw(
            2,
            picks=[
                {"library_item": 1, "take": "Copy the shape."},
                {"library_item": 2, "take": "Copy the handle."},
            ],
        ),
    )
    run(fake_model, steps)
    change_the_draw()
    calling(
        fake_model,
        say,
        (
            "edit_scene_picture",
            {"scene": 2, "change": "Tilt the mug a little", "keep": ["The mug, room and hand"]},
        ),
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
        earlier = [p["library_number"] for p in original.sent["photos"] if "library_number" in p]
        assert len(edit["pictures"]) == 16
        assert len(earlier) == 17 and sent == earlier[2:]
        assert f"Image 2: Copy detail {sent[0]}." in edit["prompt"]
        assert f"Image 16: Copy detail {sent[-1]}." in edit["prompt"]
        [warning] = warnings
        assert "earlier library photos 1, 2 were left out" in warning["text"]
        assert ("problem", warning["text"]) in recorded(api, session_id)
        assert warning["text"] not in [text for _, text in chat(api, session_id)]
