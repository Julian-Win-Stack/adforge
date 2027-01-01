import io
import json
import os
import random
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from itertools import groupby
from pathlib import Path
from typing import Any, Literal
from unittest.mock import DEFAULT, MagicMock
from uuid import UUID

import anthropic
import cv2
import httpx2
import numpy as np
import numpy.typing as npt
import PIL.Image
import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from pydantic import BaseModel
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient
from werkzeug import Request, Response

from activity import staff_looks
from adforge import celery_app, file_store
from agents import producer_page, send_now, tasks
from agents.models import ToolCall
from agents.page_for_producer import PAGE_HEADING
from agents.scene_agent import small_in_frame
from chat.models import Session
from gateway import gateway
from gateway.fake import PREFILL_REFUSED, FakeModel, ends_on_the_user_side, turn
from gateway.gateway import use_model
from gateway.models import ModelCall
from gateway.openai_adapter import OpenAIProvider
from gateway.types import (
    BlockedBySafetyFilter,
    ModelReply,
    ModelRequest,
    StepFinished,
    ToolUse,
    Turn,
    TurnHandoff,
    TurnReply,
    TurnRequest,
)
from jobs import (
    assembly,
    beat_tracking,
    body_measure,
    listing_size,
    notices,
    on_screen_check,
    preview_copy,
    product_card,
    product_cut_out,
    product_look,
    rough_product_size,
    sharpen,
)
from jobs.library import SentList
from jobs.models import Job, LibraryItem
from jobs.pace import END_CARD_SECONDS, h3_clip_seconds
from jobs.page import DECLARED_DATA_HEADING

from . import ffmpeg_replay, shards
from .monitored import sentry_events  # noqa: F401 (fixture)

# What is sent to Langfuse, kept in memory, for every test that reads its traces.
from .traced import _langfuse, traces  # noqa: F401 (fixtures)

celery_app.conf.update(task_always_eager=True, task_eager_propagates=True)


class _FinishedStream:
    def __init__(self, reply: object) -> None:
        self.reply = reply

    def __enter__(self) -> _FinishedStream:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def get_final_message(self) -> object:
        return self.reply


def _refusing_prefill(*_: object, messages: Sequence[dict[str, Any]] = (), **__: object) -> object:
    if not ends_on_the_user_side(messages):
        request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        body = {
            "type": "error",
            "error": {"type": "invalid_request_error", "message": PREFILL_REFUSED},
        }
        raise anthropic.BadRequestError(
            f"Error code: 400 - {body}",
            response=httpx2.Response(400, request=request, json=body),
            body=body,
        )
    return DEFAULT


@pytest.fixture
def anthropic_client(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Iterator[MagicMock]:
    client = MagicMock()
    client.with_options.return_value = client
    # Claude refuses, with a 400, a request whose last message is not the user's: turns and
    # summaries alike. A test that sets its own side effect takes this check off.
    client.messages.stream.side_effect = _refusing_prefill
    client.beta.messages.create.side_effect = _refusing_prefill
    # A summary is streamed. Tests script its whole reply on `beta.messages.create`, and
    # the stream asks that for the reply when it opens, as a real stream fails there too.
    client.beta.messages.stream.side_effect = lambda **kwargs: _FinishedStream(
        client.beta.messages.create(**kwargs)
    )
    settings.CLAUDE_API_KEY = "test-key"
    settings.CLAUDE_BEDROCK_API_KEY = ""
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kwargs: client)
    gateway._anthropic.cache_clear()
    yield client
    gateway._anthropic.cache_clear()


@pytest.fixture(scope="session")
def django_db_modify_db_settings(django_db_modify_db_settings_parallel_suffix: None) -> None:
    """With `TEST_DB_TEMPLATE` (CI), each worker's test database is copied from that database,
    migrated once beforehand, instead of every worker running every migration (~20 s each)."""
    if template := os.environ.get("TEST_DB_TEMPLATE"):
        settings.DATABASES["default"].setdefault("TEST", {})["TEMPLATE"] = template


def _commits(item: pytest.Item) -> bool:
    marker = item.get_closest_marker("django_db")
    return marker is not None and bool(marker.kwargs.get("transaction"))


# First, so `-m "not slow"` sees the marks.
@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark tests that commit or draw a words page `slow`, then keep this run's shard."""
    for item in items:
        if _commits(item) or item.get_closest_marker("real_words_page") is not None:
            item.add_marker(pytest.mark.slow)
        if _commits(item):
            # Read from CI's JUnit report by tests/added_time.py.
            item.user_properties.append(("commits", "1"))
    shard = os.environ.get("TEST_SHARD")
    if not shard:
        return
    weights = shards.file_weights(
        ((_file(item), _commits(item)) for item in items), shards.measured_seconds()
    )
    mine = shards.files_of_shard(weights, *shards.parse_shard(shard))
    kept = [item for item in items if _file(item) in mine]
    config.hook.pytest_deselected(items=[item for item in items if _file(item) not in mine])
    items[:] = kept


def _file(item: pytest.Item) -> str:
    return item.nodeid.split("::")[0]


def picture(width: int, height: int, colour: tuple[int, int, int], format: str = "PNG") -> bytes:
    """A real image file of one colour."""
    file = io.BytesIO()
    PIL.Image.new("RGB", (width, height), colour).save(file, format=format)
    return file.getvalue()


# The mug's photos, told apart by colour. The side one is as big as a phone takes them.
MUG_FRONT = picture(400, 300, (143, 170, 140))  # sage green
MUG_SIDE = picture(1600, 1200, (236, 229, 206))  # cream

PRODUCT_PAGE = """<!doctype html>
<html>
<head>
  <title>Stoneware Mug | Kiln & Co</title>
  <meta property="og:image" content="{side}">
  <script type="application/ld+json">
    {{"@context": "https://schema.org", "@type": "Product", "name": "Stoneware Mug",
      "image": ["/cdn/mug-front.png", "{side}"],
      "brand": {{"@type": "Brand", "name": "Kiln & Co"}},
      "offers": {{"@type": "Offer", "price": "24.00", "priceCurrency": "USD",
                  "availability": "https://schema.org/InStock"}}}}
  </script>
  <script>window.analytics = "tracking code, not page text";</script>
  <style>.price {{ color: red; }}</style>
</head>
<body>
  <h1>Stoneware Mug</h1>
  <p class="price">$24.00</p>
  <p>Hand-thrown, holds 350 ml, dishwasher safe.</p>
</body>
</html>
"""


# What the page check answers for the mug's page.
READABLE = {"decision": "readable", "reason": "The page names the mug, its price and its size."}
MISSING_SHOP_LOGO = ("info", "The accepted page shows no shop logo.")

# What the filter answers when nothing on the product page needs removing.
KEEP_PAGE_TEXT: dict[str, list[int]] = {"distractions": [], "buyers_words": []}


# What the photo picker answers when a test doesn't say: on the shampoo's marked
# screenshot, its big gallery photo (I8) and the same photo's thumbnail (I16).
def picker_fields(marks: list[str], copies: list[list[str]]) -> list[dict[str, Any]]:
    """The picker's fields for each picture in `marks`: every one a front photo of the
    product alone, each its own copy group but for those listed together in `copies`."""
    groups = {mark: number for number, group in enumerate(copies, 1) for mark in group}
    return [
        {
            "picture": mark,
            "copy_group": groups.get(mark, len(copies) + number),
            "kind": "side",
            "side": "front",
            "alone": "yes",
            "colour": "amber",
            "target": "",
            "label": f"The product, in picture {mark}.",
        }
        for number, mark in enumerate(marks, 1)
    ]


def shampoo_picked(
    changes: dict[str, Any] | None = None, *, copies: list[list[str]] | None = None
) -> dict[str, Any]:
    """The picker's answer on the shampoo's page, with `changes`, and its fields for every
    picture it picked. I16 is a thumbnail of I8's photo: the two are one copy group."""
    answer = {
        "product": "Detox Clarifying Hair Shampoo",
        "gallery_images": [8, 16],
        "more_images": [],
        "notes": "",
        "face_images": [],
        "page_blocked": False,
        **(changes or {}),
    }
    marks = [f"I{n}" for n in [*answer["gallery_images"], *answer["more_images"]]] + [
        f"R{n}" for n in answer.get("record_images", []) if n > 0
    ]
    return {
        **answer,
        "pictures": picker_fields(marks, [["I8", "I16"]] if copies is None else copies),
    }


SHAMPOO_PICKED = shampoo_picked()

# What the Face-note call answers for a photo with no stranger's face in it.
NO_FACE: dict[str, Any] = {"has_face": False}
# A shop's own clean photo, as the on-screen check answers for it (jobs.on_screen_check).
ON_SCREEN: dict[str, Any] = {
    "taken_by": "shop",
    "problems": [],
    "on_screen": "yes",
    "reason": "A clean, well-lit shop photo.",
}


def relabelled(*positions: int) -> tuple[str, str]:
    """The notice that the kept page photos at `positions` were labelled again from their own
    files: every kept page photo the picker gave fields is (#1689)."""
    many = len(positions) > 1
    return (
        "info",
        f"The photo picker saw product photo{'s' if many else ''} "
        f"{', '.join(map(str, positions))} only small or not at all, so "
        f"{'each' if many else 'it'} was labelled again from its own file for the ad's picture "
        "library, in place of the picker's guess.",
    )


def labelled_by_the_call(count: int) -> str:
    """The notice saying the labelling call labelled `count` of the page's photos, which the
    photo picker didn't, as the mug page's two declared photos are."""
    if count == 1:
        return (
            "The photo picker didn't say what 1 of the page's photo shows, so a call of its "
            "own looked at it and labelled it for the ad's picture library, as the picker "
            "labels the photos it picks."
        )
    return (
        f"The photo picker didn't say what {count} of the page's photos show, so a call of its "
        "own looked at each and labelled them for the ad's picture library, as the picker "
        "labels the photos it picks."
    )


# What the labelling call answers for a photo the picker never saw, when a test doesn't say:
# the product from the front, alone.
LABELLED: dict[str, Any] = {
    "kind": "side",
    "side": "front",
    "alone": "yes",
    "colour": "green",
    "target": "",
    "label": "The product from the front, alone on a plain background.",
}

# What the producer plans for the mug's page: three scenes, opening and closing on the
# presenter, with a B-roll scene between. It already meets spec #401's plan rules: talking
# styles and product states that differ, lines of 12 or more words,
# the brand in the last line and an end card line in the page's own words.
PLAN: dict[str, Any] = {
    "decision": "plan",
    "reason": "Three scenes: what the mug is, what it's like to use, and its price.",
    "question": None,
    "plan": {
        "scenes": [
            {
                "line": "Meet the Stoneware Mug from Kiln & Co for your favourite tea.",
                "overlay": "Kiln & Co",
                "kind": "talking",
                "shows": "The presenter lifts the mug beside her face",
                "talking_style": "selfie",
                "product_state": "out of the box",
                "shows_to_lens": True,
                "packaging_photo": None,
            },
            {
                "line": "Hand-thrown, holds 350 ml, and dishwasher safe for all your everyday "
                "drinks.",
                "overlay": None,
                "kind": "broll",
                "kind_why": "The close view of the hand-thrown finish cannot be shown at arm's "
                "length.",
                "shows": "A hand turns the mug to show its handle",
                "broll_kind": "showcase",
                "person_shown": "no face",
                "usage": None,
                "result": None,
                "needs": [],
                "talking_style": None,
                "product_state": None,
                "shows_to_lens": False,
                "packaging_photo": None,
            },
            {
                "line": "Yours for $24.00, get your Stoneware Mug from Kiln & Co today.",
                "overlay": "$24.00",
                "kind": "talking",
                "shows": "The presenter sips tea from the mug",
                "talking_style": "propped",
                "product_state": "in use",
                "shows_to_lens": False,
                "packaging_photo": None,
            },
        ],
        "product_name": "Stoneware Mug",
        "product_colour": "sage green",
        "colour_photos": [1],
        "product_size": "handheld",
        # No product photos, so a test's picks are its own; tests/test_scene_cohesion.py
        # sets them.
        "product_photos": [],
        "real_size": "350 ml mug, about 10 cm tall",
        "real_size_estimated": False,
        "person_gender": "woman",
        "person_looks": "A potter in her thirties in a linen apron, in a sunny workshop.",
        "person_voice": "A warm, relaxed woman in her thirties with a soft British accent.",
        "product_behaviour": "The mug holds a hot or cold drink poured into it, and is lifted "
        "by its handle.",
        "brand": "Kiln & Co",
        "end_card_line": "Hand-thrown, holds 350 ml, dishwasher safe.",
        "end_card_price": "$24.00",
    },
}
# The plan's 36 words take the fake voice 18 seconds: it speaks 2 words a second.


# What the planner says about a B-roll scene when a test doesn't say: it shows the mug at
# its best, with no face in it, and needs nothing the main photo can't show.
SHOWCASE: dict[str, Any] = {
    "broll_kind": "showcase",
    "person_shown": "no face",
    "usage": None,
    "result": None,
    "needs": [],
}


def broll_labels() -> list[tuple[str, str, str, str, list[dict[str, Any]]]]:
    """Each stored scene's B-roll kind, person, usage, result and needs, in order."""
    return list(
        Job.objects.get().scenes.values_list(
            "broll_kind", "person_shown", "usage", "result", "needs"
        )
    )


def broll(scene: dict[str, Any]) -> dict[str, Any]:
    """A planned scene with SHOWCASE's B-roll labels when it shows something, as
    every B-roll scene must have them; otherwise a talking selfie, out of its box, that shows
    the product to the lens. What `scene` gives wins."""
    shows = scene.get("shows")
    if shows and shows.strip():
        return {
            **SHOWCASE,
            "kind": "broll",
            "kind_why": "This close view cannot be shown at arm's length.",
            **scene,
        }
    return {
        "kind": "talking",
        "shows": "The presenter shows the product to the lens",
        "talking_style": "selfie",
        "product_state": "out of the box",
        "shows_to_lens": True,
        **scene,
    }


def styled(scenes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`scenes` as they meet the whole-plan rules for talking scenes (jobs.plan_rules), for a
    test about something else: each talking scene not given a style or a product state gets
    one that differs from the talking scene's before it, "talking while doing it" in the
    middle. What a scene gives wins."""
    out: list[dict[str, Any]] = []
    style, state = "", ""
    for number, scene in enumerate(scenes, start=1):
        scene = dict(scene)
        if scene.get("kind") == "talking":
            middle = 1 < number < len(scenes)
            if not scene.get("talking_style"):
                scene["talking_style"] = (
                    "talking while doing it"
                    if middle
                    else next(s for s in ("selfie", "propped") if s != style)
                )
            if not scene.get("product_state"):
                scene["product_state"] = next(s for s in ("out of the box", "in use") if s != state)
            if middle:
                scene["shows_to_lens"] = False
            style, state = scene["talking_style"], scene["product_state"]
        out.append(scene)
    return out


def facts_ok(*scenes: int) -> dict[str, Any]:
    """What the fact check answers when every one of `scenes` matches the page."""
    return {
        "decision": "checked",
        "reason": "Every claim is stated on the page.",
        "question": None,
        "lines": [
            {"scene": scene, "verdict": "ok", "wrong": None, "problem": None, "page_says": None}
            for scene in scenes
        ],
    }


# The mug plan's fact check, when all three lines match the page.
FACTS_OK = facts_ok(1, 2, 3)

# What the model planning the ad's before-picture answers when a test doesn't say.
BEFORE_PICTURE_PLAN: dict[str, Any] = {
    "prompt": "An upright 9:16 photo in a real, ordinary pottery workshop. A wooden workbench.",
    "prompt_reason": "Every B-roll scene happens on the workbench.",
}

# The B-roll starting picture judge's answer, when it finds nothing that can't exist.
# What the cut-out check answers when a test doesn't say: the thing alone and unchanged.
CUT_OUT_OK: dict[str, Any] = {
    "photo_shows": "The product from the front, its label facing the camera.",
    "cut_out_shows": "Only the product, unchanged, on a plain grey background.",
    "verdict": "pass",
    "problem": None,
}

# What the helper ask answers before a cut-out when a test doesn't say: nothing of the product
# is hidden or cut off in the photo, so no other photo is needed.
NOTHING_COVERED: dict[str, Any] = {"covered": False, "covered_part": "", "helpers": []}

# What the owner part's picture check answers when a test doesn't say: as its sentence says.
PART_PICTURE_OK: dict[str, Any] = {
    "picture_shows": "Only the part, drawn as the sentence says, on a plain grey background.",
    "verdict": "pass",
    "problem": None,
}


PICTURE_OK: dict[str, Any] = {
    "objects": [
        {
            "name": "mug",
            "side_facing_camera": "the front",
            "parts_seen": "a handle on the right side",
            "a_real_one_could_look_like_this": True,
            "why": "A real mug has its handle on its side.",
        }
    ],
    "verdict": "pass",
    "problem": None,
}


# The judge of a clip with a sent list (#228): its first question, when the references and
# the behaviour note show enough to judge the clip, and the PRODUCT check finding nothing wrong.
REFERENCES_ENOUGH: dict[str, Any] = {
    "references_show": "The mug from the front, and tea being poured into it.",
    "clip_shows": "Tea poured into the mug, seen from the front, 0 s to 5 s.",
    "verdict": "enough",
    "references_never_show": None,
}
CLIP_PRODUCT_OK: dict[str, Any] = {
    "product_from_references": "A white mug with a handle on the right. Never shown: its base.",
    "frames": [{"time": 0.0, "product_shows": "The mug from the front.", "differs": ""}],
    "verdict": "pass",
    "compared_against": None,
    "clip_shows": None,
    "real_product_shows": None,
    "fault_frame_times": [],
    "fault": None,
    "references_never_show": None,
}
CLIP_MOTION_OK: dict[str, Any] = {
    "look": {
        "in_the_clip": "A mug on a workbench, tea pouring into it.",
        "start": "The mug is empty.",
        "moments": [{"time": 1.0, "what_happens": "Tea pours into the mug."}],
        "end": "The mug is full.",
    },
    "ordered_action": "Pour tea into the mug.",
    "seen_action": "Tea is poured into the mug.",
}


NO_TURN: dict[str, Any] = {
    "faces_in_the_pictures": "The front faces the camera.",
    "faces_in_the_clip": "The front faces the camera throughout.",
    "answer": "no",
    "second": None,
    "what": "It stays front-facing.",
}


def asked_with(fake_model: FakeModel, *purposes: str) -> list[ModelRequest[Any]]:
    """Every request the clip judge is sent for `purposes`, in the order sent, each answered
    as by default."""
    defaults: dict[str, Callable[[ModelRequest[Any]], dict[str, Any]]] = {
        "check_clip_pass_through": lambda _: {
            "answer": "no",
            "seconds": [],
            "what": "Nothing passes through anything solid.",
        },
        "check_clip_turn": lambda _: NO_TURN,
        "check_clip_references": lambda _: REFERENCES_ENOUGH,
        "check_clip_product": lambda _: CLIP_PRODUCT_OK,
    }
    requests: list[ModelRequest[Any]] = []
    for purpose in purposes:

        def answering(request: ModelRequest[Any], purpose: str = purpose) -> dict[str, Any]:
            requests.append(request)
            return defaults[purpose](request)

        fake_model.answer_unscripted(purpose, answering)
    return requests


def a_plan_with(**changes: Any) -> dict[str, Any]:
    """PLAN with some of its plan's fields replaced."""
    return {**PLAN, "plan": {**PLAN["plan"], **changes}}


def plan_with(*lines: str) -> dict[str, Any]:
    """PLAN with these lines for its scenes, each said by the person to camera, and the
    product's name as "mug", which the first of them must say."""
    scenes = [{"line": line} for line in lines]
    return {**PLAN, "plan": {**PLAN["plan"], "scenes": scenes, "product_name": "mug"}}


# The planning checks' arguments when the shop owner has made no choice.
NO_CHOICES: dict[str, Any] = {}


@pytest.fixture
def background_on_screen_checks() -> None:
    """Keep the background on-screen checks a picture joining the library queues."""


@pytest.fixture(autouse=True)
def _no_background_on_screen_checks(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Most tests leave out the on-screen checks queued as pictures join the library, so their
    paid calls and replies are what they script. A picture is still checked when it is first
    shown (jobs.on_screen_check); tests of the check ask for `background_on_screen_checks`."""
    if "background_on_screen_checks" not in request.fixturenames:
        monkeypatch.setattr(on_screen_check, "check_soon", lambda job: None)


@pytest.fixture
def messages_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """A message sent while the Producer works waits for its turn to end, as it does once the
    first Ideas card was shown: for tests of waiting messages in a chat without that card."""
    monkeypatch.setattr(send_now, "read_at_once", lambda *_: None)


@pytest.fixture
def three_free_ads(monkeypatch: pytest.MonkeyPatch) -> None:
    """New accounts start with 3 free ads, as every account did before ticket #1988: for tests
    of what happens around the limit, written when that was the number."""
    from accounts import ad_limit

    monkeypatch.setattr(ad_limit, "NEW_ACCOUNT_FREE_ADS", 3)


def pytest_configure(config: pytest.Config) -> None:
    # Parallel test workers would each compile librosa's beat tracking at once and can write
    # a broken cache; compile it once first, in the process that starts them.
    if not hasattr(config, "workerinput"):
        beat_tracking.warm_up()


@pytest.fixture(autouse=True)
def _isolated_outside_world(settings: Settings, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path / "media"
    # Each test's staff addresses start unwritten (activity/staff_looks.py keeps, per
    # process, when it last wrote each one).
    staff_looks._written.clear()
    settings.RETRY_DELAYS_SECONDS = [0, 0]
    # A developer's own Bedrock key would send every Claude test to Bedrock.
    settings.CLAUDE_BEDROCK_API_KEY = ""
    settings.CLIP_POLL_SECONDS = 0
    # A developer's own address would take every staff email in the tests.
    settings.STAFF_ALERTS_TO = ""
    # Account pacing is exercised with real waits in test_service_limits.
    settings.OPENAI_PICTURES_PER_MINUTE = 600_000
    settings.FIRECRAWL_REQUESTS_PER_MINUTE = 600_000
    # The test shop runs on this machine, an address real jobs are never allowed to fetch.
    settings.FETCH_PRIVATE_ADDRESSES = True
    # Nothing is sent to Langfuse, even from a machine whose environment holds real keys.
    settings.LANGFUSE_PUBLIC_KEY = ""
    settings.LANGFUSE_SECRET_KEY = ""
    # Pages are read with the plain download, never by the real Firecrawl. A test that reads
    # through Firecrawl uses the `firecrawl` fixture's stand-in.
    settings.FIRECRAWL_API_KEY = ""
    # Pictures are never drawn by the real OpenAI. A test that draws one points these at a
    # stand-in.
    settings.OPENAI_PICTURES_KEY = ""
    settings.OPENAI_PICTURES_BASE_URL = ""
    # Nor on our Azure picture models. A test that draws there sets these.
    settings.AZURE_PICTURES_KEY = ""
    settings.AZURE_PICTURES_BASE_URL = ""
    settings.AZURE_PICTURES_DEPLOYMENT = ""
    settings.AZURE_PICTURES_REST_SECONDS = 0.0
    # Text and vision calls never reach the real OpenAI or Azure: the account is a made-up
    # key at an address that resolves nowhere, so building the client needs no real key and
    # a call a test forgot to fake fails here. A test that calls it uses `openai_server`.
    settings.OPENAI_API_KEY = "sk-test"
    settings.OPENAI_BASE_URL = "http://openai.invalid/v1"
    settings.OPENAI_TEXT_ON_AZURE = False
    settings.ADFORGE_RAW_ARGUMENTS_LOG = ""
    # The other providers hold no real key either, as on CI. A test that calls one sets its
    # key and points its address at a stand-in.
    settings.CLAUDE_API_KEY = ""
    settings.ELEVENLABS_API_KEY = ""
    settings.INSTANTLY_API_KEY = ""
    settings.GMAIL_IMAP_URL = "imap://127.0.0.1:1"
    settings.GMAIL_SMTP_URL = "smtp://127.0.0.1:1"
    settings.FAL_KEY = ""
    settings.CREATIFY_API_ID = ""
    settings.CREATIFY_API_KEY = ""
    # The producer carries on by itself only in the tests of that (test_carries_on.py): every
    # other test scripts each of its turns, and a nudge or a retry would take one more. A test
    # of a refused turn sees it stop at once, as when its retries are used up.
    settings.PRODUCER_MOST_NUDGES = 0
    settings.PRODUCER_FILTER_RETRY_SECONDS = []


@pytest.fixture(autouse=True)
def _ffmpeg_replayed(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """ffmpeg runs seen before with the same inputs are replayed (see ffmpeg_replay), but
    in the tests of ffmpeg and of assembly themselves, which run it every time."""
    if all(
        request.node.get_closest_marker(mark) is None for mark in ("real_ffmpeg", "real_words_page")
    ):
        monkeypatch.setattr(subprocess, "run", ffmpeg_replay.run)


@pytest.fixture(autouse=True)
def _preview_mark_not_drawn(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A finished ad's preview copy is a plain copy of its file, not another encode of the
    whole ad in every chat test that joins one, but in tests marked `real_preview_mark`."""
    if request.node.get_closest_marker("real_preview_mark") is None:
        monkeypatch.setattr(preview_copy, "_mark", shutil.copyfile)


class StandInSharpening:
    """Takes the sharpening model's place: each photo comes back at twice its size, filled with
    `colour` when one is set so a test can tell which copy a picture was cut from. `enlarged`
    lists the size of every photo it was given; `fails` makes it raise as the model can."""

    def __init__(self) -> None:
        self.enlarged: list[tuple[int, int]] = []
        self.colour: tuple[int, int, int] | None = None
        self.fails = False

    def __call__(self, photo: PIL.Image.Image) -> PIL.Image.Image:
        self.enlarged.append(photo.size)
        if self.fails:
            raise RuntimeError("not enough memory")
        size = (photo.width * 2, photo.height * 2)
        if self.colour is not None:
            return PIL.Image.new("RGB", size, self.colour)
        return photo.resize(size, PIL.Image.Resampling.LANCZOS)


@pytest.fixture(autouse=True)
def sharpening(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> StandInSharpening:
    """The sharpening model never runs in tests, which have no weights file, but in tests marked
    `real_sharpening`, which run only where the weights are."""
    stand_in = StandInSharpening()
    if request.node.get_closest_marker("real_sharpening") is None:
        monkeypatch.setattr(sharpen, "enlarge", stand_in)
    return stand_in


# The colour cut the cut-out model's stand-in makes: a pixel is product when its largest channel
# differs from the background colour (the corners') by more than this.
BACKGROUND_DIFFERENCE = 28
# Neighbouring pixels this close (per channel) are one smooth stretch of background or shadow.
FLOOD_STEP = 3
# Pieces smaller than this share of the largest piece are specks.
SPECK_SHARE = 0.03
# Background-coloured spots inside the product smaller than this share of the picture are product.
SMALL_HOLE_SHARE = 0.002


def colour_cut(photo: npt.NDArray[np.uint8]) -> npt.NDArray[np.uint8]:
    """0 or 255 for each pixel of a plain picture (BGR): 255 where it differs from the plain
    background. Its soft cast shadow, specks, and background enclosed by the product (inside a
    ring) are not product."""
    background = np.median(photo[[0, 0, -1, -1], [0, -1, 0, -1]].astype(np.float32), axis=0)
    unlike = np.abs(photo.astype(np.float32) - background).max(axis=2) > BACKGROUND_DIFFERENCE
    # A cast shadow fades smoothly out of the background while a product's edge is sharp, so
    # everything reached from the picture's corners by small steps is background.
    height, width = photo.shape[:2]
    reached = np.zeros((height + 2, width + 2), np.uint8)
    blurred = cv2.GaussianBlur(photo, (0, 0), 1.0)
    step = (FLOOD_STEP,) * 3
    for x, y in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
        if not reached[y + 1, x + 1]:
            flags = 4 | cv2.FLOODFILL_MASK_ONLY | (255 << 8)
            cv2.floodFill(blurred, reached, (x, y), (0, 0, 0), step, step, flags)
    unlike &= reached[1:-1, 1:-1] == 0
    mask = cv2.morphologyEx(
        unlike.astype(np.uint8) * 255, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8)
    )
    count, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8))
    if count <= 1:
        return np.asarray(mask, np.uint8)
    areas = stats[1:, cv2.CC_STAT_AREA]
    kept = np.isin(labels, 1 + np.flatnonzero(areas > SPECK_SHARE * areas.max()))
    holes = (~kept).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(holes, connectivity=4)
    for label in range(1, count):
        x, y, w, h, area = stats[label]
        enclosed = x > 0 and y > 0 and x + w < width and y + h < height
        if enclosed and area < SMALL_HOLE_SHARE * kept.size:
            kept[labels == label] = True
    return kept.astype(np.uint8) * 255


class StandInCutOut:
    """Takes the cut-out model's place: marks as product (255) what differs from the picture's
    plain background colour, the way a plain photo was cut before the model, or gives what
    `answer` gives for the picture. `sizes` lists the size of every picture it was given;
    `held` when each run held the machine's lock (start, end); `hold_seconds` makes a run
    last that long."""

    def __init__(self) -> None:
        self.sizes: list[tuple[int, int]] = []
        self.held: list[tuple[float, float]] = []
        self.hold_seconds = 0.0
        self.answer: Callable[[PIL.Image.Image], npt.NDArray[np.uint8]] | None = None

    def __call__(self, picture: PIL.Image.Image) -> npt.NDArray[np.uint8]:
        start = time.monotonic()
        self.sizes.append(picture.size)
        if self.hold_seconds:
            time.sleep(self.hold_seconds)
        if self.answer is not None:
            mask = self.answer(picture)
        else:
            bgr = np.ascontiguousarray(np.asarray(picture.convert("RGB"), np.uint8)[:, :, ::-1])
            mask = colour_cut(bgr)
        self.held.append((start, time.monotonic()))
        return mask


@pytest.fixture(scope="session")
def _cut_out_lock(tmp_path_factory: pytest.TempPathFactory) -> str:
    """A lock file for each test process, so test processes run side by side never wait on
    each other's cut-out runs."""
    return str(tmp_path_factory.mktemp("cut-out") / "cut-out.lock")


@pytest.fixture(autouse=True)
def cut_out(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, _cut_out_lock: str
) -> StandInCutOut:
    """The cut-out model never runs in tests, which have no weights file, but in tests marked
    `real_cut_out`, which run only where the weights are."""
    stand_in = StandInCutOut()
    if request.node.get_closest_marker("real_cut_out") is None:
        monkeypatch.setattr(product_cut_out, "infer", stand_in)
        monkeypatch.setattr(product_cut_out, "LOCK_FILE", _cut_out_lock)
    return stand_in


def signed_in_client(user: User | None = None) -> APIClient:
    """An API client signed in as `user`, or as the shop owner every chat test uses (an
    ordinary account, made on first use)."""
    client = APIClient()
    client.force_authenticate(user or shop_owner())
    return client


def shop_owner() -> User:
    user, _ = User.objects.get_or_create(
        username="owner@shop.test", defaults={"email": "owner@shop.test"}
    )
    return user


def owners_back() -> None:
    """Gives the shop owner back every chat without an owner. Migrating back before chats had
    owners, as the migration tests do, drops every owner."""
    Session.objects.filter(owner__isnull=True).update(owner=shop_owner())


@pytest.fixture
def api() -> APIClient:
    return signed_in_client()


# What the watcher writes for a video, unless a test says: it shows the product, and no
# moment or look frame.
NOTHING_WATCHED: dict[str, Any] = {
    "shows_this_product": True,
    "moments": [],
    "look_frames": [],
    "colour": "black",
}


# The first-send writer's sentence, when a test doesn't say.
FIRST_SEND_SENTENCE = "A hand uses the product in the room until the job is done."


def every_photo_whole(request: ModelRequest[Any]) -> dict[str, Any]:
    """The side picker's answer when a test doesn't say (#524, #525): the product fills every
    page photo it is shown, so each goes whole, and each photo the page's labeller called a
    side (named) with the product alone is ranked for that side, as its own side."""
    whole = {"left": 0.0, "top": 0.0, "right": 1.0, "bottom": 1.0}
    lines: list[str] = request.handoff.model_dump()["photos"]
    numbers = [int(line.split()[1].rstrip(":")) for line in lines]
    alone = re.compile(r"\(kind side, side (?P<side>.+?), alone yes,")
    sides = [
        {"side": found["side"], "ranked": [{"photo": number, "shows": "the product alone"}]}
        for number, line in zip(numbers, lines, strict=True)
        if (found := alone.search(line)) is not None and found["side"] != "none"
    ]
    return {
        "sides": sides,
        "boxes": [{"photo": n, "box": whole} for n in numbers],
        "left_out": [],
    }


@pytest.fixture
def side_picker_refused(fake_model: FakeModel) -> None:
    """The side picker's safety filter refuses every ask (#524): the scene pictures' picks
    that aren't the product alone go as redrawn cut-outs (jobs.product_only), as before
    true crops."""

    def refused(_: object) -> dict[str, Any]:
        raise BlockedBySafetyFilter("the side picker refused")

    fake_model.answer_unscripted("pick_side_photos", refused)


@pytest.fixture
def current_scene_endings() -> None:
    """Use the current ending-tool contract, including its refusals for missing arguments."""


@pytest.fixture
def fake_model(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[FakeModel]:
    fake = FakeModel()
    monkeypatch.setattr(tasks.run_page_video_watch, "delay", tasks.run_page_video_watch)
    fake.answer_unscripted(product_card.PURPOSE, product_card_from_the_fixture)
    fake.answer_unscripted("filter_page_text", lambda _: KEEP_PAGE_TEXT)
    fake.answer_unscripted("pick_photos", lambda _: SHAMPOO_PICKED)
    fake.answer_unscripted("note_face", lambda _: NO_FACE)
    fake.answer_unscripted("mark_product_edges", lambda _: {"edges_cut": [], "whole_product": True})
    fake.answer_unscripted(
        "count_shot_source_product",
        lambda _: {"box": {"left": 0, "top": 0, "right": 1, "bottom": 1}, "worn": True},
    )
    fake.answer_unscripted(
        "shot_side_check",
        lambda _: {
            "photo_shows": "the front",
            "shot_needs": "the front",
            "unseen_side": False,
            "hidden_state": False,
            "what_hidden": "",
            "why": "The shot uses the side shown.",
        },
    )
    fake.answer_unscripted(
        "shot_side_after_draw", lambda _: {"side": "none", "second_side": "none"}
    )
    fake.answer_unscripted("label_photo", lambda _: LABELLED)
    fake.answer_unscripted("cut_graphic", lambda _: {"photos": []})
    fake.answer_unscripted("check_on_screen", lambda _: ON_SCREEN)
    fake.answer_unscripted("check_starting_picture", lambda _: PICTURE_OK)
    fake.answer_unscripted("pose_fit", lambda _: {"fits": True, "why": "The pose fits."})
    fake.answer_unscripted(
        "describe_product_logo",
        lambda _: {"shown": False, "description": "", "image": 0, "box": []},
    )
    fake.answer_unscripted("check_cut_out", lambda _: CUT_OUT_OK)
    fake.answer_unscripted("pick_cut_out_helpers", lambda _: NOTHING_COVERED)
    fake.answer_unscripted("pick_side_photos", every_photo_whole)
    fake.answer_unscripted("check_part_picture", lambda _: PART_PICTURE_OK)
    fake.answer_unscripted("plan_before_picture", lambda _: BEFORE_PICTURE_PLAN)
    fake.answer_unscripted(
        "check_clip_pass_through",
        lambda _: {"answer": "no", "seconds": [], "what": "Nothing passes through anything solid."},
    )
    fake.answer_unscripted("check_clip_turn", lambda _: NO_TURN)
    # A product video's watcher sees the product and nothing else in it, unless a test says.
    fake.answer_unscripted("watch_video", lambda _: NOTHING_WATCHED)
    for purpose in ("find_frame_words", "find_photo_words"):
        fake.answer_unscripted(
            purpose,
            lambda request: {
                "stills": [
                    {
                        "still": number,
                        "overlays": [],
                        "split_screen": False,
                        "product_seen": "clear",
                        "product_width": 80,
                    }
                    for number in range(1, len(request.images) + 1)
                ]
            },
        )
    fake.answer_unscripted("check_clip_references", lambda _: REFERENCES_ENOUGH)
    fake.answer_unscripted("check_clip_product", lambda _: CLIP_PRODUCT_OK)
    fake.answer_unscripted(product_look.MEASURE_PURPOSE, lambda _: MEASURED_FIRST_PHOTO)
    fake.answer_unscripted(product_look.PURPOSE, lambda _: LOOK_WRITTEN)
    fake.answer_unscripted(product_look.BOX_PURPOSE, drawn_product_found)
    fake.answer_unscripted(listing_size.PURPOSE, lambda _: {"measurements": []})
    fake.answer_unscripted(rough_product_size.BESIDE_PURPOSE, lambda _: NO_BESIDE_MEASURED)
    fake.answer_unscripted(rough_product_size.GUESS_PURPOSE, lambda _: {"longest_side_mm": 100})
    # No person wears or holds the product in a picture, unless a test says.
    fake.answer_unscripted(body_measure.PURPOSE, lambda _: NO_PERSON_MEASURED)
    with use_model(fake), _product_card_workers(monkeypatch):
        yield fake


def keep_last_film(request: TurnRequest) -> Turn:
    """A fixture with no more scripted turns completes the ordinary filming path."""
    chosen = keep_film_if_ready(request)
    assert chosen is not None, "No scripted model response left for 'scene_agent'"
    return chosen


def keep_film_if_ready(request: TurnRequest, *, retry_failure: bool = False) -> Turn | None:
    last = next(
        (item for item in reversed(request.handoff.conversation) if isinstance(item, ToolUse)), None
    )
    if last is None or last.tool not in {"film", "film_silent"}:
        return None
    found = re.match(r"Try (\d+)\.", last.result)
    if found is None or (retry_failure and "\nIt fails." in last.result):
        return None
    return turn(
        calls=[
            ("keep_clip", {"try": int(found.group(1)), "still_wrong": "", "clean_seconds": None})
        ]
    )


# The look line's two calls (jobs.product_look), answered for every test that doesn't script
# them: the measuring photo is library photo 1, the product filling its middle.
MEASURED_FIRST_PHOTO = {"photo": 1, "box": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9}}
LOOK_WRITTEN = {
    "what_it_is": "A round stoneware mug with one loop handle",
    "parts": "the cup and one handle",
    "size": "about 10 cm tall, about the height of a hand",
    "proportions": "about as wide as it is tall; the handle is a third of the height",
    "depth": "a round solid body, not flat",
    "edges_and_surface": "a rounded rim and a glossy glaze",
    "joins": "the handle joins the side at its top and bottom",
    "missing": "no lid and no saucer",
    "colour_and_material": "green stoneware, not blue",
    "printed_words": "none",
    "sides": "front and side; no photo shows the bottom",
    "anything_else": "",
    "use_line": "An adult holds it by the handle and drinks from it.",
    "measures": [{"name": "mug width / mug height", "share": 0.95}],
}
NO_PERSON_MEASURED = {
    "person": "none",
    "product_on": "none",
    "product_box": None,
    "longest_side_readable": False,
    "readable_why": "no person wears or holds the product",
    "pupils": None,
    "neck": None,
    "knuckles": None,
    "fingertip": None,
    "face": None,
}
NO_BESIDE_MEASURED = {**NO_PERSON_MEASURED, "ruler": "none", "same_distance": False, "thing": None}

# The drawn-product finder's answers, for every test that doesn't script it: the product fills
# the picture's middle, or isn't there.
DRAWN_PRODUCT_FOUND = {"box": {"left": 0.2, "top": 0.2, "right": 0.8, "bottom": 0.8}}
NOTHING_FOUND = {"box": {"left": 0.5, "top": 0.5, "right": 0.5, "bottom": 0.5}}


def drawn_product_found(request: Any) -> dict[str, Any]:
    """The drawn-product finder's default answer: found, but not in a fitted shop photo, so a
    shop photo start is not marked as holding the real product (and refused an unpinned clip,
    #1646) unless a test scripts the finder (tests/test_real_product_film_block.py).
    Deliberately unlike live, where a crop's product is almost always found: the older tests
    film shop-photo starts unpinned to test other things."""
    searching = request.handoff.model_dump().get("searching")
    if searching == small_in_frame.SEARCHING_REAL_PRODUCT:
        return NOTHING_FOUND
    return DRAWN_PRODUCT_FOUND


def product_card_from_the_fixture(request: ModelRequest[Any]) -> dict[str, Any]:
    words, _, declared = request.handoff.model_dump()["page_text"].partition(DECLARED_DATA_HEADING)
    details = json.loads(declared.split("\n", 1)[0]) if declared else {}
    brand = details.get("brand", "")
    name = details.get("name") or words.split("\n", 1)[0].strip()
    return {
        "name": name,
        "brand": brand.get("name", "") if isinstance(brand, dict) else brand,
        "real_size": "350 ml" if "holds 350 ml" in words else "",
        "estimated": False,
        "behaviour": "Holds a drink while upright." if name == "Stoneware Mug" else "",
    }


@contextmanager
def _product_card_workers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Join the reads before the fake model exits and Django clears the test database."""
    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
        patch.setattr(product_card, "_reading", pool)
        # The look line is written in its own thread but finished before the page read
        # carries on, so no test races it; a test of the wait gives it a real pool.
        patch.setattr(product_look, "_writing", WrittenAtOnce())
        patch.setattr(product_look, "CARD_WAIT_SECONDS", 2)
        yield


class WrittenAtOnce:
    """An executor that runs each task in a thread of its own and waits for it."""

    def submit(self, work: Callable[..., Any], *args: Any) -> Future[Any]:
        done: Future[Any] = Future()
        thread = threading.Thread(target=lambda: done.set_result(work(*args)))
        thread.start()
        thread.join()
        return done


@pytest.fixture
def product_page_url(httpserver: HTTPServer) -> str:
    """A shop served from a real local web server, with one product page and its photos."""
    side = httpserver.url_for("/cdn/mug-side.png")
    httpserver.expect_request("/products/mug").respond_with_data(
        PRODUCT_PAGE.format(side=side), content_type="text/html; charset=utf-8"
    )
    httpserver.expect_request("/cdn/mug-front.png").respond_with_data(
        MUG_FRONT, content_type="image/png"
    )
    httpserver.expect_request("/cdn/mug-side.png").respond_with_data(
        MUG_SIDE, content_type="image/png"
    )
    return httpserver.url_for("/products/mug")


# A real answer of Firecrawl's page read, for OUAI's Detox Shampoo, trimmed to the product's
# own text and one "Pairs Well With" product.
FIRECRAWL_PAGE_READ = (Path(__file__).parent / "fixtures" / "firecrawl_page_read.json").read_text()
# The shampoo's photo, as the page declares it twice: at full size, and 1,920 px wide.
SHAMPOO_PHOTO = picture(300, 400, (201, 141, 60), format="JPEG")
SHAMPOO_PHOTO_PATH = (
    "/cdn/shop/files/Update_2_DetoxShampoo_260611-17-23_Site_Asset_PDP_Product_"
    "Thumbnail_1440x1780_11.jpg"
)


# Real answers of Firecrawl's other two calls for the same page, trimmed: the marked
# screenshot's (its marking script's list cut to six pictures and five text pieces, and the
# HTML and markdown it also sends left out), and the product record's (two images a size).
FIRECRAWL_MARKED = (Path(__file__).parent / "fixtures" / "firecrawl_marked.json").read_text()
FIRECRAWL_PRODUCT = (Path(__file__).parent / "fixtures" / "firecrawl_product.json").read_text()
# The record's first official photo, R1, where the shop's CDN keeps it.
SHAMPOO_RECORD_PHOTO_PATH = (
    "/s/files/1/1043/7322/files/Update_2_DetoxShampoo_260611-17-23_Site_Asset_PDP_Product_"
    "Thumbnail_1440x1780_11.jpg"
)


def screenshot(width: int, height: int) -> bytes:
    """A page screenshot, dark at the top and light at the bottom, so no part is blank."""
    file = io.BytesIO()
    PIL.Image.linear_gradient("L").resize((width, height)).convert("RGB").save(file, "PNG")
    return file.getvalue()


# Firecrawl's screenshot of the shampoo's page, 2,600 px tall: three parts of 1,200 px. Drawn
# once: it takes about 50 ms, and no test changes it.
FIRECRAWL_SCREENSHOT = screenshot(480, 2_600)


def photo(seed: int, width: int = 320, height: int = 400) -> bytes:
    """A photo of its own: random dots, so no two seeds look alike to the copy check, and
    one seed looks the same at every size."""
    dots = random.Random(seed).randbytes(16 * 20 * 3)
    small = PIL.Image.frombytes("RGB", (16, 20), dots)
    file = io.BytesIO()
    small.resize((width, height), PIL.Image.Resampling.NEAREST).save(file, "PNG")
    return file.getvalue()


type FirecrawlCall = Literal["page", "marked", "product"]


@pytest.fixture(scope="session")
def make_httpserver() -> Iterator[HTTPServer]:
    """The local web server, answering requests at the same time as real servers do: the
    page is read with Firecrawl's three calls at once, and a slow one mustn't hold up the
    others."""
    server = HTTPServer(threaded=True)
    server.start()
    yield server
    server.clear()
    if server.is_running():
        server.stop()


class FakeFirecrawl:
    """A stand-in Firecrawl on the local web server. It answers /v2/scrape by what the
    request asks for, as the real one does: a page read (markdown and rawHtml), a marked
    screenshot (actions) and a product record each get the saved real answer, with the shop's
    address swapped for the local shop's. The screenshot is served from the local server."""

    def __init__(self, httpserver: HTTPServer) -> None:
        self.shop = httpserver.url_for("").rstrip("/")
        # What every request asked for, oldest first.
        self.requests: list[dict[str, Any]] = []
        # Answers to give each call before the real ones, such as "busy": each (status, body,
        # headers).
        self.first: dict[FirecrawlCall, list[tuple[int, dict[str, Any], dict[str, str]]]] = {
            "page": [],
            "marked": [],
            "product": [],
        }
        # How long the page read takes to answer, for a test of Firecrawl timing out.
        self.takes_seconds = 0.0
        self.before_answer: dict[FirecrawlCall, Callable[[], object]] = {}
        # Each call's answer, for a test to change, such as the shop's status code.
        self.page_read: dict[str, Any] = json.loads(
            re.sub(r"https?://theouai\.com", self.shop, FIRECRAWL_PAGE_READ)
        )
        self.page_reads: dict[str, dict[str, Any]] = {}
        shop_links = r"(?:https?:)?//(?:theouai\.com|cdn\.shopify\.com)"
        self.marked: dict[str, Any] = json.loads(re.sub(shop_links, self.shop, FIRECRAWL_MARKED))
        self.marked["data"]["actions"]["screenshots"] = [f"{self.shop}/firecrawl/screenshot.png"]
        self.product: dict[str, Any] = json.loads(re.sub(shop_links, self.shop, FIRECRAWL_PRODUCT))
        # Code keeps every official photo (#1689), so the record names only the one the local
        # shop serves: the real record's second, the splash photo, isn't served here.
        for variant in self.product["data"]["product"]["variants"]:
            variant["images"] = variant["images"][:1]
        self.screenshot = FIRECRAWL_SCREENSHOT
        # The shop's own product records (/products/<handle>.js) by handle, as Shopify gives
        # them: a handle not here answers 404, as a shop that isn't on Shopify does.
        self.shop_records: dict[str, dict[str, Any]] = {}
        httpserver.expect_request(re.compile(r"^/products/[^/]+\.js$")).respond_with_handler(
            self._shop_record
        )
        httpserver.expect_request("/v2/scrape", method="POST").respond_with_handler(self._answer)
        httpserver.expect_request("/firecrawl/screenshot.png").respond_with_handler(
            lambda _: Response(self.screenshot, content_type="image/png")
        )

    def answers_first(
        self,
        status: int,
        error: str,
        *,
        times: int = 1,
        call: FirecrawlCall = "page",
        headers: dict[str, str] | None = None,
    ) -> None:
        """Have the next `times` requests for `call` answered with an error, as when Firecrawl
        is busy."""
        self.first[call] += [(status, {"success": False, "error": error}, headers or {})] * times

    def gives_no_shop_list(self) -> None:
        """The page's schema.org data without its photos, so the shop gives no gallery list
        of its own (its /products/<handle>.js answers 404 unless a test sets one): the photos
        the picker sees beside the screenshot are Firecrawl's record's, as before #1689, and
        the photo the page declares is its og:image."""
        read = self.page_read["data"]
        read["rawHtml"], removed = re.subn(r'"image":\s*\[[^\]]*\],\s*', "", read["rawHtml"])
        assert removed == 1

    def _shop_record(self, request: Request) -> Response:
        handle = request.path.removeprefix("/products/").removesuffix(".js")
        if handle not in self.shop_records:
            return Response("Not found", status=404)
        return Response(json.dumps(self.shop_records[handle]), content_type="application/json")

    def asked(self, call: FirecrawlCall) -> list[dict[str, Any]]:
        """What every request for `call` asked for, oldest first."""
        return [asked for asked in self.requests if which_firecrawl_call(asked) == call]

    def _answer(self, request: Request) -> Response:
        if request.headers.get("Authorization") != "Bearer fc-test":
            return Response(json.dumps({"success": False, "error": "Unauthorized"}), status=401)
        asked = request.get_json()
        self.requests.append(asked)
        call = which_firecrawl_call(asked)
        if call is not None and call in self.before_answer:
            self.before_answer[call]()
        if call == "page":
            time.sleep(self.takes_seconds)
        answers = {
            "page": self.page_reads.get(asked["url"], self.page_read),
            "marked": self.marked,
            "product": self.product,
        }
        headers: dict[str, str] = {}
        if call is None:
            status, body = 400, {"success": False, "error": f"Unknown formats {asked['formats']}"}
        elif self.first[call]:
            status, body, headers = self.first[call].pop(0)
        else:
            status, body = 200, answers[call]
        return Response(
            json.dumps(body), status=status, headers=headers, content_type="application/json"
        )


def which_firecrawl_call(asked: dict[str, Any]) -> FirecrawlCall | None:
    if "actions" in asked:
        return "marked"
    if asked["formats"] == ["product"]:
        return "product"
    if set(asked["formats"]) == {"markdown", "rawHtml"}:
        return "page"
    return None


@pytest.fixture
def firecrawl(httpserver: HTTPServer, settings: Settings) -> FakeFirecrawl:
    """Pages are read through a stand-in Firecrawl, set up with a key as a real server is."""
    settings.FIRECRAWL_API_KEY = "fc-test"
    settings.FIRECRAWL_URL = httpserver.url_for("")
    return FakeFirecrawl(httpserver)


@pytest.fixture
def shampoo_page_url(httpserver: HTTPServer, firecrawl: FakeFirecrawl) -> str:
    """The shampoo's page on the local shop, as a plain download gets it, with its photo.
    Gives the link."""
    httpserver.expect_request("/products/detox-shampoo").respond_with_data(
        firecrawl.page_read["data"]["rawHtml"], content_type="text/html; charset=utf-8"
    )
    httpserver.expect_request(SHAMPOO_PHOTO_PATH).respond_with_data(
        SHAMPOO_PHOTO, content_type="image/jpeg"
    )
    httpserver.expect_request(SHAMPOO_RECORD_PHOTO_PATH).respond_with_data(
        SHAMPOO_PHOTO, content_type="image/jpeg"
    )
    return httpserver.url_for("/products/detox-shampoo")


def _start_session(api: APIClient) -> str:
    response = api.post("/api/sessions/", {}, format="json")
    assert response.status_code == 201, response.json()
    started: str = response.json()["id"]
    return started


@pytest.fixture
def session_id(api: APIClient) -> str:
    return _start_session(api)


@pytest.fixture
def say(api: APIClient, session_id: str) -> Callable[..., None]:
    """Send the user's message through the chat, with any photos attached as (name,
    content). The producer runs before the request returns, so script its turns first."""

    def sending(text: str, *photos: tuple[str, bytes]) -> None:
        if photos:
            attached = [
                SimpleUploadedFile(name, content, content_type="image/png")
                for name, content in photos
            ]
            sent = api.post(
                f"/api/sessions/{session_id}/messages/",
                {"text": text, "photos": attached},
                format="multipart",
            )
        else:
            sent = api.post(f"/api/sessions/{session_id}/messages/", {"text": text}, format="json")
        assert sent.status_code == 201, sent.json()

    return sending


@pytest.fixture
def producer_starts_page_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a model-chosen read_page turn for tests that script that Producer tool."""
    monkeypatch.setattr(producer_page, "start_owner_link", lambda _: None)


def chat(api: APIClient, session_id: str) -> list[tuple[str, str]]:
    """The conversation as the browser shows it: who said what. A notice with no words and
    nothing carried only tells a scene's card how its step ended, and isn't shown."""
    messages = api.get(f"/api/sessions/{session_id}/messages/").json()
    return [
        (message["role"], message["text"])
        for message in messages
        if message["role"] != "notice"
        or message["text"]
        or message["attachments"]
        or message.get("tries")
    ]


def recorded(api: APIClient, session_id: str, *, kind: str | None = None) -> list[tuple[str, str]]:
    """Every warning recorded for the session's ad, as (level, text), in order, as the run
    scripts read them (spec #272): the shop owner's chat shows only the ones they can act on,
    but every fallback and failure is here."""
    warnings = api.get(f"/api/sessions/{session_id}/warnings/").json()
    return [
        (warning["level"], warning["text"])
        for warning in warnings
        if kind is None or warning["kind"] == kind
    ]


def given_to_the_producer(number: int) -> list[dict[str, Any]]:
    """What the producer's model was given on its `number`th turn (from 1), as recorded."""
    calls = ModelCall.objects.filter(purpose="produce").order_by("created_at", "id")
    conversation: list[dict[str, Any]] = calls[number - 1].handoff["conversation"]
    return conversation


def told_text(handoff: Mapping[str, Any] | TurnHandoff) -> str:
    """Every word a Producer turn was given in its conversation, recorded or as the fake model
    took it: what was said, each tool's answer, each system note and each picture's label, in
    order. With no status note (#1426), what it knows is here."""
    if isinstance(handoff, TurnHandoff):
        handoff = handoff.model_dump(mode="json")
    return "\n".join(
        text
        for item in handoff["conversation"]
        for text in (
            item.get("result") or item.get("text") or "",
            *(picture["label"] for picture in item.get("pictures") or ()),
        )
    )


def told_on(number: int) -> str:
    """`told_text` of the producer's `number`th turn (from 1), as recorded."""
    calls = ModelCall.objects.filter(purpose="produce").order_by("created_at", "id")
    return told_text(calls[number - 1].handoff)


def producer_turns() -> int:
    """How many turns the producer's model has taken, over every producer that ran."""
    return ModelCall.objects.filter(purpose="produce").count()


def results_of(tool: str) -> list[str]:
    """What each call of `tool` handed back to the producer, oldest first: what the tool
    said, without the page and its photos that follow it once a page is read (ADR 0016,
    tests/test_producer_sees_the_page.py)."""
    results = ToolCall.objects.filter(tool=tool).values_list("result", flat=True)
    return [told_by_the_tool(result) for result in results]


def told_by_the_tool(result: str) -> str:
    """What a tool said in `result`, without the page and its photos that follow it once a
    page is read (ADR 0016)."""
    return result.split(f"\n\n{PAGE_HEADING}")[0]


# The clip judge's asks of a B-roll clip, judged against its sent list, as paid_for lists them
# (#228): its first question before its checks.
SENT_LIST_JUDGED = [
    "check_clip_references",
    "check_clip_product",
    "check_clip_pass_through",
    "check_clip_turn",
]
# First clips and remakes run the same checks (#693).
FIRST_CLIP_JUDGED = SENT_LIST_JUDGED
# Historical fixtures can also carry the retired description call.
_JUDGE_ORDER = [*SENT_LIST_JUDGED, "check_clip_motion"]


def paid_for(*, including_card: bool = True) -> list[str]:
    """The purpose of every model call the tools made, oldest first: the agents' own turns,
    the producer's, aside. A clip judge's asks are made all at once, so the
    ones made together are listed as SENT_LIST_JUDGED lists them, whichever answered first.
    Exclude the Product card when asserting the order of the other steps of a page read.
    The on-screen checks, look line and product sizing run in the background. Their own
    tests count their calls."""
    calls = ModelCall.objects.exclude(
        purpose__in=(
            "produce",
            "check_on_screen",
            product_look.MEASURE_PURPOSE,
            product_look.PURPOSE,
            product_look.BOX_PURPOSE,
            listing_size.PURPOSE,
            rough_product_size.BESIDE_PURPOSE,
            rough_product_size.GUESS_PURPOSE,
        )
    ).exclude(purpose=body_measure.PURPOSE, tool_call__isnull=True)
    if not including_card:
        calls = calls.exclude(purpose=product_card.PURPOSE)
    paid = list(calls.order_by("created_at", "id").values_list("purpose", flat=True))
    listed: list[str] = []
    for judging, together in groupby(paid, key=lambda purpose: purpose.startswith("check_clip_")):
        run = list(together)
        listed += sorted(run, key=_JUDGE_ORDER.index) if judging else run
    return listed


def look_line_settled() -> None:
    """Wait for the look line, written in the background after a page read, to be ready or
    failed, so a test can count what was paid after it."""
    from jobs.models import Product

    deadline = time.monotonic() + 15
    while Product.objects.filter(product_look_status=product_look.PENDING).exists():
        assert time.monotonic() < deadline, "The look line never settled"
        time.sleep(0.02)


def before_picture_file() -> str:
    """The ad's before-picture, in the file store."""
    return Job.objects.get().produced.get(kind="before_picture").file


def handoffs(purpose: str) -> list[dict[str, Any]]:
    """What each model call for `purpose` was handed, oldest first."""
    return list(
        ModelCall.objects.filter(purpose=purpose)
        .order_by("created_at", "id")
        .values_list("handoff", flat=True)
    )


SENT_LIST_FIXTURE = Path(__file__).parent / "fixtures" / "sent_list.json"


def sent_list_in_the_store() -> SentList:
    """The sent-list fixture, with each of its pictures in the file store as big as a phone
    takes them and each piece as a file of its own."""
    sent = SentList.model_validate(json.loads(SENT_LIST_FIXTURE.read_text()))
    for each in [*sent.pictures, *sent.left_out]:
        file_store.save(each.file, picture(1600, 1200, (236, 229, 206), "JPEG"))
    for piece in sent.pieces:
        file_store.save(piece.file, b"a piece of a product video")
    return sent


def served(link: str, settings: Settings) -> bytes:
    """What the browser gets from a link: the web server hands out MEDIA_ROOT at /media/."""
    assert link.startswith("/media/"), f"{link} isn't a link the web server hands out"
    return (Path(settings.MEDIA_ROOT) / link.removeprefix("/media/")).read_bytes()


@contextmanager
def _written(data: bytes) -> Iterator[str]:
    """`data` in a file of its own folder, under a name that is the same every time, so a
    look at the same video twice is an ffmpeg run the replay knows (see ffmpeg_replay)."""
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "media.mp4"
        file.write_bytes(data)
        yield str(file)


def video(data: bytes) -> tuple[int, int, float]:
    """A video's width, height and length in seconds, as ffprobe reads it."""
    with _written(data) as file:
        probed = subprocess.run(
            [settings.FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json"]
            + [file],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    found = json.loads(probed.stdout)
    (picture,) = [stream for stream in found["streams"] if stream["codec_type"] == "video"]
    return picture["width"], picture["height"], float(found["format"]["duration"])


def a_video(width: int, height: int, *, sound: bool, seconds: float = 1) -> bytes:
    """A real video, `width` by `height` px, `seconds` long, with a tone for its sound or
    none at all."""
    with tempfile.TemporaryDirectory() as folder:
        made = Path(folder) / "made.mp4"
        tone = ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"] if sound else []
        subprocess.run(
            [settings.FFMPEG, "-loglevel", "error", "-f", "lavfi"]
            + ["-i", f"testsrc=size={width}x{height}:rate=10:duration={seconds}", *tone]
            + ["-pix_fmt", "yuv420p", str(made)],
            check=True,
        )
        return made.read_bytes()


def has_sound(data: bytes) -> bool:
    """Whether a video has a sound track, as ffprobe reads it."""
    with _written(data) as file:
        probed = subprocess.run(
            [settings.FFPROBE, "-v", "error", "-show_streams", "-of", "json", file],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    return any(stream["codec_type"] == "audio" for stream in json.loads(probed.stdout)["streams"])


def colour_at(data: bytes, seconds: float) -> str:
    """Which of the fake's clip colours a video shows `seconds` in, read from its middle."""
    with _written(data) as file:
        frame = subprocess.run(
            [settings.FFMPEG, "-v", "error", "-ss", str(seconds), "-i", file]
            + ["-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
            capture_output=True,
            timeout=60,
            check=True,
        ).stdout
    shown = PIL.Image.open(io.BytesIO(frame)).convert("RGB")
    red, green, blue = shown.getpixel((shown.width // 2, shown.height // 2))  # type: ignore[misc]
    colours = {
        "red": (255, 0, 0),
        "lime": (0, 255, 0),
        "blue": (0, 0, 255),
        "yellow": (255, 255, 0),
    }
    return min(
        colours,
        key=lambda name: sum(
            (a - b) ** 2 for a, b in zip(colours[name], (red, green, blue), strict=True)
        ),
    )


def picture_at(data: bytes, seconds: float) -> PIL.Image.Image:
    """The picture a video shows `seconds` in."""
    with _written(data) as file:
        frame = subprocess.run(
            [settings.FFMPEG, "-v", "error", "-ss", str(seconds), "-i", file]
            + ["-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
            capture_output=True,
            timeout=60,
            check=True,
        ).stdout
    return PIL.Image.open(io.BytesIO(frame)).convert("RGB")


def shows_the_end_card(data: bytes, seconds: float) -> bool:
    """Whether a finished ad shows its end card `seconds` in: a white card with nothing drawn
    where TikTok and Reels cover the frame, and the product photo, not white, in the middle
    of the photo's place above the card's text."""
    shown = picture_at(data, seconds)
    width, height = shown.size
    scale = height / assembly.FRAME_HEIGHT

    def white(x: int, y: int) -> bool:
        return all(value > 235 for value in _rgb(shown, x, y))

    covered = [
        *range(0, round(assembly.SAFE_TOP * scale), 4),
        *range(round(assembly.SAFE_BOTTOM * scale), height, 4),
    ]
    photo_place = round((assembly.SAFE_TOP + 400) * scale)
    return all(white(x, y) for x in range(0, width, 8) for y in covered) and not white(
        width // 2, photo_place
    )


def drawn_in(data: bytes, seconds: float) -> set[str]:
    """Which bands of the picture, "top" or "bottom", have something drawn over the clip
    `seconds` in: pixels that differ from the clip's own colour, read from its middle. The
    bands are the top and bottom fifths of the safe area (jobs.assembly.SAFE_TOP and
    SAFE_BOTTOM); "unsafe" when anything is drawn where TikTok and Reels cover the frame."""
    with _written(data) as file:
        frame = subprocess.run(
            [settings.FFMPEG, "-v", "error", "-ss", str(seconds), "-i", file]
            + ["-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
            capture_output=True,
            timeout=60,
            check=True,
        ).stdout
    shown = PIL.Image.open(io.BytesIO(frame)).convert("RGB")
    width, height = shown.size
    clip_colour = _rgb(shown, width // 2, height // 2)
    band = height // 5

    def differs(x: int, y: int) -> bool:
        return sum(abs(a - b) for a, b in zip(_rgb(shown, x, y), clip_colour, strict=True)) > 60

    safe_top = round(assembly.SAFE_TOP * height / assembly.FRAME_HEIGHT)
    safe_bottom = round(assembly.SAFE_BOTTOM * height / assembly.FRAME_HEIGHT)
    drawn = set()
    for name, rows in (
        ("top", range(safe_top, safe_top + band)),
        ("bottom", range(safe_bottom - band, safe_bottom)),
        ("unsafe", [*range(0, safe_top), *range(safe_bottom, height)]),
    ):
        if any(differs(x, y) for x in range(0, width, 2) for y in rows):
            drawn.add(name)
    return drawn


def _rgb(image: PIL.Image.Image, x: int, y: int) -> tuple[int, int, int]:
    pixel = image.getpixel((x, y))
    assert isinstance(pixel, tuple)
    red, green, blue = pixel
    return red, green, blue


def silences(data: bytes) -> list[tuple[float, float]]:
    """Where a video's sound is silent for more than a quarter of a second, in seconds."""
    with _written(data) as file:
        heard = subprocess.run(
            [settings.FFMPEG, "-i", file, "-af", "silencedetect=noise=-40dB:d=0.25"]
            + ["-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stderr
    starts = re.findall(r"silence_start: ([\d.]+)", heard)
    ends = re.findall(r"silence_end: ([\d.]+)", heard)
    return [(round(float(s), 1), round(float(e), 1)) for s, e in zip(starts, ends, strict=True)]


def loudness(
    data: bytes, band: Literal["voice", "music"], *, between: tuple[float, float] | None = None
) -> float:
    """How loud a video's sound is, in dB, in the fake voice's band (its 440 Hz tone) or the
    fake music's (its 110 Hz hum): over the whole video, or `between` two times in seconds.
    Silence is about -91 dB."""
    frequency, passes = {
        "voice": (FakeModel.VOICE_HERTZ, 2),
        "music": (FakeModel.MUSIC_HERTZ, 4),
    }[band]
    tone = f"bandpass=f={frequency}:width_type=h:width=60"
    heard = ",".join([tone] * passes)
    if between is not None:
        # Let the filters settle on the preceding audio before measuring a short excerpt.
        heard += f",atrim={between[0]}:{between[1]}"
    with _written(data) as file:
        measured = subprocess.run(
            [settings.FFMPEG, "-i", file, "-af", f"{heard},volumedetect", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stderr
    found = re.search(r"mean_volume: (-?[\d.]+) dB", measured)
    assert found is not None, measured
    return float(found.group(1))


def lines() -> list[str]:
    """The line of each of the ad's scenes, in order."""
    return list(Job.objects.get().scenes.values_list("line", flat=True))


def a_producer_last_beat(session_id: str, *, seconds_before_it_counts_as_dead: float) -> None:
    """As if a producer copy is working in the session, and its last beat was this long
    before it counts as dead. Less than nothing means it already does."""
    ago = settings.PRODUCER_DEAD_AFTER_SECONDS - seconds_before_it_counts_as_dead
    last_beat = timezone.now() - timedelta(seconds=ago)
    Session.objects.filter(pk=session_id).update(
        producer_running=True,
        producer_seen_at=last_beat,
        producer_beat_at=last_beat,
        producer_copy=A_PRODUCER_COPY,
    )


# The copy a_producer_last_beat marks as working.
A_PRODUCER_COPY = UUID("00000000-0000-0000-0000-0000000000a1")


@pytest.fixture
def page_read(
    fake_model: FakeModel,
    product_page_url: str,
    say: Callable[..., None],
    producer_starts_page_read: None,
) -> str:
    """A chat whose ad has its product page read, with the page's 2 photos. Gives the link."""
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": product_page_url, "target_seconds": None})]),
        turn(says="I read your mug's page."),
    )
    fake_model.respond("check_page", READABLE)
    say(f"Make an ad for {product_page_url}")
    # The look line is written in the background after the read: let it settle so a test
    # starts from a product that no longer changes on its own.
    look_line_settled()
    return product_page_url


def shots_for(seconds: int) -> list[dict[str, Any]]:
    """Two silent shots that, with the end card's default, make an idea of `seconds`."""
    end_card = END_CARD_SECONDS
    half = (seconds - end_card) / 2
    return [
        {
            "shows": "A hand picks up the mug.",
            "product_where": "In the hand lifting it.",
            "differs_from_before": "First shot.",
            "starts_from_photo": "none",
            "no_photo_because": "No picture shows this action.",
            "spoken_words": 0,
            "seconds": half,
        },
        {
            "shows": "Steam rises from the coffee.",
            "product_where": "On the counter, under the rising steam.",
            "differs_from_before": "A closer view of the mug.",
            "starts_from_photo": "none",
            "no_photo_because": "No picture shows rising steam.",
            "spoken_words": 0,
            "seconds": half,
        },
    ]


def checked_plan(**changes: Any) -> dict[str, Any]:
    """The Producer's usual test ad, written directly on the checked plan form."""
    return plan_for_scenes(PLAN, seconds=5, **changes)


def plan_for_scenes(
    fixture: dict[str, Any], *, seconds: float | None = None, **changes: Any
) -> dict[str, Any]:
    """Put existing test dialogue and shots on the checked form."""
    script = fixture["plan"]
    return {
        "scenes": [
            {
                "on_screen": "using" if scene["kind"] == "broll" else "talking",
                "starts_from": "drawn",
                "sound": "voice_over" if scene["kind"] == "broll" else "speaking",
                "seconds": seconds or h3_clip_seconds(len(scene["line"].split())),
                "shows": scene["shows"],
                "line": scene["line"],
                "saved_person_in_shot": (
                    scene["kind"] == "talking" or scene.get("person_shown") == "has face"
                ),
            }
            for scene in script["scenes"]
        ],
        "person": {"looks": script["person_looks"], "gender": script["person_gender"]},
        "voice": script["person_voice"],
        "music_mood": "Warm acoustic guitar",
        "product_colour": "green",
        "product_photos": [],
        **changes,
    }


@pytest.fixture
def the_plan(request: pytest.FixtureRequest) -> dict[str, Any]:
    """The Producer's plan, using the supplied scenes when a test selects them."""
    plan: dict[str, Any] = getattr(request, "param", checked_plan())
    return plan


@pytest.fixture
def planned(
    fake_model: FakeModel, page_read: str, the_plan: dict[str, Any], say: Callable[..., None]
) -> None:
    """A chat whose Producer saved the plan form."""
    from .test_write_plan import free_plan_from

    fake_model.respond(
        "produce",
        turn(calls=[("write_plan", free_plan_from(the_plan))]),
        turn(says="Here's the plan."),
    )
    say("Plan it")


def openai_reply(content: dict[str, Any], status: str = "completed") -> dict[str, Any]:
    """A Responses API reply as OpenAI sends it, billed for 1,200 tokens in and 300 out."""
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1_789_000_000,
        "model": "gpt-5-mini",
        "status": status,
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": status,
                "content": [content],
            }
        ],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 1_200,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 300,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 1_500,
        },
    }


def openai_answer(answer: dict[str, Any]) -> dict[str, Any]:
    """A reply whose text is `answer` as JSON, the way structured output comes back."""
    return openai_reply({"type": "output_text", "text": json.dumps(answer), "annotations": []})


def openai_turn(
    says: str = "",
    *calls: tuple[str, str, dict[str, Any]],
    reasoning: Sequence[str] = (),
    reasoning_id: str = "rs_1",
    encrypted_content: str | None = None,
) -> dict[str, Any]:
    """An agent's turn as OpenAI sends it: the summary of its reasoning, in parts, when it
    gives one, then what it says, then each tool it calls, given as (call id, tool,
    arguments)."""
    reply = openai_reply({"type": "output_text", "text": says, "annotations": []})
    if not says:
        reply["output"] = []
    if reasoning or encrypted_content is not None:
        summary = [{"type": "summary_text", "text": part} for part in reasoning]
        item: dict[str, Any] = {"type": "reasoning", "id": reasoning_id, "summary": summary}
        if encrypted_content is not None:
            item["encrypted_content"] = encrypted_content
        reply["output"].insert(0, item)
    reply["output"] += [
        {
            "type": "function_call",
            "id": f"fc_{call_id}",
            "call_id": call_id,
            "name": tool,
            "arguments": json.dumps(arguments),
            "status": "completed",
        }
        for call_id, tool, arguments in calls
    ]
    return reply


def openai_turn_response(reply: dict[str, Any]) -> Callable[[Request], Response]:
    """Serve a scripted response in the format its caller requested."""

    def respond(request: Request) -> Response:
        if request.get_json().get("stream"):
            status = reply["status"]
            event = f"response.{status}"
            data = json.dumps({"type": event, "response": reply, "sequence_number": 0})
            return Response(f"event: {event}\ndata: {data}\n\n", mimetype="text/event-stream")
        return Response(json.dumps(reply), mimetype="application/json")

    return respond


@pytest.fixture
def openai_server(
    httpserver: HTTPServer, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., None]]:
    """Our real OpenAI code, talking to a stand-in OpenAI server on this machine.
    Call it with the replies the server should send, one per request, in order."""
    settings.OPENAI_API_KEY = "sk-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")
    # Exercise the OpenAI wire protocol and its billing with an OpenAI Producer model.
    settings.PRODUCER_MODEL = "gpt-6.2-sol"

    def reply_with(*replies: dict[str, Any]) -> None:
        for reply in replies:
            httpserver.expect_oneshot_request("/v1/responses", method="POST").respond_with_handler(
                openai_turn_response(reply)
            )

    with use_model(OpenAIText()), _product_card_workers(monkeypatch):
        yield reply_with


class OpenAIText(FakeModel):
    """Text calls and agents' turns go to our real OpenAI code; the portrait and voice are
    faked, so a test of what the models are sent needs no stand-in picture or voice service."""

    name = "openai"

    def __init__(self) -> None:
        super().__init__()
        self._openai = OpenAIProvider()
        self.answer_unscripted(product_card.PURPOSE, product_card_from_the_fixture)
        self.answer_unscripted(product_look.MEASURE_PURPOSE, lambda _: MEASURED_FIRST_PHOTO)
        self.answer_unscripted(product_look.PURPOSE, lambda _: LOOK_WRITTEN)
        self.answer_unscripted(product_look.BOX_PURPOSE, drawn_product_found)
        self.answer_unscripted(listing_size.PURPOSE, lambda _: {"measurements": []})
        self.answer_unscripted(body_measure.PURPOSE, lambda _: NO_PERSON_MEASURED)
        self.answer_unscripted(rough_product_size.BESIDE_PURPOSE, lambda _: NO_BESIDE_MEASURED)
        self.answer_unscripted(rough_product_size.GUESS_PURPOSE, lambda _: {"longest_side_mm": 100})

    def complete[Out: BaseModel](
        self, request: ModelRequest[Out], *, on_openai: bool = False
    ) -> ModelReply[Out]:
        # The background page work (the Product card and the look line) stays faked, so the
        # stand-in server's replies go to the calls a test scripts, in order.
        if request.purpose in (
            product_card.PURPOSE,
            product_look.MEASURE_PURPOSE,
            product_look.PURPOSE,
            product_look.BOX_PURPOSE,
            listing_size.PURPOSE,
            body_measure.PURPOSE,
            rough_product_size.BESIDE_PURPOSE,
            rough_product_size.GUESS_PURPOSE,
        ):
            return super().complete(request, on_openai=on_openai)
        return self._openai.complete(request, on_openai=on_openai)

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        return self._openai.take_turn(request, on_openai=on_openai)


class FakeDns:
    """What host names look up to when a job checks where a link points. Only that check
    sees these; the fetch itself still goes to the real host. A name not in `records`
    doesn't exist, and a record can be an error to raise instead of an address."""

    def __init__(self) -> None:
        self.records: dict[str, str | socket.gaierror] = {}
        self.lookups: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(socket, name)

    def getaddrinfo(self, host: str, port: int, **_: Any) -> list[Any]:
        self.lookups.append(host)
        record = self.records.get(host)
        if record is None:
            raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known")
        if isinstance(record, socket.gaierror):
            raise record
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (record, port))]


# example.com's address: anywhere on the public internet.
PUBLIC_ADDRESS = "93.184.215.14"


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> FakeDns:
    """Name lookups as a real job sees them, with private addresses refused. The test shop
    runs on this machine, so a test that needs it to pass the check points it at
    PUBLIC_ADDRESS."""
    settings.FETCH_PRIVATE_ADDRESSES = False
    fake = FakeDns()
    monkeypatch.setattr("jobs.page.socket", fake)
    return fake


# --- Scene steps ------------------------------------------------------------------------------


class HeldSteps:
    """Scene steps started in the background, held until the test runs them."""

    def __init__(self) -> None:
        self.held: list[int] = []

    def run_held(self) -> None:
        """Run every step held so far, oldest first, as a worker would."""
        while self.held:
            self.run_next()

    def run_next(self) -> None:
        """Run the oldest step held."""
        tasks.run_scene_step(self.held.pop(0))


class WorkerStopped(BaseException):
    """The worker running a step stopped mid-way, as when its machine is shut down."""


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch) -> Iterator[HeldSteps]:
    held = HeldSteps()
    monkeypatch.setattr(tasks.run_scene_step, "delay", held.held.append)
    yield held


@pytest.fixture
def checked(fake_model: FakeModel, planned: None, say: Callable[..., None]) -> None:
    """A chat whose ad is planned, has its person, and whose three lines passed the fact
    check."""
    fake_model.respond(
        "produce",
        turn(calls=[("create_person", {})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(says="The script is checked."),
    )
    say("Make the person and check the script")


# --- The scripted producer (spec #247 Testing Decisions) --------------------------------------

# One step of a producer's script: a tool call (tool, arguments) is a turn making that one
# call; a list of them is one turn making them all; a string is what it says to the shop
# owner, a turn that calls nothing and so ends its work; a Turn, or a callable making one when
# the turn is taken (to read what an earlier call handed back), is taken as it is, and may end
# the script; so is an error the producer's model raises instead of taking the turn, as a test
# of a stop on purpose (with expect_stop) ends a script.
type ScriptStep = (
    str
    | tuple[str, dict[str, Any]]
    | list[tuple[str, dict[str, Any]]]
    | Turn
    | Callable[[], Turn]
    | BaseException
)

# What the scripted producer says when its script doesn't end with words of its own.
SCRIPTED_REPLY = "On it."
REVIEW_FIRST_AD = ("see", {"what": "finished_ad", "ad": 1, "scene": None, "number": None})


def scripted_turns(
    *script: ScriptStep, reply: str = SCRIPTED_REPLY
) -> list[Turn | Callable[[], Turn] | BaseException]:
    """The producer's turns for `script`, ending with `reply` when the script ends on a tool
    call or a list of them."""
    turns: list[Turn | Callable[[], Turn] | BaseException] = []
    for step in script:
        if isinstance(step, str):
            turns.append(turn(says=step))
        elif isinstance(step, tuple):
            turns.append(turn(calls=[step]))
        elif isinstance(step, list):
            turns.append(turn(calls=step))
        else:
            turns.append(step)
    if not script or isinstance(script[-1], tuple | list):
        turns.append(turn(says=reply))
    return turns


class ScriptedProducer:
    """The producer, faked and scripted per test: it makes exactly the tool calls a test
    gives it, so the test proves the tools, the notes and what the shop owner sees, not the
    agent's judgment. The producer's turns scripted for a message or a wake must all be taken
    by it, and it must not have had to stop, unless the test said it expects that
    (expect_stop), or the test fails there; every other model's script must be used up by the
    test's end."""

    def __init__(
        self,
        fake_model: FakeModel,
        say: Callable[..., None],
        steps: HeldSteps,
        api: APIClient,
        session_id: str,
    ) -> None:
        self.fake_model = fake_model
        self._say = say
        self.steps = steps
        self._api = api
        self.session_id = session_id
        self._stop_expected = False

    def told(
        self, message: str, *script: ScriptStep, photos: Sequence[tuple[str, bytes]] = ()
    ) -> None:
        """The shop owner sends `message` (with `photos`, each (name, content)), and the
        producer takes `script` before it stops, its scene steps held for the worker."""
        stops = self._stops()
        self.fake_model.respond("produce", *scripted_turns(*script))
        self._say(message, *photos)
        self._all_used(stops)

    def woken(self, *script: ScriptStep) -> None:
        """The worker runs the oldest step held, and the producer, woken by it ending, takes
        `script`: it is woken when a step fails, or when the last step running finishes."""
        assert self.steps.held, "No scene step is waiting for the worker"
        stops = self._stops()
        self.fake_model.respond("produce", *scripted_turns(*script))
        self.steps.run_next()
        self._all_used(stops)

    def steps_run(self, reply: str = "Done.") -> None:
        """The worker runs every step held, oldest first; once the last finishes, the
        producer, woken, says `reply` and starts nothing."""
        assert self.steps.held, "No scene step is waiting for the worker"
        stops = self._stops()
        self.fake_model.respond("produce", turn(says=reply))
        self.steps.run_held()
        self._all_used(stops)

    def finished_meanwhile(self) -> None:
        """The worker runs the oldest step held, which finishes while another still runs, so
        the producer isn't woken (round 7, item 13)."""
        assert len(self.steps.held) > 1, "The step held would be the last one running"
        stops = self._stops()
        self.steps.run_next()
        self._all_used(stops)

    def said(self) -> list[str]:
        """What the producer said in the chat, oldest first."""
        return [text for role, text in chat(self._api, self.session_id) if role == "agent"]

    def expect_stop(self) -> None:
        """The next told or woken is to end with the producer having had to stop, as a test of
        a stop on purpose wants: it fails if the producer didn't stop."""
        self._stop_expected = True

    def scripts_left(self) -> dict[str, int]:
        """Every purpose with scripted outcomes left unused, and how many."""
        return self.fake_model.scripts_left()

    def _stops(self) -> list[str]:
        session = Session.objects.get(pk=self.session_id)
        return [
            warning["text"]
            for warning in notices.warnings_for(session)
            if warning.get("kind") == notices.PRODUCER_GAVE_UP.name
        ]

    def _all_used(self, stops_before: list[str]) -> None:
        left = self.fake_model.left("produce")
        assert left == 0, f"{left} of the producer's scripted turns were never taken"
        stopped = self._stops()[len(stops_before) :]
        if self._stop_expected:
            self._stop_expected = False
            assert stopped, "The producer was expected to stop, and didn't"
        else:
            assert stopped == [], stopped


@pytest.fixture
def producer(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    session_id: str,
) -> Iterator[ScriptedProducer]:
    """The producer, scripted by the test (see ScriptedProducer). Its scene steps are held
    until the test runs them. At the test's end, every model's script must be used up: a
    script left over claims a path that never ran."""
    scripted = ScriptedProducer(fake_model, say, steps, api, session_id)
    yield scripted
    assert scripted.scripts_left() == {}, "Scripted but never used"


def without_passive_notes[T](conversation: Sequence[T]) -> list[T]:
    """`conversation` without the passive notes that join a turn but never start one: the
    changing facts told once (#1423) and the page's evidence notes. For tests that pin the
    rest of what a turn was given."""
    return [
        each
        for each in conversation
        if not (
            each.get("passive")
            if isinstance(each, dict)
            else isinstance(each, StepFinished) and each.passive
        )
    ]


def without_fact_notes[T](conversation: Sequence[T]) -> list[T]:
    """`conversation` without the notes of changing facts told once (#1423), for tests that
    pin the rest of what a turn was given."""
    from agents.loop import SYSTEM_NOTE
    from agents.models import SystemNote

    notes = SystemNote.objects.filter(kind=SystemNote.Kind.CHANGING_FACT)
    ids = {f"note:{pk}" for pk in notes.values_list("pk", flat=True)}
    texts = {f"{SYSTEM_NOTE} {text}" for text in notes.values_list("text", flat=True)}
    return [
        each
        for each in conversation
        if not (
            each.get("kind") == "step_finished" and each.get("text") in texts
            if isinstance(each, dict)
            else isinstance(each, StepFinished) and each.source_id in ids
        )
    ]


def not_plain(*numbers: int) -> None:
    """Label library photos `numbers` (all when none) as not the product alone on a plain
    background, so use_shop_photo crops or extends them rather than putting their product in a
    new place (#1510). The page fixtures' one-colour photos are labelled plain."""
    items = LibraryItem.objects.all()
    if numbers:
        items = items.filter(number__in=numbers)
    items.update(alone="no")
