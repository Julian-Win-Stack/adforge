"""Only the shop's real photos go as the product in a drawing (#1556): never a video frame, a
face-swapped copy or a drawn picture; faceless ones when any exist; photos that all show a
face go cut to the product, never redrawn; a cast member's saved picture is for the person
only."""

from typing import Any

import pytest

from adforge import file_store
from gateway.fake import FakeModel
from jobs.library import LookFrame, Made, PagePhoto, add_to_library
from jobs.models import Job, LibraryItem, ProducedItem, ProductPhoto

from .conftest import ScriptedProducer, handoffs, photo, results_of
from .library_photos import label
from .test_page_views_to_the_judge import page_draw, page_views_plan  # noqa: F401
from .test_scene_face_swap import FACE_PASSES
from .test_true_crops import BOX, HIGH, WIDE

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("page_views_plan")]

PRODUCT_LINE = "The ad's product, a real photo of it. Match its design, colours and lettering."
PERSON_ONLY = "This picture is for the person only: do not take the product from it."


def real_photo(*, alone: str = "yes", kind: str = "side", face: bool = False) -> int:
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
    picture = label(kind, "front", "sage-green", words, alone=alone)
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
    assert f"Every real photo of the product shows a face, so photo {worn} went" in answer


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
