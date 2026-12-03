"""Write the Producer's HTML words page over the joined ad."""

from dataclasses import replace
from math import fsum
from pathlib import Path
from tempfile import TemporaryDirectory

from django.db import transaction
from pydantic import Field, StrictFloat

from adforge import file_store
from chat.models import Message
from gateway.types import Image
from jobs import ad_words, assembly, notices, pace, product_options, words_page, work
from jobs.library import library_of
from jobs.models import Job, Scene
from jobs.plan_checks import usable_shop_photos

from .loop import Failed, Refused, ToolResult
from .models import ToolCall
from .producer_common import AdTool, _a_planned_job
from .producer_versions import assembly_inputs

WORDS_PAGE_RULES = f"""\
After the scenes are made, set the cuts if needed, write the words page, then join the ad.
write_words_page saves HTML with inline CSS that plays over the video. The frame is 9:16,
{assembly.FRAME_WIDTH} by {assembly.FRAME_HEIGHT} pixels at {assembly.FRAME_RATE} frames per second.
Apps cover the top {words_page.SAFE_TOP}, bottom {assembly.FRAME_HEIGHT - assembly.SAFE_BOTTOM},
and right {assembly.SAFE_RIGHT} pixels. Use the shipped fonts ({", ".join(words_page.FONT_NAMES)}),
pictures by library number, and the shop logo and CSS brand colours when listed. There is no
internet or script. Set data-start and data-end in seconds or tie them to a cut with
cut:2:start, cut:2:end or cut:2:start+0.25. The end card is the final stretch of the page.
Its times can be named end-card:start and end-card:end. For ads planned at {pace.SHORT_AD_SECONDS}
seconds or less, it defaults to {pace.SHORT_END_CARD_SECONDS} seconds and accepts
{pace.MIN_END_CARD_SECONDS} to {pace.SHORT_END_CARD_MAX}. For longer ads, it defaults to
{pace.END_CARD_SECONDS} seconds and accepts {pace.MIN_END_CARD_SECONDS} to {pace.LONG_END_CARD_MAX}.
If the edit is short, let shots play longer with set_cut_windows. Keep the end card at its
chosen length.
Use the page for the words and background of a text-only cut. It plays at its planned length.
The app draws spoken captions above the page. Look at the returned frames before you
finish. Run run_planning_checks with words_page set to true to check the page's facts.\n
"""


class WriteWordsPage(AdTool):
    """Save the words and graphics as HTML with inline CSS over the ad. Time elements
    with data-start and data-end in ad seconds or relative to cuts (cut:2:start,
    cut:2:end, cut:2:start+0.25). The last stretch is the end card. Use only the listed
    fonts, pictures and brand colours. Speech captions are separate and automatic.
    Inspect the returned timeline and pictures before joining. Replaces this ad's page
    without filming anything. Leave the end-card length out to use the default.
    """

    name = "write_words_page"
    runs_while_paused = True

    html: str = Field(description="The ad's HTML and inline CSS, including the end card.")
    end_card_seconds: StrictFloat | None = Field(default=None, allow_inf_nan=False)

    def run(self, call: ToolCall) -> ToolResult:
        from .tasks import fallback_scenes, fallback_signatures

        if call.answer == "made" and call.result:
            return ToolResult(call.result, [Image(**picture) for picture in call.pictures])
        job = _a_planned_job(call, ad=self.ad)
        clips, music = assembly_inputs(job)
        try:
            timeline = work.ad_timeline(clips, music, job=job)
            limits = _card_limits(job, clips, timeline)
            default, maximum = limits
            seconds = self.end_card_seconds if self.end_card_seconds is not None else default
            if not pace.MIN_END_CARD_SECONDS <= seconds <= maximum:
                raise Refused(
                    f"the end card must be {pace.MIN_END_CARD_SECONDS:g} to {maximum:g} seconds "
                    "for this ad. If the edit is short, let shots play longer with "
                    "set_cut_windows."
                )
            timeline = replace(timeline, end_card_seconds=seconds)
            timings = ad_words.timings_of(timeline)
            assets = ad_words.assets_for(job)
            fallbacks = fallback_scenes(job)
            recoveries = _recovered_cuts(job, timeline, assets, fallbacks)
            with TemporaryDirectory(prefix="ad-words-") as folder:
                with ad_words.drawing(job):
                    drafted = words_page.draw_words_draft(
                        self.html,
                        seconds=timeline.seconds,
                        output=Path(folder) / "words.mov",
                        cuts=timeline.cuts,
                        files=ad_words.loads(assets.pictures),
                        brand_colours=assets.colours,
                        recoveries=recoveries,
                    )
                if drafted.value is None:
                    detail = "\n".join(drafted.problems)
                    if drafted.technical_failure:
                        notices.post_notice(
                            job, notices.WORDS_PAGE_DRAW_FAILED, detail, Message.Level.PROBLEM
                        )
                        raise Failed(detail)
                    raise Refused(detail)
                with transaction.atomic():
                    current = Job.objects.select_for_update().get(pk=job.pk)
                    newest_clips, newest_music = assembly_inputs(current)
                    newest = work.ad_timeline(newest_clips, newest_music, job=current)
                    if (
                        timings != ad_words.timings_of(newest)
                        or ad_words.layer_of(current.words_page)
                        != ad_words.layer_of(job.words_page)
                        or fallback_signatures(fallback_scenes(current))
                        != fallback_signatures(fallbacks)
                        or _card_limits(current, newest_clips, newest) != limits
                    ):
                        raise Refused(
                            "the ad changed while the words page was drawing. Read its current "
                            "state and try again."
                        )
                    draft = drafted.value
                    review = draft.review.record() if draft.review is not None else None
                    findings = ad_words.findings_for(current, review, newest)
                    page: ad_words.Page = {
                        "html": self.html,
                        "end_card_seconds": seconds,
                        "timings": timings,
                        "pictures": assets.pictures,
                        "brand_colours": assets.colours,
                        "layer": file_store.save_file("words-page.mov", draft.path),
                        "text": list(draft.text),
                        "review": review,
                    }
                    if fallbacks:
                        page["recovered_scenes"] = fallback_signatures(fallbacks)
                    pictures = [
                        Image(
                            f"Words page at {second:g} seconds",
                            file_store.save("words-page.png", frame),
                        )
                        for second, frame in draft.frames.items()
                    ]
                    reply = ["Stored the words page. The ad needs a new join."]
                    if job.words_page and job.words_page["timings"] != timings:
                        reply.append(ad_words.TIMELINE_MOVED)
                    reply.extend(timeline.describe())
                    if call.session.one_agent:
                        reply.extend(_direct_words_advice(current, assets, draft.review))
                    else:
                        reply.append(assets.describe())
                    if findings:
                        reply.extend(["Findings to fix before joining:", *findings])
                    current.words_page = page
                    current.save(update_fields=["words_page"])
                    call.result = "\n".join(reply)
                    call.answer = "made"
                    call.pictures = [
                        {"label": picture.label, "key": picture.key} for picture in pictures
                    ]
                    call.save(update_fields=["result", "answer", "pictures"])
                    return ToolResult(call.result, pictures)
        except assembly.InvalidCutWindow as invalid:
            raise Refused(str(invalid)) from invalid
        except OSError as error:
            detail = "The words page drawing could not be saved."
            notices.post_notice(job, notices.WORDS_PAGE_DRAW_FAILED, detail, Message.Level.PROBLEM)
            raise Failed(detail) from error


def _direct_words_advice(
    job: Job, assets: ad_words.Assets, review: words_page.Review | None
) -> list[str]:
    idea_and_look = " ".join(
        f"{label}: {' '.join(sentence.splitlines())}"
        for label, sentence in (("Ad idea", job.idea), ("Ad look", job.look))
        if sentence.strip()
    )
    card_pictures = [
        assets.pictures[name]
        for name in (review.product_photo_names if review else ())
        if name in assets.pictures
    ]
    colours = ad_words.product_photo_colours(job, card_pictures=card_pictures)
    if not colours:
        notices.post_notice(
            job,
            notices.WORDS_PAGE_PRODUCT_COLOURS_UNAVAILABLE,
            "No product photo colours could be read for the words page. "
            "Using the shop website's colours when available.",
            Message.Level.INFO,
        )
    return [line for line in (idea_and_look, assets.describe(product_colours=colours)) if line]


def _recovered_cuts(
    job: Job, timeline: work.AdTimeline, assets: ad_words.Assets, scenes: dict[int, Scene]
) -> list[words_page.RecoveredCut]:
    if not scenes:
        return []
    photo_keys = {
        photo.file
        for photo in usable_shop_photos(library_of(job), product_options.chosen(job))
        if file_store.exists(photo.file)
    }
    pictures = tuple(name for name, key in assets.pictures.items() if key in photo_keys)
    if not pictures:
        notices.post_once(
            job,
            notices.RECOVERY_NEEDS_PRODUCT_PHOTO,
            f"I need a clear product photo to finish ad {job.number}. Please attach one.",
        )
        raise Refused("there is no usable shop product photo for the replacement shot.")
    return [
        words_page.RecoveredCut(
            cut.scene, cut.start, cut.end, pictures, tuple(scenes[cut.scene].owner_words)
        )
        for cut in timeline.cuts
        if cut.scene in scenes
    ]


def _card_limits(
    job: Job, scenes: list[work.SceneCut], timeline: work.AdTimeline
) -> tuple[float, float]:
    planned = [part.scene.seconds for part in scenes]
    seconds = (
        fsum(length for length in planned if length is not None)
        if None not in planned
        else timeline.end_card_start
    )
    return pace.end_card_limits(job.target_seconds, seconds)
