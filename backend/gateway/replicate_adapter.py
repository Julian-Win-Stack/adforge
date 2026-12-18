"""Masked character edits through Replicate's model prediction API."""

import base64
import time
from decimal import Decimal
from typing import Any

import httpx
from django.conf import settings

from adforge.retry import OutsideServiceDown, retry_after

from .money import refuse_if_out_of_money
from .types import FaceSwapFailed, NotSetUp

WAIT_SECONDS = 180.0
POLL_SECONDS = 3.0
BUSY_TRIES = 6
BUSY_PAUSE_SECONDS = 10.0
FINAL_STATUSES = ("succeeded", "failed", "canceled")


class ReplicateProvider:
    name = "replicate"

    def __init__(self, client: httpx.Client | None = None) -> None:
        if client is None:
            if not settings.REPLICATE_API_TOKEN:
                raise NotSetUp("Replicate has no API token")
            client = httpx.Client(
                base_url=settings.REPLICATE_BASE_URL,
                headers={"Authorization": f"Bearer {settings.REPLICATE_API_TOKEN}"},
                timeout=settings.REPLICATE_TIMEOUT_SECONDS,
            )
        self._client = client

    def swap_face(
        self, *, model: str, face: bytes, picture: bytes, mask: bytes, prompt: str
    ) -> bytes:
        made = self._request(
            "POST",
            f"/models/{model}/predictions",
            json={
                "input": {
                    "prompt": prompt,
                    "character_reference_image": _image_uri(face),
                    "image": _image_uri(picture),
                    "mask": _image_uri(mask),
                    "style_type": "Realistic",
                    "magic_prompt_option": "Off",
                }
            },
            headers={"Prefer": "wait=60"},
        )
        deadline = time.monotonic() + WAIT_SECONDS
        while made.get("status") not in FINAL_STATUSES:
            prediction = made.get("id")
            if not isinstance(prediction, str) or not prediction:
                raise FaceSwapFailed("Replicate returned no prediction to check")
            if time.monotonic() + POLL_SECONDS > deadline:
                raise FaceSwapFailed("Replicate took too long to redraw the head")
            time.sleep(POLL_SECONDS)
            made = self._request("GET", f"/predictions/{prediction}", deadline=deadline)
        if made["status"] != "succeeded":
            raise FaceSwapFailed(f"Replicate's head redraw {made['status']}: {made.get('error')}")
        output = made.get("output")
        if isinstance(output, list) and output:
            output = output[0]
        if not isinstance(output, str) or not output:
            raise FaceSwapFailed(
                "Replicate redrew the head without a picture", billable_units=Decimal(1)
            )
        try:
            return _download(output)
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            raise FaceSwapFailed(
                f"Replicate redrew the head, but the picture could not be fetched: {error}",
                billable_units=Decimal(1),
            ) from error

    def _request(
        self, verb: str, path: str, *, deadline: float | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        for attempt in range(BUSY_TRIES):
            try:
                response = self._client.request(verb, path, **kwargs)
            except httpx.TransportError as error:
                raise OutsideServiceDown(f"Replicate could not be reached: {error}") from error
            if response.status_code != 429:
                return _answer(response)
            delay = retry_after(response.headers)
            if delay is None:
                delay = BUSY_PAUSE_SECONDS * (attempt + 1)
            if attempt == BUSY_TRIES - 1 or (
                deadline is not None and time.monotonic() + delay > deadline
            ):
                break
            time.sleep(delay)
        raise FaceSwapFailed("Replicate stayed busy (429) while redrawing the head")


def _answer(response: httpx.Response) -> dict[str, Any]:
    refuse_if_out_of_money(response, "Replicate")
    if response.status_code >= 500:
        raise OutsideServiceDown(
            f"Replicate answered {response.status_code}", retry_after=retry_after(response.headers)
        )
    if response.status_code >= 400:
        raise FaceSwapFailed(f"Replicate refused the head redraw ({response.status_code})")
    try:
        reply = response.json()
    except ValueError as error:
        raise FaceSwapFailed("Replicate's prediction was unreadable") from error
    if not isinstance(reply, dict):
        raise FaceSwapFailed("Replicate's prediction was unreadable")
    return reply


def _image_uri(picture: bytes) -> str:
    if picture.startswith(b"\x89PNG"):
        kind = "png"
    elif picture[:4] == b"RIFF" and picture[8:12] == b"WEBP":
        kind = "webp"
    else:
        kind = "jpeg"
    return f"data:image/{kind};base64," + base64.b64encode(picture).decode("ascii")


def _download(url: str) -> bytes:
    # Output links may use another host. Only the API client carries the token.
    response = httpx.get(url, timeout=WAIT_SECONDS, follow_redirects=True)
    response.raise_for_status()
    return response.content
