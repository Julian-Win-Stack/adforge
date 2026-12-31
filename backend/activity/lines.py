"""One line of a shop's timeline, and what is known of it by its kind alone: its group, whether it
is a problem and whether it is a main step (spec #2138, "Reading")."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .models import Row
from .words import BEFORE_SIGN_IN

GROUPS = (
    "videos",
    "presses",
    "typing",
    "looking",
    "messages",
    "app",
    "money",
    "problems",
    "staff",
    "visitors",
)
_GROUP_OF = {
    kind: group
    for group, kinds in {
        "videos": ("play", "download", "download_stopped", "link_made", "link_stopped"),
        "presses": ("click", "picked", "key", "copied", "menu_opened"),
        "typing": ("typing", "files_picked"),
        "messages": (
            "chat_opened",
            "chat_hidden",
            "message",
            "idea_picked",
            "fixes_sent",
            "page_pasted",
            "sent_now",
            "ad_dropped",
            "question_answered",
            "post_answer",
            "post_question_closed",
            "fix_pointer_ended",
        ),
        "app": (
            "app_opened_chat",
            "ideas_shown",
            "ad_picked",
            "ad_finished",
            "question_asked",
            "agent_said",
            "ready_email",
        ),
        "money": (
            "offer_seen",
            "out_of_ads_shown",
            "card_tapped",
            "card_saved",
            "paid",
            "charge_failed",
            "more_ads_asked",
        ),
        "problems": (
            "failed_call",
            "app_error",
            "slow_call",
            "offline",
            "video_failed",
            "problem_shown",
            "sign_in_failed",
        ),
    }.items()
    for kind in kinds
}
# Everything else a person does is coming, going and looking.
_LOOKING = "looking"
# What Main steps leaves out.
_DETAIL = {
    "click",
    "typing",
    "chat_shown",
    "visit_started",
    "visit_ended",
    "away",
    "agent_said",
    "picked",
    "key",
    "files_picked",
    "copied",
    "menu_opened",
    "scroll",
    "seen",
    "page_loaded",
    "page_shown",
    "slow_call",
    "offline",
    "shared_stay",
    "shared_click",
}


@dataclass
class Line:
    at: datetime
    kind: str
    by: str
    label: str
    text: str | None = None
    session: uuid.UUID | None = None
    details: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    page: str = ""
    # The page load to open the screen recording of, when one is kept.
    recording: str = ""
    by_staff: bool = False
    # Someone with no account yet: the shop itself, before it signed in.
    before_sign_in: bool = False
    # Only on a line that folds others.
    folded: list[Line] | None = None
    count: int | None = None
    over: timedelta = timedelta(0)
    # The chat message it tells of.
    message: int | None = None
    # The email of the staff account that wrote it in the shop's chat.
    writer: str = ""

    @property
    def told(self) -> str:
        """Its label as a reader sees it."""
        return f"{self.label}, written by {self.writer}" if self.writer else self.label

    @property
    def group(self) -> str:
        if self.by == "staff":
            return "staff"
        if self.by == "visitor" or self.before_sign_in:
            return "visitors"
        return _GROUP_OF.get(self.kind, _LOOKING)

    @property
    def warn(self) -> bool:
        match self.kind:
            case "play" | "shared_play":
                return self.details.get("started") is False
            case "download_stopped":
                return self.details.get("why") == "failed"
            case "charge_failed" | "shared_failed" | "shared_pressed":
                return True
        return _GROUP_OF.get(self.kind) == "problems"

    @property
    def main_step(self) -> bool:
        return self.kind not in _DETAIL

    @property
    def own_act(self) -> bool:
        """Whether the person did it: not the app, nor a call or an error of an open page."""
        return self.by == "owner" and _GROUP_OF.get(self.kind) != "problems"


def fold(
    lines: list[Line],
    label: str,
    *,
    kind: str | None = None,
    like: Line | None = None,
    count: int | None = None,
    over: timedelta | None = None,
) -> Line:
    """One line for several, in their order: at the time of the first, reading as `label`, with
    the details of `like` (the first unless another is given)."""
    lines = sorted(lines, key=lambda one: one.at)
    first, last = lines[0], lines[-1]
    like = like or first
    if first.before_sign_in and not label.startswith(BEFORE_SIGN_IN):
        label = f"{BEFORE_SIGN_IN}{label}"
    return Line(
        first.at,
        kind or like.kind,
        like.by,
        label,
        like.text,
        like.session,
        like.details,
        id=f"fold-{first.id}",
        page=first.page,
        recording=first.recording,
        by_staff=first.by_staff,
        before_sign_in=first.before_sign_in,
        folded=lines,
        count=count if count is not None else len(lines),
        over=over if over is not None else last.at - first.at,
    )


# What a viewer did on a shared video's page. The last two are detail for staff's own reading:
# they start no email and count as no look (activity/watch_mail.py).
SHARED_KINDS = (
    Row.Kind.SHARED_OPENED,
    Row.Kind.SHARED_PLAY,
    Row.Kind.SHARED_DOWNLOAD,
    Row.Kind.SHARED_PRESSED,
    Row.Kind.SHARED_FAILED,
    Row.Kind.SHARED_ASKED,
    Row.Kind.SHARED_LOCKED,
    Row.Kind.SHARED_CARD,
    Row.Kind.SHARED_OFFER,
)
ALL_SHARED = (*SHARED_KINDS, Row.Kind.SHARED_STAY, Row.Kind.SHARED_CLICK)
