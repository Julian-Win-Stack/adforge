"""Only the shop's real photos go as the product in a drawing (#1556): never a video frame, a
face-swapped copy or a drawn picture; faceless ones when any exist; photos that all show a
face go cut to the product, never redrawn; a cast member's saved picture is for the person
only."""

from typing import Any

import pytest

from adforge import file_store
from agents.one_agent_scenes import PERSON_ONLY
from gateway.fake import FakeModel
from jobs.as_the_product import ALL_FACES, NOT_IN_COLOUR
from jobs.cut_and_send import ad_colour
from jobs.as_the_product import LINE as PRODUCT_LINE
from jobs.library import LookFrame, Made, OwnerPhoto, PagePhoto, TrueCrop, add_to_library
from jobs.models import Job, LibraryItem, ProducedItem, ProductPhoto, Scene

from .conftest import ScriptedProducer, handoffs, photo, results_of
from .library_photos import label
from .test_page_views_to_the_judge import page_draw, page_views_plan  # noqa: F401
from .test_scene_face_swap import FACE_PASSES
from .test_true_crops import BOX, HIGH, WIDE

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("page_views_plan")]


def real_photo(
    *, alone: str = "yes", kind: str = "side", face: bool = False, colour: str = ""
) -> int:
    """The job's next page photo, big, with or without a stranger's face: its library
    number."""
    job = Job.objects.get()
    position = job.product.photos.count() + 1
    file = file_store.save(
        f"jobs/{job.pk}/photo-{position}.png", photo(position, width=WIDE, height=HIGH)
    )
    ProductPhoto.objects.create(
        product=job.product,
        position=position,
        file=file,
        source_url=f"https://shop.example/{position}.png",
        has_face=face,
    )
    words = "A person wears the mug." if face else "The mug from the front."
    picture = label(kind, "front", colour or ad_colour(job), words, alone=alone)
    return add_to_library(job, file, picture, PagePhoto(photo=position)).number


def video_frame() -> int:
    job = Job.objects.get()
    file = file_store.save(f"jobs/{job.pk}/frame.png", photo(90))
    picture = label("side", "front", "sage-green", "A frame of the page video.", alone="no")
    return add_to_library(job, file, picture, LookFrame(video=1, second=2.0)).number


def drawn_picture() -> int:
    job = Job.objects.get()
    file = file_store.save(f"jobs/{job.pk}/made.png", photo(91))
    picture = label("side", "front", "sage-green", "A drawn mug.", alone="no")
    return add_to_library(job, file, picture, Made(references=[1])).number


def planned(*numbers: int) -> None:
    Job.objects.update(product_photos=list(numbers))


def sent() -> list[dict[str, Any]]:
    made = ProducedItem.objects.filter(kind="starting_picture").latest("pk")
    assert made.sent is not None
    return list(made.sent["photos"])


def as_the_product() -> list[int]:
    return [each["library_number"] for each in sent() if PRODUCT_LINE in each["line"]]


def draw_with_no_picks(producer: ScriptedProducer, scene: int = 2) -> None:
    producer.told("Draw the scene.", page_draw(scene, picks=[]))
    producer.steps.run_held()


def test_only_the_real_close_up_goes_as_the_product(producer: ScriptedProducer) -> None:
    close_up = LibraryItem.objects.get(number=1).number
    worn = real_photo(alone="no", face=True)
    frame = video_frame()
    planned(close_up, worn, frame)

    draw_with_no_picks(producer)

    assert as_the_product() == [close_up]
    assert not handoffs("swap_face")
    [draw] = handoffs("draw_scene_picture")
    assert LibraryItem.objects.get(number=frame).file not in draw["pictures"]


def test_with_no_real_photo_planned_three_real_photos_go_close_ups_first(
    producer: ScriptedProducer,
) -> None:
    # The page's other photos show the product in a state, so they come last.
    LibraryItem.objects.exclude(number=1).update(kind="state", alone="no")
    held = real_photo(alone="no")
    alone = real_photo()
    state = real_photo(alone="no", kind="state")
    planned(video_frame(), drawn_picture())

    draw_with_no_picks(producer)

    assert as_the_product() == [1, alone, held]
    assert state not in as_the_product()


def test_faceless_real_photos_go_and_those_with_a_face_stay_out(
    producer: ScriptedProducer,
) -> None:
    worn = real_photo(alone="no", face=True)
    held = real_photo(alone="no")
    planned(worn, held)

    draw_with_no_picks(producer)

    assert as_the_product() == [held]


def test_real_photos_that_all_show_a_face_go_cut_to_the_product_and_the_answer_says_so(
    producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    worn = real_photo(alone="no", face=True)
    fake_model.answer_unscripted("check_face_swap", lambda _: FACE_PASSES)
    fake_model.respond(
        "pick_side_photos",
        {
            "sides": [{"side": "front", "ranked": [{"photo": worn, "shows": "worn"}]}],
            "boxes": [{"photo": worn, "box": BOX}],
            "left_out": [],
        },
    )
    planned(worn)

    draw_with_no_picks(producer)

    crop = LibraryItem.objects.get(source={"came_from": "true_crop", "of": worn})
    [product] = [each for each in sent() if PRODUCT_LINE in each["line"]]
    assert product["library_number"] == worn and product["file"] == crop.file
    assert not handoffs("swap_face")
    [answer] = results_of("draw_scene_picture")
    assert f"{ALL_FACES}, so photo {worn} went" in answer


def test_a_cast_members_saved_picture_is_for_the_person_only(
    producer: ScriptedProducer,
) -> None:
    draw_with_no_picks(producer, scene=3)

    people = [each["line"] for each in sent() if "Match the face and appearance" in each["line"]]
    assert people and all(PERSON_ONLY in line for line in people)


def test_a_photo_the_producer_names_with_its_own_words_goes_as_before(
    producer: ScriptedProducer,
) -> None:
    held = real_photo(alone="no")
    planned(1)

    producer.told(
        "Draw the scene.",
        page_draw(picks=[{"library_item": held, "take": "Copy how the hand holds it."}]),
    )
    producer.steps.run_held()

    lines = {each["library_number"]: each["line"] for each in sent()}
    assert lines[held].endswith("Copy how the hand holds it.")
    assert as_the_product() == [1]


def test_with_no_real_photo_planned_faceless_real_photos_go_before_those_with_a_face(
    producer: ScriptedProducer,
) -> None:
    LibraryItem.objects.update(kind="state", alone="no")
    worn = [real_photo(face=True) for _ in range(3)]
    held = real_photo(alone="no")
    planned(video_frame())

    draw_with_no_picks(producer)

    assert held in as_the_product()
    assert not set(worn) & set(as_the_product())


def test_a_photo_the_owner_excluded_never_goes_as_the_product(producer: ScriptedProducer) -> None:
    held = real_photo(alone="no")
    planned(1, held)
    Scene.objects.filter(number=2).update(excluded=[1])

    draw_with_no_picks(producer)

    assert as_the_product() == [held]


def test_a_faceless_photo_in_a_hand_goes_as_its_true_crop_never_redrawn(
    producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    held = real_photo(alone="no")
    fake_model.respond(
        "pick_side_photos",
        {
            "sides": [{"side": "front", "ranked": [{"photo": held, "shows": "in a hand"}]}],
            "boxes": [{"photo": held, "box": BOX}],
            "left_out": [],
        },
    )
    planned(held)

    draw_with_no_picks(producer)

    crop = LibraryItem.objects.get(source={"came_from": "true_crop", "of": held})
    [product] = [each for each in sent() if PRODUCT_LINE in each["line"]]
    assert product["file"] == crop.file
    assert not handoffs("make_product_only")


def test_a_held_true_crop_goes_when_the_side_picker_gives_no_box(
    producer: ScriptedProducer, fake_model: FakeModel
) -> None:
    worn = real_photo(alone="no", face=True)
    job = Job.objects.get()
    file = file_store.save(f"jobs/{job.pk}/crop.png", photo(92))
    cut = label("side", "front", "sage-green", "The mug, cut out.")
    crop = add_to_library(job, file, cut, TrueCrop(of=worn))
    fake_model.respond("pick_side_photos", {"sides": [], "boxes": [], "left_out": []})
    planned(worn)

    draw_with_no_picks(producer)

    [product] = [each for each in sent() if PRODUCT_LINE in each["line"]]
    assert product["file"] == crop.file


def test_an_owner_photo_kept_for_something_else_never_goes_as_the_product(
    producer: ScriptedProducer,
) -> None:
    LibraryItem.objects.update(kind="state", alone="no")
    job = Job.objects.get()
    file = file_store.save(f"jobs/{job.pk}/gift-box.png", photo(93))
    box = label("side", "front", "sage-green", "The shop's own gift box.")
    gift = add_to_library(job, file, box, OwnerPhoto(original=file)).number
    planned(video_frame())

    draw_with_no_picks(producer)

    assert gift not in as_the_product()


def test_an_edit_sends_only_real_photos_as_the_product(producer: ScriptedProducer) -> None:
    worn = real_photo(alone="no", face=True)
    planned(1, worn, video_frame())
    draw_with_no_picks(producer)

    producer.told(
        "Tilt the mug.",
        ("edit_scene_picture", {"scene": 2, "change": "Tilt the mug.", "keep": ["The room"]}),
    )
    producer.steps.run_held()

    assert ProducedItem.objects.filter(kind="starting_picture").count() == 2
    assert as_the_product() == [1]
    assert not handoffs("swap_face")


def test_a_real_photo_in_another_colour_stays_out_when_one_shows_the_ads_colour(
    producer: ScriptedProducer,
) -> None:
    colour = ad_colour(Job.objects.get())
    red = real_photo(alone="no", colour="red")
    held = real_photo(alone="no", colour=colour)
    planned(red, held)

    draw_with_no_picks(producer)

    assert as_the_product() == [held]
    assert not handoffs("recolour_picture")


def test_real_photos_none_in_the_ads_colour_go_unpainted_marked_with_the_colour(
    producer: ScriptedProducer,
) -> None:
    colour = ad_colour(Job.objects.get())
    red = real_photo(alone="no", colour="red")
    planned(red)

    draw_with_no_picks(producer)

    [product] = [each for each in sent() if each["library_number"] == red]
    assert product["line"].endswith(
        f"in red. Match its design and lettering, and draw the product in {colour}."
    )
    assert not handoffs("recolour_picture")
    [answer] = results_of("draw_scene_picture")
    assert f"{NOT_IN_COLOUR} {colour}, so photos {red} went" in answer
