"""Swaps faces through Replicate's HTTP API (spec #1806 Piece 11; prototype)."""

import base64
import time
from decimal import Decimal
from functools import cache
from typing import Any

import httpx
from django.conf import settings

from adforge.retry import OutsideServiceDown, retry_after

from .money import refuse_if_out_of_money
from .types import FaceSwapFailed

# How long to wait for a prediction Replicate has not finished in its first answer.
WAIT_SECONDS = 120.0
LOOK_SECONDS = 2.0


class ReplicateProvider:
    name = "replicate"

    def __init__(self) -> None:
        # The gateway does the retrying, so each attempt gets its own record.
        self._client = httpx.Client(
            base_url=settings.REPLICATE_BASE_URL,
            headers={"Authorization": f"Bearer {settings.REPLICATE_API_TOKEN}"},
            timeout=settings.REPLICATE_TIMEOUT_SECONDS,
        )

    def swap_face(self, *, model: str, face: bytes, picture: bytes) -> bytes:
        body = {
            "version": self._version(model),
            "input": {"swap_image": _uri(face), "input_image": _uri(picture)},
        }
        made = self._answer(self._client.post, "/predictions", json=body, wait=True)
        deadline = time.monotonic() + WAIT_SECONDS
        while made.get("status") not in ("succeeded", "failed", "canceled"):
            if time.monotonic() > deadline:
                raise OutsideServiceDown("Replicate took too long to swap the face")
            time.sleep(LOOK_SECONDS)
            made = self._answer(self._client.get, f"/predictions/{made['id']}")
        if made["status"] != "succeeded":
            raise FaceSwapFailed(f"Replicate's face swap {made['status']}: {made.get('error')}")
        output = made["output"]
        url = output if isinstance(output, str) else output[0]
        # A swap has been billed: one that can't be fetched is still paid for.
        try:
            return _download(str(url))
        except (OutsideServiceDown, httpx.HTTPStatusError) as error:
            raise FaceSwapFailed(
                f"Replicate swapped the face, but the picture could not be fetched: {error}",
                billable_units=Decimal(1),
            ) from error

    def _version(self, model: str) -> str:
        return _latest_version(self, model)

    def _answer(self, send: Any, path: str, *, wait: bool = False, **sent: Any) -> dict[str, Any]:
        try:
            response = send(path, headers={"Prefer": "wait=60"} if wait else {}, **sent)
        except httpx.TransportError as error:
            raise OutsideServiceDown(f"Replicate could not be reached: {error}") from error
        refuse_if_out_of_money(response, "Replicate")
        if response.status_code == 429 or response.status_code >= 500:
            raise OutsideServiceDown(
                f"Replicate answered {response.status_code}",
                retry_after=retry_after(response.headers),
            )
        response.raise_for_status()
        reply: dict[str, Any] = response.json()
        return reply


@cache
def _latest_version(provider: ReplicateProvider, model: str) -> str:
    found = provider._answer(provider._client.get, f"/models/{model}")
    return str(found["latest_version"]["id"])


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
