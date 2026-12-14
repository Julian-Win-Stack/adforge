"""Prototype paste-by-default: keep the drawn fingers in front of a pasted product.

The paste lays the shop photo's product pixels over the picture model's copy; where the model
drew a hand gripping the product, fingers that cross it were pasted over (film test, Dec 13:
the brush handle, 0 of 3 kept). The picture model is asked once to paint every hand in a crop
of the drawing one flat colour; those pixels are the hand, and the drawing is put back there
after the paste. Throwaway code.
"""

import io
import logging

import cv2
import numpy as np
import PIL.Image

from adforge import file_store
from gateway import gateway
from jobs.models import Job

from . import paste_relight
from .real_paste import Pixels

logger = logging.getLogger(__name__)

PURPOSE = "mark_hands_in_picture"
PROMPT = (
    "Paint every human hand, finger, thumb and wrist in this picture solid flat magenta "
    "(#FF00FF), exactly over its own outline, including fingers in front of any object. Change "
    "nothing else: every other pixel, every object and the background stay exactly as they are. "
    "If there is no hand, return the picture unchanged."
)
# Grown this many frame pixels so the hand's soft edge comes back with it.
GROW = 3


def hand_mask(job: Job | None, scene: Pixels, near: Pixels) -> Pixels | None:
    """0/255: the hands the picture model finds in the crop of `scene` round `near` (the
    product's laid place, 0/255), in frame pixels; None when there is none."""
    if not (near > 127).any():
        return None
    x0, y0, x1, y1 = paste_relight.crop_for(near, None)
    crop = scene[y0:y1, x0:x1]
    sent = cv2.resize(crop, paste_relight.SENT_SIZE, interpolation=cv2.INTER_LANCZOS4)
    out = io.BytesIO()
    PIL.Image.fromarray(np.ascontiguousarray(sent[:, :, ::-1])).save(out, format="PNG")
    sent_key = file_store.save("hands-sent.png", out.getvalue())
    answer_key = gateway.relight_picture(job=job, purpose=PURPOSE, prompt=PROMPT, picture=sent_key)
    with PIL.Image.open(io.BytesIO(file_store.read(answer_key))) as opened:
        answer = np.asarray(opened.convert("RGB"), np.int16)
    red, green, blue = answer[..., 0], answer[..., 1], answer[..., 2]
    magenta = ((red > 170) & (blue > 170) & (green < 110)).astype(np.uint8) * 255
    magenta = np.asarray(
        cv2.morphologyEx(magenta, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8)), np.uint8
    )
    if not magenta.any():
        return None
    back = cv2.resize(magenta, (x1 - x0, y1 - y0), interpolation=cv2.INTER_NEAREST)
    mask = np.zeros(scene.shape[:2], np.uint8)
    mask[y0:y1, x0:x1] = back
    return np.asarray(cv2.dilate(mask, np.ones((2 * GROW + 1,) * 2, np.uint8)), np.uint8)


def put_back(pixels: Pixels, drawing: Pixels, hands: Pixels) -> Pixels:
    """The drawing's own pixels where the hands are, with a soft edge."""
    alpha = (cv2.GaussianBlur(hands, (0, 0), 1.5).astype(np.float32) / 255.0)[..., None]
    mixed = drawing.astype(np.float32) * alpha + pixels.astype(np.float32) * (1 - alpha)
    return np.asarray(np.clip(mixed, 0, 255), np.uint8)
