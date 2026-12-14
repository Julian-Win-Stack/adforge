"""Makes background music, relights pictures, enlarges them, finds things in them and cuts
things out of them, through fal's HTTP API."""

import base64
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from django.conf import settings

from adforge.retry import OutsideServiceDown, retry_after, with_retries

from .money import refuse_if_out_of_money
from .types import (
    MusicDownloadFailed,
    MusicRefused,
    RelightFailed,
    SeeFailed,
    SegmentFailed,
    UpscaleFailed,
)


class FalProvider:
    name = "fal"

    def __init__(self) -> None:
        # The gateway does the retrying, so each attempt gets its own record.
        self._client = httpx.Client(
            base_url=settings.FAL_BASE_URL,
            headers={"Authorization": f"Key {settings.FAL_KEY}"},
            timeout=settings.FAL_TIMEOUT_SECONDS,
        )

    def compose(self, *, model: str, prompt: str, seconds: int) -> bytes:
        # fal.run answers once the music is made, with a link to it.
        made = self._post(f"/{model}", {"prompt": prompt})
        audio = made["audio"]
        url = audio if isinstance(audio, str) else audio["url"]
        # A track has been billed. Retry fetching this track independently of making it.
        try:
            return with_retries(lambda: _download(url))
        except (OutsideServiceDown, httpx.HTTPStatusError) as error:
            raise MusicDownloadFailed(
                "fal made the music, but the file could not be fetched",
                billable_units=Decimal(1),
            ) from error

    def relight(self, *, model: str, prompt: str, picture: bytes) -> bytes:
        # fal.run answers once the picture is made, with a link to it.
        uri = "data:image/png;base64," + base64.b64encode(picture).decode()
        made = self._post(
            f"/{model}",
            {"prompt": prompt, "image_urls": [uri], "num_images": 1},
            refused=RelightFailed,
        )
        # A picture has been billed: one that can't be fetched is still paid for.
        try:
            return _download(str(made["images"][0]["url"]), what="picture", timeout=FETCH_SECONDS)
        except (OutsideServiceDown, httpx.HTTPStatusError) as error:
            raise RelightFailed(
                f"fal relit the picture, but it could not be fetched: {error}",
                billable_units=Decimal(1),
            ) from error

    def upscale(self, *, model: str, picture: bytes, timeout: float) -> bytes:
        # fal.run answers once the picture is made, with a link to it. The model takes a PNG.
        uri = "data:image/png;base64," + base64.b64encode(picture).decode()
        made = self._post(f"/{model}", {"image_url": uri}, refused=UpscaleFailed, timeout=timeout)
        # A picture has been billed: one that can't be fetched is still paid for.
        try:
            return _download(str(made["image"]["url"]), what="picture", timeout=FETCH_SECONDS)
        except (OutsideServiceDown, httpx.HTTPStatusError, KeyError, TypeError) as error:
            raise UpscaleFailed(
                f"fal enlarged the picture, but it could not be fetched: {error}",
                billable_units=Decimal(1),
            ) from error

    def segment_by_box(
        self, *, model: str, picture: bytes, box: tuple[int, int, int, int], timeout: float
    ) -> list[bytes]:
        # fal.run answers once the masks are made, with a link to each.
        x_min, y_min, x_max, y_max = box
        made = self._post(
            f"/{model}",
            {
                "image_url": "data:image/jpeg;base64," + base64.b64encode(picture).decode(),
                "box_prompts": [{"x_min": x_min, "y_min": y_min, "x_max": x_max, "y_max": y_max}],
                "return_multiple_masks": False,
                "apply_mask": False,
            },
            refused=SegmentFailed,
            timeout=timeout,
        )
        # The request has been billed: masks that can't be fetched are still paid for, and an
        # answer with no mask is no cut (the thing would be lost from its photo's split).
        try:
            masks = [
                _download(str(mask["url"]), what="mask", timeout=FETCH_SECONDS)
                for mask in made["masks"]
            ]
            if not masks:
                raise KeyError("no mask in the answer")
            return masks
        except (OutsideServiceDown, httpx.HTTPStatusError, KeyError, TypeError) as error:
            raise SegmentFailed(
                f"fal cut the thing out, but its mask could not be fetched: {error}",
                billable_units=Decimal(1),
            ) from error

    def see(self, *, model: str, picture: bytes, prompt: str, timeout: float) -> list[bytes]:
        # fal.run answers once the masks are made, with a link to each (SAM 3 by words).
        uri = "data:image/jpeg;base64," + base64.b64encode(picture).decode()
        made = self._post(
            f"/{model}",
            {
                "image_url": uri,
                "prompt": prompt,
                "return_multiple_masks": True,
                "max_masks": MOST_MASKS,
                "apply_mask": False,
            },
            refused=SeeFailed,
            timeout=timeout,
        )
        # The look has been billed: a mask that can't be fetched is still paid for.
        try:
            return [
                _download(str(mask["url"]), what="mask", timeout=FETCH_SECONDS)
                for mask in made.get("masks") or []
            ]
        except (OutsideServiceDown, httpx.HTTPStatusError, KeyError, TypeError) as error:
            raise SeeFailed(
                f"fal found the masks, but one could not be fetched: {error}",
                billable_units=Decimal(1),
            ) from error

    def _post(
        self,
        path: str,
        body: dict[str, Any],
        *,
        refused: type[MusicRefused]
        | type[RelightFailed]
        | type[UpscaleFailed]
        | type[SeeFailed]
        | type[SegmentFailed] = MusicRefused,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        try:
            if timeout is None:
                response = self._client.post(path, json=body)
            else:
                response = self._client.post(path, json=body, timeout=timeout)
        except httpx.TransportError as error:
            raise OutsideServiceDown(f"fal could not be reached: {error}") from error
        refuse_if_out_of_money(response, "fal")
        if response.status_code == 429 or response.status_code >= 500:
            raise OutsideServiceDown(
                f"fal answered {response.status_code}", retry_after=retry_after(response.headers)
            )
        if response.status_code == 422 and _content_policy_refusal(response):
            raise refused(
                f"fal rejected the {_ASKED[refused]} request under its content policy",
                billable_units=_billable_units(response),
            )
        response.raise_for_status()
        reply: dict[str, Any] = response.json()
        return reply


# What each kind of request is called in a refusal's words.
_ASKED: dict[type[Exception], str] = {
    MusicRefused: "music",
    RelightFailed: "relight",
    UpscaleFailed: "upscale",
    SeeFailed: "find-in-picture",
    SegmentFailed: "cut-out",
}

# How many masks one look asks for at most (spec #1688 part 8.1).
MOST_MASKS = 8


def _content_policy_refusal(response: httpx.Response) -> bool:
    # fal documents typed errors, including content flagged by a partner model. Its message
    # is for display and is not the machine-readable reason.
    try:
        body = response.json()
    except ValueError:
        return False
    detail = body.get("detail") if isinstance(body, dict) else None
    return isinstance(detail, list) and any(
        isinstance(error, dict) and error.get("type") == "content_policy_violation"
        for error in detail
    )


def _billable_units(response: httpx.Response) -> Decimal | None:
    try:
        units = Decimal(response.headers.get("X-Fal-Billable-Units", "0"))
    except InvalidOperation:
        return None
    return units if units.is_finite() and units > 0 else None


# How long a relit picture's link may take to answer, in seconds.
FETCH_SECONDS = 120.0


def _download(url: str, *, what: str = "music", timeout: float | None = None) -> bytes:
    # Somewhere other than fal's API, so it isn't sent the API key.
    try:
        response = httpx.get(
            url, timeout=timeout or settings.FAL_TIMEOUT_SECONDS, follow_redirects=True
        )
    except httpx.TransportError as error:
        raise OutsideServiceDown(f"fal's {what} could not be fetched: {error}") from error
    if response.status_code == 429 or response.status_code >= 500:
        raise OutsideServiceDown(
            f"fal's {what} link answered {response.status_code}",
            retry_after=retry_after(response.headers),
        )
    response.raise_for_status()
    return response.content
