"""What the video API was sent for a clip, read back so a redone clip can be compared with
the saved one (`bench_redo --what clip`).

A clip's request is two records: what the app built for it (`ProducedItem.sent`, a
jobs.library.SentList) and what the video model was asked (the `make_broll_clip` ModelCall's
handoff, a gateway.types.BrollClipHandoff). The handoff is found through the clip's file: the
`collect_broll_clip` call that fetched the file names the video id the `make_broll_clip` call
was given."""

import difflib
from dataclasses import dataclass
from typing import Any

from gateway.models import ModelCall
from jobs.models import ProducedItem

from .run_folder import Check

MAKING = "make_broll_clip"
COLLECTING = "collect_broll_clip"
# Row ids inside the sent list: a copy of the chat has its own, so they always differ.
ROW_IDS = ("scene_run", "failed_end_picture_id")


@dataclass(frozen=True)
class ClipRequest:
    """A clip's prompt, and every other setting it was sent with, by name."""

    prompt: str
    settings: dict[str, Any]


def _asked(clip: ProducedItem) -> ModelCall | None:
    """The succeeded call that asked the video model for `clip`."""
    calls = clip.job.model_calls.filter(outcome=ModelCall.Outcome.SUCCEEDED)
    fetched = calls.filter(purpose=COLLECTING, output__file=clip.file).order_by("-pk").first()
    if fetched is None or not isinstance(fetched.handoff, dict):
        return None
    return (
        calls.filter(purpose=MAKING, output__video_id=fetched.handoff.get("video_id"))
        .order_by("-pk")
        .first()
    )


def request_of(clip: ProducedItem) -> ClipRequest | None:
    """`clip`'s request, or None when neither record was kept (such as a clip made before
    either existed)."""
    asked = _asked(clip)
    handoff: dict[str, Any] = dict(asked.handoff) if asked is not None else {}
    sent: dict[str, Any] = dict(clip.sent or {})
    if not handoff and not sent:
        return None
    prompt = str(handoff.pop("prompt", None) or sent.get("prompt") or "")
    sent.pop("prompt", None)
    for row_id in ROW_IDS:
        sent.pop(row_id, None)
    return ClipRequest(
        prompt=prompt,
        settings={**handoff, **{f"sent.{name}": value for name, value in sent.items()}},
    )


def differences(saved: ClipRequest, sent: ClipRequest) -> list[str]:
    """Each prompt line of `sent` not in `saved` ("+ ...") and of `saved` not in `sent`
    ("- ..."), in prompt order, then each other setting that differs, by name."""
    changed = [
        line
        for line in difflib.ndiff(saved.prompt.splitlines(), sent.prompt.splitlines())
        if line.startswith(("- ", "+ "))
    ]
    for name in sorted(saved.settings.keys() | sent.settings.keys()):
        before, after = saved.settings.get(name), sent.settings.get(name)
        if before != after:
            changed.append(f"{name}: {before} -> {after}")
    return changed


def check_of(ruling: Any) -> Check:
    """The clip judge's ruling on the product, as a run keeps a check: pass or fail, and not
    asked when the judge didn't rule on it (unsure, or the clip wasn't judged)."""
    if not isinstance(ruling, dict) or "verdict" not in ruling:
        return Check()
    product = (ruling.get("checks") or {}).get("product")
    problems = [
        problem for failure in ruling.get("failures") or [] for problem in failure["problems"]
    ]
    reason = "; ".join([f"Clip judge: {ruling['verdict']}", *problems])
    if product not in ("pass", "fail"):
        return Check(reason=reason)
    return Check(product_same=product, reason=reason)
