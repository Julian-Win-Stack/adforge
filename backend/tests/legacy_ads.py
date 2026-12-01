"""Stored fixtures for older ads exercised by the current editing and filming tools."""

from collections.abc import Callable
from typing import Any

import pytest

from gateway.fake import FakeModel, meanwhile, turn
from gateway.types import Turn
from jobs import colours, library_sheets
from jobs.library import PagePhoto, PictureLabel, VideoWatch, add_to_library, keep_watch
from jobs.models import Job, Product, ProductVideo, Scene

from .conftest import PLAN, broll, styled


def save_legacy_ad(reply: dict[str, Any]) -> None:
    """Load a saved plan-shaped fixture into the chat that just opened its product page."""
    job = Job.objects.get()
    saved = reply["plan"]
    Product.objects.filter(pk=job.product_id).update(
        product_name=saved["product_name"],
        brand=saved.get("brand", ""),
        real_size=saved.get("real_size", ""),
        real_size_estimated=saved.get("real_size_estimated", False),
        product_behaviour=saved.get("product_behaviour", ""),
    )
    positions = library_sheets.photo_positions(job)
    job.colour_photo_positions = [
        positions[n] for n in saved.get("colour_photos", []) if n in positions
    ]
    job.product_colour = colours.entry(saved["product_colour"])
    job.product_photos = saved.get("product_photos", [])
    job.person_gender = saved.get("person_gender", "")
    job.person_looks = saved.get("person_looks", "")
    job.person_voice = saved.get("person_voice", "")
    job.end_card_line = saved.get("end_card_line", "")
    job.end_card_price = saved.get("end_card_price", "")
    job.status = Job.Status.PLANNED
    job.save(
        update_fields=[
            "colour_photo_positions",
            "product_colour",
            "product_photos",
            "person_gender",
            "person_looks",
            "person_voice",
            "end_card_line",
            "end_card_price",
            "status",
        ]
    )
    fields = (
        "line",
        "shows",
        "kind_why",
        "overlay",
        "broll_kind",
        "person_shown",
        "usage",
        "result",
        "part",
        "talking_style",
        "product_state",
    )
    for number, scene in enumerate(saved["scenes"], start=1):
        job.scenes.create(
            number=number,
            kind=scene.get("kind")
            or (Scene.Kind.BROLL if scene.get("shows") else Scene.Kind.TALKING),
            **{field: scene.get(field) or "" for field in fields},
            needs=[
                {**need, "photos": [positions[n] for n in need["photos"] if n in positions]}
                for need in scene.get("needs", [])
            ],
            scene_pictures=scene.get("scene_pictures", []),
            piece=scene.get("piece"),
            owner_part=scene.get("owner_part"),
            second_state=scene.get("second_state", False),
            shows_to_lens=scene.get("shows_to_lens", False),
            packaging_photo=scene.get("packaging_photo"),
        )


def open_legacy_ad(saved: dict[str, Any], *, then: Turn | None = None) -> Callable[[], Turn]:
    """Resume the fixture through chat after its page read completes."""
    return meanwhile(
        lambda: save_legacy_ad(saved), then or turn(calls=[("read_ad", {"scene": None})])
    )


@pytest.fixture
def archived_planned(page_read: str) -> None:
    """A saved older plan for tests that exercise historical scene fields."""
    save_legacy_ad(PLAN)


@pytest.fixture
def archived_broll_checked(fake_model: FakeModel, page_read: str, say: Callable[..., None]) -> None:
    """A saved older ad with B-roll, checked and ready for new editing and filming."""
    from .test_producer_broll import BROLL_PLAN, check_broll_plan

    save_legacy_ad(BROLL_PLAN)
    check_broll_plan(fake_model, say)


def filled_legacy_scene_fields(reply: dict[str, Any]) -> dict[str, Any]:
    """Fill scene-kind details for plans testing another planner behavior."""
    if reply.get("plan") is None:
        return reply
    scenes = []
    given = reply["plan"]["scenes"]
    for number, old in enumerate(given, 1):
        scene = dict(old)
        # A middle scene given no kind or action is B-roll, as the planner is told.
        if scene.get("kind") is None and not scene.get("shows") and 1 < number < len(given):
            scene = broll({**scene, "shows": f"A hand lifts the mug at angle {number}"})
        if scene.get("kind") is None:
            scene["kind"] = "broll" if scene.get("shows") else "talking"
        if scene["kind"] == "talking":
            scene["shows"] = (
                scene.get("shows") or f"The presenter displays the mug from angle {number}"
            )
        else:
            scene.setdefault("kind_why", "The detail requires a close view of the product.")
            scene["person_shown"] = "no face"
        scenes.append(scene)
    return {**reply, "plan": {**reply["plan"], "scenes": styled(scenes)}}


LIBRARY_SIZE = 12
WATCHED_VIDEO: dict[str, Any] = {
    "moments": [
        {
            "number": 1,
            "start": 1.0,
            "end": 6.0,
            "happens": "Tea is poured into the mug.",
            "on_screen": "The mug on a table, a teapot pouring, steam rising.",
        },
        {
            "number": 2,
            "start": 7.0,
            "end": 10.0,
            "happens": "The mug is lifted by its handle.",
            "on_screen": "One hand round the handle, the mug full.",
        },
    ],
    "look_frames": [3.0],
    "colour": "green",
    "transcript": "",
}


def the_library_and_its_video_are_ready() -> None:
    """The job's library, filled up to LIBRARY_SIZE after the page's photos, and its watched
    page video, made while the producer works."""
    job = Job.objects.get()
    front = job.product.photos.get(position=1).file
    for _ in range(job.product.library.count() + 1, LIBRARY_SIZE + 1):
        add_to_library(
            job,
            front,
            PictureLabel(kind="side", side="front", alone="yes", colour="green", label="The mug."),
            PagePhoto(photo=1),
        )
    video = ProductVideo.objects.create(
        product=job.product, position=1, kind=ProductVideo.Kind.VIDEO
    )
    keep_watch(video, VideoWatch.model_validate(WATCHED_VIDEO))
