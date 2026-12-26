"""The Producer's place, edit and end frames reach the same scene cards and film tools."""

import pytest
from django.db.models.signals import post_save
from PIL import Image
from pytest_django import Settings
from rest_framework.test import APIClient

from adforge import file_store
from agents import tasks
from agents.loop import SHOWN_EARLIER, ToolResult
from agents.models import ToolCall
from agents.one_agent_pictures import ShowSceneCloseFrame, UseShopPhoto
from agents.scene_agent import new_place_photo
from agents.scene_agent.silent import SHOWN_AS_IT_IS
from agents.scene_prompts import (
    PINNED_CAMERA_PACE,
    PRODUCT_STAYS_STILL,
    PUSH_IN,
    REFERENCE_END,
)
from chat.models import Attachment, Message, PictureProgress
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ToolUse
from jobs import library, notices, on_screen_check, photo_quality, work
from jobs.models import Job, ProducedItem, ProductVideo, SceneAgentRun
from jobs.picture_rules import BEFORE_FILM_FACT

from .conftest import (
    ScriptedProducer,
    a_video,
    handoffs,
    not_plain,
    picture,
    recorded,
    results_of,
)
from .conftest import WorkerStopped as UnrecordedStepStopped
from .test_one_agent_film import MOVEMENT, film, keep, product_plan, write_through_chat
from .test_one_agent_scene_pictures import draw, recent_results
from .test_photo_quality import _detailed_photo, _png
from .test_producer_restarts import WorkerStopped, the_worker_stops
from .test_scene_pictures import PICTURE_PASSES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]


def test_the_producer_extends_a_shop_photo_and_films_into_the_previewed_crop(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    job = Job.objects.get()
    source = next(item.source for item in library.library_of(job) if item.number == 2)
    assert isinstance(source, library.PagePhoto)
    native = file_store.save("native-shop-photo.png", picture(2400, 2800, (90, 110, 130)))
    job.product.library.filter(number=2).update(file=native)
    job.product.photos.filter(position=source.photo).update(file=native)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    not_plain(2)
    fit = (
        "use_shop_photo",
        {
            "scene": 1,
            "library_item": 2,
            "method": "extend",
            "continues_above": "Continue the plain wall.",
            "continues_below": "Continue the tabletop.",
        },
    )
    producer.told("Use the shop photo for the scene.", fit, "The photo is being fitted.")
    assert "Code fitted plain library photo" not in results_of("use_shop_photo")[-1]
    assert len(producer.steps.held) == 1
    producer.steps.run_next()
    finished = recent_results(fake_model)[-1]
    [start] = finished.pictures
    assert finished.text.endswith(BEFORE_FILM_FACT)
    assert len(handoffs("extend_real_photo")) == 1
    fitted = ProducedItem.objects.get(file=start.key)
    # Shown in the chat only when filmed (#1970): no progress frame while it is drawn.
    assert not PictureProgress.objects.exists()
    assert not Attachment.objects.filter(file=start.key).exists()

    producer.told(
        "Show how close we could get.",
        ("show_close_frame", {"scene": 1, "crop_x": 50, "crop_y": 50, "closeness": 2}),
        "Here is the closer view.",
    )
    assert not producer.steps.held
    [preview] = [
        each
        for each in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(each, ToolUse) and each.tool == "show_close_frame"
    ]
    assert recent_results(fake_model)[-1].pictures == [start]
    assert f"Whole starting picture {fitted.pk} {SHOWN_EARLIER}" in preview.result
    [close] = preview.pictures
    assert close.key != start.key
    assert "1200 real pixels" in preview.result and "768 pixels wide" in preview.result
    assert "stretch" not in preview.result
    reference = int(preview.result.split()[2])
    producer.told(
        "How would the crop look from the top?",
        ("show_close_frame", {"scene": 1, "crop_x": 50, "crop_y": 0, "closeness": 2}),
        "Here's a look at the top.",
    )
    mixed = results_of("show_close_frame")[-1]
    assert "1200 real pixels across the shop photo and 540 across the fitted background" in mixed
    assert "fitted background will stretch" in mixed and "shop photo stays sharp" in mixed
    assert "1.4 times closer, below the available crop range" in mixed
    producer.told(
        "Film the push in.",
        film(move=PUSH_IN, close_frame=reference, product_movement="A hand lifts the product."),
        film(move=PUSH_IN, close_frame=reference),
        "The clip is filming.",
    )
    refused, started = results_of("film")[:2]
    assert refused.startswith("Refused:") and "light or background" in refused
    assert started.startswith("Started filming")
    # Filming posts the picture it films, once, labelled with its scene (#1970).
    assert f"Starting picture {fitted.pk} is now in the chat (chat picture 1)." in started
    [posted] = Attachment.objects.filter(file=start.key)
    assert (posted.scene, posted.version) == (1, work.version_label(fitted))
    producer.steps.run_next()
    (sent,) = handoffs("make_broll_clip")
    assert (sent["starting_picture"], sent["end_picture"]) == (start.key, close.key)
    shot = sent["prompt"].splitlines()[0]
    camera = shot.split("[Push In] from ", 1)[1].partition(", medium amplitude.")[0]
    start_framing, end_framing = camera.split(" to ", 1)
    assert start_framing and end_framing and ", medium amplitude." in shot
    assert all(line in shot for line in (PINNED_CAMERA_PACE, PRODUCT_STAYS_STILL, MOVEMENT))
    producer.told("Keep this shot.", keep(1), "The shot is kept.")
    assert results_of("keep_clip")[-1].startswith("Kept try 1")
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    assert cards[0]["pictures"][0]["url"].endswith(start.key)


def test_the_producer_films_the_edited_start_and_its_end_frame(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, api: APIClient
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told("Draw this scene.", draw(), "The picture is being drawn.")
    producer.steps.run_next()
    [original] = recent_results(fake_model)[-1].pictures
    producer.told(
        "Straighten the tablecloth.",
        (
            "edit_scene_picture",
            {"scene": 1, "change": "Straighten the tablecloth.", "keep": ["the product"]},
        ),
        "The edit is underway.",
    )
    producer.steps.run_next()
    drawn, checked = recent_results(fake_model)[-2:]
    assert drawn.pictures == [original]
    [edited] = checked.pictures
    original_number = original.label.removeprefix("Starting picture ")
    assert f"Previous starting picture {original_number} {SHOWN_EARLIER}" in checked.text
    assert str(PICTURE_PASSES["product_same"]["says"]) in checked.text
    assert handoffs("draw_scene_picture")[-1]["pictures"][0] == original.key

    # The new end will be the last attempt left in this run.
    SceneAgentRun.objects.update(end_pictures=5)
    finishing = (
        "make_end_picture",
        {"scene": 1, "change": "The hand sets the mug down.", "keep": ["the table"]},
    )
    producer.told("Set the last frame.", finishing, "The end picture is underway.")
    producer.steps.run_next()
    drawn_edit, end = recent_results(fake_model)[-2:]
    assert drawn_edit.pictures == [edited]
    [last] = end.pictures
    assert f"{edited.label} {SHOWN_EARLIER}" in end.text
    end_number = int(last.label.rsplit(" ", 1)[1])
    producer.told("Try another end picture.", finishing, "The run used its tries.")
    assert "6" in results_of("make_end_picture")[-1]
    assert len(handoffs("make_end_picture")) == 1

    job = Job.objects.get()
    page_video = job.product.videos.create(
        kind=ProductVideo.Kind.VIDEO,
        position=1,
        file=file_store.save("page-video.mp4", a_video(96, 64, sound=True, seconds=5)),
    )
    library.keep_watch(
        page_video,
        library.VideoWatch(
            moments=[
                library.Moment(
                    number=1, start=0, end=3, happens="The mug turns.", on_screen="The mug."
                )
            ],
            look_frames=[],
            colour="green",
            transcript="",
        ),
    )
    producer.told(
        "Consider the page video.",
        ("set_references", {"scene": 1, "piece": {"video": 1, "moment": 1}}),
        "The shop's own video is only for watching.",
    )
    answer = results_of("set_references")[-1]
    assert answer.startswith("Code changed: page video 1 is the shop's own footage")
    assert "no video moment was kept; the scene films from its pictures" in answer
    assert Job.objects.get().scenes.get(number=1).piece is None
    producer.told(
        "Film that exact end.",
        film(end_picture=end_number, end_picture_reason="Match the saved result."),
        "The clip is filming.",
    )
    producer.steps.run_next()
    (sent,) = handoffs("make_broll_clip")
    assert (sent["starting_picture"], sent["end_picture"]) == (edited.key, last.key)
    assert REFERENCE_END in sent["prompt"]
    assert not sent.get("reference_videos")
    kept = job.produced.get(kind=ProducedItem.Kind.CLIP)
    assert kept.sent is not None and kept.sent["keep_final_frame"]
    cards = api.get(f"/api/sessions/{producer.session_id}/scenes/").json()
    edited_card = next(p for p in cards[0]["pictures"] if p["url"].endswith(edited.key))
    assert edited_card["ends"][0]["url"].endswith(last.key)


@pytest.mark.parametrize(
    "source",
    [library.Made(references=[]), library.OwnerPhoto(original="original-owner-photo.png")],
    ids=["drawn", "cleaned-owner-photo"],
)
def test_only_original_library_photos_can_be_used_as_shop_photos(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, source: library.Source
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    job = Job.objects.get()
    original = library.library_of(job)[0]
    label = library.PictureLabel(
        kind="side", side="front", alone="yes", colour="green", label="A drawing"
    )
    drawn = library.add_to_library(job, original.file, label, source)
    producer.told(
        "Use this library item to open.",
        ("use_shop_photo", {"scene": 1, "library_item": drawn.number, "method": "crop"}),
        "I will use an original photo.",
    )
    assert str(drawn.number) in results_of("use_shop_photo")[-1]
    assert not producer.steps.held


def test_an_edit_with_no_paid_receipt_is_not_submitted_again_after_restart(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_through_chat(producer, fake_model, product_page_url, product_plan())
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told("Draw this scene.", draw(), "The picture is being drawn.")
    producer.steps.run_next()
    fake_model.respond("draw_scene_picture", UnrecordedStepStopped())
    producer.told(
        "Straighten the tablecloth.",
        (
            "edit_scene_picture",
            {"scene": 1, "change": "Straighten the tablecloth.", "keep": ["the product"]},
        ),
        "The edit is underway.",
    )
    with pytest.raises(UnrecordedStepStopped):
        producer.steps.run_next()
    requests = list(fake_model.edits_asked)
    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    assert fake_model.edits_asked == requests
    assert not recent_results(fake_model)[-1].pictures


@pytest.mark.parametrize("capped", [False, True], ids=["detailed", "capped-at-600"])
def test_a_crop_that_needs_no_service_returns_with_its_tool_answer(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    capped: bool,
) -> None:
    settings.QUALITY_CHECKS = False
    write_shop_photo_plan(producer, fake_model, product_page_url)
    content = picture(5000, 1332, (143, 170, 140)) if capped else _png(_detailed_photo(2000))
    replace_front_photo(content)
    # Unsharpened: a photo sharpened first is fitted in the background.
    crop = {"scene": 1, "library_item": 1, "method": "crop", "sharpen": False}
    producer.told(
        "Crop the shop photo.",
        ("use_shop_photo", crop),
        "Here is the crop.",
    )
    assert not producer.steps.held
    (answer,) = [
        item
        for item in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(item, ToolUse) and item.tool == "use_shop_photo"
    ]
    assert len(answer.pictures) == 1
    assert answer.result.endswith(BEFORE_FILM_FACT)
    assert not recent_results(fake_model)
    # Not posted until filmed (#1970): the answer says so, and its card is told it is made.
    assert "shows in the chat when it is filmed" in answer.result
    assert not Attachment.objects.filter(scene=1).exists()
    assert Message.objects.filter(
        step_scene=1, step_state=Message.StepState.MADE, role=Message.Role.NOTICE
    ).exists()

    call = ToolCall.objects.get(tool="use_shop_photo")
    assert call.arguments == crop
    retry = UseShopPhoto.model_validate(call.arguments).run(call)
    assert isinstance(retry, ToolResult)
    assert retry.text == call.result


def test_out_of_range_crops_are_fitted_and_previewed(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.QUALITY_CHECKS = False
    write_shop_photo_plan(producer, fake_model, product_page_url)
    replace_front_photo(_png(_detailed_photo(2000)))
    producer.told(
        "Crop the shop photo.",
        ("use_shop_photo", {"scene": 1, "library_item": 1, "method": "crop", "focus_x": 120}),
        "Here is the crop.",
    )
    assert "Code moved the crop centre to 100%, 50%." in results_of("use_shop_photo")[-1]
    cropped = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert cropped.sent is not None
    assert cropped.sent["form"]["focus_x"] == 100

    # A page of the product itself is shown as it is, whatever the call asks.
    Job.objects.get().product.library.filter(number=1).update(
        kind="how-to", on_screen="yes", on_screen_note=on_screen_check.OWN_SCREEN_OR_PAGE
    )
    producer.told(
        "Open on the shop's page.",
        (
            "use_shop_photo",
            {"scene": 1, "library_item": 1, "method": "draw_around", "around": "A desk."},
        ),
        "Here is the page.",
    )
    assert (
        SHOWN_AS_IT_IS.format(number=1, fit="cut it to", bands="")
        in (results_of("use_shop_photo")[-1])
    )
    page = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).latest("pk")
    assert page.sent is not None
    assert (page.sent["form"]["how"], page.sent["form"]["sharpened"]) == ("cropped", False)
    assert not fake_model.edits_asked and not producer.steps.held
    # One not checked yet is checked before it could be set in a new place as a plain photo.
    replace_front_photo(_png(_detailed_photo(2100)))
    Job.objects.get().product.library.filter(number=1).update(on_screen="", on_screen_note="")
    Job.objects.get().scenes.filter(number=1).update(
        on_screen="product", saved_person_in_shot=False, product_setting="On a desk."
    )
    monkeypatch.setattr(new_place_photo, "is_plain", lambda _: True)
    fake_model.answer_unscripted(
        "check_on_screen",
        lambda _: {
            "taken_by": "shop",
            "problems": [],
            "on_screen": "yes",
            "reason": "Clear.",
            "own_screen_or_page": "yes",
        },
    )
    unchecked = {"scene": 1, "library_item": 1}
    producer.told("Open on it again.", ("use_shop_photo", unchecked), "Here is the page.")
    assert (
        SHOWN_AS_IT_IS.format(number=1, fit="cut it to", bands="")
        in (results_of("use_shop_photo")[-1])
    )
    producer.told("Film it.", film(seconds=5), "The clip is being filmed.")
    assert results_of("film")[-1].startswith("Started filming scene 1.")

    producer.told(
        "Check an unusable crop.",
        ("show_close_frame", {"scene": 1, "closeness": "NaN"}),
        "I can preview a different crop.",
    )
    refused = results_of("show_close_frame")[-1]
    assert refused.startswith("Refused:") and "closeness" in refused
    producer.told(
        "Preview a closer view.",
        ("show_close_frame", {"scene": 1, "crop_y": -10, "closeness": 3}),
        "Here is the closer crop.",
    )
    assert (
        "Code set the crop centre to 50%, 0% and the closeness to 2.5."
        in (results_of("show_close_frame")[-1])
    )


def replace_front_photo(content: bytes) -> str:
    job = Job.objects.get()
    file = file_store.save("front.png", content)
    job.product.photos.filter(position=1).update(file=file)
    job.product.library.filter(number=1).update(file=file)
    return file


def write_shop_photo_plan(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str, *, item: int = 1
) -> None:
    planned = product_plan()
    planned["scenes"][0]["start_photo"] = item
    planned["product_photos"] = [item]
    write_through_chat(producer, fake_model, product_page_url, planned)
    not_plain()


def add_shop_photo(
    job: Job, content: bytes, option: str, *, on_plain_background: bool = False
) -> library.LibraryEntry:
    file = file_store.save("side.png", content)
    position = job.product.photos.count() + 1
    job.product.photos.create(position=position, file=file, option=option)
    label = library.PictureLabel(
        kind="side",
        side="side",
        alone="yes" if on_plain_background else "no",
        colour="green",
        label="A side view.",
        option=option,
    )
    return library.add_to_library(job, file, label, library.PagePhoto(photo=position))


def test_a_small_shop_photo_can_guide_the_drawing_of_a_scene_it_cannot_start(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_shop_photo_plan(producer, fake_model, product_page_url)
    fake_model.answer_unscripted("produce", lambda _: turn())
    small = replace_front_photo(picture(380, 380, (143, 170, 140)))
    job = Job.objects.get()
    job.product.product_options = ["Matte", "Gloss"]
    job.product.save(update_fields=["product_options"])
    job.product.library.filter(number=1).update(option="Matte", alone="yes")
    job.product.library.filter(number=2).update(option="Gloss", alone="no")
    broken = add_shop_photo(job, b"Unreadable", "Matte")
    detailed = picture(1600, 1200, (143, 170, 140))
    unplanned = add_shop_photo(job, detailed, "Matte", on_plain_background=True)
    eligible = add_shop_photo(job, detailed, "Matte")
    models_before = ModelCall.objects.exclude(purpose="produce").count()

    producer.told(
        "Prepare the opening scene.",
        ("use_shop_photo", {"scene": 1, "library_item": 1, "method": "crop"}),
        "I'll draw the scene using this photo as a reference.",
    )

    answer = results_of("use_shop_photo")[-1]
    # A plain photo, put in a new place across the frame's whole width.
    assert "380 real pixels" in answer and "needs 400" in answer
    assert "reference for a drawn picture" in answer and "Library photo 2" not in answer
    # A plain photo is offered as readily as any other (#1508).
    assert f"Library photo {unplanned.number} has enough detail in a new place" in answer
    assert f"Library photo {eligible.number}" not in answer
    assert not producer.steps.held
    assert not Job.objects.get().scenes.get(number=1).steps.exists()
    assert not SceneAgentRun.objects.filter(starting_pictures__gt=0).exists()
    assert ModelCall.objects.exclude(purpose="produce").count() == models_before
    ((_, text),) = recorded(
        api, producer.session_id, kind=notices.SHOP_PHOTO_TOO_LITTLE_DETAIL.name
    )
    assert "Scene 1" in text and "library photo 1" in text and "380 real pixels" in text
    assert any(
        broken.file in text
        for _, text in recorded(api, producer.session_id, kind=notices.PHOTO_NOT_MEASURED.name)
    )

    producer.told(
        "Go ahead and draw it.",
        draw(picks=[{"library_item": 1, "take": "Use the shape and finish."}]),
        "The picture is being drawn.",
    )
    producer.steps.run_next()
    assert small in handoffs("draw_scene_picture")[0]["pictures"]
    producer.told("Film this scene.", film(), "The clip is filming.")
    producer.steps.run_next()
    [fitted] = handoffs("make_broll_clip")
    made = ProducedItem.objects.get(kind=ProducedItem.Kind.STARTING_PICTURE)
    assert fitted["starting_picture"] == made.file != small


def test_enlarged_shop_photo_can_pass_as_an_extension_when_its_crop_cannot(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_shop_photo_plan(producer, fake_model, product_page_url)
    fake_model.answer_unscripted("produce", lambda _: turn())
    enlarged = _png(_detailed_photo(300).resize((2400, 2400), Image.Resampling.BICUBIC))
    replace_front_photo(enlarged)
    assert photo_quality.measure(enlarged).enlargement == pytest.approx(3.8, abs=0.1)
    # A busy photo, not the product alone on a plain background, so it can be extended.
    Job.objects.get().product.library.filter(number=1).update(alone="no")

    producer.told(
        "Try using the shop photo.",
        ("use_shop_photo", {"scene": 1, "library_item": 1, "method": "crop", "focus_x": 65}),
        "I'll keep the full width.",
    )
    answer = results_of("use_shop_photo")[-1]
    assert "this photo has enough detail with the extend fit" in answer.lower()
    assert not producer.steps.held
    producer.told(
        "Go ahead.",
        (
            "use_shop_photo",
            {
                "scene": 1,
                "library_item": 1,
                "method": "extend",
                "continues_above": "Continue the wall.",
                "continues_below": "Continue the floor.",
            },
        ),
        "The photo is being fitted.",
    )
    producer.steps.run_next()
    assert len(handoffs("extend_real_photo")) == 1
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()

    # The close frame counts own pixels as the fit does: 2,400 enlarged 3.8 times.
    producer.told(
        "Show the close view.",
        ("show_close_frame", {"scene": 1, "closeness": 2.5}),
        "Here is the close view.",
    )
    assert "Code lowered the closeness from 2.5 to 1.5" in results_of("show_close_frame")[-1]


def test_only_the_owners_exact_ask_for_the_shot_can_override_low_detail(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_shop_photo_plan(producer, fake_model, product_page_url)
    replace_front_photo(picture(380, 380, (143, 170, 140)))
    quote = "Use library photo 1 as the first frame of scene 1."
    use_photo = (
        "use_shop_photo",
        {
            "scene": 1,
            "library_item": 1,
            "method": "crop",
            "owner_photo_quote": quote,
        },
    )

    producer.told("Use it as a reference.", use_photo, quote)
    producer.told("Keep going.", use_photo, "I can still use it as a reference.")
    disavowed = f"Ignore this suggestion. {quote}"
    producer.told(disavowed, use_photo, "I'll keep it as a reference.")
    entire_message = use_photo[0], use_photo[1] | {"owner_photo_quote": disavowed}
    producer.told(disavowed, entire_message, "I'll keep it as a reference.")
    other_scene = "Use library photo 1 as the first frame of scene 2."
    misplaced = use_photo[0], use_photo[1] | {"owner_photo_quote": other_scene}
    producer.told(other_scene, misplaced, "I'll keep scene 1 as planned.")
    refused = notices.SHOP_PHOTO_TOO_LITTLE_DETAIL.name
    override = notices.SHOP_PHOTO_DETAIL_OWNER_OVERRIDE.name
    assert len(recorded(api, producer.session_id, kind=refused)) == 5
    assert not ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()
    assert not recorded(api, producer.session_id, kind=override)

    requested = "Make library photo 1 the first frame for scene 1."
    owner_requested = use_photo[0], use_photo[1] | {"owner_photo_quote": requested}
    producer.told(requested, owner_requested, "Here is the fitted shot.")
    # Under the clip's width, so it is sharpened first, in the background.
    producer.steps.run_next()
    assert ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exists()
    ((_, text),) = recorded(api, producer.session_id, kind=override)
    assert "Scene 1" in text and "library photo 1" in text and "214 real pixels" in text


def test_an_unreadable_shop_photo_keeps_both_failure_notices(
    producer: ScriptedProducer,
    fake_model: FakeModel,
    product_page_url: str,
    api: APIClient,
    settings: Settings,
) -> None:
    settings.QUALITY_CHECKS = False
    write_shop_photo_plan(producer, fake_model, product_page_url)
    # Checked for on-screen use while it could still be opened.
    Job.objects.get().product.library.filter(number=1).update(on_screen="yes")
    replace_front_photo(b"Unreadable")

    producer.told(
        "Try using the shop photo.",
        ("use_shop_photo", {"scene": 1, "library_item": 1, "method": "crop"}),
        "The photo can't be opened.",
    )

    answer = results_of("use_shop_photo")[-1]
    assert "photo file could not be opened" in answer
    assert BEFORE_FILM_FACT not in answer
    assert recorded(api, producer.session_id, kind=notices.PHOTO_NOT_MEASURED.name)
    assert recorded(api, producer.session_id, kind=notices.REAL_PHOTO_NOT_FITTED.name)
    assert not recorded(api, producer.session_id, kind=notices.SHOP_PHOTO_TOO_LITTLE_DETAIL.name)
    assert not Job.objects.get().scenes.get(number=1).steps.exists()


def test_the_worker_recovers_a_shop_photo_and_its_paid_check_without_paying_again(
    producer: ScriptedProducer, fake_model: FakeModel, product_page_url: str
) -> None:
    write_shop_photo_plan(producer, fake_model, product_page_url, item=2)
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    producer.told(
        "Extend the shop photo.",
        ("use_shop_photo", {"scene": 1, "library_item": 2, "method": "extend"}),
        "Fitting the photo.",
    )
    stopped = the_worker_stops(
        post_save,
        ModelCall,
        when=lambda call: (
            call.purpose == "check_scene_picture" and call.outcome == ModelCall.Outcome.SUCCEEDED
        ),
        after_commit=True,
    )
    with stopped, pytest.raises(WorkerStopped):
        producer.steps.run_next()
    tasks.carry_on_after_the_worker_starts()
    producer.steps.run_held()

    assert len(handoffs("extend_real_photo")) == 1
    assert len(handoffs("check_scene_picture")) == 1
    assert recent_results(fake_model)[-1].pictures


def test_the_fit_tools_say_the_400_line_and_the_four_ways_out_of_sharpening() -> None:
    told = UseShopPhoto.model_json_schema()
    sharpen_box = told["properties"]["sharpen"]
    close_sharpen_box = ShowSceneCloseFrame.model_json_schema()["properties"]["sharpen"]

    assert "400" in told["description"] and "600" not in told["description"]
    assert "better as a reference" not in told["description"]
    assert sharpen_box["default"] is True
    # Left out, the close frame follows the starting picture's fit.
    assert close_sharpen_box["default"] is None
    for box in (sharpen_box, close_sharpen_box):
        ways = box["description"]
        assert "Sharpening can make the product lose some of its details." in ways
        assert "unsharpened" in ways and "wider" in ways
        assert "draw a new picture, the shop photo as its reference" in ways
        assert "bigger photo" in ways
