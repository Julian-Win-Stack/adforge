"""Requirement 22 for the one-shot calls that show pictures to a model, driven through the
chat: when the safety filter refuses a call over one picture, the call is made again without
it, the run carries on, and the chat says in red which picture was left out and why."""

import re
from collections.abc import Callable
from typing import Any

import pytest
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from gateway.models import ModelCall
from gateway.types import BlockedBySafetyFilter, ModelRequest

from .conftest import (  # noqa: F401 (FakeFirecrawl for the fixtures)
    PLAN,
    READABLE,
    FakeFirecrawl,
    HeldSteps,
    chat,
    handoffs,
    photo,
    recorded,
    results_of,
)
from .test_producer_page import notices
from .test_product_videos import picks_videos, player, tiny_mp4  # noqa: F401 (fixtures)

pytestmark = [pytest.mark.django_db(transaction=True)]

FIVE_PHOTOS_PAGE = """<!doctype html>
<html>
<head>
  <title>Stoneware Mug</title>
  <script type="application/ld+json">
    {{"@context": "https://schema.org", "@type": "Product", "name": "Stoneware Mug",
      "image": [{images}],
      "offers": {{"@type": "Offer", "price": "24.00", "priceCurrency": "USD"}}}}
  </script>
</head>
<body>
  <h1>Stoneware Mug</h1>
  <p>Hand-thrown, holds 350 ml, dishwasher safe.</p>
</body>
</html>
"""


@pytest.fixture
def five_photos_page(httpserver: HTTPServer) -> str:
    """A product page with five photos of its product."""
    paths = [f"/cdn/mug-{number}.png" for number in range(1, 6)]
    for number, path in enumerate(paths, 1):
        httpserver.expect_request(path).respond_with_data(
            photo(number, 300, 400), content_type="image/png"
        )
    images = ", ".join(f'"{path}"' for path in paths)
    httpserver.expect_request("/products/mug").respond_with_data(
        FIVE_PHOTOS_PAGE.format(images=images), content_type="text/html; charset=utf-8"
    )
    return httpserver.url_for("/products/mug")


# The five photos' library on the planner's sheets: four on the first, one on the second.
FIRST_SHEET = "Library pictures 1 to 4 (each numbered and labelled under it)"
SECOND_SHEET = "Library picture 5 (numbered and labelled under it)"


def refused_over(label: str, answer: dict[str, Any]) -> Callable[[ModelRequest[Any]], Any]:
    """A model whose safety filter refuses any call showing the picture labelled `label`."""

    def answering(request: ModelRequest[Any]) -> dict[str, Any]:
        if label in [image.label for image in request.images]:
            raise BlockedBySafetyFilter("content_policy_violation")
        return answer

    return answering


def picture(number: int) -> str:
    """The label of the sheet holding library picture `number` alone."""
    return f"Library picture {number} (numbered and labelled under it)"


def refused_over_picture(
    number: int, answer: Callable[[ModelRequest[Any]], Any] | dict[str, Any]
) -> Callable[[ModelRequest[Any]], Any]:
    """A model whose safety filter refuses any call showing library picture `number`, on
    whichever sheet it is."""

    def answering(request: ModelRequest[Any]) -> Any:
        for image in request.images:
            found = re.match(r"Library pictures? (\d+)(?: to (\d+))?", image.label)
            assert found is not None
            first = int(found[1])
            if first <= number <= int(found[2] or first):
                raise BlockedBySafetyFilter("content_policy_violation")
        return answer(request) if callable(answer) else answer

    return answering


def labels_shown(purpose: str) -> list[list[str]]:
    """The labels of the pictures each call for `purpose` was shown, oldest first."""
    calls = ModelCall.objects.filter(purpose=purpose).order_by("created_at", "id")
    return [[image["label"] for image in call.images] for call in calls]


def refusals(api: APIClient, session_id: str) -> list[tuple[str, str]]:
    """Every warning recorded about the safety filter: its level and what it says. They are
    the developer's, so none is in the shop owner's chat (spec #272)."""
    said = [(level, text) for level, text in recorded(api, session_id) if "safety filter" in text]
    assert not [notice for notice in notices(api, session_id) if notice in said]
    return said
