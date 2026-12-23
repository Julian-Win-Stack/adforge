"""After the owner's "the product looks wrong", check_product_look's `fix` box (#1629): "fix
only the product" redraws just the square around the product in the scene's pictures and keeps
the rest; "draw the picture again" draws the whole picture new, as before. For a tiny product
with guides, the hand-over also shows the guides and the starting picture enlarged on the
product. Through the chat, outside services faked."""

from collections.abc import Callable
from typing import Any

import numpy
import pytest
from rest_framework.test import APIClient

from agents import look_check, show_pictures
from agents.loop import NO_WHY
from agents.models import PLAN_DETAIL, AskedChangeFiling, ToolCall
from agents.scene_agent import product_redraw
from gateway.fake import FakeModel
from gateway.models import ModelCall
from jobs import notices, product_guides, product_look
from jobs.models import Job, ProducedItem, Product
from jobs.picture_rules import PEOPLE_FILM_FACT

from .conftest import (
    DRAWN_PRODUCT_FOUND,
    LOOK_WRITTEN,
    HeldSteps,
    handoffs,
    recorded,
    results_of,
)
from .test_draw_product_shots import drawn, redo, shots, six_scenes  # noqa: F401
from .test_owner_says_product_looks_wrong import (
    BLOCKED,
    END,
    NEW_PARTS,
    OWNER,
    checked,
    filed,
    one_part_wrong,
    pictures_of,
    told,
)
from .test_product_redraw import DRAWN_BOX, REDRAWN_BLUE, drawing, pixels, same_size  # noqa: F401
from .test_tool_answers import without_a_why

pytestmark = pytest.mark.django_db(transaction=True)

CHANGE = "The pendant has no ring above it."
ONLY = look_check.PRODUCT_ONLY
ZERO = {"left": 0.5, "top": 0.5, "right": 0.5, "bottom": 0.5}


def finding(fake_model: FakeModel, *drawn_boxes: dict[str, float] | None) -> None:
    """The box finder: each of `drawn_boxes` in turn in a drawn picture (the last one for every
    later one; None is not there), the redrawn patch always the same size as the drawn one."""
    left = list(drawn_boxes)

    def answer(request: Any) -> dict[str, Any]:
        searching = request.handoff.model_dump().get("searching")
        if searching == product_redraw.DRAWN:
            box = left.pop(0) if len(left) > 1 else left[0]
            return {"box": box or ZERO}
        if searching == product_redraw.REDRAWN:
            return {"box": same_size()}
        return DRAWN_PRODUCT_FOUND

    fake_model.answer_unscripted(product_look.BOX_PURPOSE, answer)


def filed_for_scene_2(fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    told(fake_model, say, OWNER, filed())


def redraws() -> list[dict[str, Any]]:
    return handoffs(product_redraw.PURPOSE)


def answer_call() -> ToolCall:
    made = ToolCall.objects.filter(tool="check_product_look").order_by("pk").last()
    assert made is not None
    return made


def kept(line: str, **values: Any) -> str:
    """`line` up to the check's ruling, which the database may give back in another order."""
    return line.split("{ruling}")[0].format(**values)


def ends() -> list[ProducedItem]:
    return list(ProducedItem.objects.filter(kind=ProducedItem.Kind.END_PICTURE).order_by("pk"))


# --- The box ------------------------------------------------------------------------------------


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_an_answer_without_fix_is_refused_naming_both_choices_and_nothing_is_saved_or_drawn(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    filed_for_scene_2(fake_model, say, steps)
    before = Product.objects.get().product_look_parts
    told(fake_model, say, "Fix it.", checked(one_part_wrong(), fix=None))

    [answer] = results_of("check_product_look")
    assert answer.startswith("Refused")
    assert f'"{look_check.PRODUCT_ONLY}"' in answer and f'"{look_check.WHOLE}"' in answer
    assert Product.objects.get().product_look_parts == before
    assert not redraws() and len(pictures_of(2)) == 1
    assert AskedChangeFiling.objects.get().look_checked is None


def test_the_box_tells_what_each_choice_can_do() -> None:
    described = look_check.CheckProductLook.model_json_schema()["properties"]["fix"]
    assert look_check.FIX_FACTS in described["description"]


# --- Fix only the product ----------------------------------------------------------------------


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_fixing_only_the_product_redraws_its_square_keeps_the_rest_and_shows_three_pictures(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    job = Job.objects.get()
    boxes = [
        {"hands": "A hand steadies the mug." if scene.number == 2 else "no people"}
        for scene in job.scenes.all()
    ]
    job.chosen_plan = (job.chosen_plan or {}) | {PLAN_DETAIL: {"scenes": boxes}}
    job.save(update_fields=["chosen_plan"])
    filed_for_scene_2(fake_model, say, steps)
    fake_model.respond("produce", without_a_why(*checked("right", CHANGE, fix=ONLY)))
    say("Fix it.")

    [request] = redraws()
    assert product_redraw.WORDS_LINE.format(words=CHANGE) in request["prompt"]
    old, new = pictures_of(2)
    assert new.version == old.version + 1
    assert old.step is not None and old.step.result.endswith(PEOPLE_FILM_FACT)
    record = (new.sent or {})["product_redraw"]
    assert (new.sent or {})["redrawn_from"] == old.pk
    assert record["patch"] == request["pictures"][0] and record["file"] == new.file
    assert new.ruling == record["ruling"] and new.ruling["status"] == "passed"
    # Every pixel outside the square is the old picture's.
    before, after = pixels(old.file), pixels(new.file)
    cut = record["cut"]
    outside = numpy.ones(before.shape[:2], dtype=bool)
    outside[cut["top"] : cut["top"] + cut["side"], cut["left"] : cut["left"] + cut["side"]] = False
    assert (before[outside] == after[outside]).all()
    middle = after[cut["top"] + cut["side"] // 2, cut["left"] + cut["side"] // 2]
    assert tuple(int(value) for value in middle) == REDRAWN_BLUE
    # Nothing else was drawn: no new shot, no new drawing.
    assert len(handoffs("draw_product_shot")) == 2

    [answer] = results_of("check_product_look")
    assert kept(look_check.KEPT, scene=2, picture=new.pk) in answer
    assert look_check.OUT_OF_DATE in answer
    # Kept, not posted: the Producer is told the owner can't see it yet (#1761).
    assert show_pictures.shows_when_filmed(f"Starting picture {new.pk}") in answer
    assert answer.endswith(f"\n{NO_WHY}\n\n{PEOPLE_FILM_FACT}")
    shown = [each["key"] for each in answer_call().pictures]
    assert shown == [record["patch"], record["tries"][record["kept_try"]], new.file]
    # The Producer is shown them on its next turn.
    told(fake_model, say, "And?")
    seen = [
        image.key
        for event in fake_model.turns_taken[-1].handoff.conversation
        for image in getattr(event, "pictures", ())
    ]
    assert set(shown) <= set(seen)
    # The scene's picture tools work again.
    told(fake_model, say, "Lift it.", redo((2, "Lift it.")))
    assert results_of("draw_product_shots")[-1].startswith("Started scenes 2")


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_changed_parts_are_saved_and_the_redraw_carries_the_new_look_line_and_their_words(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    filed_for_scene_2(fake_model, say, steps)
    before = Product.objects.get().product_look_parts
    told(fake_model, say, "Fix it.", checked(one_part_wrong(), fix=ONLY))

    assert Product.objects.get().product_look_parts == {**before, "parts": NEW_PARTS}
    [request] = redraws()
    assert product_look.drawing_line(Job.objects.get()) in request["prompt"]
    assert "Parts: " + NEW_PARTS in request["prompt"]
    assert product_redraw.WORDS_LINE.format(words=f"parts: {NEW_PARTS}") in request["prompt"]
    [answer] = results_of("check_product_look")
    assert "Changed the look line's parts; every other part is as it was." in answer
    _, new = pictures_of(2)
    assert kept(look_check.KEPT, scene=2, picture=new.pk) in answer


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_an_end_picture_is_fixed_the_same_way_and_tied_to_the_new_start(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    drawn(fake_model, say, steps, END)
    [old_end] = ends()
    told(fake_model, say, OWNER, filed())
    told(fake_model, say, "Fix it.", checked("right", CHANGE, fix=ONLY))
    steps.run_held()

    _, new = pictures_of(2)
    start_redraw, end_redraw = redraws()
    _, new_end = ends()
    assert new_end.made_from == new
    assert (new_end.sent or {})["redrawn_from"] == old_end.pk
    assert (new_end.sent or {})["product_redraw"]["patch"] == end_redraw["pictures"][0]
    assert new_end.version == old_end.version + 1
    # No end picture was made again from scratch.
    assert len(handoffs("make_end_picture")) == 1
    [answer] = results_of("check_product_look")
    assert kept(look_check.END_KEPT, picture=new_end.pk) in answer
    assert show_pictures.not_in_chat(f"End picture {new_end.pk}") in answer


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_an_end_picture_whose_redraw_is_skipped_is_left_to_be_made_again(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    drawn(fake_model, say, steps, END)
    told(fake_model, say, OWNER, filed())
    finding(fake_model, DRAWN_BOX, None)
    told(fake_model, say, "Fix it.", checked("right", CHANGE, fix=ONLY))

    assert len(pictures_of(2)) == 2 and len(ends()) == 1
    [answer] = results_of("check_product_look")
    assert look_check.END_AGAIN in answer
    assert AskedChangeFiling.objects.get().look_checked is not None


@pytest.mark.parametrize("why", ["not-found", "error"])
@pytest.mark.usefixtures("six_scenes", "drawing")
def test_when_the_product_cannot_be_redrawn_nothing_is_drawn_and_the_scene_still_waits(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, why: str
) -> None:
    filed_for_scene_2(fake_model, say, steps)
    if why == "not-found":
        finding(fake_model, None)
    else:
        fake_model.respond(product_redraw.PURPOSE, RuntimeError("the provider broke"))
    told(fake_model, say, "Fix it.", checked(one_part_wrong(), fix=ONLY))

    assert len(pictures_of(2)) == 1
    [answer] = results_of("check_product_look")
    reason = (
        look_check.NOT_FOUND.format(scene=2)
        if why == "not-found"
        else "the product redraw was skipped (RuntimeError: the provider broke)"
    )
    saved = " The look line changes are saved."
    assert look_check.NOT_FIXED.format(scene=2, why=reason, saved=saved) in answer
    assert Product.objects.get().product_look_parts["parts"] == NEW_PARTS
    assert AskedChangeFiling.objects.get().look_checked is None
    told(fake_model, say, "Lift it.", redo((2, "Lift it.")))
    assert BLOCKED in results_of("draw_product_shots")[-1]
    # Answered again with "draw the picture again", the scene is redrawn as before.
    told(fake_model, say, "Draw it again.", checked("right", CHANGE))
    assert "from its saved shot" in results_of("check_product_look")[-1]


# --- What the look check starts with -----------------------------------------------------------


def tiny_with_guides(fake_model: FakeModel) -> None:
    """The look line reads the product as 9 mm; its main part is found 100 px wide in the real
    photo sent as the product (400x300)."""
    fake_model.answer_unscripted(
        product_look.PURPOSE, lambda _: {**LOOK_WRITTEN, "longest_side_mm": 9}
    )
    box = {"left": 0.375, "top": 0.4, "right": 0.625, "bottom": 0.6}
    fake_model.answer_unscripted(product_guides.PURPOSE, lambda _: {"box": box})


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_a_tiny_product_with_guides_hands_over_the_guides_and_the_picture_enlarged(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    tiny_with_guides(fake_model)
    filed_for_scene_2(fake_model, say, steps)

    guides = product_guides.of_job(Job.objects.get())
    assert guides
    labels = [each["label"] for each in ToolCall.objects.get(tool="file_scene_change").pictures]
    keys = [each["key"] for each in ToolCall.objects.get(tool="file_scene_change").pictures]
    [picture] = pictures_of(2)
    zoomed = keys[-1]
    assert keys[-1 - len(guides) : -1] == [guide.file for guide in guides]
    assert labels[-1 - len(guides) : -1] == [
        f"Library photo {guide.photo}, enlarged on the product's main part" for guide in guides
    ]
    assert keys[-2 - len(guides)] == picture.file
    assert labels[-1] == "Scene 2, starting picture, enlarged on the product"
    assert zoomed != picture.file
    assert pixels(zoomed).shape[:2] == (product_guides.SIDE, product_guides.SIDE)
    assert look_check.ENLARGED in results_of("file_scene_change")[0]


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_a_tiny_product_not_found_in_the_picture_hands_over_as_before(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    tiny_with_guides(fake_model)
    finding(fake_model, None)
    filed_for_scene_2(fake_model, say, steps)

    [picture] = pictures_of(2)
    keys = [each["key"] for each in ToolCall.objects.get(tool="file_scene_change").pictures]
    assert keys[-1] == picture.file
    assert look_check.ENLARGED not in results_of("file_scene_change")[0]


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_a_product_that_is_not_tiny_hands_over_as_before_with_no_search(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    searches = ModelCall.objects.filter(
        purpose=product_look.BOX_PURPOSE, handoff__has_key="searching"
    )
    before_filing = searches.count()

    told(fake_model, say, OWNER, filed())

    [picture] = pictures_of(2)
    keys = [each["key"] for each in ToolCall.objects.get(tool="file_scene_change").pictures]
    assert keys[-1] == picture.file
    assert searches.count() == before_filing


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_with_no_starting_picture_nothing_is_drawn_and_the_scene_still_waits(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, shots(1, 2))
    told(fake_model, say, OWNER, filed(4))
    told(fake_model, say, "Fix it.", checked("right", CHANGE, scene=4, fix=ONLY))

    [answer] = results_of("check_product_look")
    why = look_check.NO_START.format(scene=4)
    assert look_check.NOT_FIXED.format(scene=4, why=why, saved="") in answer
    assert not redraws()
    assert AskedChangeFiling.objects.get().look_checked is None


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_a_picture_not_drawn_is_not_redrawn(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    filed_for_scene_2(fake_model, say, steps)
    # As for a fitted shop photo: no draw_scene_picture or product-shot call behind it.
    monkeypatch.setattr(look_check, "drawn_from", lambda _picture: None)
    told(fake_model, say, "Fix it.", checked("right", CHANGE, fix=ONLY))

    [answer] = results_of("check_product_look")
    why = look_check.NOT_DRAWN.format(scene=2)
    assert look_check.NOT_FIXED.format(scene=2, why=why, saved="") in answer
    assert not redraws() and len(pictures_of(2)) == 1


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_a_newer_picture_made_during_the_redraw_is_never_replaced(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    filed_for_scene_2(fake_model, say, steps)
    real = product_redraw.redraw_product

    def meanwhile(*args: Any, **kwargs: Any) -> product_redraw.Redrawn:
        made = real(*args, **kwargs)
        [old] = pictures_of(2)
        # A drawing that was already running finishes while the product is redrawn.
        ProducedItem.objects.create(
            job=old.job, scene=old.scene, step=old.step, kind=old.kind, file=old.file, version=9
        )
        return made

    monkeypatch.setattr(product_redraw, "redraw_product", meanwhile)
    told(fake_model, say, "Fix it.", checked("right", CHANGE, fix=ONLY))

    [answer] = results_of("check_product_look")
    why = look_check.NEWER.format(scene=2)
    assert look_check.NOT_FIXED.format(scene=2, why=why, saved="") in answer
    assert [picture.version for picture in pictures_of(2)] == [1, 9]
    assert AskedChangeFiling.objects.get().look_checked is None


@pytest.mark.usefixtures("six_scenes", "drawing")
def test_a_failed_enlarging_records_a_notice_and_hands_over_as_before(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
    session_id: str,
) -> None:
    tiny_with_guides(fake_model)

    drawn(fake_model, say, steps, shots(1, 2))

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("the file store broke")

    monkeypatch.setattr(product_redraw, "find", broken)
    told(fake_model, say, OWNER, filed())

    [picture] = pictures_of(2)
    keys = [each["key"] for each in ToolCall.objects.get(tool="file_scene_change").pictures]
    assert keys[-1] == picture.file
    [(level, text)] = recorded(api, session_id, kind=notices.LOOK_CHECK_ZOOM_FAILED.name)
    assert level == "problem" and "the file store broke" in text
