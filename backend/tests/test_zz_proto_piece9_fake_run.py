"""Throwaway free fake run for spec #1806 Piece 9 (draw around by default); prototype only."""


import io
import os
from collections.abc import Callable
from typing import Any

import numpy as np
import PIL.Image
import pytest
from django.test import override_settings
from pytest_httpserver import HTTPServer

from agents import plan_card
from agents.models import ToolCall
from gateway.fake import FakeModel, turn
from agents import product_shots
from gateway.types import BlockedBySafetyFilter
from jobs import draw_around, frame_words, library_items, real_pictures
from jobs.library import GraphicCut, LookFrame, library_of
from jobs.models import Job, ProducedItem

from .conftest import LABELLED, FakeFirecrawl, HeldSteps, recorded, results_of
from .test_product_videos import picks_videos, player, read  # noqa: F401
from .test_proto_draw_around import keeps_in_place
from .test_scene_pictures import PICTURE_PASSES
from .test_video_watcher import look_frame, moment, serve, watched
from .test_write_plan import MIXED_SCENES, free_plan_from, plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]
OUT = os.environ.get("PIECE9_OUT", "/tmp/piece9-fake-run.txt")


def _video(tmp_path: Any, name: str, colour: str) -> bytes:
    import subprocess

    from django.conf import settings

    made = tmp_path / f"{name}.mp4"
    subprocess.run(
        [settings.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i",
         f"{colour}=size=720x1280:rate=10",
         "-t", "8", "-pix_fmt", "yuv420p", str(made)],
        check=True,
    )
    return made.read_bytes()


def _graphic() -> bytes:
    rng = np.random.default_rng(5)
    pixels = rng.integers(0, 256, size=(1400, 1000, 3), dtype=np.uint8)
    pixels[900:, :, :] = 255  # a white words panel at the bottom
    out = io.BytesIO()
    PIL.Image.fromarray(pixels).save(out, "PNG")
    return out.getvalue()


CAPTION = {"left": 10, "top": 84, "right": 90, "bottom": 92, "text": "SO COMFY", "on_product": False}


@override_settings(QUALITY_CHECKS=True)
def test_piece_9_draw_around_by_default(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    steps: HeldSteps,
    picks_videos: list[dict[str, Any]],  # noqa: F811
    tmp_path: Any,
    api: Any,
    session_id: str,
) -> None:
    out: list[str] = []
    serve(httpserver, "/cdn/videos/shop.mp4", _video(tmp_path, "shop", "testsrc2"), "video/mp4")
    serve(httpserver, "/cdn/videos/customer.mp4", _video(tmp_path, "cust", "mandelbrot"), "video/mp4")
    serve(httpserver, "/cdn/gallery/graphic.png", _graphic(), "image/png")
    import json

    returns = firecrawl.marked["data"]["actions"]["javascriptReturns"]
    marks = json.loads(returns[3]["value"])
    marks["imgs"].append({"n": 90, "src": f"{firecrawl.shop}/cdn/gallery/graphic.png",
                          "srcset": "", "alt": "", "href": ""})
    returns[3]["value"] = json.dumps(marks)
    from .conftest import shampoo_picked

    fake_model.answer_unscripted("pick_photos", lambda _: shampoo_picked({"gallery_images": [8, 16, 90]}))
    erased: list[bool] = []

    def erase(pictures: Any) -> bytes:
        erased.append(True)
        return keeps_in_place(pictures)
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/shop.mp4"))
    picks_videos.append(player(2, f"{firecrawl.shop}/cdn/videos/customer.mp4") | {"place": "customer"})
    fake_model.respond(
        "watch_video",
        watched(moments=[moment(0.0, 3.0, "A hand pumps it."), moment(4.0, 8.0, "It goes on hair.")],
                look_frames=[look_frame(1.0, "The bottle in a hand.")]),
        watched(moments=[moment(0.0, 4.0, "A customer holds it by her face.")],
                look_frames=[look_frame(2.0, "A customer holds the bottle.")]),
    )
    fake_model.answer_unscripted(
        "note_face", lambda r: {"has_face": "customer" in r.handoff.photo}
    )
    fake_model.answer_unscripted(
        frame_words.PURPOSE,
        lambda r: {"stills": [{"still": n, "overlays": [] if erased else [CAPTION], "split_screen": False, "product_seen": "clear", "product_width": 70}
                              for n in range(1, r.handoff.stills + 1)]},
    )
    fake_model.answer_unscripted(
        "label_photo",
        lambda r: LABELLED | ({"printed_text": "a few large words", "alone": "no", "kind": "in-use"}
                             if "graphic" in r.handoff.photo else {}),
    )
    fake_model.answer_unscripted(
        "cut_graphic",
        lambda r: {"photos": [{"x0": 0, "y0": 0, "x1": 100, "y1": 62, "shows": "a hand", "person": True}]},
    )
    read(fake_model, say, shampoo_page_url)
    job = Job.objects.get()
    out.append("=== LIBRARY (source, real?, label) ===")
    for item in library_of(job):
        out.append(f"{item.number} {type(item.source).__name__} {item.source} real={library_items.is_original_shop_photo(item)} customer={library_items.from_customer(item)} words={frame_words.note(item)!r} :: {item.label}")
    for ph in job.product.photos.exclude(from_video=None):
        out.append(f"VIDEO PHOTO video={ph.from_video.position} at={ph.at_second} has_face={ph.has_face} url={ph.source_url}")
    out.append("note_face calls: " + str([r.handoff for r in fake_model.asked if r.purpose == "note_face"]))
    page = ToolCall.objects.filter(tool="read_page").last()
    out.append("=== read_page answer tail (moment 1, before the ideas) ===")
    out.append("\n".join(l for l in page.result.splitlines() if "ibrary" in l or "video" in l or "cut out" in l)[:3000])
    out.append("=== moment 2: plan guidance (before the plan) ===")
    out.append(plan_card._plan_guidance(job, people_ideas=()))

    frames = [i for i in library_of(job) if isinstance(i.source, LookFrame)]
    shop_frame = next(i for i in frames if not library_items.from_customer(i))
    cust_frame = next(i for i in frames if library_items.from_customer(i))
    cuts = [i for i in library_of(job) if isinstance(i.source, GraphicCut)]
    scenes = [
        MIXED_SCENES[0] | {"photo_this_way": "none"},
        MIXED_SCENES[1] | {"photo_this_way": shop_frame.number},
        MIXED_SCENES[2],
    ]
    fake_model.respond("produce", turn(calls=[("write_plan", free_plan_from(plan(scenes=scenes)))]), turn(says="Plan."))
    say("Go with your own pick.")
    out.append("=== write_plan answer tail (moment 3: per-shot lines) ===")
    out.append(results_of("write_plan")[-1][-1800:])

    fake_model.answer_unscripted("produce", lambda _: turn())
    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    refuse = {"now": False}

    def around(pictures: Any) -> bytes:
        if refuse["now"]:
            raise BlockedBySafetyFilter("fake filter")
        return keeps_in_place(pictures)

    fake_model.draws(draw_around.PURPOSE, around)
    fake_model.draws(frame_words.ERASE_PURPOSE, erase)
    fake_model.draws(product_shots.SHOT_PURPOSE, keeps_in_place)
    fake_model.draws(product_shots.ADD_PURPOSE, keeps_in_place)
    fake_model.draws("draw_scene_picture", keeps_in_place)

    def call(tool: str, arguments: dict[str, Any]) -> None:
        from jobs.models import SceneAgentRun

        SceneAgentRun.objects.update(starting_picture_limit=50)
        fake_model.respond("produce", turn(calls=[(tool, arguments)]))
        say("Make it.")
        steps.run_held()

    def shot(**extra: Any) -> dict[str, Any]:
        return {
            "scene": 2,
            "description": "The bottle in a hand, the whole woman at a bathroom sink.",
            "real_size": "A 300 ml bottle, about as tall as her hand is long.",
            "product_words": "none in view",
            "on_product": "her hand holds it",
            **extra,
        }

    people = "A woman in her thirties, a bright bathroom, morning light."
    steps_before = 0

    def report(title: str) -> None:
        nonlocal steps_before
        out.append(f"=== {title} ===")
        last = ToolCall.objects.filter(agent="producer").order_by("pk").last()
        out.append(f"call answer: {last.tool}: {str(last.result)[-700:]}")
        made = ProducedItem.objects.filter(kind=ProducedItem.Kind.STARTING_PICTURE).order_by("pk")
        for item in made[steps_before:]:
            sent = item.sent or {}
            out.append(f"made: form={sent.get('form')}")
            out.append(f"  code_changes={sent.get('code_changes')}")
            out.append(f"  prompt={str(sent.get('prompt') or '')[:400]!r}")
        steps_before = made.count()
        from gateway.models import ModelCall

        asked = ModelCall.objects.filter(purpose=draw_around.PURPOSE).order_by("pk").last()
        if asked is not None:
            out.append(f"  last draw-around request: {str(asked.handoff.get('prompt'))[:700]!r}")
        for row in ToolCall.objects.filter(agent="producer").order_by("pk"):
            pass

    out.append("=== before-pictures line (write_plan) ===")
    out.append(results_of("write_plan")[-1][-900:])
    call("draw_product_shots", {"people_place_light": people, "shots": [shot()]})
    report("A. draw_product_shots, scene 2 photo_this_way = shop frame (default: draw around)")
    call("draw_product_shots", {"redo": [{"scene": 2, "change": "Show more of the sink."}]})
    report("B. redo of scene 2 (draws around again with the change)")
    call("draw_product_shots", {"people_place_light": people,
                                "shots": [shot(free_drawing_because="I want a new angle.", same_picture_reason="new angle")]})
    report("C. free_drawing_because filled (drawn as today)")
    refuse["now"] = True
    call("draw_product_shots", {"people_place_light": people, "shots": [shot(same_picture_reason="try")]})
    report("D. picture model's filter refuses the draw-around (falls back to drawing)")
    refuse["now"] = False
    call("draw_product_shots", {"people_place_light": people,
                                "shots": [shot(photo_this_way=cust_frame.number)]})
    report("E1. photo_this_way = a customer's face frame, no cast member (drawn as today, why said)")
    job.produced.create(kind=ProducedItem.Kind.PORTRAIT, cast_name="presenter", file=shop_frame.file, version=1)
    call("draw_product_shots", {"people_place_light": people,
                                "picks": [{"person": "presenter", "take": "her face"}],
                                "shots": [shot(photo_this_way=cust_frame.number)]})
    report("E2. photo_this_way = a customer's face frame, cast picked (around, face given)")
    from jobs.models import Scene

    Scene.objects.filter(number=2).update(photo_this_way=str(shop_frame.number))
    call("draw_scene_picture", {"scene": 2, "real_size": "A 300 ml bottle.", "product_words": "none in view",
                                "description": "The woman at the sink, the bottle in her hand.",
                                "one_step_because": "one step"})
    report("F. draw_scene_picture, scene 2 plan photo_this_way = shop frame (around)")
    out.append("=== notices ===")
    for level, text in recorded(api, session_id):
        out.append(f"{level}: {text[:300]}")
    open(OUT, "w").write("\n".join(map(str, out)))
