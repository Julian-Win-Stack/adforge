"""Prototype (prototype/agent-hands, Julian's go Dec 14 2026 10:43 AM PT): the Producer's hands on
a pasted product.

When the app's paste of the shop's real product goes wrong, the Producer's only move used to be a
new drawing. Here it gets:

1. A close-up of the product in every picture whose product was pasted by code, beside the shop
   photo it came from (`close_up`, shown by `draw_starting_picture.result`).
2. `run_python`: its own code on one shot's files, with the app's paste steps as functions
   (`agents/workbench_child.py`), run in a child process with a time and memory limit.
3. `use_workbench_picture`: the workbench's picture becomes the shot's starting picture. The
   hand-back names where every product piece came from; code composes those pieces from the
   shop photos last, so the product's pixels are the shop's by construction.

Throwaway prototype code: rebuilt properly with `implement` if Julian approves it. The child
still has the app's settings loaded (keys in `settings`); a build for main needs the keys out of
its reach and no network but the paid steps it calls through the parent.
"""

import json
import logging
import os
import select
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from pydantic import BaseModel, Field

from adforge import file_store
from chat import messages
from chat.models import Message
from gateway.models import ModelCall
from gateway.types import Image
from jobs import library_items, notices, product_cut_out, real_paste, real_photo
from jobs.assembly import FRAME_HEIGHT, FRAME_WIDTH
from jobs.models import ProducedItem, Scene, SceneAgentRun, SceneStep

from . import one_agent_scenes, step_signals
from .loop import Refused, ToolResult
from .models import ToolCall
from .producer_common import AdTool, _a_planned_scene
from jobs import cut_and_send

from .scene_agent import new_place_photo
from .scene_agent.draw_starting_picture import current_picture, keep_picture, result
from .scene_agent.photos import SelectedPhoto
from .scene_agent.picture_check import PICTURE_HEIGHT, PRODUCT_HEIGHT, REAL_PRODUCT, check

logger = logging.getLogger(__name__)

FRAME = (FRAME_WIDTH, FRAME_HEIGHT)
# Brief: 14 workbench calls (run_python and the hand-back) and 2 redraws a shot.
MOST_CALLS = 14
MOST_REDRAWS = 2
SECONDS = int(os.environ.get("WORKBENCH_SECONDS", "420"))
# The cut-out model alone peaks near 7 GB.
MOST_MEMORY_GB = float(os.environ.get("WORKBENCH_MEMORY_GB", "11"))
MOST_SHOWN = 4
ROOT = Path(os.environ.get("WORKBENCH_ROOT", Path(tempfile.gettempdir()) / "adforge-workbench"))
TOOLS = ("run_python", "use_workbench_picture")
BACKEND = Path(__file__).resolve().parent.parent

# Facts told at the tools (no rule, no refusal; AGENTS.md "What the Producer is told").
FACTS = (
    "What you hand back with use_workbench_picture is what gets filmed. The product's pixels "
    "must be the shop's own photo pixels: a drawing model's product is what this workbench "
    "replaces, because its details are often wrong. A product's pieces should sit the way one "
    "shop photo shows them: a box half open, built from a closed box and a lid from another "
    "photo, has only the shop's pixels but shows a state the shop never showed. Mirroring the "
    "product turns its print and engraving backwards; mirroring the drawn scene around it is "
    "fine. Where a hand touches the product, a finger or thumb on the product's front reads as "
    "holding it; a product hanging in front of a hand does not."
)


# ----- the close-up -----


def close_up(made: ProducedItem) -> Image | None:
    """The product in `made` at about 1:1 (enlarged when small) beside the shop photo it was
    pasted from, cropped to the product; None when code did not paste it. Kept once made."""
    sent = made.sent or {}
    if key := sent.get("close_up"):
        return Image(label=f"Close-up of starting picture {made.pk}", key=str(key))
    if not new_place_photo.holds_paste(made):
        return None
    form = sent.get("form") or {}
    try:
        body = product_cut_out.open_mask(str(form["body_mask"]))
        photo = real_paste_bgr(str(form["pasted_photo"]))
        picture = cv2.imdecode(np.frombuffer(file_store.read(made.file), np.uint8), 1)
        picture = cv2.resize(picture, FRAME, interpolation=cv2.INTER_AREA)
        matrix = np.asarray(form["matrix"], np.float64)
        sheet = sheet_of(picture, photo, body, matrix)
    except Exception as error:  # a close-up never stops the answer
        logger.warning("close-up of picture %s failed: %s", made.pk, error)
        notices.post_notice(
            made.job,
            notices.WORKBENCH_CLOSE_UP_FAILED,
            f"Scene {made.scene.number if made.scene else '?'}: no close-up of starting picture "
            f"{made.pk}: {error}",
            Message.Level.PROBLEM,
        )
        return None
    ok, data = cv2.imencode(".jpg", sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])
    key = file_store.save(f"workbench/close-up-{made.pk}.jpg", data.tobytes())
    ProducedItem.objects.filter(pk=made.pk).update(sent={**sent, "close_up": key})
    made.sent = {**sent, "close_up": key}
    return Image(label=f"Close-up of starting picture {made.pk}", key=key)


def real_paste_bgr(key: str) -> np.ndarray:
    picture = real_photo.opened(key)
    return cv2.cvtColor(np.asarray(picture), cv2.COLOR_RGB2BGR)


def sheet_of(
    picture: np.ndarray, photo: np.ndarray, body: np.ndarray, matrix: np.ndarray
) -> np.ndarray:
    """Left: the picture around the pasted product; right: the photo around the product."""
    m3 = matrix if matrix.shape == (3, 3) else np.vstack([matrix, [0, 0, 1]])
    ys, xs = np.where(body > 127)
    if not len(xs):
        raise ValueError("the pasted mask is empty")
    corners = np.float64(
        [
            [xs.min(), ys.min(), 1],
            [xs.max(), ys.min(), 1],
            [xs.max(), ys.max(), 1],
            [xs.min(), ys.max(), 1],
        ]
    )
    moved = corners @ m3.T
    moved = moved[:, :2] / moved[:, 2:3]
    left = crop(picture, moved[:, 0].min(), moved[:, 1].min(), moved[:, 0].max(), moved[:, 1].max())
    right = crop(photo, xs.min(), ys.min(), xs.max(), ys.max())
    height = max(512, min(900, left.shape[0]))
    parts = [
        cv2.resize(
            p,
            (max(1, round(p.shape[1] * height / p.shape[0])), height),
            interpolation=cv2.INTER_CUBIC if p.shape[0] < height else cv2.INTER_AREA,
        )
        for p in (left, right)
    ]
    gap = np.full((height, 12, 3), 255, np.uint8)
    return np.hstack([parts[0], gap, parts[1]])


def crop(img: np.ndarray, left: float, top: float, right: float, bottom: float) -> np.ndarray:
    w, h = right - left, bottom - top
    pad = 0.2 * max(w, h, 40)
    l, t = int(max(0, left - pad)), int(max(0, top - pad))
    r, b = int(min(img.shape[1], right + pad)), int(min(img.shape[0], bottom + pad))
    if r <= l or b <= t:
        raise ValueError("the product lies outside the picture")
    return img[t:b, l:r]


# ----- the workbench folder -----


def folder_for(scene: Scene, picture: ProducedItem) -> Path:
    return ROOT / f"job{scene.job_id}-scene{scene.number}" / f"picture{picture.pk}"


def state_path(scene: Scene) -> Path:
    return ROOT / f"job{scene.job_id}-scene{scene.number}.state.json"


def read_state(scene: Scene) -> dict[str, Any]:
    path = state_path(scene)
    return json.loads(path.read_text()) if path.exists() else {"redraws": 0}


def drawing_of(picture: ProducedItem) -> str | None:
    """The picture model's drawing the picture was pasted on: the newest picture the model
    made for the tool call that made it."""
    if picture.step is None:
        return None
    for call in ModelCall.objects.filter(
        tool_call_id=picture.step.tool_call_id, outcome=ModelCall.Outcome.SUCCEEDED
    ).order_by("-created_at"):
        file = (call.output or {}).get("file") if isinstance(call.output, dict) else None
        if (
            file
            and str(file).endswith((".png", ".jpg", ".jpeg", ".webp"))
            and file_store.exists(str(file))
        ):
            return str(file)
    return None


def write_frame(key: str, path: Path) -> None:
    pixels = cv2.imdecode(np.frombuffer(file_store.read(key), np.uint8), 1)
    cv2.imwrite(str(path), cv2.resize(pixels, FRAME, interpolation=cv2.INTER_AREA))


def prepared(scene: Scene, picture: ProducedItem) -> Path:
    """The shot's workbench folder: drawing.png, app.png (the picture), every shop photo
    upright with its label, the photo code pasted from and its cut-out, context.json."""
    folder = folder_for(scene, picture)
    if (folder / "context.json").exists():
        return folder
    folder.mkdir(parents=True, exist_ok=True)
    form = (picture.sent or {}).get("form") or {}
    job = scene.job
    write_frame(picture.file, folder / "app.png")
    drawing = drawing_of(picture)
    write_frame(drawing or picture.file, folder / "drawing.png")
    photos = []
    for item in library_items.originals(job):
        try:
            upright = real_paste_bgr(item.file)
        except Exception:  # an unreadable photo is left out, and listed so
            photos.append(
                {"number": item.number, "label": item.display_label, "file": None, "key": item.file}
            )
            continue
        name = f"photo-{item.number}.png"
        cv2.imwrite(str(folder / name), upright)
        photos.append(
            {"number": item.number, "label": item.display_label, "file": name, "key": item.file}
        )
    if form.get("pasted_photo"):
        cv2.imwrite(str(folder / "app-photo.png"), real_paste_bgr(str(form["pasted_photo"])))
    if form.get("body_mask"):
        cv2.imwrite(
            str(folder / "app-photo-cutout.png"), product_cut_out.open_mask(str(form["body_mask"]))
        )
    context = {
        "picture_id": picture.pk,
        "job_id": job.pk,
        "scene": scene.number,
        "shop": job.product.product_name if job.product_id else "product",
        "photos": photos,
        "used_photo": form.get("real_photo"),
        "pasted_photo_key": form.get("pasted_photo"),
        "matrix": form.get("matrix"),
        "place_and_light": form.get("place_and_light") or "",
        "in_scene": bool(form.get("in_scene")),
        "drawing_key": drawing,
        "drawing_is_picture": drawing is None,
    }
    (folder / "context.json").write_text(json.dumps(context, indent=1, default=str))
    return folder


def files_line(folder: Path) -> str:
    names = sorted(p.name for p in folder.iterdir() if not p.name.startswith(("_", ".")))
    return ", ".join(names)


# ----- running code -----


def run_child(folder: Path, code: str, redraws_left: int) -> dict[str, Any]:
    """Run `code` in a child process in `folder`: its answer (out, shown, error, redraws)."""
    env = {k: v for k, v in os.environ.items()}
    env["WORKBENCH_REDRAWS_LEFT"] = str(redraws_left)
    # The child reads the same database and files as this process (a test's too).
    from django.conf import settings

    db = settings.DATABASES["default"]
    env["DATABASE_URL"] = (
        f"postgres://{db['USER']}:{db['PASSWORD']}@{db['HOST'] or 'localhost'}:{db['PORT'] or 5432}/{db['NAME']}"
    )
    env["MEDIA_ROOT"] = str(settings.MEDIA_ROOT)
    process = subprocess.Popen(
        [sys.executable, "-m", "agents.workbench_child", str(folder)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=str(BACKEND),
        env=env,
        text=True,
        start_new_session=True,
    )
    assert process.stdin is not None and process.stdout is not None
    process.stdin.write(json.dumps({"code": code}) + "\n")
    process.stdin.close()
    started = time.monotonic()
    stopped = ""
    while True:
        if time.monotonic() - started > SECONDS:
            stopped = f"The code ran past {SECONDS} s and was stopped; files it saved are kept."
            break
        if rss_gb(process.pid) > MOST_MEMORY_GB:
            stopped = f"The code used more than {MOST_MEMORY_GB:g} GB of memory and was stopped."
            break
        ready, _, _ = select.select([process.stdout], [], [], 0.5)
        if ready:
            line = process.stdout.readline()
            if not line:
                stopped = "The code's process ended without an answer."
                break
            if line.startswith("@@ANSWER@@"):
                process.wait(timeout=30)
                return dict(json.loads(line[len("@@ANSWER@@") :]))
    try:
        os.killpg(process.pid, 9)
    except OSError:
        pass
    process.wait()
    return {"out": "", "shown": [], "error": stopped, "redraws": 0, "stopped": True}


def rss_gb(pid: int) -> float:
    """Resident memory of `pid` and its children, in GB (Linux /proc)."""
    total = 0
    try:
        pids = [pid] + [
            int(p) for p in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
        ]
    except OSError:
        return 0.0
    for each in pids:
        try:
            for line in Path(f"/proc/{each}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    total += int(line.split()[1])
        except OSError:
            pass
    return total / 1e6


def calls_on(scene: Scene, picture: ProducedItem, *, count: bool = True) -> int:
    """Workbench calls already made on `picture` (a shot's starting picture); counts this one."""
    state = read_state(scene)
    calls = state.setdefault("calls", {})
    used = int(calls.get(str(picture.pk), 0))
    if count and used < MOST_CALLS:
        calls[str(picture.pk)] = used + 1
        ROOT.mkdir(parents=True, exist_ok=True)
        state_path(scene).write_text(json.dumps(state))
    return used


def shot_picture(scene: Scene, number: int | None) -> ProducedItem:
    pictures = scene.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).exclude(file="")
    picture = (
        pictures.filter(pk=number).first()
        if number is not None
        else pictures.order_by("-created_at", "-pk").first()
    )
    if picture is None:
        raise Refused(
            "Name a starting picture of this scene."
            if number is not None
            else "This scene has no starting picture yet."
        )
    return picture


class RunPython(AdTool):
    __doc__ = (
        "Workbench for one shot's starting picture: runs your Python code in a folder holding "
        "that picture's files (drawing.png = the picture model's drawing, app.png = the "
        "picture, photo-<n>.png = every shop photo upright at full size, app-photo.png and "
        "app-photo-cutout.png = the photo code pasted from and its cut-out, context.json), and "
        "answers with what it printed, any error, and up to 4 pictures you queued with "
        "bench.show(...). numpy (np), OpenCV (cv2), PIL and `bench` are there; `bench` wraps "
        "the app's own paste steps (cut_out, pieces, find_copy, copy_box, warp, corners_matrix, "
        "paste, relight, seen_product, lies_on_product, put_back, hand_near, fix_hand, "
        "redraw, and the helpers load, save, zoom, side_by_side, show): print bench.help() for "
        "each one's arguments and cost. Names you set (arrays, numbers, text), your imports and "
        "your functions stay for your next call on the same picture; files stay too. Each call runs at most "
        f"{SECONDS // 60} minutes. A starting picture has {MOST_CALLS} workbench calls (run_python and "
        f"use_workbench_picture together) and {MOST_REDRAWS} redraws. " + FACTS
    )

    name = "run_python"
    scene: int
    picture: int | None = Field(
        default=None, description="The starting picture to work on. Null: the scene's latest."
    )
    code: str = Field(description="Python code to run in the shot's workbench folder.")

    def run(self, call: ToolCall) -> str | ToolResult:
        if not self.code.strip():
            raise Refused("Write the code to run.")
        scene = _a_planned_scene(call, self.scene, ad=self.ad)
        picture = shot_picture(scene, self.picture)
        used = calls_on(scene, picture)
        if used >= MOST_CALLS:
            raise Refused(
                f"Starting picture {picture.pk} has used its {MOST_CALLS} workbench calls."
            )
        folder = prepared(scene, picture)
        state = read_state(scene)
        drawn = f"redraws-{picture.pk}"
        answer = run_child(folder, self.code, MOST_REDRAWS - int(state.get(drawn, 0)))
        if answer.get("redraws"):
            state = read_state(scene)
            state[drawn] = int(state.get(drawn, 0)) + int(answer["redraws"])
            state_path(scene).write_text(json.dumps(state))
        if answer.get("stopped"):
            notices.post_notice(
                scene.job,
                notices.WORKBENCH_CODE_STOPPED,
                f"Scene {scene.number}, picture {picture.pk}: {answer['error']}",
                Message.Level.PROBLEM,
                scene=scene.number,
            )
        text = (answer.get("out") or "(nothing printed)")[-6000:]
        if answer.get("error"):
            text += f"\nERROR:\n{answer['error']}"
        left = MOST_CALLS - used - 1
        text += (
            f"\n(Workbench folder of starting picture {picture.pk}: {files_line(folder)}. "
            f"{left} workbench calls and {MOST_REDRAWS - int(state.get(drawn, 0))} redraws "
            "left for this picture.)"
        )
        pictures = []
        for name, label in list(answer.get("shown") or [])[:MOST_SHOWN]:
            path = folder / name
            if not path.exists():
                continue
            pixels = cv2.imread(str(path))
            if pixels is None:
                continue
            longest = max(pixels.shape[:2])
            if longest > 1600:
                k = 1600 / longest
                pixels = cv2.resize(pixels, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
            ok, data = cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, 88])
            key = file_store.save(
                f"workbench/shown-{scene.job_id}-{scene.number}.jpg", data.tobytes()
            )
            pictures.append(Image(label=label or name, key=key))
        call.pictures = [{"label": p.label, "key": p.key} for p in pictures]
        call.save(update_fields=["pictures"])
        return ToolResult(text, pictures) if pictures else text


# ----- handing back -----


class Piece(BaseModel):
    photo: str = Field(
        description="Where this piece's pixels come from: a shop photo's number, or 'app-photo' "
        "for app-photo.png."
    )
    mask: str = Field(
        description="File name in the workbench folder of the 0/255 mask of this piece's "
        "pixels, in that photo's own pixels."
    )
    matrix: list[list[float]] = Field(
        description="The 2x3 or 3x3 matrix taking that photo's pixels to the 1080x1920 frame."
    )


class UseWorkbenchPicture(AdTool):
    __doc__ = (
        "Make a workbench picture (run_python) the shot's starting picture, or hand back 'none' "
        "with why. Name where every product piece in it came from (photo, mask, matrix): code "
        "lays those photo pixels over your picture last, taking your picture's broad light "
        "and colour there as the app's own paste does (never its detail), except where on_top marks "
        "something lying on the product (fingers, food, wool) that stays from your picture. "
        "So the product's pixels in the saved picture are the shop photo's. " + FACTS
    )

    name = "use_workbench_picture"
    scene: int
    picture: int | None = Field(
        default=None, description="The starting picture whose workbench you used. Null: the latest."
    )
    file: str = Field(
        description="File name in the workbench folder of your 1080x1920 picture, or 'none'."
    )
    what_was_wrong: str = Field(description="What was wrong with the app's picture, in a sentence.")
    pieces: list[Piece] = Field(
        default_factory=list,
        description="Every product piece in your picture and where it came from.",
    )
    on_top: str | None = Field(
        default=None,
        description="File name of a 0/255 frame-sized mask of what lies on or in front of the "
        "product in your picture and stays as it is.",
    )
    reason: str | None = Field(
        default=None, description="With 'none': why, and what the shot needs instead."
    )

    def run(self, call: ToolCall) -> str | ToolResult:
        if not self.what_was_wrong.strip():
            raise Refused("Say what was wrong with the app's picture.")
        scene = _a_planned_scene(call, self.scene, ad=self.ad)
        picture = shot_picture(scene, self.picture)
        folder = folder_for(scene, picture)
        if self.file.strip().lower() != "none" and calls_on(scene, picture) >= MOST_CALLS:
            raise Refused(
                f"Starting picture {picture.pk} has used its {MOST_CALLS} workbench calls."
            )
        if self.file.strip().lower() == "none":
            if not (self.reason or "").strip():
                raise Refused("Say why no picture is right, and what the shot needs instead.")
            notices.post_notice(
                scene.job,
                notices.WORKBENCH_NONE,
                f"Scene {scene.number}, picture {picture.pk}: the Producer handed back no "
                f"picture. Wrong: {self.what_was_wrong} Why: {self.reason}",
                Message.Level.INFO,
                scene=scene.number,
            )
            return f"Noted: no workbench picture for scene {scene.number}. The starting picture is unchanged."
        if not self.pieces:
            raise Refused("Name every product piece in the picture: its photo, mask and matrix.")
        path = folder / Path(self.file).name
        base = cv2.imread(str(path)) if path.exists() else None
        if base is None:
            raise Refused(
                f"There is no picture {self.file} in the workbench folder of picture {picture.pk}."
            )
        if base.shape[:2] != (FRAME[1], FRAME[0]):
            base = cv2.resize(base, FRAME, interpolation=cv2.INTER_AREA)
        on_top = None
        if self.on_top:
            on_top = cv2.imread(str(folder / Path(self.on_top).name), 0)
            if on_top is None:
                raise Refused(f"There is no mask {self.on_top} in the workbench folder.")
            on_top = cv2.resize(on_top, FRAME, interpolation=cv2.INTER_NEAREST)
        form = (picture.sent or {}).get("form") or {}
        composed, record, said = compose(scene, folder, base, self.pieces, on_top, form)
        return self._keep(call, scene, picture, composed, record, said)

    def _keep(
        self,
        call: ToolCall,
        scene: Scene,
        picture: ProducedItem,
        composed: np.ndarray,
        record: dict[str, Any],
        said: list[str],
    ) -> ToolResult:
        ok, data = cv2.imencode(".png", composed)
        key = file_store.save(
            f"workbench/starting-{scene.job_id}-{scene.number}.png", data.tobytes()
        )
        with transaction.atomic():
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad, needs_clip=False)
            one_agent_scenes.require_idle_scene(scene)
            run, filing = one_agent_scenes.run_for_making(call, scene)
            step = one_agent_scenes.start_making_step(
                call,
                scene,
                SceneStep.Kind.DRAW_SCENE_PICTURE,
                run=run,
                note=f"Workbench picture: {self.what_was_wrong}",
                enqueue=False,
                filing=filing,
            )
            window = call.scene_run if run is None else run
            if window is None:
                window = SceneAgentRun.objects.get(pk=ToolCall.objects.get(pk=call.pk).scene_run_id)
            numbers = [int(p.photo) for p in self.pieces if p.photo.isdigit()]
            originals = {item.number: item for item in library_items.originals(scene.job)}
            photos = [
                SelectedPhoto(
                    file=originals[n].file,
                    line="Image 1: the shop's own product photo",
                    library_number=n,
                    original_file=originals[n].file,
                )
                for n in dict.fromkeys(numbers)
                if n in originals
            ] or [
                SelectedPhoto(file=str(form_key), line="Image 1: the shop's own product photo")
                for form_key in [record["pasted_photo"]]
            ]
            colour = cut_and_send.planned_colour(scene)
            ruling = check(
                scene.job,
                key,
                photos,
                scene_step=step,
                colour=colour,
                starting=scene,
                making="starting picture",
            )
            ruling = {
                **new_place_photo.held(ruling),
                REAL_PRODUCT: True,
                PRODUCT_HEIGHT: record["body_box"][3] - record["body_box"][1],
                PICTURE_HEIGHT: FRAME_HEIGHT,
            }
            told = [
                f"{new_place_photo.WHICH_PRODUCT}the shop photos' own pixels ("
                + ", ".join(record["sources"])
                + "), laid by code from your workbench hand-back.",
                *said,
            ]
            made = keep_picture(
                call,
                key,
                prompt=f"Workbench hand-back: {self.what_was_wrong}",
                ruling=ruling,
                photos=photos,
                colour=colour,
                form={
                    "real_photo": numbers[0]
                    if numbers
                    else (picture.sent or {}).get("form", {}).get("real_photo"),
                    "how": "workbench",
                    "workbench": True,
                    "from_picture": picture.pk,
                    "what_was_wrong": self.what_was_wrong,
                    "lined_up": True,
                    "pieces": record["pieces"],
                    "matrix": record["matrix"],
                    "body_mask": record["body_mask"],
                    "pasted_photo": record["pasted_photo"],
                    "body_box": record["body_box"],
                    "place_and_light": ((picture.sent or {}).get("form") or {}).get(
                        "place_and_light"
                    ),
                    "in_scene": ((picture.sent or {}).get("form") or {}).get("in_scene"),
                },
                previous_picture=current_picture(call),
                window=window,
                step=step,
                code_changes=tuple(told),
            )
            # Its own cap, not the starting-picture limit.
            SceneAgentRun.objects.filter(pk=window.pk).update(
                starting_pictures=F("starting_pictures") - 1
            )
            step.status = SceneStep.Status.FINISHED
            step.finished_at = timezone.now()
            step.save(update_fields=["status", "finished_at"])
        messages.add(
            call.session,
            role=Message.Role.AGENT,
            carrying=one_agent_scenes.shown(step, made),
            step=step_signals.signal(step, Message.StepState.MADE),
        )
        answer = result(made)
        call.result, call.answer = answer.text, "made"
        call.pictures = [{"label": p.label, "key": p.key} for p in answer.pictures]
        call.save(update_fields=["result", "answer", "pictures"])
        return answer


def compose(
    scene: Scene,
    folder: Path,
    base: np.ndarray,
    pieces: list[Piece],
    on_top: np.ndarray | None,
    form: dict[str, Any],
) -> tuple[np.ndarray, dict[str, Any], list[str]]:
    """`base` with every piece's photo pixels laid over it last: the photo read from the
    library (never from the workbench folder), its mask from the folder, its broad brightness
    taken from `base`, its edge softened a pixel; `on_top` keeps base's pixels."""
    originals = {item.number: item for item in library_items.originals(scene.job)}
    out = base.astype(np.float32)
    whole = np.zeros(FRAME[::-1], np.uint8)
    said, records, sources = [], [], []
    biggest: tuple[int, dict[str, Any]] | None = None
    for i, piece in enumerate(pieces, 1):
        if piece.photo.strip().lower() == "app-photo":
            key = form.get("pasted_photo")
            if not key:
                raise Refused(f"Piece {i}: this picture has no app-photo.")
            label = "app-photo"
        elif piece.photo.strip().isdigit() and int(piece.photo) in originals:
            key = originals[int(piece.photo)].file
            label = f"photo {int(piece.photo)}"
        else:
            raise Refused(f"Piece {i}: {piece.photo} is not a shop photo number or 'app-photo'.")
        photo = real_paste_bgr(str(key))
        mask = cv2.imread(str(folder / Path(piece.mask).name), 0)
        if mask is None:
            raise Refused(f"Piece {i}: there is no mask {piece.mask} in the workbench folder.")
        if mask.shape[:2] != photo.shape[:2]:
            raise Refused(
                f"Piece {i}: mask {piece.mask} is {mask.shape[1]}x{mask.shape[0]}, but {label} is "
                f"{photo.shape[1]}x{photo.shape[0]}; the mask must be in the photo's own pixels."
            )
        m = np.asarray(piece.matrix, np.float64)
        if m.shape == (2, 3):
            m = np.vstack([m, [0, 0, 1]])
        if m.shape != (3, 3):
            raise Refused(f"Piece {i}: the matrix must be 2x3 or 3x3.")
        if np.linalg.det(m[:2, :2]) < 0:
            said.append(
                f"Piece {i} ({label}) is mirrored by its matrix, so its print reads backwards."
            )
        binary = np.where(mask > 127, 255, 0).astype(np.uint8)
        # As the app's paste: a product laid much smaller is shrunk with averaging first.
        scale = float(np.sqrt(abs(np.linalg.det(m[:2, :2]))))
        if scale < real_paste.PRE_SHRINK:
            photo = cv2.resize(photo, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            binary = cv2.resize(binary, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            m_used = m @ np.diag([1 / scale, 1 / scale, 1.0])
        else:
            m_used = m
        warped = cv2.warpPerspective(photo, m_used, FRAME, flags=cv2.INTER_LANCZOS4)
        warped = warped.astype(np.float32)
        wmask = cv2.warpPerspective(binary, m_used, FRAME, flags=cv2.INTER_LINEAR)
        solid = wmask > 127
        if solid.sum() < 50:
            raise Refused(f"Piece {i}: its matrix lays it (almost) outside the frame.")
        # Broad light from the hand-back picture, as the app's own paste takes it from the
        # drawing (real_paste.pasted): a low-pass shift in Lab, so the fine detail stays the
        # photo's. Brightness is taken whole, colour at the app paste's strength.
        spread = max(10.0, FRAME_WIDTH * real_paste.LIGHT_SPREAD)
        keep = solid.astype(np.float32)[..., None]
        weight = cv2.GaussianBlur(keep, (0, 0), spread)[..., None] + 1e-3
        base_lab = cv2.cvtColor(base, cv2.COLOR_BGR2LAB).astype(np.float32)
        photo_lab = cv2.cvtColor(np.clip(warped, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB)
        photo_lab = photo_lab.astype(np.float32)
        shift = (
            cv2.GaussianBlur(base_lab * keep, (0, 0), spread)
            - cv2.GaussianBlur(photo_lab * keep, (0, 0), spread)
        ) / weight
        shift *= np.float32([1.0, real_paste.LIGHT_STRENGTH, real_paste.LIGHT_STRENGTH])
        lit_lab = np.clip(photo_lab + shift, 0, 255)
        lit = cv2.cvtColor(lit_lab.astype(np.uint8), cv2.COLOR_LAB2BGR).astype(np.float32)
        alpha = cv2.GaussianBlur(
            cv2.erode(wmask, np.ones((3, 3), np.uint8)).astype(np.float32) / 255, (0, 0), 1.0
        )
        if on_top is not None:
            alpha = alpha * (1 - cv2.GaussianBlur((on_top > 127).astype(np.float32), (0, 0), 1.0))

        def detail(p: np.ndarray) -> np.ndarray:
            return p - cv2.GaussianBlur(p, (0, 0), 2.0)

        inner = cv2.erode(solid.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
        if on_top is not None:
            inner &= on_top <= 127
        differ = (
            float(np.abs(detail(lit) - detail(base.astype(np.float32)))[inner].mean())
            if inner.any()
            else 0.0
        )
        if differ > 6:
            said.append(
                f"Piece {i} ({label}): the fine detail of your picture where it lies differed "
                f"from its photo's ({differ:.0f} levels on average); the saved picture shows the "
                "photo's pixels there."
            )
        out = out * (1 - alpha[..., None]) + lit * alpha[..., None]
        whole |= solid.astype(np.uint8) * 255
        mask_key = product_cut_out.save_mask(
            np.where(mask > 127, 255, 0).astype(np.uint8), "workbench/piece-mask.png"
        )
        rec = {
            "photo": label,
            "pasted_photo": str(key),
            "body_mask": mask_key,
            "matrix": m.tolist(),
            "light_shift": [round(float(v), 1) for v in shift[solid].mean(axis=0)],
            "detail_differed": round(differ, 1),
        }
        records.append(rec)
        sources.append(f"piece {i} from {label}")
        if biggest is None or solid.sum() > biggest[0]:
            biggest = (int(solid.sum()), rec)
    assert biggest is not None
    ys, xs = np.where(whole > 0)
    # Later steps (an edit's paste-again, the close-up) read one photo, mask and 2x3 matrix: the
    # biggest piece carried into the frame, so a 3x3 matrix needs no special case there.
    main = biggest[1]
    m = np.asarray(main["matrix"], np.float64)
    main_photo = cv2.warpPerspective(
        real_paste_bgr(main["pasted_photo"]), m, FRAME, flags=cv2.INTER_LINEAR
    )
    main_mask = cv2.warpPerspective(
        product_cut_out.open_mask(main["body_mask"]), m, FRAME, flags=cv2.INTER_LINEAR
    )
    ok, data = cv2.imencode(".png", main_photo)
    record = {
        "pieces": records,
        "sources": sources,
        "pasted_photo": file_store.save("workbench/main-piece.png", data.tobytes()),
        "body_mask": product_cut_out.save_mask(
            np.where(main_mask > 127, 255, 0).astype(np.uint8), "workbench/main-piece-mask.png"
        ),
        "matrix": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        "body_box": [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())],
    }
    return np.clip(out, 0, 255).astype(np.uint8), record, said
