"""Mark where a shop's product runs out of a real picture."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from adforge.retry import OutsideServiceDown
from chat.models import Message
from gateway.gateway import UnreadableImage, call_model
from gateway.models import ModelCall
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    Handoff,
    Image,
    ModelRequestFailed,
    NotSetUp,
    UnusableReply,
)

from . import notices
from .job_locks import PRODUCT_EDGES_LOCK, one_at_a_time
from .library import LibraryEntry
from .models import Job

PURPOSE = "mark_product_edges"
type Edge = Literal["top", "bottom", "left", "right"]
EDGES: tuple[Edge, ...] = ("top", "bottom", "left", "right")
CUT_EDGES = "real_product_cut"

INSTRUCTIONS = (
    "You are shown one photo of a shop's product. The product is named in product_name. Answer "
    "two questions about the product itself.\n"
    'edges_cut: the list of the photo\'s edges ("top", "bottom", "left", "right") where the '
    "product itself runs out of the photo, so part of it is outside the picture. People, "
    "furniture or the room running out of the photo do not count. Empty list if the product "
    "does not touch any edge.\n"
    "whole_product: true only when the whole product is inside the photo and some background "
    "shows between the product and every edge of the photo. When you are not sure, answer false."
)
LIST_FACT = (
    "A picture that cuts the product off can still be kept as the shot. The picture model "
    "and the video model make up whatever a picture does not hold, so each side is told "
    "apart: on the sides where the product is whole, the picture can be widened or drawn "
    "around (use_shop_photo with extend or draw_around); beside an edge where the product "
    "leaves the picture, a wider picture or a move that shows past that edge (a pull back, "
    "a pan or tilt toward it, a person stepping back, the product moving so the missing "
    "part comes into view) gets a made-up part of the product. Movement that stays inside "
    "the picture keeps the product as photographed."
)


class _Subject(Handoff):
    product_name: str


class _Answer(BaseModel):
    edges_cut: list[Edge]
    whole_product: bool


@dataclass(frozen=True)
class Mark:
    edges_cut: tuple[Edge, ...]
    whole: bool
    answered: bool = True

    @property
    def cut_off(self) -> bool:
        return not self.whole

    def paints_cut_edge(self, painted: tuple[Edge, ...]) -> bool:
        """Unknown edges prevent adding any band. Known edges only prevent adjacent bands."""
        return (
            bool(painted)
            and self.cut_off
            and (not self.edges_cut or not set(self.edges_cut).isdisjoint(painted))
        )

    def line(self) -> str:
        if self.whole:
            return "Shows the whole product."
        if self.edges_cut:
            return f"Cuts the product off ({', '.join(self.edges_cut)})."
        if not self.answered:
            return (
                "Not checked for whether it shows the whole product, so treated as cutting it off."
            )
        return "Cuts the product off."

    def why(self) -> str:
        if self.whole:
            return "it shows the whole product"
        if self.edges_cut:
            return f"it cuts the product off ({', '.join(self.edges_cut)})"
        if not self.answered:
            return "it was not checked for whether it shows the whole product"
        return "it does not show the whole product with room on every side"


UNKNOWN = Mark((), False, answered=False)


def saved_mark(job: Job, item: LibraryEntry) -> Mark | None:
    """The saved verdict, including an answered check that could not mark the edges."""
    earlier = (
        ModelCall.objects.filter(
            job__product_id=job.product_id,
            purpose=PURPOSE,
            images__contains=[{"key": item.file}],
        )
        .order_by("-pk")
        .first()
    )
    if earlier is not None:
        if earlier.outcome == ModelCall.Outcome.SUCCEEDED and earlier.output is not None:
            return _mark_from(_Answer.model_validate(earlier.output))
        return UNKNOWN
    return None


def mark(job: Job, item: LibraryEntry) -> Mark:
    """Keep the first edge verdict for the product's picture, including an unsure or failed
    check, so every ad of the product reads it without asking again."""
    # Keyed by the picture, not the ad, so the checks of one ad run side by side and never
    # wait on a step that holds the ad.
    with one_at_a_time(PRODUCT_EDGES_LOCK, f"{job.product_id}:{item.file}"):
        earlier = saved_mark(job, item)
        if earlier is not None:
            return earlier
        warnings = Job.with_dropped.values_list("ad_warnings", flat=True).get(pk=job.pk)
        if any(
            warning.get("kind") == notices.PRODUCT_EDGES_NOT_MARKED.name
            and warning.get("photo_source") == item.file
            for warning in warnings
        ):
            return UNKNOWN
        try:
            answer = call_model(
                job=job,
                purpose=PURPOSE,
                instructions=INSTRUCTIONS,
                handoff=_Subject(product_name=job.product.product_name or "the product"),
                output=_Answer,
                images=[Image("Photo", item.file)],
                single_attempt=True,
            )
        except (
            AnswerTookTooLong,
            BlockedBySafetyFilter,
            ModelRequestFailed,
            NotSetUp,
            OutsideServiceDown,
            OSError,
            UnreadableImage,
            UnusableReply,
        ) as error:
            failed = error
        else:
            return _mark_from(answer)
    # Told after the picture's lock is let go: the notice waits for the ad's row.
    notices.post_notice(
        job,
        notices.PRODUCT_EDGES_NOT_MARKED,
        f"Library item {item.number} wasn't checked for whether it shows the whole "
        f"product ({failed}), so it counts as cutting the product off.",
        Message.Level.PROBLEM,
        photo_source=item.file,
    )
    return UNKNOWN


def _mark_from(answer: _Answer) -> Mark:
    edges = tuple(edge for edge in EDGES if edge in answer.edges_cut)
    return Mark(edges, answer.whole_product and not edges)
