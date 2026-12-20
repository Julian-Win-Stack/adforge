"""The bare-first fact told where the Producer draws the product (spec #1688 part 18):
draw_scene_picture's one_step_because box, the fact after a starting picture whose check failed
on the product, and check_product_look's third choice "I draw it myself". Outside services
faked."""

import io
import re
from collections.abc import Callable, Sequence
from typing import Any

import PIL.Image
import pytest
from rest_framework.test import APIClient

from agents import look_check, show_pictures
from agents.models import AskedChangeFiling, ToolCall
from agents.one_agent_scenes import ONE_STEP_BLANK
from agents.scene_agent import part_fix, product_flags
from agents.scene_agent.draw_starting_picture import BARE_FIRST_FACT, DRAW_NEXT_FACT, DRAW_PURPOSE
from chat.models import Session
from gateway.fake import FakeModel, turn
from jobs import new_place, notices, part_photos, real_pictures
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import Product, SceneStep
from jobs.picture_rules import BEFORE_FILM_FACT, FIRST_FLAG_FACT

from .conftest import HeldSteps, ScriptedProducer, handoffs, recorded, results_of
from .test_draw_product_shots import drawn, redo, shots, six_scenes  # noqa: F401
from .test_one_agent_scene_pictures import (  # noqa: F401
    FIRST_DESCRIPTION,
    draw,
    recent_results,
    saved_plan,
)
from .test_owner_says_product_looks_wrong import (
    OWNER,
    checked,
    filed,
    one_part_wrong,
    pictures_of,
    scene_2_drawn_and_filed,
    shot_requests,
    told,
)
from .test_part_fix import measurements
from .test_real_product_in_scene import NECK, ON, in_chat, made, unlike
from .test_scene_pictures import PICTURE_PASSES
from .test_use_shop_photo_new_place import plain_photo

pytestmark = pytest.mark.django_db(transaction=True)

SELF = look_check.SELF
PRODUCT_FAILS = {
    **PICTURE_PASSES,
    "product_same": {"passes": False, "says": "The handle leaves the wrong side."},
}
NOT_READY = {
    **PICTURE_PASSES,
    "product_ready": {"passes": False, "says": "The mug is still empty."},
}
REASON = "A hand holds it, but the ring is tiny and one step drew it right before."


def answer_after(fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps) -> str:
    fake_model.answer_unscripted("produce", lambda _: turn())
    say("Draw it.")
    steps.run_held()
    return recent_results(fake_model)[-1].text


# --- one_step_because on draw_scene_picture ---------------------------------------------------


def without_unposted_line(answer: str) -> str:
    """`answer` without its line saying the new picture shows once filmed (#1970)."""
    line = re.escape(show_pictures.shows_when_filmed("Starting picture 0")).replace("0", r"\d+")
    assert re.search(line, answer)
    return re.sub(f" {line}", "", answer)


@pytest.mark.usefixtures("saved_plan")
@pytest.mark.parametrize("blank", ["", "   "], ids=["empty", "spaces"])
def test_a_blank_reason_is_refused_before_any_step_or_model_call(
    blank: str, fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("produce", turn(calls=[draw(one_step_because=blank)]))
    say("Draw the first scene.")

    [refused] = results_of("draw_scene_picture")
    assert refused.startswith("Refused:") and ONE_STEP_BLANK in refused
    assert not steps.held and not SceneStep.objects.exists()
    assert not handoffs(DRAW_PURPOSE)


@pytest.mark.usefixtures("saved_plan")
def test_a_draw_without_the_box_is_refused_with_the_line_not_a_schema_error(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    call = draw()
    del call[1]["one_step_because"]
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("produce", turn(calls=[call]))
    say("Draw the first scene.")

    [refused] = results_of("draw_scene_picture")
    assert ONE_STEP_BLANK in refused
    assert not steps.held


@pytest.mark.usefixtures("saved_plan")
@pytest.mark.parametrize("reason", ["no product", REASON])
def test_any_reason_draws_as_before_and_reaches_no_model(
    reason: str, fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw(one_step_because=reason)]))
    answer = answer_after(fake_model, say, steps)

    assert results_of("draw_scene_picture")[0].startswith("Started")
    [drawn_request] = handoffs(DRAW_PURPOSE)
    assert FIRST_DESCRIPTION in drawn_request["prompt"]
    for request in handoffs(DRAW_PURPOSE) + handoffs("check_scene_picture"):
        assert reason not in str(request)
    assert reason not in answer


@pytest.mark.usefixtures("saved_plan")
def test_a_call_saved_without_the_box_draws_after_a_restart(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    saved = draw()[1]
    del saved["one_step_because"]
    ToolCall.objects.create(
        session=Session.objects.get(),
        agent="producer",
        tool="draw_scene_picture",
        call_id="call-saved-before-the-one-step-box",
        arguments=saved,
        why="Scene 1 opens the ad.",
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    say("Carry on.")

    assert results_of("draw_scene_picture")[-1].startswith("Started")
    steps.run_next()
    assert len(handoffs(DRAW_PURPOSE)) == 1


@pytest.mark.usefixtures("six_scenes")
def test_the_look_checks_redraw_of_a_picture_saved_without_the_box_is_not_refused(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    drawn(fake_model, say, steps, draw(3))
    saved = ToolCall.objects.get(tool="draw_scene_picture")
    saved.arguments = {k: v for k, v in saved.arguments.items() if k != "one_step_because"}
    saved.save(update_fields=["arguments"])
    quote = "The mug in scene 3 has a second handle."
    told(fake_model, say, quote, filed(3, quotes=[quote]))
    drawn(fake_model, say, steps, checked("right", "Draw one handle only.", scene=3))

    assert "from its saved request" in results_of("check_product_look")[0]
    assert len(handoffs(DRAW_PURPOSE)) == 2


# --- the fact after a starting picture whose check failed --------------------------------------


@pytest.mark.usefixtures("saved_plan")
def test_a_drawn_picture_failed_on_the_product_includes_the_bare_first_fact(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PRODUCT_FAILS)
    fake_model.respond("produce", turn(calls=[draw()]))
    answer = answer_after(fake_model, say, steps)

    assert (
        answer.index(DRAW_NEXT_FACT)
        < answer.index(BEFORE_FILM_FACT)
        < answer.index(FIRST_FLAG_FACT)
    )
    assert "fix_product_part" in answer
    [old] = pictures_of(1)
    selected = real_pictures.real_pictures(old.job)[0]
    fake_model.respond(part_photos.PURPOSE, {"number": selected.number})
    measurements(fake_model, 0.6, 0.6)
    repair = ("fix_product_part", {"scene": 1, "part": "handle", "what": "One handle."})

    told(fake_model, say, "Fix the handle.", repair)

    [request] = handoffs(part_fix.WHOLE_PURPOSE)
    assert request["pictures"][0] == old.file and len(request["pictures"]) == 2
    [repair_answer] = results_of("fix_product_part")
    assert product_flags.SECOND_FLAG_FACT.format(count=2) in repair_answer
    assert repair_answer.endswith(look_check.PART_STILL_FLAGGED)
    assert look_check.END_AGAIN not in repair_answer
    told(fake_model, say, "Try the same fix again.", repair, draw())
    assert product_flags.REFUSAL.format(count=2) in results_of("fix_product_part")[-1]
    assert product_flags.REFUSAL.format(count=2) in results_of("draw_scene_picture")[-1]
    assert len(handoffs(part_fix.WHOLE_PURPOSE)) == 1


@pytest.mark.usefixtures("saved_plan")
@pytest.mark.parametrize("ruling", [PICTURE_PASSES, NOT_READY], ids=["passed", "only-q3"])
def test_a_drawn_picture_passed_or_failed_only_on_readiness_has_no_fact(
    ruling: dict[str, Any], fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: ruling)
    fake_model.respond("produce", turn(calls=[draw()]))
    answer = answer_after(fake_model, say, steps)

    assert BARE_FIRST_FACT not in answer


@pytest.mark.usefixtures("saved_plan")
def test_an_edit_of_a_drawn_picture_failed_on_the_product_ends_with_the_fact(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond("check_scene_picture", PICTURE_PASSES, PRODUCT_FAILS)
    fake_model.respond("produce", turn(calls=[draw()]))
    assert BARE_FIRST_FACT not in answer_after(fake_model, say, steps)
    edit = ("edit_scene_picture", {"scene": 1, "change": "Turn the handle.", "keep": ["table"]})
    fake_model.respond("produce", turn(calls=[edit]))
    answer = answer_after(fake_model, say, steps)

    # The fact ends what the picture's answer says; the earlier picture's note follows it.
    assert f"{DRAW_NEXT_FACT}\nPrevious starting picture" in without_unposted_line(answer)


@pytest.mark.usefixtures("six_scenes")
def test_a_product_shot_and_its_edit_failed_on_the_product_have_no_fact(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("check_scene_picture", lambda _: PRODUCT_FAILS)
    drawn(fake_model, say, steps, shots(1))
    shot_answer = recent_results(fake_model)[-1].text
    edit = ("edit_scene_picture", {"scene": 1, "change": "Turn the handle.", "keep": ["sill"]})
    drawn(fake_model, say, steps, edit)
    told(fake_model, say, "And?")
    edit_answer = recent_results(fake_model)[-1].text

    assert shot_requests()
    assert "Starting picture" in shot_answer and "Starting picture" in edit_answer
    assert BARE_FIRST_FACT not in shot_answer
    assert BARE_FIRST_FACT not in edit_answer


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_pasted_picture_failed_on_physics_includes_the_bare_first_fact(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())
    fake_model.answer_unscripted(
        "check_scene_picture",
        lambda _: {**PICTURE_PASSES, "physics": {"passes": False, "says": "It floats."}},
    )

    _, answer = made(producer, fake_model, place_and_light=NECK, **ON)

    assert without_unposted_line(answer).endswith(f"{DRAW_NEXT_FACT}\n\n{BEFORE_FILM_FACT}")


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_pasted_picture_that_passed_has_no_fact(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)

    _, answer = made(producer, fake_model, place_and_light=NECK, **ON)

    assert BARE_FIRST_FACT not in answer


@pytest.mark.usefixtures("producer_starts_page_read")
def test_a_stand_in_failed_on_the_product_includes_the_bare_first_fact(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    in_chat(producer, fake_model, product_page_url, plain_photo())

    def elsewhere(_: Sequence[bytes]) -> bytes:
        out = io.BytesIO()
        PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (90, 120, 150)).save(out, "PNG")
        return out.getvalue()

    # The copy can't be lined up, so the picture model's copy is kept as a stand-in.
    fake_model.draws(new_place.PURPOSE, elsewhere)
    fake_model.answer_unscripted("find_copy_in_drawing", lambda _: {"found": False})
    unlike(fake_model)

    _, answer = made(producer, fake_model, place_and_light=NECK, **ON)

    assert "the picture model's copy of library photo 2" in answer
    assert (
        answer.index(DRAW_NEXT_FACT)
        < answer.index(BEFORE_FILM_FACT)
        < answer.index(FIRST_FLAG_FACT)
    )


# --- check_product_look: "I draw it myself" ---------------------------------------------------


@pytest.mark.usefixtures("six_scenes")
def test_i_draw_it_myself_saves_the_look_line_draws_nothing_and_lifts_the_block(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps)
    told(fake_model, say, OWNER, filed())
    requests_before = len(shot_requests()) + len(handoffs(DRAW_PURPOSE))
    calls_before = len(fake_model.edits_asked)
    told(fake_model, say, "Fix it.", checked(one_part_wrong(), fix=SELF))
    steps.run_held()

    [answer] = results_of("check_product_look")
    assert answer.startswith("Changed the look line's parts; every other part is as it was.\n")
    # The one-photo shots have no look line. The separate full drawing still uses one.
    assert "older look line: scene 3." in answer
    assert answer.endswith("\n" + look_check.SELF_TOLD.format(scene=2))
    assert Product.objects.get().product_look_parts["parts"]
    assert len(shot_requests()) + len(handoffs(DRAW_PURPOSE)) == requests_before
    assert len(fake_model.edits_asked) == calls_before
    assert len(pictures_of(2)) == 1
    assert not AskedChangeFiling.objects.filter(look_checked__isnull=True).exists()
    assert not recorded(api, session_id, kind=notices.LOOK_CHECK_REDO_NOT_STARTED.name)
    # The scene's drawing tools work again.
    drawn(fake_model, say, steps, redo((2, "Lift the mug.")))
    told(fake_model, say, "Draw it again.", draw(2))
    assert results_of("draw_product_shots")[-1].startswith("Started scenes 2")
    assert results_of("draw_scene_picture")[-1].startswith("Started scene 2")


@pytest.mark.usefixtures("six_scenes")
def test_i_draw_it_myself_with_a_right_look_line_still_needs_the_picture_change(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps)
    told(fake_model, say, "Fix it.", checked("right", fix=SELF))

    [answer] = results_of("check_product_look")
    assert answer.startswith("Refused") and "picture_change is empty" in answer
    assert AskedChangeFiling.objects.get().look_checked is None


@pytest.mark.usefixtures("six_scenes")
def test_drawing_again_a_picture_that_was_not_drawn_ends_with_the_fact_and_keeps_its_notice(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
    api: APIClient,
    session_id: str,
) -> None:
    scene_2_drawn_and_filed(fake_model, say, steps)
    # As for a fitted shop photo: no draw_scene_picture or product-shot call behind it.
    monkeypatch.setattr(look_check, "drawn_from", lambda _picture: None)
    told(fake_model, say, "Fix it.", checked("right", "One handle."))

    [answer] = results_of("check_product_look")
    assert answer.endswith(
        "Scene 2's starting picture wasn't drawn by draw_scene_picture or draw_product_shots, "
        f"so code redrew nothing. Draw it again yourself. {BARE_FIRST_FACT}"
    )
    assert recorded(api, session_id, kind=notices.LOOK_CHECK_REDO_NOT_STARTED.name)
