from collections.abc import Callable
from typing import Any

import pytest
from django.utils import timezone
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents import show_pictures, tasks
from agents.loop import SHOWN_EARLIER
from agents.models import PLAN_DETAIL, ToolCall
from agents.one_agent_scenes import (
    _PLANNED_PHOTO,
    DRAWN_BECAUSE_BOX,
    KEPT_AROUND,
    MATCH_FACT,
    NONE_IN_VIEW,
    NOT_LAID,
    PRODUCT_WORDS_BOX,
    PRODUCT_WORDS_LINE,
    PRODUCT_WORDS_REMINDER,
    REAL_SIZE_BOX,
    REAL_SIZE_LINE,
)
from agents.plan_words import ROOM_CHECK
from agents.scene_agent import draw_starting_picture, page_views, product_flags
from agents.scene_prompts import PRODUCT_DESIGN_LINE
from chat.models import Session
from gateway.fake import FakeModel, meanwhile, turn
from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, StepFinished
from jobs import (
    draw_around,
    library_items,
    notices,
    on_screen_check,
    photo_polish,
    plan_form,
    product_look,
    real_pictures,
)
from jobs.library import OwnerPart, PagePhoto, PictureLabel, Side, add_to_library, library_of
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.picture_rules import BEFORE_FILM_FACT
from jobs.plan_form import LIGHT_PER_SHOT
from jobs.scene_look import OWN_LIGHT_SETTING_LINE

from .conftest import (
    MUG_FRONT,
    MUG_SIDE,
    HeldSteps,
    WorkerStopped,
    chat,
    handoffs,
    not_plain,
    recorded,
    results_of,
)
from .test_photo_quality import _detailed_photo, _png
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("saved_plan")]

FIRST_DESCRIPTION = "The product stands on a wooden table in soft morning light."
SECOND_DESCRIPTION = "Frame the product from the side on a dark shelf."
REAL_SIZE = (
    "The mug is 9 cm tall, about the height of a palm; the whole mug shows, handle to the right."
)
MUG_WORDS = [{"item": "the mug", "words": "GOOD MORNING, SUNSHINE"}]
SCENE_LINE = "Look at the details."
PICTURE_FAILS = {
    **PICTURE_PASSES,
    "physics": {"passes": False, "says": "The handle floats beside the product."},
}


@pytest.fixture
def saved_plan(session_id: str) -> None:
    """Start with an ad planned, so each owner message drives the drawing stage."""
    job = Job.start(Session.objects.get(pk=session_id))
    job.product.product_name = "Stoneware mug"
    job.product.save(update_fields=["product_name"])
    photos: tuple[tuple[Side, bytes], ...] = (("front", MUG_FRONT), ("side", MUG_SIDE))
    for number, (side, data) in enumerate(photos, 1):
        file = file_store.save(f"mug-{side}.png", data)
        job.product.photos.create(position=number, file=file)
        label = PictureLabel(
            kind="side", side=side, alone="yes", colour="green", label=f"The mug from the {side}."
        )
        add_to_library(job, file, label, PagePhoto(photo=number))
    job.status = Job.Status.PLANNED
    job.product_photos = [1]
    job.save(update_fields=["status", "product_photos"])
    for number, shows in enumerate((FIRST_DESCRIPTION, SECOND_DESCRIPTION), 1):
        job.scenes.create(
            number=number,
            kind=Scene.Kind.BROLL,
            shows=shows,
            line=SCENE_LINE,
            on_screen="product",
            starts_from="drawn",
            sound="voice_over",
            seconds=5,
            saved_person_in_shot=False,
        )


def draw(scene: int = 1, **details: Any) -> tuple[str, dict[str, Any]]:
    return "draw_scene_picture", {
        "scene": scene,
        "real_size": REAL_SIZE,
        "product_words": NONE_IN_VIEW,
        "description": FIRST_DESCRIPTION,
        "one_step_because": "no product",
        **details,
    }


def recent_results(fake: FakeModel) -> list[StepFinished]:
    return [
        event
        for event in fake.turns_taken[-1].handoff.conversation
        if isinstance(event, StepFinished) and not event.passive
    ]


def test_the_one_agent_draws_two_scenes_and_sees_each_result_as_it_finishes(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    settings: Settings,
) -> None:
    settings.PRODUCER_MOST_NUDGES = 1
    job = Job.objects.get()
    detail = file_store.save("plan-draw-source.png", _png(_detailed_photo(1200)))
    job.product.library.filter(number=2).update(file=detail)
    job.scenes.filter(number=2).update(photo_this_way="2")
    product_fails = {
        **PICTURE_PASSES,
        "product_same": {"passes": False, "says": "The handle is the wrong shape."},
    }
    fake_model.respond("check_scene_picture", product_fails, PICTURE_PASSES)
    fake_model.respond(
        "produce",
        turn(
            calls=[
                draw(picks=[{"library_item": 2, "take": "Use its angle."}]),
                draw(
                    2,
                    description=SECOND_DESCRIPTION,
                    product_words=[{"item": "the mug", "words": "STONEWARE"}],
                ),
            ]
        ),
        turn(),
    )
    say("Draw the first two scenes.")

    tools = {tool.name for tool in fake_model.turns_taken[-1].tools}
    assert "draw_scene_picture" in tools
    assert "start_scene_agent" not in tools
    assert len(steps.held) == 2
    assert all("started" in result.casefold() for result in results_of("draw_scene_picture"))
    assert not handoffs("draw_scene_picture")

    fake_model.respond("produce", turn())
    steps.run_next()
    [first] = recent_results(fake_model)
    assert len(steps.held) == 1
    assert "scene 1" in first.text.lower()
    assert '"status": "failed"' in first.text
    assert "The handle is the wrong shape." in first.text
    expected_guidance = f"{product_flags.FIRST_FLAG_FACT}\n{real_pictures.LIST_HEADING}"
    assert expected_guidance in first.text
    assert len(recorded(api, session_id, kind="first_product_flag")) == 1
    assert "starting pictures 1 of 6" in first.text
    [picture] = first.pictures
    # Not in the chat until it is filmed (#1970), so no chat picture number.
    assert picture.label.removeprefix("Starting picture ").isdigit()
    [drawn] = handoffs("draw_scene_picture")
    originals = {item.number: item.file for item in library_of(Job.objects.get())}
    assert FIRST_DESCRIPTION in drawn["prompt"]
    assert "Use its angle." in drawn["prompt"]
    assert PRODUCT_DESIGN_LINE in drawn["prompt"]
    assert {originals[1], originals[2]} <= set(drawn["pictures"])

    # Not filmed nor posted, so no scene card shows it yet (#1970).
    assert api.get(f"/api/sessions/{session_id}/scenes/").json() == []

    completed_before = len(fake_model.turns_taken)
    fake_model.respond("produce", turn())
    fake_model.answer_unscripted("produce", lambda _: turn())
    steps.run_next()
    first_turn_after_second_draw = fake_model.turns_taken[completed_before]
    second = next(
        event
        for event in first_turn_after_second_draw.handoff.conversation
        if isinstance(event, StepFinished) and event.pictures and "scene 2" in event.text.lower()
    )
    assert '"status": "passed"' in second.text
    assert product_flags.FIRST_FLAG_FACT not in second.text
    # The plan's keepable photo is the first reference of a new drawing, never drawn around.
    assert KEPT_AROUND.format(scene=2, photo=2) not in second.text
    assert not handoffs("draw_around_real_photo")
    [_, redrawn] = handoffs("draw_scene_picture")
    assert SECOND_DESCRIPTION in redrawn["prompt"]
    assert REAL_SIZE in redrawn["prompt"]
    assert "STONEWARE" in redrawn["prompt"]
    assert product_look.DRAWING_LINE.split("{look}", 1)[0] in redrawn["prompt"]
    assert "Image 1: Start from this picture of the product" in redrawn["prompt"]
    assert redrawn["pictures"][0] == detail
    assert fake_model.left("produce") == 0


def unposted_line(result: StepFinished) -> str:
    """What a new starting picture's answer says while it isn't in the chat (#1970)."""
    return show_pictures.shows_when_filmed(result.pictures[-1].label)


@pytest.mark.parametrize("second_fails", [True, False], ids=["second-fails", "second-passes"])
def test_the_second_failed_start_lists_the_unclaimed_shop_photos(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    settings: Settings,
    second_fails: bool,
) -> None:
    settings.PRODUCER_MOST_NUDGES = 1
    job = Job.objects.get()
    # Scene 2 takes a different shop photo from the one its plan names.
    job.scenes.filter(number=2).update(start_photo=1)
    detail = file_store.save("detailed-shop-photo.png", _png(_detailed_photo(2000)))
    job.product.library.filter(number=2).update(file=detail)
    job.product.photos.filter(position=2).update(file=detail)
    photos = []
    for number, description in enumerate(
        ("Former fitted view.", "Uneven light.", "Clear overhead view."), start=3
    ):
        job.product.photos.create(position=number, file=detail)
        label = PictureLabel(
            kind="side", side="side", alone="yes", colour="green", label=description
        )
        photos.append(add_to_library(job, detail, label, PagePhoto(photo=number)))
    first_fit, failed, passed = photos
    job.product.library.filter(number=failed.number).update(on_screen=on_screen_check.FAILS)
    job.product.library.filter(number=passed.number).update(on_screen=on_screen_check.PASSES)
    job.scenes.filter(number=1).update(start_photo=passed.number)

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond(
        "check_scene_picture",
        PICTURE_PASSES,
        PICTURE_PASSES,
        PICTURE_FAILS,
        PICTURE_FAILS if second_fails else PICTURE_PASSES,
        PICTURE_PASSES,
    )
    # Photos with more than the product on a plain background, so they are cropped.
    not_plain()
    for number in (first_fit.number, 2):
        fake_model.respond(
            "produce",
            turn(
                calls=[("use_shop_photo", {"scene": 2, "library_item": number, "method": "crop"})]
            ),
        )
        say(f"Fit library photo {number} for scene 2.")
        assert results_of("use_shop_photo")[-1].startswith("Started fitting")
        steps.run_next()

    offered_photos = "Shop photos no scene of this ad starts from yet"
    for attempt in range(1, 4 if second_fails else 3):
        fake_model.respond("produce", turn(calls=[draw()]))
        say(f"Draw scene 1, attempt {attempt}.")
        steps.run_next()
        *earlier, latest = [
            event
            for event in recent_results(fake_model)
            if event.pictures and event.text.startswith("Scene 1's starting picture")
        ]
        assert f"starting pictures {attempt} of 6" in latest.text
        status = "failed" if attempt == 1 or (attempt == 2 and second_fails) else "passed"
        assert f'"status": "{status}"' in latest.text.split("Compared with")[0]
        if attempt == 1 or not second_fails:
            assert all(
                phrase not in latest.text
                for phrase in ("has now failed", plan_form.CLOSE_VIEW_FACT, offered_photos)
            )
            continue
        photo_lines = "\n".join(
            f"- {library_items.library_line(item)}"
            for item in library_of(job)
            if item.number in (first_fit.number, passed.number)
        )
        [previous] = earlier[-1].pictures
        assert previous.label.startswith("Starting picture ")
        assert unposted_line(latest) in latest.text
        assert latest.text.replace(f" {unposted_line(latest)}", "").endswith(
            "\nThis scene's starting picture has now failed 2 times."
            " Starting pictures of scenes 2 are already those scenes' own; "
            "filmed again here, two scenes would look the same."
            f" {plan_form.CLOSE_VIEW_FACT} {offered_photos} "
            "(use_shop_photo, or the end of a pinned push-in with show_close_frame):\n"
            f"{photo_lines}\nPrevious {previous.label.lower()} {SHOWN_EARLIER}"
            f"\n\n{BEFORE_FILM_FACT}"
        )
        # Not filmed nor posted: the scene card doesn't show it either (#1970).
        shown = latest.pictures[-1]
        cards = api.get(f"/api/sessions/{session_id}/scenes/").json()
        assert not any(
            picture["url"].endswith(shown.key)
            for card in cards
            for picture in card.get("pictures", [])
        )

    if second_fails:
        scene = job.scenes.get(number=1)
        second = scene.produced.get(kind=ProducedItem.Kind.STARTING_PICTURE, version=2)
        assert "has now failed 2 times." in draw_starting_picture.result(second).text


def test_the_second_failure_says_when_every_shop_photo_is_claimed(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    job = Job.objects.get()
    job.scenes.filter(number=2).update(start_photo=1)
    job.scenes.create(number=3, kind=Scene.Kind.SILENT, start_photo=2)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_FAILS, PICTURE_FAILS)
    for _ in range(2):
        fake_model.respond("produce", turn(calls=[draw()]))
        say("Draw scene 1.")
        steps.run_next()

    first, finished = [event for event in recent_results(fake_model) if event.pictures]
    [previous] = first.pictures
    assert previous.label.startswith("Starting picture ")
    assert finished.text.replace(f" {unposted_line(finished)}", "").endswith(
        "Every shop photo is already some scene's start."
        f"\nPrevious {previous.label.lower()} {SHOWN_EARLIER}"
        f"\n\n{BEFORE_FILM_FACT}"
    )
    assert "Starting pictures of scenes" not in finished.text
    assert "Shop photos no scene" not in finished.text


def test_picture_tools_tell_the_producer_their_limits(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn())
    say("What picture can we draw?")
    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    drawing = tools["draw_scene_picture"]
    assert "takes at most 16 references" in drawing.description
    assert "Send draws for independent scenes in the same turn" not in drawing.description
    picks = drawing.arguments.model_json_schema()["properties"]["picks"]["description"]
    assert all(phrase in picks for phrase in ("how-to photo", "owner part", "excluded"))
    assert "A scene holds one owner part; to change a saved part use correct_owner_part." in (
        tools["set_owner_part"].description
    )
    for tool, fields in (
        ("use_shop_photo", {"focus_x": "0-100", "focus_y": "0-100"}),
        ("show_close_frame", {"crop_x": "0-100", "crop_y": "0-100", "closeness": "1.5 to 2.5"}),
    ):
        properties = tools[tool].arguments.model_json_schema()["properties"]
        for field, span in fields.items():
            assert span in properties[field]["description"]
            assert not ({"minimum", "maximum"} & properties[field].keys())


def test_a_full_draw_reports_the_packaging_photo_it_could_not_send(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    job = Job.objects.get()
    job.scenes.filter(number=1).update(
        kind=Scene.Kind.TALKING, product_state="in its box", packaging_photo=2
    )
    packaging = job.product.photos.get(position=2).file
    fake_model.respond(
        "produce",
        turn(calls=[draw(picks=[{"library_item": 1, "take": "Match the cup."}] * 16)]),
        turn(),
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)

    say("Draw a person holding the boxed cup.")
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    steps.run_held()

    (request,) = handoffs("draw_scene_picture")
    assert packaging not in request["pictures"]
    (finished,) = recent_results(fake_model)
    reason = "Code left out packaging photo 2: the picture model's 16 references were full."
    assert reason in finished.text
    ((_, notice),) = recorded(api, session_id, kind=notices.PACKAGING_PHOTO_NOT_SENT.name)
    assert reason in notice


def test_a_missing_reference_is_refused_before_work_starts(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.respond(
        "produce",
        turn(
            calls=[
                draw(picks=[{"library_item": 999, "take": "Use its angle."}]),
                draw(picks=[{"picture": 999, "take": "Use its background."}]),
            ]
        ),
        turn(),
    )
    say("Use the photos for the scene.")
    library, picture = results_of("draw_scene_picture")
    assert "999" in library and "1, 2" in library
    assert "999" in picture and "Use the picture number" in picture
    assert not steps.held
    assert not handoffs("draw_scene_picture")


def test_the_run_can_reuse_a_picture_and_refuses_a_seventh_draw(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    picks: list[dict[str, Any]] = []
    for attempt in range(1, 7):
        fake_model.respond("produce", turn(calls=[draw(picks=picks)]))
        say(f"Please draw picture {attempt}.")
        steps.run_next()
        latest = recent_results(fake_model)[-1]
        assert f"starting pictures {attempt} of 6" in latest.text
        if not picks:
            [starting] = latest.pictures
            picks = [
                {
                    "picture": int(
                        starting.label.removeprefix("Starting picture ").split(" (chat picture")[0]
                    ),
                    "take": "Keep the setting.",
                }
            ]
    second = handoffs("draw_scene_picture")[1]
    assert starting.key in second["pictures"]
    assert picks[0]["take"] in second["prompt"]

    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw it a seventh time.")
    assert "6" in results_of("draw_scene_picture")[-1]
    assert not steps.held
    assert len(handoffs("draw_scene_picture")) == 6


@pytest.mark.parametrize("azure_refused_first", [False, True])
def test_restarting_a_paid_draw_recovers_the_picture_without_drawing_again(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    settings: Settings,
    azure_refused_first: bool,
) -> None:
    if azure_refused_first:
        settings.AZURE_PICTURES_KEY = "azure-key"
        settings.AZURE_PICTURES_BASE_URL = "https://ours.openai.azure.com/openai/v1/"
        fake_model.respond("draw_scene_picture", *[BlockedBySafetyFilter("refused")] * 2)
    asks = 3 if azure_refused_first else 1
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("produce", turn(calls=[draw()]))
    fake_model.respond("check_scene_picture", WorkerStopped(), PICTURE_PASSES)
    say("Draw the first scene.")

    with pytest.raises(WorkerStopped):
        steps.run_next()
    assert len(handoffs("draw_scene_picture")) == asks
    assert not recent_results(fake_model)

    tasks.carry_on_after_the_worker_starts()
    steps.run_held()

    assert len(handoffs("draw_scene_picture")) == asks
    [result] = recent_results(fake_model)
    assert "starting pictures 1 of 6" in result.text
    assert result.pictures


@pytest.mark.parametrize("already_product_ref", [False, True])
def test_a_saved_around_refusal_falls_back_to_the_plan_photo_with_full_references(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    monkeypatch: pytest.MonkeyPatch,
    already_product_ref: bool,
) -> None:
    job = Job.objects.get()
    job.scenes.filter(number=1).update(photo_this_way="2")
    monkeypatch.setattr(page_views, "MOST_PICTURES", 1)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    picks = []
    if already_product_ref:
        job.product_photos = [2]
        job.save(update_fields=["product_photos"])
    else:
        picks = [{"library_item": 1, "take": "Angle."}]
    fake_model.respond("produce", turn(calls=[draw(picks=picks)]))
    say("Draw the first scene.")

    step = SceneStep.objects.get(kind=SceneStep.Kind.DRAW_SCENE_PICTURE)
    # A step saved before Dec 22 2026, when code chose to draw around the plan's photo.
    step.pictures_sent = [{_PLANNED_PHOTO: 2, photo_polish.ENABLED: True}]
    step.prompt = "The exact request recorded before the worker stopped."
    step.save(update_fields=["prompt", "pictures_sent"])
    step.tool_call.model_calls.create(
        purpose=draw_around.PURPOSE,
        provider="fake",
        model="fake",
        attempt=1,
        duration_ms=0,
        handoff={},
        outcome=ModelCall.Outcome.FAILED,
        error=f"{BlockedBySafetyFilter.__name__}: filtered",
    )
    steps.run_held()

    assert step.tool_call.model_calls.filter(purpose=draw_around.PURPOSE).count() == 1
    [ordinary] = handoffs("draw_scene_picture")
    assert ordinary["pictures"] == [job.product.library.get(number=2).file]
    assert "Image 1: Start from this picture of the product" in ordinary["prompt"]
    expected = NOT_LAID.format(scene=1, photo=2, why="the picture model's filter refused it")
    assert expected in recent_results(fake_model)[0].text
    job.refresh_from_db()
    assert [
        warning["text"]
        for warning in notices.warnings_for_ad(job)
        if warning["kind"] == notices.DRAWN_AROUND_NOT_LAID.name
    ] == [expected]


def test_restarting_a_draw_with_no_provider_receipt_never_resubmits_it(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("produce", turn(calls=[draw()]))
    fake_model.respond("draw_scene_picture", WorkerStopped())
    # The look line is written before the scene is drawn.
    product_look.ensure(Job.objects.get())
    asked_before, made_before = len(fake_model.edits_asked), fake_model.edits
    say("Draw the first scene.")

    with pytest.raises(WorkerStopped):
        steps.run_next()
    assert len(fake_model.edits_asked) == asked_before + 1
    assert fake_model.edits == made_before

    tasks.carry_on_after_the_worker_starts()
    steps.run_held()

    assert len(fake_model.edits_asked) == asked_before + 1
    [result] = recent_results(fake_model)
    assert "before its result was saved" in result.text
    assert "may have been billed" in result.text
    assert any(
        "before its result was saved" in text
        for role, text in chat(api, session_id)
        if role == "notice"
    )

    fake_model.respond("produce", turn(calls=[draw()]))
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    say("Please draw it again.")
    steps.run_held()

    assert len(fake_model.edits_asked) == asked_before + 2
    assert recent_results(fake_model)[-1].pictures


def test_reusing_a_picture_cannot_send_another_scenes_owner_part(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    job = Job.objects.get()
    first = job.scenes.get(number=1)
    assert job.session is not None
    part_file = file_store.save("mug-interior.png", MUG_FRONT)
    part = add_to_library(
        job,
        part_file,
        PictureLabel(kind="state", side="top", alone="yes", colour="green", label="The interior."),
        OwnerPart(part="interior", ad=job.number),
    )
    first.owner_part_picture = job.product.library.get(number=part.number)
    first.save(update_fields=["owner_part_picture"])
    past_call = ToolCall.objects.create(
        session=job.session,
        job=job,
        agent="app",
        tool="saved_picture",
        call_id="earlier-draws",
        arguments={},
        finished_at=timezone.now(),
    )
    past_step = first.steps.create(
        tool_call=past_call,
        kind=SceneStep.Kind.DRAW_SCENE_PICTURE,
        status=SceneStep.Status.FINISHED,
    )
    earlier = first.produced.create(
        job=job,
        step=past_step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        version=1,
        file=file_store.save("inside-angle.png", MUG_FRONT),
        sent={
            "photos": [
                {"file": part_file, "line": "Image 1: interior", "library_number": part.number}
            ]
        },
    )
    nested = first.produced.create(
        job=job,
        step=past_step,
        kind=ProducedItem.Kind.STARTING_PICTURE,
        version=2,
        file=file_store.save("second-angle.png", MUG_SIDE),
        sent={
            "photos": [
                {
                    "file": earlier.file,
                    "line": "Image 1: earlier picture",
                    "scene_picture": earlier.pk,
                }
            ]
        },
    )
    fake_model.respond(
        "produce",
        turn(calls=[draw(2, picks=[{"picture": nested.pk, "take": "Keep its angle."}])]),
        turn(),
    )
    say("Draw the second scene using the earlier picture.")

    assert "owner part" in results_of("draw_scene_picture")[-1]
    assert not steps.held


def test_changing_the_scene_reports_that_its_draw_is_stale(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    from .test_free_scene_plan import free_plan, free_scene

    product = Job.objects.get().product
    product.page_html_key = file_store.save("mug.html", b"<title>Stoneware mug</title>")
    product.save(update_fields=["page_html_key"])
    first = free_scene(shows=FIRST_DESCRIPTION)
    second = free_scene(shows=SECOND_DESCRIPTION)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond(
        "produce", turn(calls=[("write_plan", free_plan(first, second, product_photos=[1]))])
    )
    say("Plan two views of the mug.")
    assert results_of("write_plan")[-1].startswith("Saved 2 scenes")

    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")
    steps.run_held()

    changed = first | {"shows": SECOND_DESCRIPTION}
    fake_model.respond("produce", turn(calls=[("edit_scene", {"scene": 1, "scene_plan": changed})]))
    say("Change the first scene so it shows the product from the side.")

    assert "starting picture is stale" in results_of("edit_scene")[-1]


def test_pause_cancels_a_queued_draw_and_refuses_new_work(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
) -> None:
    def pause_while_choosing() -> None:
        response = api.post(f"/api/sessions/{session_id}/pause/", {})
        assert response.status_code == 200

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond(
        "produce", turn(calls=[draw()]), meanwhile(pause_while_choosing, turn(calls=[draw(2)]))
    )
    say("Draw the scenes.")

    # The turn in flight at the pause is cut: its draw never becomes a call.
    [first] = results_of("draw_scene_picture")
    assert "started" in first.casefold()
    assert len(steps.held) == 1
    steps.run_held()
    assert not handoffs("draw_scene_picture")


@pytest.mark.parametrize("tool", ["edit_scene_picture", "make_end_picture"])
@pytest.mark.parametrize("while_queued", [False, True], ids=["before", "queued"])
def test_an_excluded_source_photo_blocks_descendant_picture_work(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, tool: str, while_queued: bool
) -> None:
    from jobs.library import ProductOnly

    scene = Scene.objects.get(number=2)
    scene.fact_checked = True
    scene.save(update_fields=["fact_checked"])
    source = next(item for item in library_of(scene.job) if item.number == 2)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond(
        "produce", turn(calls=[draw(2, picks=[{"library_item": 2, "take": "Copy the handle."}])])
    )
    say("Draw the second scene.")
    steps.run_held()
    assert len(handoffs("draw_scene_picture")) == 1
    paid_edits = fake_model.edits_asked.copy()

    def make_derivative() -> None:
        fake_model.respond(
            "produce",
            turn(calls=[(tool, {"scene": 2, "change": "Move the mug closer.", "keep": []})]),
        )
        say("Move the mug closer in that picture.")

    if while_queued:
        make_derivative()
        assert steps.held

    version = add_to_library(
        scene.job,
        file_store.save("product-only-mug.png", MUG_SIDE),
        PictureLabel.model_validate(source.model_dump(include=set(PictureLabel.model_fields))),
        ProductOnly(of=source.number),
    )
    assert version.file != source.file
    fake_model.respond(
        "produce", turn(calls=[("set_references", {"scene": 2, "exclude": [version.number]})])
    )
    say("Do not use that photo again.")
    assert f"owner exclusions are {version.number}" in results_of("set_references")[-1]
    if while_queued:
        steps.run_held()
        assert "owner excluded" in recent_results(fake_model)[-1].text.casefold()
    else:
        make_derivative()
        assert "owner excluded" in results_of(tool)[-1].casefold()
    assert not steps.held
    assert fake_model.edits_asked == paid_edits


def test_the_real_size_and_own_light_reach_the_picture_model(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    Job.objects.update(chosen_plan={PLAN_DETAIL: {"place": f"{LIGHT_PER_SHOT} an oak table"}})
    Scene.objects.update(product_setting="The table in the dark.")
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")
    steps.run_next()

    [drawn] = handoffs("draw_scene_picture")
    assert FIRST_DESCRIPTION in drawn["prompt"]
    assert REAL_SIZE_LINE.format(size=REAL_SIZE) in drawn["prompt"]
    own_light = OWN_LIGHT_SETTING_LINE.format(setting="The table in the dark.")
    assert own_light in drawn["prompt"].splitlines()
    [finished] = recent_results(fake_model)
    assert REAL_SIZE in finished.text
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert REAL_SIZE in (made.sent or {})["form"]["description"]


@pytest.mark.parametrize("blank", ["", "   "], ids=["empty", "spaces"])
def test_a_blank_real_size_is_refused_before_any_work(
    blank: str, fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw(real_size=blank)]))
    say("Draw the first scene.")

    [refused] = results_of("draw_scene_picture")
    assert refused.startswith("Refused:")
    assert "real_size" in refused and "size" in refused.casefold()
    assert "holds or wraps the product" in refused
    assert not steps.held
    assert not SceneStep.objects.exists()
    assert not handoffs("draw_scene_picture")

    fake_model.respond("produce", turn(calls=[draw()]))
    say("Fill the size and draw it.")
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    steps.run_next()
    assert len(handoffs("draw_scene_picture")) == 1


def test_the_draw_form_asks_for_the_real_size_before_the_description(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn())
    say("What picture can we draw?")
    drawing = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}["draw_scene_picture"]
    schema = drawing.arguments.model_json_schema()
    assert "real_size" in schema["required"]
    fields = list(schema["properties"])
    assert fields.index("real_size") < fields.index("description")
    assert schema["properties"]["real_size"]["description"] == REAL_SIZE_BOX
    box = REAL_SIZE_BOX.casefold()
    assert "gift box, bag, wrapping or case" in box
    assert "worked out from the product's real size" in box
    assert "person holding or receiving it" in box
    assert "hidden inside" in box
    assert "neither the product nor anything holding it is in this picture" in box
    assert "when the product is not in this picture, say so" not in box


def test_a_gift_box_hiding_the_product_gets_its_size_drawn_and_repeated(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    gift_box = (
        "The product is hidden inside a wrapped gift box, worked out from the product's real "
        "size: about 30 x 12 x 10 cm, as long as her forearm and held easily in both hands."
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw(real_size=gift_box)]))
    say("Draw the gift scene.")
    steps.run_next()

    [drawn] = handoffs("draw_scene_picture")
    assert REAL_SIZE_LINE.format(size=gift_box) in drawn["prompt"]
    [finished] = recent_results(fake_model)
    assert gift_box in finished.text
    assert "Compare the sizes in the picture with it before filming" in finished.text
    assert "product's size" not in finished.text


def test_a_draw_saved_before_the_real_size_box_still_draws(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")
    saved = ToolCall.objects.get(tool="draw_scene_picture")
    saved.arguments = {key: value for key, value in saved.arguments.items() if key != "real_size"}
    saved.save(update_fields=["arguments"])

    steps.run_next()

    [drawn] = handoffs("draw_scene_picture")
    assert FIRST_DESCRIPTION in drawn["prompt"]
    assert REAL_SIZE_LINE.format(size="") not in drawn["prompt"]
    [finished] = recent_results(fake_model)
    assert finished.pictures
    assert "real size you gave" not in finished.text


def test_a_draw_saved_before_the_box_that_never_started_still_draws_after_a_restart(
    fake_model: FakeModel, checked: None, say: Callable[..., None], steps: HeldSteps
) -> None:
    session = Session.objects.get()
    ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="draw_scene_picture",
        call_id="call-saved-before-the-box",
        arguments={"scene": 1, "description": FIRST_DESCRIPTION},
        why="Scene 1 opens the ad.",
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    say("Carry on.")

    assert results_of("draw_scene_picture")[-1].startswith("Started")
    steps.run_next()
    [drawn] = handoffs("draw_scene_picture")
    assert FIRST_DESCRIPTION in drawn["prompt"]


def test_the_product_words_reach_the_picture_model_and_come_back_with_the_picture(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw(product_words=MUG_WORDS)]))
    say("Draw the first scene.")
    steps.run_next()

    [drawn] = handoffs("draw_scene_picture")
    assert FIRST_DESCRIPTION in drawn["prompt"]
    assert PRODUCT_WORDS_LINE in drawn["prompt"]
    assert "the mug: \u201cGOOD MORNING, SUNSHINE\u201d" in drawn["prompt"]
    [finished] = recent_results(fake_model)
    assert PRODUCT_WORDS_REMINDER.format(words="- the mug: \u201cGOOD MORNING, SUNSHINE\u201d") in (
        finished.text
    )
    assert finished.text.endswith(BEFORE_FILM_FACT)


def test_every_listed_item_reaches_the_picture_model(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    two = [
        {"item": "the left card", "words": "THANK YOU"},
        {"item": "the right card", "words": "HAPPY BIRTHDAY"},
    ]
    fake_model.respond("produce", turn(calls=[draw(product_words=two)]))
    say("Draw the first scene.")
    steps.run_next()

    [drawn] = handoffs("draw_scene_picture")
    assert "the left card: \u201cTHANK YOU\u201d" in drawn["prompt"]
    assert "the right card: \u201cHAPPY BIRTHDAY\u201d" in drawn["prompt"]
    [finished] = recent_results(fake_model)
    assert "THANK YOU" in finished.text and "HAPPY BIRTHDAY" in finished.text


def test_none_in_view_draws_with_no_words_line(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw(product_words=NONE_IN_VIEW)]))
    say("Draw the first scene.")
    steps.run_next()

    [drawn] = handoffs("draw_scene_picture")
    assert FIRST_DESCRIPTION in drawn["prompt"]
    assert PRODUCT_WORDS_LINE not in drawn["prompt"]
    [finished] = recent_results(fake_model)
    assert finished.pictures
    assert PRODUCT_WORDS_REMINDER.split("{words}")[0] not in finished.text


@pytest.mark.parametrize(
    "blank",
    [
        None,
        [],
        "",
        [{"item": "the mug", "words": "  "}],
        [{"item": "", "words": "GOOD MORNING"}],
    ],
    ids=["missing", "empty-list", "empty-string", "blank-words", "blank-item"],
)
def test_a_blank_product_words_box_is_refused_before_any_work(
    blank: Any, fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    name, arguments = draw(product_words=blank)
    if blank is None:
        del arguments["product_words"]
    fake_model.respond("produce", turn(calls=[(name, arguments)]))
    say("Draw the first scene.")

    [refused] = results_of("draw_scene_picture")
    assert refused.startswith("Refused:")
    assert "product_words" in refused and NONE_IN_VIEW in refused
    assert not steps.held
    assert not SceneStep.objects.exists()
    assert not handoffs("draw_scene_picture")

    fake_model.respond("produce", turn(calls=[draw(product_words=MUG_WORDS)]))
    say("Fill the words and draw it.")
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    steps.run_next()
    assert len(handoffs("draw_scene_picture")) == 1


def test_the_draw_form_asks_for_the_product_words_after_the_real_size(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn())
    say("What picture can we draw?")
    drawing = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}["draw_scene_picture"]
    schema = drawing.arguments.model_json_schema()
    assert "product_words" in schema["required"]
    fields = list(schema["properties"])
    assert fields.index("real_size") < fields.index("product_words") < fields.index("description")
    assert schema["properties"]["product_words"]["description"] == PRODUCT_WORDS_BOX


def test_a_draw_saved_before_the_product_words_box_still_draws(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw(product_words=MUG_WORDS)]))
    say("Draw the first scene.")
    saved = ToolCall.objects.get(tool="draw_scene_picture")
    saved.arguments = {
        key: value for key, value in saved.arguments.items() if key != "product_words"
    }
    saved.save(update_fields=["arguments"])

    steps.run_next()

    [drawn] = handoffs("draw_scene_picture")
    assert FIRST_DESCRIPTION in drawn["prompt"]
    assert PRODUCT_WORDS_LINE not in drawn["prompt"]
    [finished] = recent_results(fake_model)
    assert finished.pictures


def test_a_draw_saved_with_the_size_but_before_the_words_box_draws_after_a_restart(
    fake_model: FakeModel, checked: None, say: Callable[..., None], steps: HeldSteps
) -> None:
    session = Session.objects.get()
    ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="draw_scene_picture",
        call_id="call-saved-before-the-words-box",
        arguments={"scene": 1, "real_size": REAL_SIZE, "description": FIRST_DESCRIPTION},
        why="Scene 1 opens the ad.",
    )
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    say("Carry on.")

    assert results_of("draw_scene_picture")[-1].startswith("Started")
    steps.run_next()
    [drawn] = handoffs("draw_scene_picture")
    assert REAL_SIZE_LINE.format(size=REAL_SIZE) in drawn["prompt"]
    assert PRODUCT_WORDS_LINE not in drawn["prompt"]


def test_a_shot_with_planned_words_comes_back_with_a_check_for_their_room(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    job = Job.objects.get()
    job.chosen_plan = {
        "plan_detail": {
            "scenes": [
                {"words_on_screen": "Made for slow mornings"},
                {"words_on_screen": "none"},
            ]
        }
    }
    job.save(update_fields=["chosen_plan"])
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond(
        "produce", turn(calls=[draw(), draw(scene=2, description=SECOND_DESCRIPTION)])
    )
    say("Draw both scenes.")
    steps.run_next()
    steps.run_next()

    worded, plain = sorted(recent_results(fake_model), key=lambda each: each.text)
    assert worded.text.startswith("Scene 1's starting picture is ready.")
    assert ROOM_CHECK.format(line="Made for slow mornings") in worded.text
    assert plain.text.startswith("Scene 2's starting picture is ready.")
    assert ROOM_CHECK.split("{line}")[-1] not in plain.text
    [drawn, _] = handoffs("draw_scene_picture")
    assert "Made for slow mornings" not in drawn["prompt"]


def test_planned_words_that_no_longer_match_the_scenes_are_not_repeated(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    job = Job.objects.get()
    job.chosen_plan = {
        "plan_detail": {
            "scenes": [
                {"words_on_screen": "Made for slow mornings"},
                {"words_on_screen": "none"},
                {"words_on_screen": "Yours every day"},
            ]
        }
    }
    job.save(update_fields=["chosen_plan"])
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")
    steps.run_next()

    [finished] = recent_results(fake_model)
    assert finished.pictures
    assert "Made for slow mornings" not in finished.text


# --- A scene whose plan names the photo its real product comes from (#1656) --------------------

UNEXPLAINED_DRAW = (
    "Scene 1's plan puts the shop's real product in from library photo 2. Make it with "
    "use_shop_photo, library_item 2 and real_product_in_scene, or fill drawn_because with why "
    "this picture is drawn instead."
)


def test_a_scene_whose_plan_names_a_shop_photo_is_drawn_only_with_a_reason(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps
) -> None:
    Scene.objects.filter(number=1).update(photo_showing_shot="2", draw_reason="")
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("check_scene_picture", PICTURE_PASSES)
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")

    [refused] = results_of("draw_scene_picture")
    assert refused.startswith(f"Refused: {UNEXPLAINED_DRAW}")
    assert not steps.held
    assert not SceneStep.objects.exists()
    assert not handoffs("draw_scene_picture")

    fake_model.respond(
        "produce", turn(calls=[draw(drawn_because="She holds it so its back faces the camera.")])
    )
    say("Draw it anyway.")
    assert results_of("draw_scene_picture")[-1].startswith("Started")
    steps.run_next()
    assert len(handoffs("draw_scene_picture")) == 1


@pytest.mark.parametrize(
    ("shown_by", "reason"),
    [("2", "The story needs the clasp side, which no photo shows."), ("none", "")],
    ids=["plan-reason", "no-photo"],
)
def test_a_reason_in_the_plan_or_no_photo_named_lets_the_drawing_go_ahead(
    shown_by: str, reason: str, fake_model: FakeModel, say: Callable[..., None]
) -> None:
    Scene.objects.filter(number=1).update(photo_showing_shot=shown_by, draw_reason=reason)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.respond("produce", turn(calls=[draw()]))
    say("Draw the first scene.")

    assert results_of("draw_scene_picture")[-1].startswith("Started")


def test_the_drawing_step_tells_when_a_shot_can_hold_the_real_product(
    fake_model: FakeModel, say: Callable[..., None]
) -> None:
    fake_model.respond("produce", turn())
    say("What picture can we draw?")
    tools = {tool.name: tool for tool in fake_model.turns_taken[-1].tools}
    drawing = tools["draw_scene_picture"]
    assert plan_form.REAL_PRODUCT_FACT in drawing.description
    assert MATCH_FACT in drawing.description
    because = drawing.arguments.model_json_schema()["properties"]["drawn_because"]
    assert because["description"] == DRAWN_BECAUSE_BOX
    assert plan_form.PHOTO_DETAIL_FACT in DRAWN_BECAUSE_BOX
