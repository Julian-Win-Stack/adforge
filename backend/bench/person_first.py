"""Prototype stills test, "person first, then the real product" (worn shots).

Not wired into the app. For a saved new-place call of a worn product:
1. the picture model draws the scene with a bare neckline (same request as the app's, its
   necklace words taken out);
2. one vision call measures her (body_measure's parts) and marks the hollow of her throat;
3. code lays the real cut-out (solid body and its own loop) on her chest at true size;
4. one edit adds the chain and the shadow: A on the whole picture, B with a mask that lets only
   the chain's path and a band round the pendant change;
5. the photo's own pixels are pasted back with the app's line-up.

Run from backend/ in `manage.py shell` (see run_scene). PERSON_FIRST_FAKE=1 fakes every paid
call (the drawing is a plain picture, the vision answer fixed, the edits hand the picture back).
"""

import base64
import io
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
import PIL.Image
from pydantic import BaseModel

from adforge import file_store
from gateway import catalog
from gateway.gateway import call_model, edit_picture
from gateway.models import ModelCall
from gateway.types import Handoff, Image
from jobs import body_measure, new_place, product_cut_out
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import Job
from jobs.real_photo import save_picture

FAKE = os.environ.get("PERSON_FIRST_FAKE") == "1"
BARE = "Her neck, collarbones and the V of her neckline are bare: no necklace, no chain, no pendant, no jewellery of any kind."
BARE_PROMPT = (
    "Image 1 is a blank tall frame. Replace all of it with the scene below, so the whole frame "
    "reads as one real photograph taken in that place and light. No text."
)
EDIT_PROMPT = (
    "Add a thin silver snake chain (about 1.2 mm thick) from both sides of her neck through the "
    "pendant's top loop, and the pendant's soft shadow on her skin. Change nothing else. The "
    "pendant stays exactly as it is: the same place, size, angle, shape, every detail and every "
    "reflection; draw no ring, loop or connector between chain and pendant other than the "
    "pendant's own top loop."
)
# Where the pendant hangs: the top of its loop this many cm below the hollow of the throat, for
# an 18-inch chain on an adult (it falls just below the collarbones).
DROP_CM = {18: 6.0, 16: 3.0}
WORN_WORDS = ("chain", "pendant", "necklace", "cross")
CHAIN_INCHES = 18
# Mask B: the band round the pendant and the chain's path, in cm.
BAND_CM = 1.2
CHAIN_PATH_CM = 2.4


class Hollow(BaseModel):
    person: Literal["adult", "child", "none"]
    throat_hollow: body_measure.Point | None
    neck: body_measure.Pair | None
    knuckles: body_measure.Pair | None
    face: body_measure.Pair | None
    pupils: body_measure.Pair | None
    thumbnail: body_measure.Pair | None = None


class _Handoff(Handoff):
    what: str


HOLLOW_INSTRUCTIONS = (
    body_measure.INSTRUCTIONS.split("Also say whether")[0]
    .replace("The picture shows the product named in the handoff, maybe on or with a person.\n", "")
    .replace("Measure the one person who wears or holds the product, as drawn, so the product's size can be\ncompared with theirs.", "Measure the main person in the picture, as drawn.")
    + "\nAlso say whether that person is an adult or a child, and give throat_hollow: the "
    "centre of the hollow at the base of the front of the neck, between the inner ends of the "
    "two collarbones (the suprasternal notch), as one point. If no person shows, say person "
    '"none".'
)


@dataclass
class Try:
    scene: str
    variant: str
    number: int
    bare: str = ""
    laid: str = ""
    edited: str = ""
    final: str = ""
    per_cm: float | None = None
    true_px: float | None = None
    laid_px: float | None = None
    hollow: tuple[float, float] | None = None
    lined_up: bool = False
    found: str = ""
    error: float | None = None
    scale: float | None = None
    moved_px: float | None = None
    pendant_px: float | None = None
    ratio_to_true: float | None = None
    body_box: tuple[int, int, int, int] | None = None
    cost: float = 0.0
    note: str = ""
    matrix: list[list[float]] = field(default_factory=list)
    laid_matrix: list[list[float]] = field(default_factory=list)
    laid_box: tuple[int, int, int, int] | None = None
    # Order 2: the edit's pendant against the laid one (mean colour difference over the laid
    # body, 0-255), how it was pasted, and how much of the edit's own pendant shows round it.
    laid_diff: float | None = None
    pasted_at: str = ""
    leftover_share: float | None = None
    # Variant C: where the chain's lowest point landed against the planned point (px).
    chain_low: tuple[int, int] | None = None
    chain_off_px: float | None = None


def _bgr(picture: PIL.Image.Image) -> np.ndarray:
    return cv2.cvtColor(np.asarray(picture.convert("RGB")), cv2.COLOR_RGB2BGR)


def _rgb(pixels: np.ndarray) -> PIL.Image.Image:
    return PIL.Image.fromarray(np.ascontiguousarray(pixels[:, :, ::-1]))


def _open(key: str) -> PIL.Image.Image:
    return PIL.Image.open(io.BytesIO(file_store.read(key))).convert("RGB")


def bare_scene(words: str) -> str:
    """The scene words with every sentence about the necklace taken out and the bare neckline
    said instead."""
    sentences = re.split(r"(?<=[.!?])\s+", " ".join(words.split()))
    kept: list[str] = []
    for sentence in sentences:
        low = sentence.lower()
        if any(w in low for w in WORN_WORDS):
            # Keep the pose, without the necklace.
            sentence = re.sub(r"^She has just fastened the necklace: both", "Both", sentence)
            sentence = sentence.replace(", just letting go of the fastened chain", ", fingers under her hair")
            sentence = re.sub(r"toward the pendant", "toward the centre of her chest", sentence)
            sentence = re.sub(r"a few centimetres below the bottom ray", "a few centimetres below the centre of her chest", sentence)
            low = sentence.lower()
            if any(w in low for w in WORN_WORDS):
                continue
        kept.append(sentence)
    return " ".join(kept) + " " + BARE


def _scale_line(prompt: str) -> str:
    """The app's 'the frame's width shows about N cm' line, without its product sentence."""
    found = re.search(r"(The frame's width shows about .*?Draw every person, hand and face at that scale)", prompt)
    return (found.group(1) + ".") if found else ""


def draw_bare(job: Job, saved: ModelCall) -> tuple[str, str]:
    prompt = saved.handoff["prompt"]
    scene = prompt.split("\nScene: ", 1)[1]
    people = re.findall(r"(Image \d+: the face and appearance of .*?take only the person from it\.)", prompt)
    asked = BARE_PROMPT + " " + _scale_line(prompt) + " " + " ".join(people) + "\nScene: " + bare_scene(scene)
    canvas = save_picture(PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (128, 128, 128)), "pf-blank.png")
    pictures = [canvas, *saved.handoff["pictures"][1:]]
    if FAKE:
        return _fake_person(), asked
    key = edit_picture(job=job, purpose=new_place.PURPOSE, prompt=asked, pictures=pictures, keep_shape=True)
    picture = _open(key).resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS)
    return save_picture(picture, "pf-bare.png"), asked


def _fake_person() -> str:
    picture = PIL.Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (40, 50, 90))
    pixels = np.asarray(picture).copy()
    cv2.rectangle(pixels, (430, 0), (650, 700), (210, 170, 150), -1)
    cv2.ellipse(pixels, (540, 1000), (500, 420), 0, 0, 360, (210, 170, 150), -1)
    return save_picture(PIL.Image.fromarray(pixels), "pf-fake-bare.png")


def measure(job: Job, key: str) -> Hollow:
    if FAKE:
        p = body_measure.Point
        return Hollow(
            person="adult",
            throat_hollow=p(x=500, y=380),
            neck=body_measure.Pair(first=p(x=398, y=250), second=p(x=602, y=250)),
            knuckles=None,
            face=None,
            pupils=None,
        )
    return call_model(
        job=job,
        purpose=body_measure.PURPOSE,
        instructions=HOLLOW_INSTRUCTIONS,
        handoff=_Handoff(what="a person"),
        output=Hollow,
        images=[Image("The picture", key)],
        pay_once=True,
    )


def per_cm(hollow: Hollow) -> float | None:
    measured = body_measure.Measured(
        person=hollow.person,
        product_on="neck",
        product_box=None,
        longest_side_readable=True,
        readable_why="",
        pupils=hollow.pupils,
        neck=hollow.neck,
        knuckles=hollow.knuckles,
        fingertip=None,
        face=hollow.face,
        thumbnail=hollow.thumbnail,
    )
    scale = body_measure.scale_of(measured, FRAME_WIDTH, FRAME_HEIGHT)
    return None if isinstance(scale, str) else scale.per_cm


@dataclass
class Cut:
    photo: str
    own: np.ndarray
    body: np.ndarray
    clean: np.ndarray  # photo pixels without the background's fringe
    alpha: np.ndarray  # solid body and its own loop, soft edge
    top: int
    loop_x: float
    height: int
    solid: np.ndarray | None = None  # body and its tall bail post (255), the paste mask
    rays_top: int = 0  # the top ray's top, below the bail post


def cut_of(photo: str, bail: bool = True) -> Cut:
    picture = _open(photo)
    soft, body = product_cut_out.body_of(photo)
    ys, xs = np.nonzero(body > 127)
    top, bottom = int(ys.min()), int(ys.max())
    band = ys <= top + max(2, round((bottom - top) * 0.04))
    loop_x = float(xs[band].mean())
    # The body leaves out the thin top loop (it reads as a strand). Take it back: the soft
    # cut-out in a narrow column above the body's top, the piece joined to the body.
    width = int(xs.max() - xs.min()) + 1
    column = np.zeros(body.shape, np.uint8)
    half = max(3, round(width * 0.07))
    reach = round((bottom - top) * 0.35)
    x0, x1 = max(0, round(loop_x) - half), round(loop_x) + half
    column[max(0, top - reach) : top + 3, x0:x1] = 1
    solid = ((body > 127) | ((soft > 127) & (column > 0))).astype(np.uint8)
    count, labels = cv2.connectedComponents(solid)
    keep = labels == labels[ys[band][0], xs[band][0]]
    near = cv2.dilate(keep.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    only = np.where(near, soft, 0).astype(np.uint8)
    clean = product_cut_out.without_fringe(np.asarray(picture), only, body)
    rays_top = top
    if not bail:
        # A bead-like product (the chain runs through its own top): the body alone.
        keep = body > 127
    kys, kxs = np.nonzero(keep)
    top = int(kys.min())
    band = kys <= top + 3
    loop_x = float(kxs[band].mean())
    return Cut(photo, _bgr(picture), body, clean, only, top, loop_x, bottom - top + 1, (keep * 255).astype(np.uint8), rays_top)


def lay(bare: str, cut: Cut, true_px: float, hollow_xy: tuple[float, float], drop_px: float) -> tuple[str, np.ndarray]:
    k = true_px / cut.height
    tx = hollow_xy[0] - k * cut.loop_x
    ty = hollow_xy[1] + drop_px - k * cut.top
    matrix = np.float32([[k, 0, tx], [0, k, ty]])
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    colour = cv2.warpAffine(cut.clean, matrix, size, flags=cv2.INTER_AREA if k < 1 else cv2.INTER_LANCZOS4)
    alpha = cv2.warpAffine(cut.alpha, matrix, size, flags=cv2.INTER_LINEAR).astype(np.float32)[:, :, None] / 255
    base = np.asarray(_open(bare)).astype(np.float32)
    out = (colour.astype(np.float32) * alpha + base * (1 - alpha)).clip(0, 255).astype(np.uint8)
    return save_picture(PIL.Image.fromarray(out), "pf-laid.png"), matrix


def mask_b(cut: Cut, matrix: np.ndarray, hollow: Hollow, cm: float) -> bytes:
    return _png(_editable(cut, matrix, hollow, cm, protect=True))


def _png(editable: np.ndarray) -> bytes:
    rgba = np.zeros((FRAME_HEIGHT, FRAME_WIDTH, 4), np.uint8)
    rgba[:, :, 3] = np.where(editable > 0, 0, 255).astype(np.uint8)
    buffer = io.BytesIO()
    PIL.Image.fromarray(rgba, mode="RGBA").save(buffer, format="PNG")
    return buffer.getvalue()


def _editable(cut: Cut, matrix: np.ndarray, hollow: Hollow, cm: float, *, protect: bool) -> np.ndarray:
    """PNG the size of the frame: transparent (editable) on a band round the pendant and the
    chain's path from both sides of the neck to the loop; opaque elsewhere."""
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    placed = cv2.warpAffine(cut.body, matrix, size, flags=cv2.INTER_NEAREST)
    band = round(BAND_CM * cm)
    editable = cv2.dilate((placed > 127).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * band + 1, 2 * band + 1)))
    loop = tuple(int(v) for v in (matrix @ np.float32([cut.loop_x, cut.top, 1])))
    assert hollow.neck is not None
    for side in (hollow.neck.first, hollow.neck.second):
        neck_pt = (round(side.x / 1000 * FRAME_WIDTH), round(side.y / 1000 * FRAME_HEIGHT))
        cv2.line(editable, neck_pt, loop, 1, max(2, round(CHAIN_PATH_CM * cm)))
    # The pendant itself stays protected: only round it and the chain's path may change.
    if protect:
        editable[placed > 127] = 0
    return editable


DISC_CM = 0.4
CORRIDOR_CM = 1.0


def _editable_plus(cut: Cut, matrix: np.ndarray, hollow: Hollow, cm: float, *, protect: bool) -> np.ndarray:
    """B+ mask: two thin corridors from the sides of her neck ending in a small disc at the
    bail's top; a shadow band beside and below the three rays only (none beside the bail post
    above the top ray). With `protect`, the pendant and its bail stay out of it."""
    assert cut.solid is not None and hollow.neck is not None
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    rays = cv2.warpAffine(cut.body, matrix, size, flags=cv2.INTER_NEAREST) > 127
    solid = cv2.warpAffine(cut.solid, matrix, size, flags=cv2.INTER_NEAREST) > 127
    band = round(BAND_CM * cm)
    editable = cv2.dilate(rays.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * band + 1, 2 * band + 1)))
    rays_top_y = int(round(float(matrix[1, 1]) * cut.rays_top + float(matrix[1, 2])))
    editable[:rays_top_y, :] = 0
    tip = tuple(int(round(v)) for v in (matrix @ np.float32([cut.loop_x, cut.top, 1])))
    for side in (hollow.neck.first, hollow.neck.second):
        neck_pt = (round(side.x / 1000 * FRAME_WIDTH), round(side.y / 1000 * FRAME_HEIGHT))
        cv2.line(editable, neck_pt, tip, 1, max(2, round(CORRIDOR_CM * cm)))
    cv2.circle(editable, tip, max(2, round(DISC_CM * cm)), 1, -1)
    if protect:
        editable[solid] = 0
    return editable


EDIT_PROMPT_PLUS = EDIT_PROMPT + (
    " The chain passes through the small eye at the very top of the pendant's tall thin bail "
    "post, so the chain's lowest point is the top of that post, well above the top ray; the "
    "post stays whole and visible below the chain."
)


def edit(job: Job, laid: str, mask: bytes | None) -> tuple[str, float]:
    """One edit of the laid picture; the picture's key and its cost."""
    if FAKE:
        return laid, 0.0
    import openai

    model = catalog.MODEL_FOR_PURPOSE[new_place.PURPOSE]
    size = catalog.edit_size(FRAME_WIDTH, FRAME_HEIGHT)
    w, h = (int(v) for v in size.split("x"))
    picture = _open(laid).resize((w, h), PIL.Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    picture.save(buffer, format="PNG")
    asked: dict[str, object] = {
        "model": model,
        "image": [("laid.png", buffer.getvalue(), "image/png")],
        "prompt": EDIT_PROMPT,
        "size": size,
        "quality": "high",
    }
    if mask is not None:
        m = PIL.Image.open(io.BytesIO(mask)).resize((w, h), PIL.Image.Resampling.NEAREST)
        mb = io.BytesIO()
        m.save(mb, format="PNG")
        asked["mask"] = ("mask.png", mb.getvalue(), "image/png")
    client = openai.OpenAI()
    for attempt in range(3):
        try:
            reply = client.images.edit(**asked)  # type: ignore[arg-type]
            break
        except openai.APIStatusError as error:
            if attempt == 2 or error.status_code < 500 and error.status_code != 429:
                raise
            time.sleep(10)
    usage = reply.usage
    cost = float(
        catalog.picture_cost_usd(
            model,
            usage.input_tokens if usage else 0,
            usage.output_tokens if usage else 0,
            usage.input_tokens_details.image_tokens if usage else 0,
        )
    )
    data = base64.b64decode(reply.data[0].b64_json)  # type: ignore[index,arg-type]
    made = PIL.Image.open(io.BytesIO(data)).convert("RGB").resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS)
    return save_picture(made, "pf-edited.png"), cost


NEAR_PX = 4.0
NEAR_DIFF = 14.0


def paste_at_laid_or_lined(cut: Cut, laid: str, edited: str, matrix: np.ndarray, t: Try) -> str:
    """Order 2: when the edit's pendant sits within a few px of the laid place (line-up moved
    it at most NEAR_PX and kept its size, or it matches the laid pixels closely), the cut-out's
    own pixels go back at the laid place; else the line-up's paste."""
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    placed = cv2.warpAffine(cut.body, matrix, size, flags=cv2.INTER_NEAREST) > 127
    a = np.asarray(_open(laid)).astype(np.float32)
    b = np.asarray(_open(edited)).astype(np.float32)
    t.laid_diff = round(float(np.abs(a - b)[placed].mean()), 1)
    t.laid_matrix = matrix.tolist()
    t.laid_box = new_place.box_in_frame(cut.body, matrix.astype(np.float32))
    lined = paste_back(cut, edited, matrix, t)
    near = (t.lined_up and (t.moved_px or 0) <= NEAR_PX and abs((t.scale or 1) - 1) <= 0.02) or t.laid_diff <= NEAR_DIFF
    if not near:
        t.pasted_at = "line-up" if t.lined_up else "none"
        final = lined
    else:
        pasted, _ = new_place._pasted(cut.own, cut.body, _bgr(_open(edited)), matrix.astype(np.float32), whole=True)
        t.pasted_at = "laid place"
        t.body_box = t.laid_box
        t.pendant_px = round(float(np.hypot(matrix[0, 0], matrix[1, 0])) * cut.height, 1)
        final = save_picture(_rgb(pasted), "pf-final.png")
    # Leftover: silver-looking pixels of the edit just round the pasted body that weren't there
    # in the laid picture.
    box = t.body_box or t.laid_box
    if box is not None:
        m = np.float32(t.matrix) if (t.pasted_at == "line-up" and t.matrix) else matrix.astype(np.float32)
        body_at = cv2.warpAffine(cut.body, m, size, flags=cv2.INTER_NEAREST) > 127
        ring = cv2.dilate(body_at.astype(np.uint8), np.ones((9, 9), np.uint8)).astype(bool) & ~body_at
        f = np.asarray(_open(final)).astype(np.float32)
        hsv = cv2.cvtColor(f.astype(np.uint8), cv2.COLOR_RGB2HSV)
        silver = (hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 170)
        was = cv2.cvtColor(a.astype(np.uint8), cv2.COLOR_RGB2HSV)
        was_silver = (was[:, :, 1] < 40) & (was[:, :, 2] > 170)
        new = silver & ~was_silver & ring
        t.leftover_share = round(float(new.sum() / max(1, ring.sum())), 3)
    return final


def paste_back(cut: Cut, edited: str, matrix: np.ndarray, t: Try) -> str:
    scene = _bgr(_open(edited))
    start = matrix.astype(np.float32)
    found, how = new_place.find_copy(cut.own, cut.body, scene, start)
    if not isinstance(found, str):
        found = new_place._not_collapsed(found, start)
    if isinstance(found, str) or found.error > new_place.most_error(cut.body, found.matrix):
        why = found if isinstance(found, str) else f"line-up error {found.error:.1f} px"
        shaped = new_place.shape_or_boxed_fit(cut.own, cut.body, scene, start, None, edited)
        if isinstance(shaped, str):
            t.note = f"{why}; {shaped}"
            return edited
        found, how = shaped[0], f"{shaped[1]}, after: {why}"
        pasted, leftover = new_place.paste_anyway(cut.own, cut.body, scene, found.matrix)
        if pasted is None:
            t.note = f"{how}; leftover {leftover:.0%} too much to cover"
            return edited
    else:
        pasted, _ = new_place._pasted(cut.own, cut.body, scene, found.matrix, whole=True)
    t.lined_up, t.found, t.error = True, how, found.error
    k0 = float(np.hypot(start[0, 0], start[1, 0]))
    k1 = float(np.hypot(found.matrix[0, 0], found.matrix[1, 0]))
    t.scale = round(k1 / k0, 3)
    middle = np.float32([cut.own.shape[1] / 2, cut.own.shape[0] / 2, 1])
    t.moved_px = round(float(np.linalg.norm(found.matrix @ middle - start @ middle)), 1)
    t.pendant_px = round(k1 * cut.height, 1)
    t.body_box = new_place.box_in_frame(cut.body, found.matrix)
    t.matrix = found.matrix.tolist()
    return save_picture(_rgb(pasted), "pf-final.png")


def run_scene(scene: str, chat_job: str, tool_call: int, photo: str, mm: float, tries: int, out: Path, variants: str = "AB") -> list[Try]:
    job = Job.objects.get(pk=chat_job)
    saved = ModelCall.objects.filter(tool_call_id=tool_call, purpose=new_place.PURPOSE).order_by("id").first()
    assert saved is not None, f"no saved drawing for call {tool_call}"
    cut = cut_of(photo)
    out.mkdir(parents=True, exist_ok=True)
    done: list[Try] = []
    for number in range(1, tries + 1):
        before = _spent(job)
        bare, asked = draw_bare(job, saved)
        hollow = measure(job, bare)
        bare_cost = _spent(job) - before
        (out / f"{scene}-bare-prompt.txt").write_text(asked)
        cm = per_cm(hollow)
        for variant in variants:
            t = Try(scene, variant, number, bare=bare, cost=round(bare_cost / len(variants), 4))
            done.append(t)
            if hollow.throat_hollow is None or cm is None or hollow.neck is None:
                t.note = f"not measured: {hollow.model_dump_json()}"
                continue
            t.per_cm = round(cm, 2)
            t.true_px = round(mm / 10 * cm, 1)
            t.hollow = (hollow.throat_hollow.x / 1000 * FRAME_WIDTH, hollow.throat_hollow.y / 1000 * FRAME_HEIGHT)
            laid, matrix = lay(bare, cut, t.true_px, t.hollow, DROP_CM[CHAIN_INCHES] * cm)
            t.laid, t.laid_px = laid, t.true_px
            try:
                t.edited, cost = edit(job, laid, mask_b(cut, matrix, hollow, cm) if variant == "B" else None)
            except Exception as error:  # a failed try is a finding
                t.note = f"edit failed: {type(error).__name__}: {str(error)[:200]}"
                continue
            t.cost = round(t.cost + cost, 4)
            t.final = paste_at_laid_or_lined(cut, laid, t.edited, matrix, t)
            if t.pendant_px and t.true_px:
                t.ratio_to_true = round(t.pendant_px / t.true_px, 3)
            (out / "tries.jsonl").open("a").write(json.dumps(asdict(t)) + "\n")
            print(json.dumps({k: v for k, v in asdict(t).items() if k not in ("matrix",)}))
    return done


def _spent(job: Job) -> float:
    total = ModelCall.objects.filter(job=job).exclude(cost_usd=None).values_list("cost_usd", flat=True)
    return float(sum(total, Decimal(0)))


CHAIN_PROMPT = (
    "Add only a thin silver snake chain (about 1.2 mm thick) worn around her neck: it comes "
    "from both sides of her neck down over her skin, and its two sides meet at their lowest "
    "point in one small plain closed silver loop, with nothing hanging from it. Change nothing "
    "else in the picture."
)


def run_c(scene: str, chat_job: str, bare: str, photo: str, mm: float, out: Path) -> Try:
    """Variant C: the edit adds only the chain to the bare-neck picture (masked to its path);
    code finds the chain's lowest point and lays the cut-out's loop there, with a soft contact
    shadow made by code."""
    job = Job.objects.get(pk=chat_job)
    cut = cut_of(photo)
    before = _spent(job)
    hollow = measure(job, bare)
    cm = per_cm(hollow)
    t = Try(scene, "C", 1, bare=bare, cost=round(_spent(job) - before, 4))
    assert hollow.throat_hollow is not None and cm is not None and hollow.neck is not None
    t.per_cm, t.true_px = round(cm, 2), round(mm / 10 * cm, 1)
    t.hollow = (hollow.throat_hollow.x / 1000 * FRAME_WIDTH, hollow.throat_hollow.y / 1000 * FRAME_HEIGHT)
    planned = (t.hollow[0], t.hollow[1] + DROP_CM[CHAIN_INCHES] * cm)
    # Mask: the chain's path from both sides of the neck to the planned point, and a small
    # circle there.
    editable = np.zeros((FRAME_HEIGHT, FRAME_WIDTH), np.uint8)
    point = (round(planned[0]), round(planned[1]))
    for side in (hollow.neck.first, hollow.neck.second):
        neck_pt = (round(side.x / 1000 * FRAME_WIDTH), round(side.y / 1000 * FRAME_HEIGHT))
        cv2.line(editable, neck_pt, point, 1, max(2, round(CHAIN_PATH_CM * cm)))
    cv2.circle(editable, point, round(1.0 * cm), 1, -1)
    rgba = np.zeros((FRAME_HEIGHT, FRAME_WIDTH, 4), np.uint8)
    rgba[:, :, 3] = np.where(editable > 0, 0, 255).astype(np.uint8)
    buffer = io.BytesIO()
    PIL.Image.fromarray(rgba, mode="RGBA").save(buffer, format="PNG")
    global EDIT_PROMPT
    kept = EDIT_PROMPT
    EDIT_PROMPT = CHAIN_PROMPT
    try:
        t.edited, cost = edit(job, bare, buffer.getvalue())
    finally:
        EDIT_PROMPT = kept
    t.cost = round(t.cost + cost, 4)
    # The chain's lowest point: the lowest changed, silver-looking pixel inside the path mask.
    a = np.asarray(_open(bare)).astype(np.int16)
    b = np.asarray(_open(t.edited)).astype(np.int16)
    changed = (np.abs(a - b).max(axis=2) > 40) & (editable > 0)
    changed = cv2.morphologyEx(changed.astype(np.uint8), cv2.MORPH_OPEN, np.ones((2, 2), np.uint8)) > 0
    ys, xs = np.nonzero(changed)
    if len(ys) == 0:
        t.note = "no chain found"
        low = point
    else:
        bottom = ys.max()
        sel = ys >= bottom - 2
        low = (int(round(xs[sel].mean())), int(bottom))
    t.chain_low = low
    t.chain_off_px = round(float(np.hypot(low[0] - planned[0], low[1] - planned[1])), 1)
    # Lay the cut-out with its loop's top a little above the chain's lowest point (the chain
    # runs through the loop).
    k = t.true_px / cut.height
    loop_top_y = low[1] - 0.25 * cm
    matrix = np.float32([[k, 0, low[0] - k * cut.loop_x], [0, k, loop_top_y - k * cut.top]])
    size = (FRAME_WIDTH, FRAME_HEIGHT)
    colour = cv2.warpAffine(cut.clean, matrix, size, flags=cv2.INTER_AREA).astype(np.float32)
    alpha = cv2.warpAffine(cut.alpha, matrix, size, flags=cv2.INTER_LINEAR).astype(np.float32) / 255
    base = np.asarray(_open(t.edited)).astype(np.float32)
    # Contact shadow: the pendant's shape blurred, moved down-right a little, low opacity.
    shift = np.float32([[1, 0, 0.12 * cm], [0, 1, 0.2 * cm]])
    shadow = cv2.GaussianBlur(cv2.warpAffine(alpha, shift, size), (0, 0), 0.15 * cm)
    base = base * (1 - 0.35 * shadow[:, :, None])
    out_px = (colour * alpha[:, :, None] + base * (1 - alpha[:, :, None])).clip(0, 255).astype(np.uint8)
    t.final = save_picture(PIL.Image.fromarray(out_px), "pf-final-c.png")
    t.laid = t.final
    t.laid_matrix = t.matrix = matrix.tolist()
    t.body_box = t.laid_box = new_place.box_in_frame(cut.body, matrix)
    t.lined_up, t.pasted_at = True, "code laid on the chain's lowest point"
    t.pendant_px = round(k * cut.height, 1)
    t.ratio_to_true = round(t.pendant_px / t.true_px, 3)
    out.mkdir(parents=True, exist_ok=True)
    (out / "tries.jsonl").open("a").write(json.dumps(asdict(t)) + "\n")
    print(json.dumps({k: v for k, v in asdict(t).items() if "matrix" not in k}))
    return t


FEATHER_PX = 3


def merge_masked(bare: str, edited: str, region: np.ndarray) -> tuple[np.ndarray, int]:
    """B+: the edit's pixels only inside `region` (feathered a few px), the bare picture's own
    pixels everywhere else. The merged picture (BGR) and the largest difference from the bare
    picture outside the feathered region (0 when nothing outside changed)."""
    a = _bgr(_open(bare)).astype(np.float32)
    b = _bgr(_open(edited)).astype(np.float32)
    reach = cv2.dilate(region.astype(np.uint8), np.ones((2 * 3 * FEATHER_PX + 1,) * 2, np.uint8)) > 0
    weight = cv2.GaussianBlur(region.astype(np.float32), (0, 0), FEATHER_PX)
    weight = np.where(reach, np.maximum(weight, region.astype(np.float32)), 0)[:, :, None]
    merged = (b * weight + a * (1 - weight)).clip(0, 255).astype(np.uint8)
    outside = int(np.abs(merged.astype(np.int16) - a.astype(np.int16))[~reach].max())
    return merged, outside


def run_bplus(scene: str, chat_job: str, tool_call: int, photo: str, mm: float, plan: list[str], out: Path, light_pair: bool = False, chain_inches: int = CHAIN_INCHES, bail: bool = True) -> list[Try]:
    """B+ tries. `plan`: for each try, "reuse" (the scene's first bare-neck drawing, given as
    plan[0] = its key) or "fresh" (a new drawing)."""
    job = Job.objects.get(pk=chat_job)
    saved = ModelCall.objects.filter(tool_call_id=tool_call, purpose=new_place.PURPOSE).order_by("id").first()
    assert saved is not None
    cut = cut_of(photo, bail=bail)
    out.mkdir(parents=True, exist_ok=True)
    reused = plan[0]
    done: list[Try] = []
    for number, how in enumerate(plan[1:], start=1):
        before = _spent(job)
        bare = reused if how == "reuse" else draw_bare(job, saved)[0]
        hollow = measure(job, bare)
        cm = per_cm(hollow)
        t = Try(scene, "B+", number, bare=bare, note=f"bare: {how}")
        t.cost = round(_spent(job) - before, 4)
        done.append(t)
        if hollow.throat_hollow is None or cm is None or hollow.neck is None:
            t.note += f"; not measured: {hollow.model_dump_json()}"
            continue
        t.per_cm, t.true_px = round(cm, 2), round(mm / 10 * cm, 1)
        t.hollow = (hollow.throat_hollow.x / 1000 * FRAME_WIDTH, hollow.throat_hollow.y / 1000 * FRAME_HEIGHT)
        laid, matrix = lay(bare, cut, t.true_px, t.hollow, DROP_CM[chain_inches] * cm)
        t.laid, t.laid_px = laid, t.true_px
        try:
            global EDIT_PROMPT
            kept_prompt = EDIT_PROMPT
            EDIT_PROMPT = EDIT_PROMPT_PLUS
            try:
                t.edited, cost = edit(job, laid, _png(_editable_plus(cut, matrix, hollow, cm, protect=True)))
            finally:
                EDIT_PROMPT = kept_prompt
        except Exception as error:
            t.note += f"; edit failed: {type(error).__name__}: {str(error)[:200]}"
            continue
        t.cost = round(t.cost + cost, 4)
        region = _editable_plus(cut, matrix, hollow, cm, protect=False) > 0
        merged, outside = merge_masked(bare, t.edited, region)
        t.note += f"; max diff outside mask vs bare = {outside}"
        m32 = matrix.astype(np.float32)
        # The laid place: the edit's copy under it, against the laid picture.
        placed = cv2.warpAffine(cut.body, m32, (FRAME_WIDTH, FRAME_HEIGHT), flags=cv2.INTER_NEAREST) > 127
        lb = _bgr(_open(laid)).astype(np.float32)
        eb = _bgr(_open(t.edited)).astype(np.float32)
        t.laid_diff = round(float(np.abs(lb - eb)[placed].mean()), 1)
        t.moved_px = _shift_of(cut, laid, t.edited, m32)
        edit_bgr = _bgr(_open(t.edited))
        pasted, _ = new_place._pasted(cut.own, cut.solid, merged, m32, whole=True, light=edit_bgr)
        t.final = save_picture(_rgb(pasted), "pf-bplus-final.png")
        if light_pair and number == 1:
            kept = new_place.LIGHT_STRENGTH
            new_place.LIGHT_STRENGTH = 0.0
            try:
                plain, _ = new_place._pasted(cut.own, cut.solid, merged, m32, whole=True, light=edit_bgr)
            finally:
                new_place.LIGHT_STRENGTH = kept
            t.note += "; no-light version: " + save_picture(_rgb(plain), "pf-bplus-nolight.png")
        t.lined_up, t.pasted_at = True, "laid place (app _pasted, light from the edit)"
        # The chain's lowest point against the bail's top; and whether the whole post shows.
        tip = matrix @ np.float32([cut.loop_x, cut.top, 1])
        corridors = (_editable_plus(cut, matrix, hollow, cm, protect=True) > 0)
        corridors[int(tip[1]) + round(DISC_CM * cm) + 1 :, :] = False
        changed = (np.abs(eb - lb).max(axis=2) > 40) & corridors
        changed = cv2.morphologyEx(changed.astype(np.uint8), cv2.MORPH_OPEN, np.ones((2, 2), np.uint8)) > 0
        ys, xs = np.nonzero(changed)
        if len(ys):
            low_y = int(ys.max()); low_x = float(xs[ys >= low_y - 2].mean())
            t.chain_low = (int(low_x), low_y)
            t.chain_off_px = round(float(np.hypot(low_x - tip[0], low_y - tip[1])), 1)
        post = (cv2.warpAffine(cut.solid, m32, (FRAME_WIDTH, FRAME_HEIGHT), flags=cv2.INTER_NEAREST) > 127) & ~placed
        post_diff = float(np.abs(_bgr(_open(laid)).astype(np.float32) - pasted.astype(np.float32))[post].mean()) if post.any() else -1
        t.note += f"; post pixels {int(post.sum())}, post diff final vs laid {post_diff:.1f} (full post shows: {'yes' if 0 <= post_diff < 35 else 'no'})"
        t.laid_matrix = t.matrix = matrix.tolist()
        t.body_box = t.laid_box = new_place.box_in_frame(cut.body, m32)
        t.pendant_px = round(float(matrix[0, 0]) * cut.height, 1)
        t.ratio_to_true = round(t.pendant_px / t.true_px, 3)
        ring = cv2.dilate(placed.astype(np.uint8), np.ones((9, 9), np.uint8)).astype(bool) & ~placed
        f = cv2.cvtColor(pasted, cv2.COLOR_BGR2HSV)
        w = cv2.cvtColor(_bgr(_open(laid)), cv2.COLOR_BGR2HSV)
        silver = (f[:, :, 1] < 40) & (f[:, :, 2] > 170)
        was = (w[:, :, 1] < 40) & (w[:, :, 2] > 170)
        t.leftover_share = round(float((silver & ~was & ring).sum() / max(1, ring.sum())), 3)
        (out / "tries.jsonl").open("a").write(json.dumps(asdict(t)) + "\n")
        print(json.dumps({k: v for k, v in asdict(t).items() if "matrix" not in k}))
    return done


def _shift_of(cut: Cut, laid: str, edited: str, matrix: np.ndarray) -> float:
    """How far (px) the edit's pendant sits from the laid one: masked template match in a
    window round the laid place, sizes 0.85-1.15."""
    lay_g = cv2.cvtColor(np.asarray(_open(laid)), cv2.COLOR_RGB2GRAY)
    ed_g = cv2.cvtColor(np.asarray(_open(edited)), cv2.COLOR_RGB2GRAY)
    l, t, r, b = new_place.box_in_frame(cut.body, matrix)
    mask = (cv2.warpAffine(cut.body, matrix, (FRAME_WIDTH, FRAME_HEIGHT), flags=cv2.INTER_NEAREST) > 127).astype(np.uint8)
    tpl, tm = lay_g[t:b, l:r], mask[t:b, l:r]
    reach = 60
    x0, y0 = max(0, l - reach), max(0, t - reach)
    area = ed_g[y0 : b + reach, x0 : r + reach]
    best: tuple[float, float] | None = None
    for size in np.arange(0.85, 1.16, 0.03):
        t2 = cv2.resize(tpl, None, fx=size, fy=size)
        m2 = cv2.resize(tm, None, fx=size, fy=size, interpolation=cv2.INTER_NEAREST)
        res = cv2.matchTemplate(area, t2, cv2.TM_SQDIFF, mask=m2)
        value, _, loc, _ = cv2.minMaxLoc(res)
        score = -value / max(1, int(m2.sum()))
        if best is None or score > best[0]:
            cx, cy = loc[0] + t2.shape[1] / 2 + x0, loc[1] + t2.shape[0] / 2 + y0
            best = (score, float(np.hypot(cx - (l + r) / 2, cy - (t + b) / 2)))
    assert best is not None
    return round(best[1], 1)


TONE_SIGMA_CM = 1.5


def repaste(cut: Cut, t: dict, hollow: Hollow, cm: float, *, tone: bool = True) -> tuple[np.ndarray, int]:
    """B+ again from a try's saved pictures (free): the edit's pixels only in the mask, its
    broad skin tone brought back to the bare picture's (the chain and the shadow stay), then
    the real pendant and its whole bail pasted at the laid place with the app's paste, the
    real shape kept everywhere (agree off, so the drawn skin over the post can't hide it)."""
    matrix = np.float32(t["laid_matrix"])
    region = _editable_plus(cut, matrix, hollow, cm, protect=False) > 0
    bare = _bgr(_open(t["bare"])).astype(np.float32)
    edited = _bgr(_open(t["edited"])).astype(np.float32)
    if tone:
        sigma = TONE_SIGMA_CM * cm
        # Tone stats on skin only: not the pendant (with a margin) and not silver-looking pixels.
        solid = cv2.warpAffine(cut.solid, matrix, (FRAME_WIDTH, FRAME_HEIGHT), flags=cv2.INTER_NEAREST)
        near = cv2.dilate(solid, np.ones((round(0.6 * cm) * 2 + 1,) * 2, np.uint8)) > 127
        hsv = cv2.cvtColor(edited.clip(0, 255).astype(np.uint8), cv2.COLOR_BGR2HSV)
        silver = (hsv[:, :, 1] < 50) & (hsv[:, :, 2] > 150)
        w = (region & ~near & ~silver).astype(np.float32)
        wb = cv2.GaussianBlur(w, (0, 0), sigma)[:, :, None] + 1e-4
        mean_bare = cv2.GaussianBlur(bare * w[:, :, None], (0, 0), sigma) / wb
        mean_edit = cv2.GaussianBlur(edited * w[:, :, None], (0, 0), sigma) / wb
        edited = np.where(region[:, :, None], edited + (mean_bare - mean_edit), edited)
    tuned = save_picture(_rgb(edited.clip(0, 255).astype(np.uint8)), "pf-tuned.png")
    merged, outside = merge_masked(t["bare"], tuned, region)
    pasted, _ = new_place._pasted(cut.own, cut.solid, merged, matrix, whole=True, agree=False, light=_bgr(_open(t["edited"])))
    return pasted, outside


# ---- Variant S, "stand-in": the real product pasted over the picture model's own copy, at the
# true size by the body, its attach point on the copy's. Nothing here names a kind of product:
# with no strand, the attach point falls back to the copy's centre.


@dataclass
class Stand:
    scene: str
    drawing: str
    final: str = ""
    covered: str = ""
    box: tuple[float, float, float, float] | None = None
    stand_px: float | None = None
    true_px: float | None = None
    ratio: float | None = None
    per_cm: float | None = None
    tilt_deg: float | None = None
    attach: tuple[float, float] | None = None
    attach_how: str = ""
    leftover_before: float | None = None
    leftover_after_cover: str = ""
    gap_px: float | None = None
    matrix: list[list[float]] = field(default_factory=list)
    body_box: tuple[int, int, int, int] | None = None
    note: str = ""


def _attach_of(soft: np.ndarray, body: np.ndarray) -> tuple[tuple[float, float] | None, str]:
    """Where a strand meets the body: going up from the body's top, the strand's single run
    just below the row where it first splits in two; None when no strand touches the body."""
    strand = (soft > 127) & ~(body > 127)
    ys, xs = np.nonzero(body > 127)
    top = int(ys.min())
    cx = float(xs[ys <= top + 3].mean())
    count, labels = cv2.connectedComponents(((soft > 127)).astype(np.uint8))
    joined = labels == labels[ys[0], xs[0]]
    strand &= joined
    last = None
    for y in range(top, max(0, top - soft.shape[0]), -1):
        row = np.nonzero(strand[y])[0]
        if len(row) == 0:
            break
        runs = np.split(row, np.nonzero(np.diff(row) > 2)[0] + 1)
        near = [r for r in runs if abs(r.mean() - cx) < soft.shape[1] * 0.25]
        if len(near) >= 2:
            break
        if near:
            last = (float(near[0].mean()), float(y))
    if last is None:
        return None, "no strand"
    return last, "strand meets the copy"


def run_stand_in(scene: str, chat_job: str, drawing: str, photo: str, mm: float, out: Path, bail: bool = True) -> Stand:
    from agents.scene_agent import zoomed_guide

    job = Job.objects.get(pk=chat_job)
    cut = cut_of(photo, bail=bail)
    assert cut.solid is not None
    picture = _open(drawing).resize((FRAME_WIDTH, FRAME_HEIGHT), PIL.Image.Resampling.LANCZOS)
    key = save_picture(picture, "pf-stand-drawing.png")
    s = Stand(scene, key)
    box = zoomed_guide.find_copy_box(job, photo, key)
    if box is None:
        s.note = "copy finder found nothing"
        return s
    s.box = box
    W, H = FRAME_WIDTH, FRAME_HEIGHT
    l, t, r, b = box[0] * W, box[1] * H, box[2] * W, box[3] * H
    side = max(r - l, b - t)
    # A square round the box, grown so the strand above shows.
    cx, cy = (l + r) / 2, (t + b) / 2
    half = side * 0.9
    x0, y0 = int(max(0, cx - half)), int(max(0, cy - half))
    x1, y1 = int(min(W, cx + half)), int(min(H, cy + half))
    crop = picture.crop((x0, y0, x1, y1))
    soft = product_cut_out.run(crop)
    if soft.shape[:2] != (y1 - y0, x1 - x0):
        soft = cv2.resize(soft, (x1 - x0, y1 - y0))
    body = product_cut_out.rigid(soft)
    # Keep the body piece inside the finder's box.
    inbox = np.zeros(body.shape, bool)
    inbox[int(t - y0) : int(b - y0), int(l - x0) : int(r - x0)] = True
    count, labels = cv2.connectedComponents((body > 127).astype(np.uint8))
    best = max(range(1, count), key=lambda i: int(((labels == i) & inbox).sum()), default=None)
    if best is None:
        s.note = "no copy in the box"
        return s
    body = ((labels == best) * 255).astype(np.uint8)
    ys, xs = np.nonzero(body > 127)
    s.stand_px = float(ys.max() - ys.min() + 1)
    attach, how = _attach_of(soft, body)
    if attach is None:
        attach = (float(xs.mean()), float(ys.mean()))
        how = "no strand: the copy's centre"
    s.attach = (attach[0] + x0, attach[1] + y0)
    s.attach_how = how
    # Tilt: the line from the attach point to the copy's centre against the same line in the
    # real cut-out.
    centre = np.array([xs.mean() + x0, ys.mean() + y0])
    ry, rx = np.nonzero(cut.solid > 127)
    real_centre = np.array([rx.mean(), ry.mean()])
    if how.startswith("no strand"):
        tilt = 0.0
        real_attach = real_centre
    else:
        real_attach = np.array([cut.loop_x, float(cut.top)])
        a1 = np.degrees(np.arctan2(*(centre - np.array(s.attach))[::-1]))
        a0 = np.degrees(np.arctan2(*(real_centre - real_attach)[::-1]))
        tilt = float(a1 - a0)
    s.tilt_deg = round(tilt, 1)
    # Size: the true size by the person as drawn; the copy's size when nobody is measured.
    scale = body_measure.person_scale(job, key)
    if isinstance(scale, body_measure.BodyScale):
        s.per_cm = round(scale.per_cm, 2)
        s.true_px = round(mm / 10 * scale.per_cm, 1)
    else:
        s.note += f"no body measure ({scale}); sized to the copy; "
        s.true_px = s.stand_px * cut.height / max(1, (np.nonzero(cut.body > 127)[0].ptp() + 1))
    s.ratio = round(s.true_px / s.stand_px, 3) if s.stand_px else None
    k = s.true_px / cut.height
    rot = cv2.getRotationMatrix2D((0, 0), -tilt, k)  # rotate + scale about the origin
    moved = rot[:, :2] @ real_attach
    rot[:, 2] = np.array(s.attach) - moved
    matrix = rot.astype(np.float32)
    s.matrix = matrix.tolist()
    s.body_box = new_place.box_in_frame(cut.solid, matrix)
    scene_bgr = _bgr(picture)
    # Leftover before the cover: the copy's area outside the real product, against the real area.
    copy_full = np.zeros((H, W), bool)
    copy_full[y0:y1, x0:x1] = body > 127
    real = cv2.warpAffine(cut.solid, matrix, (W, H), flags=cv2.INTER_LINEAR) > 127
    s.leftover_before = round(float((copy_full & ~real).sum() / max(1, real.sum())), 3)
    pasted, leftover = new_place.paste_anyway(cut.own, cut.solid, scene_bgr, matrix)
    if pasted is None:
        s.leftover_after_cover = f"refused by paste_anyway (leftover {leftover:.0%}); plain _pasted used, no cover"
        pasted, _ = new_place._pasted(cut.own, cut.solid, scene_bgr, matrix, whole=True, agree=False)
    else:
        s.leftover_after_cover = f"covered ({leftover:.0%} of the real area)"
    # A few px of the drawn strand stay over the attach point (the strand wraps over the metal).
    if not how.startswith("no strand"):
        strand_full = np.zeros((H, W), bool)
        strand_full[y0:y1, x0:x1] = (soft > 127) & ~(body > 127)
        keep = np.zeros((H, W), np.uint8)
        cv2.circle(keep, (int(s.attach[0]), int(s.attach[1])), max(2, round(0.12 * (s.per_cm or 20))), 1, -1)
        keep = (keep > 0) & strand_full
        pasted[keep] = scene_bgr[keep]
        # Gap: drawn strand's lowest point near the attach against the real loop's top.
        sy, sx = np.nonzero(strand_full)
        if len(sy):
            near = np.hypot(sx - s.attach[0], sy - s.attach[1]) < 3 * (s.per_cm or 20)
            if near.any():
                i = np.argmax(np.where(near, sy, -1))
                loop_top = matrix @ np.float32([cut.loop_x, cut.top, 1])
                s.gap_px = round(float(np.hypot(sx[i] - loop_top[0], sy[i] - loop_top[1])), 1)
    s.final = save_picture(_rgb(pasted), "pf-stand-final.png")
    out.mkdir(parents=True, exist_ok=True)
    (out / "stand.jsonl").open("a").write(json.dumps(asdict(s)) + "\n")
    print(json.dumps({k: v for k, v in asdict(s).items() if k != "matrix"}))
    return s
