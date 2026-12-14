# ruff: noqa
"""The workbench module the Producer's code reads as `bench` (prototype, agents/workbench.py;
taken from the Dec 14 by-hand workbench test's rig, wbbench.py, whose words the agent read).
Runs in agents.workbench_child with cwd = the shot's folder. Every function wraps one of the
app's own steps or is a small helper. Pictures are numpy BGR arrays; the frame is 1080x1920.
Matrices map photo pixels to the frame: 2x3 (move, turn, resize) or 3x3 (perspective)."""

import json, os
import cv2, numpy as np
from django.conf import settings

FRAME = (1080, 1920)
_ctx = json.load(open("context.json"))
shown = []  # pictures queued for the agent to look at (path list)
redraws = {"n": 0}
REDRAWS = int(os.environ.get("WORKBENCH_REDRAWS_LEFT", "2"))


def _job():
    from jobs.models import ProducedItem

    return ProducedItem.objects.get(id=int(_ctx["picture_id"])).job


def _picture_key():
    from jobs.models import ProducedItem

    return ProducedItem.objects.get(id=int(_ctx["picture_id"])).file


def help():
    """Print every function of this module with its arguments and what it does."""
    import inspect

    for name, f in sorted(globals().items()):
        if inspect.isfunction(f) and not name.startswith("_") and f.__module__ == __name__:
            print(f"bench.{name}{inspect.signature(f)}: {(f.__doc__ or '').strip()}")


def _key(n):
    if n == "app-photo":
        return _ctx["pasted_photo_key"]
    return next(p["key"] for p in _ctx["photos"] if p["number"] == int(n))


def photo(n):
    """Shop photo number n, full size."""
    return cv2.imread(next(p["file"] for p in _ctx["photos"] if p["number"] == n))


def cut_out(n):
    """Today's cut-out of shop photo n (the app's cut-out model, product_cut_out.body_of): 0/255
    mask of the product's solid body, the photo's size. Free (runs here, ~1 min the first time)."""
    from jobs import product_cut_out

    if os.path.exists(f"cutout-{n}.png"):
        return cv2.imread(f"cutout-{n}.png", 0)
    if n == "app-photo" and os.path.exists("app-photo-cutout.png"):
        return cv2.imread("app-photo-cutout.png", 0)
    soft, body = product_cut_out.body_of(_key(n))
    cv2.imwrite(f"cutout-{n}.png", body)
    return body


def pieces(n):
    """Shop photo n split into its separate things (the app's split: a vision call names them,
    SAM 3 masks each): list of dicts number, name, product (bool), covered_by, mask (0/255,
    photo size). Paid, cents."""
    from jobs import photo_pieces

    out = []
    for p in photo_pieces.split(_job(), _key(n), int(n)):
        m = cv2.imread(os.path.join(str(settings.MEDIA_ROOT), p.mask), 0)
        out.append(
            dict(number=p.number, name=p.name, product=p.product, covered_by=p.covered_by, mask=m)
        )
    return out


def find_copy(photo_img, body, scene, start):
    """The app's line-up (new_place.find_copy): where the drawing's copy of the cut-out is,
    searching near `start` (2x3). Returns dict(matrix, error_px, points, limit_px, how) or a
    string saying why it failed. The app pastes when error_px <= limit_px."""
    from jobs import new_place

    f, how = new_place.find_copy(photo_img, body, scene, np.asarray(start, np.float64))
    if isinstance(f, str):
        return f
    return dict(
        matrix=np.asarray(f.matrix).tolist(),
        error_px=float(f.error),
        points=int(f.points),
        limit_px=float(new_place.most_error(body, f.matrix)),
        how=how,
    )


def copy_box():
    """The app's copy finder (a vision call, cents): box [left, top, right, bottom] in frame
    pixels where the drawing's copy of the product's main part is, or None."""
    from jobs import copy_finder

    b = copy_finder.locate(
        _job(), _key(_ctx["used_photo"] or "app-photo"), _ctx["drawing_key"] or _picture_key()
    )
    if b is None:
        return None
    return [
        round(b[0] * FRAME[0]),
        round(b[1] * FRAME[1]),
        round(b[2] * FRAME[0]),
        round(b[3] * FRAME[1]),
    ]


def warp(photo_img, body, matrix):
    """Photo and its mask carried into the frame by a 2x3 or 3x3 matrix: (photo_in_frame, mask_in_frame)."""
    M = np.asarray(matrix, np.float64)
    if M.shape == (2, 3):
        M = np.vstack([M, [0, 0, 1]])
    wp = cv2.warpPerspective(photo_img, M, FRAME, flags=cv2.INTER_LINEAR)
    wb = cv2.warpPerspective(body, M, FRAME, flags=cv2.INTER_LINEAR)
    return wp, np.where(wb > 127, 255, 0).astype(np.uint8)


def corners_matrix(body, corners):
    """3x3 matrix sending the mask's box corners (top-left, top-right, bottom-right,
    bottom-left) to the four frame points `corners`."""
    ys, xs = np.where(body > 0)
    src = np.float32(
        [[xs.min(), ys.min()], [xs.max(), ys.min()], [xs.max(), ys.max()], [xs.min(), ys.max()]]
    )
    return cv2.getPerspectiveTransform(src, np.float32(corners)).tolist()


def paste(photo_img, body, scene, matrix):
    """The app's paste (real_paste.pasted, whole=True): the photo's product pixels laid on the
    scene at `matrix`, edge pulled in a pixel and softened, slivers of the drawn copy beside it
    filled from around. A 3x3 matrix is applied by carrying photo and mask into the frame first."""
    from jobs.real_paste import pasted

    M = np.asarray(matrix, np.float64)
    if M.shape == (3, 3):
        photo_img, body = warp(photo_img, body, M)
        M = np.array([[1, 0, 0], [0, 1, 0]], np.float64)
    out, _ = pasted(photo_img, body, scene, M, whole=True)
    return out


def _flat(photo_img, body, matrix):
    M = np.asarray(matrix, np.float64)
    if M.shape == (3, 3):
        photo_img, body = warp(photo_img, body, M)
        M = np.array([[1, 0, 0], [0, 1, 0]], np.float64)
    return photo_img, body, M


def relight(picture, body, matrix):
    """The app's relight (paste_relight.relit_or_plain, fal, ~$0.15): the pasted product relit
    to the picture's light. Returns (picture, what was done in words); the plain picture comes
    back when the relight's own tests refuse it."""
    from jobs import paste_relight

    _, b, M = _flat(np.zeros((body.shape[0], body.shape[1], 3), np.uint8), body, matrix)
    out, said = paste_relight.relit_or_plain(
        job=_job(), picture=picture, solid=b, matrix=M, what="starting picture", covered=None
    )
    return out, said or "relight off"


def seen_product(picture):
    """Where SAM 3 sees the product in a picture (hand_front.seen_mask, fal, cents): 0/255 mask."""
    from jobs import hand_front

    return hand_front.seen_mask(picture, _ctx["shop"])


def lies_on_product(scene, body, matrix):
    """The app's 'what lies on the product' (hand_front.covered_mask): 0/255 mask of where,
    inside the product's place, something in the DRAWING lies on it or is held in front of it
    (fingers, wool, food); None when too little. Paid (SAM 3), cents."""
    from jobs import hand_front

    _, wb = warp(np.zeros((body.shape[0], body.shape[1], 3), np.uint8), body, matrix)
    return hand_front.covered_mask(_job(), scene, wb, _ctx["shop"])


def put_back(picture, scene, mask):
    """The app's put-back (hand_front.put_back): the drawing's pixels back over the picture where
    `mask` (0/255) is set, softened at its edge."""
    from jobs import hand_front

    return hand_front.put_back(picture, scene, mask)


def hand_near(scene, body, matrix):
    """The app's 'hand at the product' (hand_front.hand_at_product): 0/255 mask of drawn hands
    coming to the product's place, or None. Free."""
    from jobs import hand_front

    _, wb = warp(np.zeros((body.shape[0], body.shape[1], 3), np.uint8), body, matrix)
    return hand_front.hand_at_product(scene, wb)


def fix_hand(picture, photo_n, photo_img, body, matrix, hands):
    """The app's hand fix (hand_front.fix_hand, OpenAI picture model, ~$0.1): the hand redrawn
    touching the pasted product, then the real product lined up and pasted again. `hands` is a
    0/255 hand mask (from hand_near or your own). Returns the fixed picture, or a string why
    the pasted picture is kept."""
    from jobs import hand_front

    photo_img, body, M = _flat(photo_img, body, matrix)
    r = hand_front.fix_hand(
        _job(),
        picture,
        hands,
        photo_img,
        body,
        M,
        _key(photo_n),
        _ctx.get("place_and_light") or "",
        _ctx["shop"],
        True,
    )
    return (
        r.pixels
        if isinstance(r, hand_front.HandFix)
        else (r or "hand fix not run: no hand crosses the product")
    )


def redraw(place_and_light, photo_n=None, share=0.5, centre_y=50, centre_x=50):
    """Redraw the scene with the app's picture call (new_place.make, OpenAI, ~$0.2), at most 2
    per case: the shop photo `photo_n` (default: the one used) cut out and laid at `share` of the
    frame's width centred at (centre_x, centre_y) percent, the model drawing `place_and_light`
    around it; then the app's whole paste chain runs. Returns dict(drawing=<file>, app=<file>,
    lined_up, note, found, matrix); the files are saved in this folder."""
    from jobs import new_place

    if redraws["n"] >= REDRAWS:
        return "no redraws left for this case"
    redraws["n"] += 1
    n = photo_n or _ctx["used_photo"] or "app-photo"
    made = new_place.make(
        _job(),
        _key(n),
        place_and_light,
        share,
        centre_y,
        centre_x=centre_x,
        people=(),
        no_people=not _ctx.get("in_scene"),
        product_name=_ctx["shop"],
    )
    M_ = str(settings.MEDIA_ROOT)
    from gateway.models import ModelCall
    import re

    c = (
        ModelCall.objects.filter(purpose=new_place.PURPOSE, job=_job())
        .order_by("-created_at")
        .first()
    )
    o = re.findall(
        r"new_place_real_photo_\w+\.png", json.dumps({k: str(v) for k, v in c.__dict__.items()})
    )
    k = (
        len([f for f in os.listdir(".") if f.startswith("redraw") and f.endswith("-drawing.png")])
        + 1
    )
    cv2.imwrite(
        f"redraw{k}-drawing.png",
        cv2.resize(cv2.imread(f"{M_}/{o[-1]}"), FRAME, interpolation=cv2.INTER_AREA),
    )
    cv2.imwrite(f"redraw{k}-app.png", cv2.resize(cv2.imread(f"{M_}/{made.file}"), FRAME))
    return dict(
        drawing=f"redraw{k}-drawing.png",
        app=f"redraw{k}-app.png",
        lined_up=made.lined_up,
        note=made.note,
        found=made.found,
        matrix=made.matrix,
        laid=list(made.placed.__dict__.values())
        if hasattr(made.placed, "__dict__")
        else str(made.placed),
    )


# helpers
def load(name, gray=False):
    return cv2.imread(name, 0 if gray else cv2.IMREAD_COLOR)


def save(img, name):
    cv2.imwrite(name, img)
    return name


def zoom(img, box, least=768):
    """Crop around box [left, top, right, bottom] (2x its size) and enlarge to at least `least` px."""
    l, t, r, b = box
    cx, cy = (l + r) / 2, (t + b) / 2
    w, h = max(r - l, 40) * 2, max(b - t, 40) * 2
    c = img[
        int(max(0, cy - h / 2)) : int(min(img.shape[0], cy + h / 2)),
        int(max(0, cx - w / 2)) : int(min(img.shape[1], cx + w / 2)),
    ]
    k = max(1.0, least / max(c.shape[:2]))
    return cv2.resize(c, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)


def side_by_side(*imgs, height=960):
    out = []
    for i in imgs:
        i = cv2.cvtColor(i, cv2.COLOR_GRAY2BGR) if i.ndim == 2 else i
        out.append(cv2.resize(i, (int(i.shape[1] * height / i.shape[0]), height)))
    return np.hstack(out)


def show(img_or_file, label=""):
    """Queue a picture (array or file name) to be shown to you with this tool call's answer (at most 4 per call)."""
    if not isinstance(img_or_file, str):
        img_or_file = save(img_or_file, f"shown-{len(os.listdir('.'))}.png")
    shown.append((img_or_file, label))
