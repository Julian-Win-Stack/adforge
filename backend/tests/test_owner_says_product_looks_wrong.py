"""When the shop owner says the product looks wrong in a scene (#1560): the filing's yes/no box
hands over the look line, the real photos and the picture; the scene's picture tools wait for
check_product_look; its answer saves the changed parts and code redoes the scene's pictures.
Outside services faked."""

from collections.abc import Callable
from typing import Any

import pytest
from django.db.models import F
from django.utils import timezone
from rest_framework.test import APIClient

from adforge import file_store
from agents import look_check, one_agent_changes, product_shots
from agents.models import AskedChangeFiling, ToolCall
from agents.scene_agent import part_fix
from agents.scene_agent.draw_starting_picture import DRAW_PURPOSE
from agents.scene_agent.photos import one_photo
from chat.models import Session
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import StepFinished, UnusableReply
from jobs import notices, product_look
from jobs.models import LibraryItem, ProducedItem, Product, Scene, SceneAgentRun, SceneStep

from .conftest import LOOK_WRITTEN, MUG_SIDE, HeldSteps, handoffs, recorded, results_of
from .test_draw_product_shots import drawn, redo, shot, shots, six_scenes  # noqa: F401
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_part_fix import measurements

pytestmark = pytest.mark.django_db(transaction=True)

OWNER = "The mug in scene 2 has a second handle. The real one has one handle."
WRONG = "The mug in scene 2 has a second handle."
BLOCKED = "Answer check_product_look for scene 2 first"
NEW_PARTS = "the cup and one loop handle, nothing else"
END = ("make_end_picture", {"scene": 2, "change": "The mug is lifted.", "keep": ["the sill"]})


def filed(scene: int = 2, **details: Any) -> tuple[str, dict[str, Any]]:
    return "file_scene_change", {
        "scene": scene,
        "instruction": "Draw the mug with its one handle.",
        "quotes": [WRONG],
        "new_asked_change": "The mug shows its one handle.",
        "product_looks_wrong": True,
        **details,
    }


def checked(
    look_line: Any, picture_change: str = "", scene: int = 2, fix: str | None = look_check.WHOLE
) -> tuple[str, Any]:
    arguments: dict[str, Any] = {"scene": scene, "look_line": look_line}
    if picture_change:
        arguments["picture_change"] = picture_change
    if fix is not None:
        arguments["fix"] = fix
    return "check_product_look", arguments


def one_part_wrong() -> list[dict[str, str]]:
    return [{"part": "parts", "text": NEW_PARTS}]


def told(fake_model: FakeModel, say: Callable[..., None], words: str, *calls: Any) -> None:
    fake_model.respond("produce", turn(calls=list(calls)))
    say(words)


def scene_2_drawn_and_filed(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, **filing: Any
) -> None:
    """Scenes 1 and 2 drawn as product shots, scene 3 drawn alone; the owner says scene 2's
    product looks wrong and the Producer files it."""
    drawn(fake_model, say, steps, shots(1, 2), draw(3))
    told(fake_model, say, OWNER, filed(**filing))


def pictures_of(scene: int) -> list[ProducedItem]:
    return list(
        ProducedItem.objects.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, scene__number=scene
        ).order_by("pk")
    )


def shot_requests() -> list[dict[str, Any]]:
    return handoffs(product_shots.SHOT_PURPOSE)


# --- Step 1: the box ---------------------------------------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_the_box_left_out_or_blank_is_refused_with_a_plain_line(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    without = filed()
    del without[1]["product_looks_wrong"]
    told(fake_model, say, OWNER, without, filed(product_looks_wrong=None))

    left_out, blank = results_of("file_scene_change")
    assert "product_looks_wrong" in left_out and left_out.startswith("Refused")
    assert blank.startswith("Refused") and one_agent_changes.LOOKS_WRONG_BLANK in blank
    assert not AskedChangeFiling.objects.exists()


@pytest.mark.usefixtures("six_scenes")
def test_with_the_box_at_no_the_filing_is_as_before_and_nothing_waits(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps, product_looks_wrong=False)
    told(
        fake_model,
        say,
        "Go on.",
        redo((2, "Lift it."), same_picture_reason="The saved photo shows this side."),
    )
    steps.run_held()

    [answer] = results_of("file_scene_change")
    assert answer.startswith("Filed the owner's change for scene 2.")
    assert "look line" not in answer
    assert not AskedChangeFiling.objects.get().product_looks_wrong
    assert results_of("draw_product_shots")[-1].startswith("Started scenes 2")
    assert len(pictures_of(2)) == 2


# --- Step 2: what the filing hands over; step 4: the block ------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_a_yes_hands_over_the_parts_the_real_photos_and_the_picture(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    Scene.objects.filter(number=2).update(photo_this_way="2")
    scene_2_drawn_and_filed(fake_model, say, steps)

    [answer] = results_of("file_scene_change")
    for name, label in product_look.PART_NAMES.items():
        text = LOOK_WRITTEN.get(name) or "(empty)"
        assert f"- {name} ({label}): {text}" in answer
    assert look_check.NEXT_STEP.format(scene=2) in answer
    call = ToolCall.objects.get(tool="file_scene_change")
    real = LibraryItem.objects.get(number=2).file
    [picture] = pictures_of(2)
    assert [each["key"] for each in call.pictures] == [real, picture.file]
    assert "real photo of the product" in call.pictures[0]["label"]
    # The Producer is shown them on its next turn.
    told(fake_model, say, "And?")
    shown = [
        image.key
        for event in fake_model.turns_taken[-1].handoff.conversation
        for image in getattr(event, "pictures", ())
    ]
    assert real in shown and picture.file in shown


@pytest.mark.usefixtures("six_scenes")
def test_until_the_look_is_checked_the_scenes_picture_tools_are_refused_and_others_are_not(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps)
    told(fake_model, say, "Do something.", END)
    told(
        fake_model,
        say,
        "Fix scene 2.",
        draw(2),
        ("edit_scene_picture", {"scene": 2, "change": "One handle.", "keep": ["the sill"]}),
        redo((2, "One handle.")),
        shots(2, 4),
        END,
        draw(4),
    )

    for tool in ("draw_scene_picture", "edit_scene_picture", "make_end_picture"):
        assert BLOCKED in results_of(tool)[-1 if tool != "draw_scene_picture" else -2], tool
    redone, together = results_of("draw_product_shots")[-2:]
    assert BLOCKED in redone and BLOCKED in together
    # Another scene isn't affected.
    assert results_of("draw_scene_picture")[-1].startswith("Started scene 4")
    # Filming the scene's existing picture is not part of the block.
    told(fake_model, say, "Film it.", film(2, owner_asked=True))
    assert BLOCKED not in results_of("film")[-1]


# --- Step 3 and 5: the answer, and what code does ----------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_one_wrong_part_changes_only_that_part_and_redoes_the_shot_from_its_photo(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps)
    before = Product.objects.get().product_look_parts
    told(fake_model, say, "Fix it.", checked(one_part_wrong()))
    steps.run_held()

    after = Product.objects.get().product_look_parts
    assert after == {**before, "parts": NEW_PARTS}
    look = Product.objects.get().product_look
    assert "Parts: " + NEW_PARTS in look
    # One new starting picture for scene 2, from its saved shot and photo.
    first, second, again = shot_requests()
    assert again["details"]["scene"] == second["details"]["scene"] == 2
    assert product_shots.ONE_PHOTO_LINE in again["prompt"]
    assert product_look.DRAWING_LINE.format(look=look) not in again["prompt"]
    assert again["pictures"][0] == LibraryItem.objects.get(number=1).file
    old, new = pictures_of(2)
    assert new.sent["form"]["wide"]["index"] == old.sent["form"]["wide"]["index"]  # type: ignore[index]
    [answer] = results_of("check_product_look")
    assert "Changed the look line's parts; every other part is as it was." in answer
    assert "from its saved shot and its one shop photo" in answer
    assert look_check.OUT_OF_DATE in answer
    # The other scenes drawn with the older look line are listed, not redone.
    assert product_look.older_look_line(["scene 3"]) in answer
    assert len(pictures_of(1)) == len(pictures_of(3)) == 1
    # The tools work again for scene 2.
    told(
        fake_model,
        say,
        "Lift it.",
        redo((2, "Lift it."), same_picture_reason="The saved photo shows this side."),
    )
    assert results_of("draw_product_shots")[-1].startswith("Started scenes 2")


@pytest.mark.usefixtures("six_scenes")
def test_the_look_checks_redo_keeps_what_touches_the_product_in_the_same_call(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    hand = "A hand holds the mug by its handle."
    two = (
        "draw_product_shots",
        {
            "people_place_light": "No people. A pale wooden windowsill in soft morning light.",
            "shots": [shot(1), shot(2, on_product=hand)],
        },
    )
    drawn(fake_model, say, steps, two)
    told(fake_model, say, OWNER, filed())
    fake_model.respond("shot_side_after_draw", {"side": "back", "second_side": "none"})
    drawn(fake_model, say, steps, checked("right", "Draw one handle only."))

    *_, again = shot_requests()
    assert again["details"]["scene"] == 2
    assert f"What touches, holds or lies on the product: {hand}" in again["prompt"]
    assert not handoffs(product_shots.ADD_PURPOSE)
    assert again["pictures"][0] == LibraryItem.objects.get(number=1).file
    assert "Draw one handle only." in again["prompt"]
    assert len(pictures_of(2)) == 2
    assert fake_model.left("shot_side_after_draw") == 1


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("fix_part", [False, True])
def test_the_look_line_is_right_keeps_every_part_and_redraws_a_drawn_picture_with_the_change(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, fix_part: bool
) -> None:
    # Unlike the batched product shots, this scene's generic draw has no planned photo.
    Scene.objects.filter(number=3).update(photo_this_way="")
    drawn(fake_model, say, steps, shots(1, 2), draw(3))
    owner_words = "The mug in scene 3 has a second handle."
    fake_model.respond("produce", turn(calls=[filed(3, quotes=[owner_words])]))
    say(owner_words, *(("owner-mug.png", MUG_SIDE),) if fix_part else ())
    before = Product.objects.get().product_look_parts
    if fix_part:
        measurements(fake_model, 0.6, 0.6)
        old = pictures_of(3)[0]
        filing = AskedChangeFiling.objects.get()
        photo = filing.owner_message.attachments.get().file
        told(
            fake_model,
            say,
            "Fix the handle.",
            (
                "check_product_look",
                {
                    "scene": 3,
                    "look_line": "right",
                    "fix": "fix the named part",
                    "part": "extra handle",
                    "what": "The mug only has the original handle.",
                },
            ),
        )
        [request] = handoffs(part_fix.WHOLE_PURPOSE)
        assert request["pictures"] == [old.file, photo]
        current = pictures_of(3)[-1]
        assert current.pk != old.pk
        [answer] = results_of("check_product_look")
        assert look_check.OUT_OF_DATE in answer
        assert look_check.END_AGAIN not in answer
        return

    drawn(fake_model, say, steps, checked("right", "Draw one handle only.", scene=3))

    assert Product.objects.get().product_look_parts == before
    first, again = handoffs(DRAW_PURPOSE)
    assert look_check.CHANGE_LINE.format(change="Draw one handle only.") in again["prompt"]
    assert first["prompt"].split("\n")[0] == again["prompt"].split("\n")[0]
    look = Product.objects.get().product_look
    assert product_look.DRAWING_LINE.format(look=look) in again["prompt"]
    assert len(pictures_of(3)) == 2
    [answer] = results_of("check_product_look")
    assert "The look line stays as it is." in answer
    assert "from its saved request" in answer
    assert "older look line" not in answer


@pytest.mark.parametrize(
    ("look_line", "change", "says"),
    [
        ("right", "", "picture_change is empty"),
        ([], "", "look_line is empty"),
        ([{"part": "handle shape", "text": "x"}], "", "is not a part of the look line"),
        ([{"part": "size", "text": " "}], "", "give new words for size"),
    ],
)
@pytest.mark.usefixtures("six_scenes")
def test_a_blank_or_unknown_answer_is_refused(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    look_line: Any,
    change: str,
    says: str,
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps)
    told(fake_model, say, "Fix it.", checked(look_line, change))

    [answer] = results_of("check_product_look")
    assert answer.startswith("Refused") and says in answer
    assert AskedChangeFiling.objects.get().look_checked is None


@pytest.mark.usefixtures("six_scenes")
def test_an_answer_with_no_waiting_filing_is_refused(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps, product_looks_wrong=False)
    told(fake_model, say, "Fix it.", checked("right", "One handle.", scene=2))

    [answer] = results_of("check_product_look")
    assert look_check.NO_FILING.format(scene=2) in answer


@pytest.mark.usefixtures("six_scenes")
def test_an_end_picture_is_made_again_from_the_new_start_with_the_old_end_change(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    drawn(fake_model, say, steps, END)
    [old_end] = ProducedItem.objects.filter(kind=ProducedItem.Kind.END_PICTURE)
    told(fake_model, say, OWNER, filed())
    drawn(fake_model, say, steps, checked(one_part_wrong()))
    steps.run_held()

    _, new = pictures_of(2)
    old_end_again, new_end = ProducedItem.objects.filter(
        kind=ProducedItem.Kind.END_PICTURE
    ).order_by("pk")
    assert old_end_again == old_end
    assert new_end.made_from == new
    assert new_end.sent["form"] == old_end.sent["form"]  # type: ignore[index]
    assert "end picture is made again" in results_of("check_product_look")[0]
    told(fake_model, say, "And?")
    ready = [
        event.text
        for event in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(event, StepFinished)
    ]
    assert any("Code started its end picture again" in text for text in ready)
    assert any(text.startswith("Scene 2. End picture") for text in ready)


@pytest.mark.usefixtures("six_scenes")
def test_no_end_picture_is_made_when_the_old_start_had_none(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps)
    drawn(fake_model, say, steps, checked(one_part_wrong()))
    steps.run_held()

    assert len(pictures_of(2)) == 2
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.END_PICTURE).exists()


@pytest.mark.usefixtures("six_scenes")
def test_with_the_tries_used_up_the_parts_are_saved_and_nothing_is_drawn(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps)
    # Filming the existing picture opens the filing's run; its tries are then used up.
    told(fake_model, say, "Film it.", film(2, owner_asked=True))
    steps.run_held()
    SceneAgentRun.objects.update(starting_pictures=F("starting_picture_limit"))
    drawn(fake_model, say, steps, checked(one_part_wrong()))

    assert Product.objects.get().product_look_parts["parts"] == NEW_PARTS
    assert len(shot_requests()) == 2
    [answer] = results_of("check_product_look")
    assert "Nothing was drawn for scene 2" in answer
    assert "starting-picture tries of this run have been used" in answer
    # The block is lifted all the same.
    assert AskedChangeFiling.objects.get().look_checked is not None


@pytest.mark.usefixtures("six_scenes")
def test_the_film_tool_films_the_new_starting_picture(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps)
    drawn(fake_model, say, steps, checked(one_part_wrong()))
    told(fake_model, say, "Film it.", film(2, owner_asked=True))
    steps.run_held()

    _, new = pictures_of(2)
    clip = ProducedItem.objects.get(kind=ProducedItem.Kind.CLIP, scene__number=2)
    assert clip.sent is not None and clip.sent["starting_picture"]["file"] == new.file


@pytest.mark.usefixtures("six_scenes")
def test_with_a_failed_look_line_a_yes_says_so_and_the_picture_is_redrawn_from_the_photos(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    def refuse(_: Any) -> dict[str, Any]:
        raise UnusableReply("The writer couldn't answer.", input_tokens=1, output_tokens=1)

    fake_model.answer_unscripted(product_look.PURPOSE, refuse)
    scene_2_drawn_and_filed(fake_model, say, steps)
    assert Product.objects.get().product_look_status == product_look.FAILED
    assert look_check.NO_LOOK_LINE in results_of("file_scene_change")[0]

    drawn(fake_model, say, steps, checked("right", "Draw one handle only."))

    *_, again = shot_requests()
    assert again["pictures"][0] == LibraryItem.objects.get(number=1).file
    assert product_look.DRAWING_LINE.split("{")[0] not in again["prompt"]
    assert "Draw one handle only." in again["prompt"]
    assert len(pictures_of(2)) == 2


@pytest.mark.usefixtures("six_scenes")
def test_correcting_the_look_line_without_a_scene_lists_the_scenes_drawn_with_the_older_one(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, session_id: str
) -> None:
    drawn(fake_model, say, steps, shots(1, 2), draw(3))
    told(
        fake_model,
        say,
        "The mug has one handle.",
        ("correct_product_card", {"line": "look", "look_parts": one_part_wrong()}),
    )

    [answer] = results_of("correct_product_card")
    assert product_look.older_look_line(["scene 3"]) in answer
    assert product_look.drawn_with_an_older_look(Session.objects.get(pk=session_id)) == [
        "scene 3",
    ]


@pytest.mark.usefixtures("six_scenes")
def test_an_edited_picture_is_redrawn_from_its_drawing_with_the_edits_change(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, draw(3))
    edit = ("edit_scene_picture", {"scene": 3, "change": "Turn the handle left.", "keep": ["x"]})
    drawn(fake_model, say, steps, edit)
    quote = "The mug in scene 3 has a second handle."
    told(fake_model, say, quote, filed(3, quotes=[quote]))
    drawn(fake_model, say, steps, checked("right", "Draw one handle only.", scene=3))

    first, *_, again = handoffs(DRAW_PURPOSE)
    change = look_check.CHANGE_LINE.format(change="Turn the handle left. Draw one handle only.")
    assert change in again["prompt"]
    assert "Edit image 1" not in again["prompt"]
    assert len(pictures_of(3)) == 3
    assert "from its saved request" in results_of("check_product_look")[0]


@pytest.mark.usefixtures("six_scenes")
def test_one_photo_shots_are_not_listed_when_the_look_line_changes(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, session_id: str
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    told(
        fake_model,
        say,
        "The mug has one handle.",
        ("correct_product_card", {"line": "look", "look_parts": one_part_wrong()}),
    )
    drawn(
        fake_model,
        say,
        steps,
        redo((1, "Lift it."), same_picture_reason="The saved photo shows this side."),
    )

    session = Session.objects.get(pk=session_id)
    assert product_look.drawn_with_an_older_look(session) == []


@pytest.mark.usefixtures("six_scenes")
def test_a_later_filing_at_no_does_not_lift_an_unanswered_yes(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps)
    quote = "Make scene 2 brighter."
    told(
        fake_model,
        say,
        quote,
        filed(quotes=[quote], new_asked_change=quote, product_looks_wrong=False),
        redo((2, "Brighter.")),
    )

    assert BLOCKED in results_of("draw_product_shots")[-1]


@pytest.mark.usefixtures("six_scenes")
def test_while_the_owner_pauses_no_end_picture_is_started_and_the_producer_is_told(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    session_id: str,
    api: APIClient,
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    drawn(fake_model, say, steps, END)
    told(fake_model, say, OWNER, filed())
    told(fake_model, say, "Fix it.", checked(one_part_wrong()))
    Session.objects.filter(pk=session_id).update(on_hold_since=timezone.now())
    steps.run_held()

    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.END_PICTURE).count() == 1
    assert not ToolCall.objects.filter(tool="make_end_picture", call_id__endswith="~end").exists()
    [(_, text)] = recorded(api, session_id, kind=notices.LOOK_CHECK_REDO_NOT_STARTED.name)
    assert text.startswith("Its end picture wasn't made again, as the owner paused the work")
    check = ToolCall.objects.get(tool="check_product_look")
    [step] = SceneStep.objects.filter(tool_call__call_id=f"{check.call_id}~2")
    assert "make it with make_end_picture" in step.result


@pytest.mark.usefixtures("six_scenes")
@pytest.mark.parametrize("via", ["producer", "owner-shot", "owner-legacy"])
def test_redo_uses_the_file_saved_by_the_named_part_fix(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, via: str
) -> None:
    drawn(fake_model, say, steps, draw(2) if via == "owner-legacy" else shots(2))
    photo = LibraryItem.objects.get(number=2)
    saved_file = photo.file
    told(
        fake_model,
        say,
        "Fix the handle from photo 2.",
        (look_check.PART_FIX_TOOL, {"scene": 2, "part": "handle", "what": "One.", "photo": 2}),
    )
    repaired = one_photo(pictures_of(2)[-1])
    assert repaired is not None and repaired.source.file == saved_file
    changed = file_store.save("updated-side.png", MUG_SIDE)
    photo.file = changed
    photo.save(update_fields=["file"])
    Product.objects.get().photos.filter(position=2).update(file=changed)

    if via == "producer":
        drawn(fake_model, say, steps, redo((2, "Lift it.")))
        check = ModelCall.objects.get(
            purpose="shot_side_check", handoff__shot=shot(2)["description"] + "\nChange: Lift it."
        )
        assert [image["key"] for image in check.images] == [saved_file]
    else:
        told(fake_model, say, OWNER, filed())
        told(fake_model, say, "Fix it.", checked(one_part_wrong()))
        steps.run_held()

    request = handoffs(DRAW_PURPOSE if via == "owner-legacy" else product_shots.SHOT_PURPOSE)[-1]
    assert request["pictures"][0] == saved_file
    assert changed not in request["pictures"]
    saved = one_photo(pictures_of(2)[-1])
    assert saved is not None and saved.replaced and saved.source.file == saved_file

    if via == "producer":
        drawn(
            fake_model,
            say,
            steps,
            (
                "draw_product_shots",
                {"redo": [{"scene": 2, "change": "Lower it.", "photo_this_way": 1}]},
            ),
        )
        saved = one_photo(pictures_of(2)[-1])
        assert saved is not None and not saved.replaced
        assert saved.source.file == LibraryItem.objects.get(number=1).file
