"""A shop's how-to photo is readable evidence for the Producer."""

from collections.abc import Callable

import pytest

from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import ToolUse
from jobs.library import library_of, sent_list_of
from jobs.models import Job

from .conftest import HeldSteps, ScriptedProducer, paid_for, results_of
from .test_broll_sent_list_end_to_end import (
    PAGE_PHOTOS,
    PICKED,
    PRESSED,
    a_plan,
    item_of,
    make_the_ad,
    page_with_a_video,  # noqa: F401 (a fixture)
    watched,
)
from .test_one_agent_film import film
from .test_one_agent_scene_pictures import draw
from .test_picker_labels import label, labelled_page  # noqa: F401 (a fixture)
from .test_product_videos import picks_videos, player  # noqa: F401 (fixtures)

pytestmark = pytest.mark.django_db(transaction=True)

GUIDE = "A guide: fill the bottle, shake, pump twice."
HOW_TO = label("I103", 4, "how-to", "none", GUIDE, alone="no")
PICKED_HOW_TO = {**PICKED, "pictures": [*PAGE_PHOTOS[:3], HOW_TO, PAGE_PHOTOS[4]]}


@pytest.mark.without_end_card_rules
def test_the_producer_can_read_a_how_to_photo_and_film_from_the_products_evidence(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    page_with_a_video: str,  # noqa: F811 (a fixture)
    producer: ScriptedProducer,
) -> None:
    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("watch_video", lambda _: watched("black", PRESSED))
    make_the_ad(
        fake_model,
        say,
        steps,
        page_with_a_video,
        lambda job: a_plan(item_of(job, "I104"), 1),
        PICKED_HOW_TO,
    )

    job = Job.objects.get()
    number = item_of(job, "I103")
    how_to = next(item for item in library_of(job) if item.number == number)
    assert how_to.kind == "how-to"
    scene = job.scenes.get(number=2)
    clip = scene.produced.get(kind="clip")
    sent = sent_list_of(clip)
    assert sent is not None and sent.mode == "reference"
    assert (sent.starting_picture, clip.picture) == (None, None)
    assert item_of(job, "I104") in [photo.library_number for photo in sent.pictures]
    assert [(piece.video, piece.moment) for piece in sent.pieces] == [(1, 1)]

    producing = ModelCall.objects.filter(
        purpose__in=[
            "draw_scene_picture",
            "make_broll_clip",
            "check_scene_picture",
            "check_clip_references",
            "check_clip_product",
        ]
    )
    assert producing.exists()
    for call in producing:
        assert how_to.file not in [image["key"] for image in call.images]
        assert how_to.file not in str(call.handoff)

    before = paid_for()
    producer.told(
        "Read the shop's directions for using the bottle.",
        ("see", {"what": "library_item", "scene": 2, "number": number}),
        "The guide says to fill the bottle, shake it, and pump twice.",
    )
    [opened] = [
        item
        for item in fake_model.turns_taken[-1].handoff.conversation
        if isinstance(item, ToolUse)
        and item.tool == "see"
        and item.result.startswith(f"Showing library item {number}.")
    ]
    assert GUIDE in opened.result
    assert [picture.key for picture in opened.pictures] == [how_to.file]

    request = "Try putting the guide itself into the second shot."
    producer.told(
        request,
        (
            "file_scene_change",
            {
                "product_looks_wrong": False,
                "scene": 2,
                "instruction": request,
                "quotes": [request],
                "new_asked_change": request,
            },
        ),
        draw(2, picks=[{"library_item": number, "take": "Copy the guide."}]),
        film(2, examples=[number], seconds=5, owner_asked=True),
        "I’ll follow its steps in words and use the product photos.",
    )
    for tool in ("draw_scene_picture", "film"):
        refused = results_of(tool)[-1]
        assert refused.startswith("Refused:")
        assert f"Library item {number} is a how-to photo" in refused
        assert "Follow its steps in words" in refused
    assert paid_for() == before
    assert not steps.held
