"""Piece 10 free fake run (spec #1806, prototype): three page videos (the shop's and two
customers'), the words call answering a mix of how the product is seen. Prints which frames
became real pictures and the notices."""

import itertools
from collections.abc import Callable
from typing import Any

import pytest
from django.test import override_settings
from pytest_httpserver import HTTPServer

from gateway.fake import FakeModel
from jobs import frame_words, library_items, real_pictures, watcher
from jobs.library import LookFrame, library_of
from jobs.models import Job

from .conftest import FakeFirecrawl, recorded
from .test_product_videos import picks_videos, player, read  # noqa: F401
from .test_video_watcher import look_frame, moment, serve, watched
from .test_zz_proto_round_fake_run import _video

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]
OUT = "/tmp/claude-0/-home-user/8d446d53-4bb6-56fb-8994-d05949856085/scratchpad/piece10-fake-run.txt"

ON_PRODUCT = {"left": 30, "top": 40, "right": 70, "bottom": 50, "text": "SALE", "on_product": True}
# What the words call says of each still, in turn.
ANSWERS = itertools.cycle(
    [
        {"product_seen": "clear", "product_width": 80},  # kept
        {"product_seen": "clear", "product_width": 30},  # too narrow
        {"product_seen": "small", "product_width": 10},
        {"product_seen": "blurred_or_hidden", "product_width": 60},
        {"product_seen": "clear", "product_width": 65, "split_screen": True},
        {"product_seen": "clear", "product_width": 90, "overlays": [ON_PRODUCT]},
        {"product_seen": "clear", "product_width": 55},  # kept
        {"product_seen": "not_in_frame", "product_width": 0},
    ]
)


def _answer(request: Any) -> dict[str, Any]:
    return {
        "stills": [
            {"still": n, "overlays": [], "split_screen": False} | next(ANSWERS)
            for n in range(1, request.handoff.stills + 1)
        ]
    }


@override_settings(QUALITY_CHECKS=True)
def test_piece_10(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tmp_path: Any,
    api: Any,
    session_id: str,
) -> None:
    out: list[str] = []
    sources = ["testsrc2", "mandelbrot", "smptebars"]
    for n, source in enumerate(sources, 1):
        serve(httpserver, f"/cdn/videos/v{n}.mp4", _video(tmp_path, f"v{n}", source), "video/mp4")
        picks_videos.append(
            player(n, f"{firecrawl.shop}/cdn/videos/v{n}.mp4")
            | ({"place": "customer"} if n > 1 else {})
        )
    moments = [moment(0.0, 2.0, "A hand lifts it."), moment(2.5, 4.5, "It is opened."),
               moment(5.0, 7.0, "It is worn."), moment(7.0, 8.0, "It is put down.")]
    fake_model.respond(
        "watch_video",
        *[
            watched(moments=moments, look_frames=[look_frame(1.0, "The product in a hand."),
                                                  look_frame(6.0, "The product worn.")])
            for _ in sources
        ],
    )
    fake_model.answer_unscripted(frame_words.PURPOSE, _answer)
    read(fake_model, say, shampoo_page_url)
    job = Job.objects.get()
    out.append(f"rule: clear and width >= {watcher.LEAST_PRODUCT_WIDTH}; at most "
               f"{watcher.MOST_VIDEO_FRAMES_A_PRODUCT} video frames")
    out.append("=== LIBRARY ===")
    for item in library_of(job):
        words = item.words
        out.append(
            f"{item.number} {type(item.source).__name__} {item.source} "
            f"real={library_items.is_original_shop_photo(item)} "
            f"seen={words.product_seen if words else '-'} :: {item.label}"
        )
    frames = [i for i in library_of(job) if isinstance(i.source, LookFrame)]
    out.append(f"video frames kept: {len(frames)}")
    out.append("=== real-picture list ===")
    out.append(real_pictures.list_for(job))
    out.append("=== words calls: stills per call ===")
    out.append(str([r.handoff.stills for r in fake_model.asked if r.purpose == frame_words.PURPOSE]))
    out.append("=== notices ===")
    for level, text in recorded(api, session_id):
        out.append(f"{level}: {text[:300]}")
    open(OUT, "w").write("\n".join(map(str, out)))
