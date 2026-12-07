"""The planner and the fact check read the product's videos: what each video says, and the
pictures cut from them, which the planner sees in the library as look frames. Through the
chat, with each video's transcript, its video pictures and their look frames set on the job by
the test where the page read would keep them."""

from collections.abc import Callable
from typing import Any

import pytest
from pytest_httpserver import HTTPServer

from gateway.fake import FakeModel, turn
from jobs.library import LookFrame, PictureLabel, add_to_library
from jobs.models import Job, ProductPhoto, ProductVideo

from .conftest import (
    NO_CHOICES,
    FakeFirecrawl,
    a_plan_with,
    broll,
    results_of,
    styled,
)
from .legacy_ads import save_legacy_ad
from .test_product_videos import picks_videos, player, read, tiny_mp4  # noqa: F401 (fixtures)

# Each request commits on its own, as on the real server, and so does the producer's work.
pytestmark = [
    pytest.mark.django_db(transaction=True),
]


def video(job: Job, position: int, *, transcript: str, file: str = "") -> ProductVideo:
    """A gallery video of the job, as the page read keeps it, with its transcript."""
    return ProductVideo.objects.create(
        product=job.product,
        position=position,
        source_url=f"https://shop.example/videos/{position}.mp4",
        kind=ProductVideo.Kind.VIDEO,
        file=file or (f"jobs/{job.pk}/videos/{position}.mp4" if transcript else ""),
        transcript=transcript,
    )


def look_frame(job: Job, photo: ProductPhoto) -> int:
    """The video picture `photo` entered in the library as a look frame, as the watcher keeps
    it. Gives its library number."""
    assert photo.from_video is not None and photo.at_second is not None
    return add_to_library(
        job,
        photo.file,
        PictureLabel(kind="state", side="none", alone="yes", colour="green", label=photo.note),
        LookFrame(video=photo.from_video.position, second=photo.at_second),
    ).number


@pytest.mark.without_end_card_rules
def test_a_moment_only_the_gallery_video_shows_is_planned_as_a_scene_and_passes_the_checks(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811 (a fixture)
    tiny_mp4: bytes,  # noqa: F811 (a fixture)
) -> None:
    httpserver.expect_request("/cdn/videos/gallery.mp4").respond_with_data(
        tiny_mp4, content_type="video/mp4"
    )
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/gallery.mp4"))
    read(fake_model, say, shampoo_page_url)

    # What the page read keeps of the video: what it says, and the one moment its reader
    # kept, cut from the frame at that second.
    job = Job.objects.get()
    (gallery,) = job.product.videos.all()
    gallery.transcript = "Two pumps lather through even the thickest hair."
    gallery.save(update_fields=["transcript"])
    page_photos = job.product.photos.count()
    kept = ProductPhoto.objects.create(
        product=job.product,
        position=page_photos + 1,
        source_url=gallery.source_url,
        file=gallery.frames[1],
        from_video=gallery,
        at_second=0.6,
        note="the pump pressed and the lather in a palm",
    )
    frame = look_frame(job, kept)

    # Page photos and the video frame are enough to plan at once.
    save_legacy_ad(
        a_plan_with(
            scenes=styled(
                [
                    {
                        "kind": "talking",
                        "line": "Meet the detox shampoo for fresh hair in your daily routine "
                        "each day.",
                        "shows": "The presenter lifts the shampoo bottle beside her face",
                        "overlay": None,
                    },
                    broll(
                        {
                            "line": "Two pumps of this detox shampoo lather through even the "
                            "thickest hair.",
                            "shows": "Two pumps of the shampoo lathered in a palm.",
                            "needs": [{"what": "the lather", "photos": [frame]}],
                            "scene_pictures": [{"number": frame, "for": "in-use"}],
                        }
                    ),
                    {
                        "kind": "talking",
                        "line": "Get your detox shampoo today and add it to your routine each day.",
                        "shows": "The presenter points to the bottle's pump",
                        "overlay": None,
                    },
                ]
            ),
            colour_photos=[1],
            product_name="detox shampoo",
        ),
    )
    fake_model.respond(
        "produce",
        turn(calls=[("create_person", {})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(says="The script is checked."),
    )
    say("Make the person and check the script")

    # The plan names the look frame by its library number; its need is kept as the photo.
    scene = job.scenes.get(number=2)
    assert scene.needs == [{"what": "the lather", "photos": [kept.position]}]
    assert results_of("run_planning_checks")[0].startswith("The checks passed.")
