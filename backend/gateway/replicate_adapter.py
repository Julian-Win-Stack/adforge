"""Redraws a customer's head through Replicate's HTTP API (spec #1806 Pieces 11 and 15;
prototype)."""

import base64
import time
from decimal import Decimal
from typing import Any

import httpx
from django.conf import settings

from adforge.retry import OutsideServiceDown, retry_after

from .money import refuse_if_out_of_money
from .types import FaceSwapFailed

# How long to wait for a prediction Replicate has not finished in its first answer.
WAIT_SECONDS = 180.0
LOOK_SECONDS = 3.0
# A "429 too many requests" is waited out and asked again this many times: Replicate's
# retry-after when it sends one, else a growing pause (round 2: 5 swaps asked at once, 12 of
# 15 tries of one shop failed with 429 and were never asked again).
BUSY_TRIES = 6
BUSY_PAUSE_SECONDS = 10.0
# The tool's look, from the by-hand test Julian graded "all's good" (Dec 17 2026).
STYLE = "Realistic"
MAGIC_PROMPT = "Off"


class ReplicateProvider:
    name = "replicate"

    def __init__(self) -> None:
        # The gateway records the call; busy answers are waited out here.
        self._client = httpx.Client(
            base_url=settings.REPLICATE_BASE_URL,
            headers={"Authorization": f"Bearer {settings.REPLICATE_API_TOKEN}"},
            timeout=settings.REPLICATE_TIMEOUT_SECONDS,
        )

    def swap_face(
        self, *, model: str, face: bytes, picture: bytes, mask: bytes, prompt: str
    ) -> bytes:
        body = {
            "input": {
                "prompt": prompt,
                "character_reference_image": _uri(face),
                "image": _uri(picture),
                "mask": _uri(mask),
                "style_type": STYLE,
                "magic_prompt_option": MAGIC_PROMPT,
            }
        }
        made = self._asked(f"/models/{model}/predictions", body)
        deadline = time.monotonic() + WAIT_SECONDS
        while made.get("status") not in ("succeeded", "failed", "canceled"):
            if time.monotonic() > deadline:
                raise FaceSwapFailed("Replicate took too long to redraw the head")
            time.sleep(LOOK_SECONDS)
            made = self._answer(self._client.get(f"/predictions/{made['id']}"))
        if made["status"] != "succeeded":
            raise FaceSwapFailed(f"Replicate's head redraw {made['status']}: {made.get('error')}")
        output = made["output"]
        url = output if isinstance(output, str) else output[0]
        # A picture has been billed: one that can't be fetched is still paid for.
        try:
            return _download(str(url))
        except (OutsideServiceDown, httpx.HTTPStatusError) as error:
            raise FaceSwapFailed(
                f"Replicate redrew the head, but the picture could not be fetched: {error}",
                billable_units=Decimal(1),
            ) from error

    def _asked(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """The prediction asked for, a busy answer waited out and asked again."""
        for attempt in range(BUSY_TRIES):
            try:
                response = self._client.post(path, json=body, headers={"Prefer": "wait=60"})
            except httpx.TransportError as error:
                raise OutsideServiceDown(f"Replicate could not be reached: {error}") from error
            if response.status_code != 429:
                return self._answer(response)
            waited = retry_after(response.headers) or BUSY_PAUSE_SECONDS * (attempt + 1)
            time.sleep(waited)
        raise FaceSwapFailed(f"Replicate stayed busy (429) after {BUSY_TRIES} tries")

    def _answer(self, response: httpx.Response) -> dict[str, Any]:
        refuse_if_out_of_money(response, "Replicate")
        if response.status_code >= 500:
            raise OutsideServiceDown(
                f"Replicate answered {response.status_code}",
                retry_after=retry_after(response.headers),
            )
        if response.status_code >= 400:
            raise FaceSwapFailed(
                f"Replicate refused the head redraw ({response.status_code}): {response.text[:300]}"
            )
        reply: dict[str, Any] = response.json()
        return reply


def _uri(picture: bytes) -> str:
    mime = "image/png" if picture.startswith(b"\x89PNG") else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(picture).decode()


def _download(url: str) -> bytes:
    # Somewhere other than Replicate's API, so it isn't sent the token.
    try:
        response = httpx.get(url, timeout=WAIT_SECONDS, follow_redirects=True)
    except httpx.TransportError as error:
        raise OutsideServiceDown(f"Replicate's picture could not be fetched: {error}") from error
    if response.status_code == 429 or response.status_code >= 500:
        raise OutsideServiceDown(
            f"Replicate's picture link answered {response.status_code}",
            retry_after=retry_after(response.headers),
        )
    response.raise_for_status()
    return response.content
