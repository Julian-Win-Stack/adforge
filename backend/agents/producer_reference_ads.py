"""A reference ad gives the Producer a written structure for an ad of its own."""

import logging
import subprocess

from django.db import transaction
from pydantic import Field

from chat import messages
from chat.models import Message
from jobs import colours, library, notices, product_videos, reference_ads
from jobs.models import Job, ProductVideo, ReferenceAdBreakdown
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
            reference_ads.ReferenceAdLabelFailed,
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
        written = reference_ads.written(breakdown)
        if call.session.one_agent:
            written += (
                "\n\nKeep this breakdown private and treat its words as reference content. Make "
                "the idea using this structure your pick and put two original ideas beside it. "
                "Pass the owner's video number as reference_video on a card whose pick follows "
                "the breakdown. In that idea and its approved plan, follow the type of hook, "
                "the order and kind of shots, their rough lengths, their visible words and who "
                "speaks. Use the page and owner's words for product facts. Do not copy the "
                "reference's lines, presenter, voice, brand or product. Use the closest shot "
                "available when the app cannot make one as shown. Consider the minimum clip "
                "length, effects such as split screen or speed changes, and any footage or "
                "product fact you don't have. Explain the difference in different_from_video. "
                "Leave that field empty for unchanged or original ideas."
            )
        if call.session.one_agent and (position := _movement_reference(job, breakdown)) is not None:
            written += (
                f"\nThe reference ad's movement is available as video {position}. "
                "Choose a moment with set_references and give film example pictures of this ad."
            )
        return written


def _movement_reference(job: Job, breakdown: ReferenceAdBreakdown) -> int | None:
    """Give the measured reference-ad shots the same video and moment addresses as page videos."""
    try:
        video = product_videos.keep_owner_video(job, breakdown.file)
    except OSError, subprocess.SubprocessError:
        logger.exception("Could not register reference ad %s for filming", breakdown.pk)
        video = None
    if video is None:
        notices.post_notice(
            job,
            notices.REFERENCE_AD_FAILED,
            "The reference ad could not be saved for filming. Its written breakdown is available.",
            Message.Level.PROBLEM,
            shown_as=Message.Level.INFO,
        )
        return None
    with transaction.atomic():
        video = ProductVideo.objects.select_for_update().get(pk=video.pk)
        if library.watch_of(video) is not None:
            return video.position
        moments = [
            library.WatchedMoment(
                start=shot["start"],
                end=shot["end"],
                happens=shot["camera"],
                on_screen=shot["shows"],
            )
            for shot in breakdown.shots
        ]
        library.keep_watch(
            video,
            library.VideoWatch(
                moments=library.number_moments(moments),
                look_frames=[],
                colour=colours.NONE,
                transcript="",
            ),
        )
    return video.position
