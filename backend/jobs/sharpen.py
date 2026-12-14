"""Enlarge a small shop photo to twice its size with a sharpening model, so a close frame cut
from it holds enough pixels to stay sharp in the clip.

Recraft's crisp upscale, asked through the gateway, makes the copy first: it keeps small printed
words right where today's model rewrote them (spec #1688 part 2). Its answer is brought to
exactly twice the photo's size. When it fails, today's model makes the copy and the caller is
told why; with no fal key Recraft is not asked and nothing is told (a setup, not a failure).

Today's model is Real-ESRGAN's `RealESRGAN_x2plus` (BSD 3-Clause, github.com/xinntao/Real-ESRGAN),
run on CPU in tiles. Its weights file is downloaded when the backend image is built and checked
against `WEIGHTS_SHA256`; the network below is the one those weights were trained for. The
enlarged copy is kept under a name made from the photo file's own bytes, so it is made once
and a different photo never reuses it."""

import hashlib
import io
import logging
import threading
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import PIL.Image
from django.conf import settings

from adforge import file_store
from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway import gateway
from gateway.types import RefusedForMoney, UpscaleFailed

from . import notices, real_photo
from .models import Job

if TYPE_CHECKING:
    import torch
WEIGHTS_SHA256 = "49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb"
SCALE = 2
# The photo is enlarged in square tiles this many pixels wide, each read with this many extra
# pixels around it so no seam shows where tiles meet; this keeps memory under about 1 GB.
TILE = 256
TILE_PAD = 16
# A photo bigger than this many pixels is not enlarged: on the CPU threads it gets it would take
# minutes. Shop photos that need it (under 1920 pixels wide) are mostly far smaller.
MOST_PIXELS = 2_100_000
# What the Producer is told whenever code sharpened a shop photo for it.
LOSES_DETAIL = "Sharpening can make the product lose some of its details."
SHARPENED = f"Code sharpened this shop photo. {LOSES_DETAIL}"

logger = logging.getLogger(__name__)

# The gateway purpose of Recraft's enlargement.
RECRAFT_PURPOSE = "sharpen_shop_photo"
# How Recraft's copy is expected to fail: the service, its answer, or the file store.
_RECRAFT_FAILED = (
    httpx.HTTPError,
    OutsideServiceDown,
    RefusedForMoney,
    UpscaleFailed,
    OSError,
    PIL.Image.DecompressionBombError,
)

_running = threading.Lock()


class SharpeningFailed(Exception):
    """The photo could not be enlarged; the message says why."""


def doubled(
    key: str, on_fallback: Callable[[str], object] | None = None, *, job: Job | None = None
) -> str:
    """The stored file of the photo at `key`, upright and enlarged to exactly twice its width
    and height, by Recraft when fal is set up, else (or when Recraft fails, `on_fallback` told
    why) by today's model. Made on first use; asking again finds the same copy. `job` is the ad
    Recraft's call is recorded for."""
    try:
        data = file_store.read(key)
    except OSError as error:
        raise SharpeningFailed(f"the photo can't be read ({error})") from error
    digest = hashlib.sha256(data).hexdigest()
    recrafted = f"sharpened-recraft-x{SCALE}/{digest}.png"
    name = f"sharpened-x{SCALE}/{digest}.png"
    # Each model's copy is kept under its own name, Recraft's looked for first: a photo already
    # sharpened by one model is never sharpened again by the other.
    if _kept(recrafted):
        return recrafted
    if settings.FAL_KEY and not _kept(name):
        from agents.pause import StoppedByPause  # Not at the top: agents imports this module.

        photo = _opened(key)
        try:
            return _by_recraft(photo, recrafted, job)
        except StoppedByPause:
            raise
        except _RECRAFT_FAILED as error:
            why = _why(error)
        except Exception as error:  # A code fault falls back too, and is logged.
            logger.exception("Recraft's sharpening failed")
            why = f"Recraft failed ({type(error).__name__}: {error})"
        if on_fallback is not None:
            on_fallback(why)

    def make() -> bytes:
        photo = _opened(key)
        if photo.width * photo.height > MOST_PIXELS:
            raise SharpeningFailed(
                f"the photo is {photo.width} x {photo.height}, too big to sharpen quickly"
            )
        try:
            big = enlarge(photo)
        except SharpeningFailed:
            raise
        except Exception as error:  # Any model failure falls back the same way.
            raise SharpeningFailed(f"the sharpening model failed ({error!r})") from error
        if big.size != (photo.width * SCALE, photo.height * SCALE):
            raise SharpeningFailed(f"the sharpening model gave {big.size}, not twice {photo.size}")
        out = io.BytesIO()
        big.save(out, format="PNG")
        return out.getvalue()

    try:
        return file_store.save_once(name, make, whole=file_store.whole_picture)
    except OSError as error:
        raise SharpeningFailed(f"the enlarged copy can't be stored ({error})") from error


def telling(job: Job, scene: int, number: object) -> Callable[[str], None]:
    """What `doubled` calls when Recraft wasn't used for library item `number` of `scene`: a
    developer notice that says why."""

    def told(why: str) -> None:
        notices.post_notice(
            job,
            notices.RECRAFT_NOT_USED,
            f"Scene {scene}: library item {number} was sharpened by today's model, not Recraft: "
            f"{why}",
            Message.Level.INFO,
            scene=scene,
        )

    return told


def _opened(key: str) -> PIL.Image.Image:
    """The photo at `key`, upright."""
    try:
        return real_photo.opened(key)
    except (OSError, PIL.Image.DecompressionBombError) as error:
        raise SharpeningFailed(f"the photo can't be opened ({error})") from error


def _kept(name: str) -> bool:
    """Whether a whole copy is already stored as `name`."""
    return file_store.exists(name) and file_store.whole_picture(file_store.read(name))


def _by_recraft(photo: PIL.Image.Image, name: str, job: Job | None) -> str:
    """`photo` enlarged by Recraft and brought to exactly twice its size, stored once as
    `name`."""

    def make() -> bytes:
        sent = io.BytesIO()
        photo.convert("RGB").save(sent, format="PNG")
        answer = gateway.upscale_picture(
            job=job,
            purpose=RECRAFT_PURPOSE,
            picture=file_store.save("sharpen-sent.png", sent.getvalue()),
        )
        with PIL.Image.open(io.BytesIO(file_store.read(answer))) as opened:
            big = opened.convert("RGB")
        # Recraft does not promise an exact factor; every later step counts on exactly twice.
        big = big.resize((photo.width * SCALE, photo.height * SCALE), PIL.Image.Resampling.LANCZOS)
        out = io.BytesIO()
        big.save(out, format="PNG")
        return out.getvalue()

    return file_store.save_once(name, make, whole=file_store.whole_picture)


def _why(error: Exception) -> str:
    """Why Recraft's copy couldn't be made, in a few words."""
    if isinstance(error, PIL.Image.DecompressionBombError | PIL.UnidentifiedImageError):
        return f"its answer can't be opened ({error})"
    if isinstance(error, OSError):
        return f"its copy can't be made or stored ({error})"
    return f"Recraft failed ({error})"


def enlarge(photo: PIL.Image.Image) -> PIL.Image.Image:
    """`photo` (RGB) at twice its width and height, by the model. Tests replace this."""
    import torch

    model = _model()
    # One enlargement at a time in this process, on a bounded number of threads, so other ads
    # made on the same machine keep moving.
    with _running, torch.inference_mode():
        torch.set_num_threads(settings.SHARPEN_THREADS)
        rgb = torch.frombuffer(bytearray(photo.convert("RGB").tobytes()), dtype=torch.uint8)
        picture = rgb.view(photo.height, photo.width, 3).permute(2, 0, 1).float() / 255
        big = _tiled(model, picture.unsqueeze(0))[0]
    pixels = (big.clamp(0, 1) * 255).round().to(torch.uint8).permute(1, 2, 0).contiguous()
    return PIL.Image.frombytes("RGB", (pixels.shape[1], pixels.shape[0]), pixels.numpy().tobytes())


def _tiled(model: torch.nn.Module, picture: torch.Tensor) -> torch.Tensor:
    import torch
    import torch.nn.functional as F

    _, _, height, width = picture.shape
    # The network halves the picture first, so it reads an even number of pixels each way.
    even = F.pad(picture, (0, width % 2, 0, height % 2), mode="replicate")
    _, _, even_height, even_width = even.shape
    out = torch.zeros((1, 3, even_height * SCALE, even_width * SCALE))
    for top in range(0, even_height, TILE):
        for left in range(0, even_width, TILE):
            bottom, right = min(top + TILE, even_height), min(left + TILE, even_width)
            read_top, read_left = max(top - TILE_PAD, 0), max(left - TILE_PAD, 0)
            read_bottom = min(bottom + TILE_PAD, even_height)
            read_right = min(right + TILE_PAD, even_width)
            tile = model(even[:, :, read_top:read_bottom, read_left:read_right])
            out[:, :, top * SCALE : bottom * SCALE, left * SCALE : right * SCALE] = tile[
                :,
                :,
                (top - read_top) * SCALE : (bottom - read_top) * SCALE,
                (left - read_left) * SCALE : (right - read_left) * SCALE,
            ]
    return out[:, :, : height * SCALE, : width * SCALE]


@cache
def _model() -> torch.nn.Module:
    import torch

    path = Path(settings.SHARPEN_WEIGHTS)
    try:
        data = path.read_bytes()
    except OSError as error:
        raise SharpeningFailed(f"the model's weights file is missing ({error})") from error
    if hashlib.sha256(data).hexdigest() != WEIGHTS_SHA256:
        raise SharpeningFailed(f"the weights file at {path} is not the one we chose")
    state = torch.load(io.BytesIO(data), map_location="cpu", weights_only=True)
    model = _network()
    model.load_state_dict(state.get("params_ema", state), strict=True)
    return model.eval()


def _network() -> torch.nn.Module:
    """Real-ESRGAN's RRDBNet at scale 2 (23 blocks, 64 features, 32 growth channels)."""
    import torch
    from torch import nn
    from torch.nn import functional as F

    class DenseBlock(nn.Module):
        def __init__(self, features: int = 64, grow: int = 32) -> None:
            super().__init__()
            self.conv1 = nn.Conv2d(features, grow, 3, 1, 1)
            self.conv2 = nn.Conv2d(features + grow, grow, 3, 1, 1)
            self.conv3 = nn.Conv2d(features + 2 * grow, grow, 3, 1, 1)
            self.conv4 = nn.Conv2d(features + 3 * grow, grow, 3, 1, 1)
            self.conv5 = nn.Conv2d(features + 4 * grow, features, 3, 1, 1)
            self.lrelu = nn.LeakyReLU(negative_slope=0.2, inplace=True)

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            x1 = self.lrelu(self.conv1(x))
            x2 = self.lrelu(self.conv2(torch.cat((x, x1), 1)))
            x3 = self.lrelu(self.conv3(torch.cat((x, x1, x2), 1)))
            x4 = self.lrelu(self.conv4(torch.cat((x, x1, x2, x3), 1)))
            x5: torch.Tensor = self.conv5(torch.cat((x, x1, x2, x3, x4), 1))
            return x5 * 0.2 + x

    class RRDB(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.rdb1, self.rdb2, self.rdb3 = DenseBlock(), DenseBlock(), DenseBlock()

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            out: torch.Tensor = self.rdb3(self.rdb2(self.rdb1(x)))
            return out * 0.2 + x

    class RRDBNet(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.conv_first = nn.Conv2d(3 * 4, 64, 3, 1, 1)
            self.body = nn.Sequential(*(RRDB() for _ in range(23)))
            self.conv_body = nn.Conv2d(64, 64, 3, 1, 1)
            self.conv_up1 = nn.Conv2d(64, 64, 3, 1, 1)
            self.conv_up2 = nn.Conv2d(64, 64, 3, 1, 1)
            self.conv_hr = nn.Conv2d(64, 64, 3, 1, 1)
            self.conv_last = nn.Conv2d(64, 3, 3, 1, 1)
            self.lrelu = nn.LeakyReLU(negative_slope=0.2, inplace=True)

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            feat = self.conv_first(F.pixel_unshuffle(x, downscale_factor=2))
            feat = feat + self.conv_body(self.body(feat))
            feat = self.lrelu(self.conv_up1(F.interpolate(feat, scale_factor=2, mode="nearest")))
            feat = self.lrelu(self.conv_up2(F.interpolate(feat, scale_factor=2, mode="nearest")))
            out: torch.Tensor = self.conv_last(self.lrelu(self.conv_hr(feat)))
            return out

    return RRDBNet()
