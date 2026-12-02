"""A reference ad gives the Producer a written structure for an ad of its own."""

import logging
import subprocess

from pydantic import Field

from adforge.retry import OutsideServiceDown
from chat import messages
from chat.models import Message
from gateway.types import (
    AnswerTookTooLong,
    BlockedBySafetyFilter,
    NotSetUp,
    RefusedForMoney,
    UnusableReply,
)
from jobs import notices, reference_ads
from jobs.reference_shots import VideoUnreadable

from .loop import Failed, Refused, Tool
from .models import ToolCall
from .producer_common import _with_product_page

logger = logging.getLogger(__name__)


class BreakDownReferenceAd(Tool):
    """Break down an owner video when the shop owner attached it and asked for an ad like it.
    Returns the length, hook, pace and shots as words for the Producer to use as structure.
    Read the product page first."""

    name = "break_down_reference_ad"

    video: int = Field(description='The attached video number from the chat. "owner video 2" is 2.')

    def run(self, call: ToolCall) -> str:
        job = _with_product_page(call, "the reference ad needs a product to plan for")
        video = messages.owner_videos(call.session, through=call.read_up_to).get(self.video)
        if video is None:
            raise Refused(f"the chat has no owner video {self.video}.")
        try:
            breakdown = reference_ads.break_down(job, video.file)
        except reference_ads.ReferenceAdTooLong as error:
            raise Refused(str(error)) from error
        except (
            VideoUnreadable,
            OSError,
            subprocess.SubprocessError,
            UnusableReply,
            BlockedBySafetyFilter,
            AnswerTookTooLong,
            OutsideServiceDown,
            RefusedForMoney,
            NotSetUp,
        ) as error:
            logger.exception("Reference ad from attachment %s couldn't be watched", video.pk)
            notices.post_notice(
                job,
                notices.REFERENCE_AD_FAILED,
                "I couldn't watch the video you sent, so I can't copy it. "
                "I'm carrying on with my own ideas.",
                Message.Level.PROBLEM,
                shown_as=Message.Level.INFO,
            )
            raise Failed(
                "the owner was told the video couldn't be watched. Use your own ideas."
            ) from error
        return reference_ads.written(breakdown)
