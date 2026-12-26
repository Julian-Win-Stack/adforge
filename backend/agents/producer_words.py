"""Write the Producer's HTML words page over the joined ad."""

import hashlib
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.db import transaction
from PIL import Image as Picture
from pydantic import Field

from adforge import file_store
from chat.models import Message
from gateway.types import Image
from jobs import ad_words, assembly, end_card_example, notices, pace, words_page, work
from jobs.models import Job

from .end_card_tool import check_card_photo
from .loop import Failed, Refused, ToolResult
from .models import ToolCall
from .on_screen_gate import words_page_failed_note
from .plan_words import lines_over_scenes, missing_planned
from .producer_common import AdTool, _a_planned_job, _listed, listed_numbers
from .producer_versions import assembly_inputs

NO_FACT_LINE = (
    "end_card_line is empty. Give one short line of fact about the product for the end card, "
    "in the page's own words."
)
TYPED_CARD_LEFT_OUT = (
    "The page's end-card part was left out: the app puts its own end card on the ad. "
    f"Change a part of that card with {end_card_example.CHANGE_TOOL}, with the owner's words."
)
FACT_LINE_KEPT = (
    "The end card keeps the fact line saved with the owner's words; end_card_line was saved "
    "but is not shown."
)
OWNERS_PHOTO_KEPT = (
    "The end card keeps what was saved with the owner's words; end_card_photo was saved but is "
    "not shown."
)
OWN_CARD_KEPT = (
    "This ad's words page was first written before the app put its own end card on ads, so "
    "it keeps the end card in your HTML. Change that card only when the owner asked; "
    f"{end_card_example.CHANGE_TOOL} moves the ad to the app's card."
)
CUSTOMER_PHOTO_LEFT_OUT = (
    "picture-{photo} is a customer's photo and may not be shown on screen, so it was left "
    "out of the page. Use a picture from the may-be-shown list."
)

WORDS_PAGE_RULES = f"""\
After the scenes are made, set the cuts if needed, write the words page, then join the ad.
The frame is 9:16,
{assembly.FRAME_WIDTH} by {assembly.FRAME_HEIGHT} pixels at {assembly.FRAME_RATE} frames per second.
Apps cover the top {words_page.SAFE_TOP}, bottom {assembly.FRAME_HEIGHT - assembly.SAFE_BOTTOM},
and right {assembly.SAFE_RIGHT} pixels. Those strips only need to stay free of words; they do not
move the middle. The frame's middle is {assembly.FRAME_WIDTH // 2} pixels across and
{assembly.FRAME_HEIGHT // 2} pixels down, and a centered layout, such as the end card or a centered
line of words, is centered on it. So a layout centered across keeps equal room on both sides:
clear of the right strip, it is at most {assembly.FRAME_WIDTH - 2 * assembly.SAFE_RIGHT} pixels
wide ({assembly.SAFE_RIGHT} to {assembly.FRAME_WIDTH - assembly.SAFE_RIGHT}).
Use the shipped fonts ({", ".join(words_page.FONT_NAMES)}),
library pictures by the exact names the app's note of library pictures on screen lists under
"may be shown", and the shop logo and CSS brand colours when listed. Put words in CSS content
only as plain strings or attr(), so the page check can read them. There is no
internet or script. Set data-start and data-end in seconds or tie them to a cut with
cut:2:start, cut:2:end, cut:2:start+0.25 or cut:2:end-0.2. The end card is the final
stretch of the ad, and the app puts it there: its logo, product photo, product name, your fact
line (end_card_line), price, rating, Shop now button and website, whichever this ad has. You
choose its product photo (end_card_photo). So
write only the words over the scenes; anything timed to end-card:start or end-card:end is left
out. The card always shows the product: when the app has no library photo of it that may be
shown, make one with make_picture from the shop's photos and set it with
{end_card_example.CHANGE_TOOL}. Every other part of the card changes only through
{end_card_example.CHANGE_TOOL}, with the owner's words that asked for it.
The end card defaults to {pace.END_CARD_SECONDS} seconds and accepts
{pace.MIN_END_CARD_SECONDS} to {pace.MAX_END_CARD_SECONDS}.
When the owner named the ad's length and the edit is short, let shots play longer with
set_cut_windows.
For a text-only cut the owner asked for, the page draws its words and background for its duration.
Outside the end card, show a library picture that failed its on-screen check only when nothing
else fits. It can still be a reference for a picture you make.\n
"""


class WriteWordsPage(AdTool):
    """Save the words and graphics as HTML with inline CSS over the ad. Speech captions
    are separate and automatic.
    Inspect the returned timeline and pictures before joining. Each filmed scene with words
    over it comes back as one picture: the shot with its words when they have arrived, in the
    middle and at the last moment they are on, left to right. A preview that has not changed
    since it was last shown is not sent again. Replaces this ad's page
    without filming anything. Leave the end-card length out to use the default; a length
    outside the allowed range is set to the nearest allowed one.
    """

    name = "write_words_page"
    runs_while_paused = True

    html: str = Field(
        description="The ad's HTML and inline CSS for the words over the scenes. The app puts "
        "the end card after them."
    )
    end_card_line: str = Field(
        default="",
        description="One short line of fact about the product for the end card, in the page's "
        "own words. Leave it empty to keep the line already on the card.",
    )
    end_card_photo: str = Field(
        default="",
        description="The product photo for the end card, by its picture name. Name one on every "
        "ad: the best of the shop's real photos, or a cut of one, from the may-be-shown list. "
        f"{end_card_example.GOOD_CARD_PHOTO}. When the owner asks for a card photo the shop "
        f"doesn't have, make it and set it with {end_card_example.CHANGE_TOOL}, with their "
        "words. Left empty, the ad keeps the photo it has, else the app picks one.",
    )
    end_card_seconds: float | None = Field(default=None, allow_inf_nan=False)

    def run(self, call: ToolCall) -> ToolResult:
        if call.answer == "made" and call.result:
            return ToolResult(call.result, [Image(**picture) for picture in call.pictures])
        job = _a_planned_job(call, ad=self.ad)
        # An ad whose page was written before the app placed its card keeps the card it
        # types; a new page that types none gets the app's card, so the ad never ends blank.
        by_app = ad_words.card_by_app(job) or not end_card_example.without_typed_card(self.html)[1]
        line = " ".join(self.end_card_line.split())
        if by_app and not line and not job.end_card_line:
            raise Refused(NO_FACT_LINE)
        clips, music = assembly_inputs(job)
        try:
            timeline = work.ad_timeline(clips, music, job=job)
            maximum = pace.MAX_END_CARD_SECONDS
            asked = (
                self.end_card_seconds
                if self.end_card_seconds is not None
                else pace.END_CARD_SECONDS
            )
            seconds = min(maximum, max(pace.MIN_END_CARD_SECONDS, asked))
            code_changed = (
                [
                    f"The end card is {seconds:g} seconds, the nearest allowed length to "
                    f"{asked:g} ({pace.MIN_END_CARD_SECONDS:g} to {maximum:g} for this ad)."
                ]
                if seconds != asked
                else []
            )
            timeline = replace(timeline, end_card_seconds=seconds)
            timings = ad_words.timings_of(timeline)
            assets = ad_words.assets_for(job)
            customer = ad_words.customer_assets(job.product)
            words_html, card_typed = (
                end_card_example.without_typed_card(self.html) if by_app else (self.html, False)
            )
            if card_typed:
                code_changed.append(TYPED_CARD_LEFT_OUT)
            photo = self.end_card_photo.strip() if by_app else ""
            if photo:
                check_card_photo(photo, assets, customer)
            earlier_photo = job.end_card_photo
            card = None
            if by_app:
                if line:
                    job.end_card_line = line
                if photo:
                    job.end_card_photo = photo
                card = end_card_example.app_card(job)
                if (job.end_card_changes or {}).get(end_card_example.FACT) is not None and line:
                    code_changed.append(FACT_LINE_KEPT)
                if photo and end_card_example.owners_photo(job.end_card_changes):
                    code_changed.append(OWNERS_PHOTO_KEPT)
            drawn_words, omitted = words_page.without_named_pictures(words_html, customer)
            card_html, on_card = words_page.without_named_pictures(
                card.html if card else "", customer
            )
            omitted = tuple(dict.fromkeys((*omitted, *on_card)))
            html = ad_words.with_card(drawn_words, card_html) if card else drawn_words
            left_out = [CUSTOMER_PHOTO_LEFT_OUT.format(photo=customer[name]) for name in omitted]
            code_changed.extend(left_out)
            files = ad_words.loads(assets.pictures)
            referenced = words_page.referenced_pictures(
                drawn_words,
                seconds=timeline.seconds,
                cuts=timeline.cuts,
                files=files,
                card=card_html,
            )
            shown = {
                name: file
                for name, file in assets.pictures.items()
                if name.startswith("picture-") and name in referenced
            }
            failed_note = words_page_failed_note(job, shown)
            with TemporaryDirectory(prefix="ad-words-") as folder:
                with ad_words.drawing(job):
                    drafted = words_page.draw_words_draft(
                        drawn_words,
                        seconds=timeline.seconds,
                        output=Path(folder) / "words.mov",
                        cuts=timeline.cuts,
                        files=files,
                        brand_colours=assets.colours,
                        card=card_html,
                    )
                if drafted.value is None:
                    detail = "\n".join(drafted.problems)
                    if drafted.technical_failure:
                        notices.post_notice(
                            job, notices.WORDS_PAGE_DRAW_FAILED, detail, Message.Level.PROBLEM
                        )
                        raise Failed(detail)
                    raise Refused(detail)
                draft = drafted.value
                code_changed.extend(drafted.notes)
                extra_pictures, pictured = _preview_pictures(
                    job, draft, clips, timeline, Path(folder)
                )
                with transaction.atomic():
                    current = Job.with_dropped.select_for_update().get(pk=job.pk)
                    newest_clips, newest_music = assembly_inputs(current)
                    newest = work.ad_timeline(newest_clips, newest_music, job=current)
                    if (
                        timings != ad_words.timings_of(newest)
                        or _source_windows(timeline) != _source_windows(newest)
                        or ad_words.layer_of(current.words_page)
                        != ad_words.layer_of(job.words_page)
                        or current.end_card_changes != job.end_card_changes
                        or current.end_card_photo != earlier_photo
                    ):
                        raise Refused(
                            "the ad changed while the words page was drawing. Read its current "
                            "state and try again."
                        )
                    review = draft.review.record() if draft.review is not None else None
                    findings = ad_words.findings_for(
                        current,
                        review,
                        card_by_app=by_app
                        and not (current.end_card_changes or {}).get(end_card_example.WHOLE_CARD),
                    )
                    page: ad_words.Page = {
                        "html": html,
                        "end_card_seconds": seconds,
                        "timings": timings,
                        "pictures": assets.pictures,
                        "brand_colours": assets.colours,
                        "layer": file_store.save_file("words-page.mov", draft.path),
                        "text": list(draft.text),
                        "review": review,
                        "app_card": by_app,
                        "card_apart": by_app,
                    }
                    if by_app:
                        page["words_html"] = words_html
                    pictures: list[Image] = []
                    same: list[str] = []
                    for label, frame in [
                        *(
                            (f"Words page at {second:g} seconds", frame)
                            for second, frame in draft.frames.items()
                        ),
                        *extra_pictures,
                    ]:
                        key = _stored_preview(current, frame)
                        earlier = next((shown for shown in pictures if shown.key == key), None)
                        if earlier is None:
                            pictures.append(Image(label, key))
                        else:
                            same.append(f"{label}: the same picture as {earlier.label}.")
                    reply = [
                        "Stored the words page. The ad needs a new join.",
                        *code_changed,
                        *same,
                    ]
                    if failed_note:
                        reply.append(failed_note)
                    if job.words_page and job.words_page["timings"] != timings:
                        reply.append(ad_words.TIMELINE_MOVED)
                    reply.extend(timeline.describe())
                    if lines := lines_over_scenes(
                        html, timeline.cuts, timeline.seconds, rendered=draft.rendered_text
                    ):
                        reply.extend(["On-screen words by scene:", *lines])
                    reply.extend(_scene_pictures_note(pictured))
                    reply.extend(missing_planned(html, current, rendered=draft.rendered_text))
                    reply.extend(_direct_words_advice(current, assets, draft.review))
                    if card is not None:
                        reply.append(end_card_example.told(card, current.end_card_changes))
                    else:
                        reply.append(OWN_CARD_KEPT)
                    if findings:
                        reply.extend(["Findings to fix before joining:", *findings])
                    current.words_page = page
                    saved = ["words_page"]
                    if by_app and line:
                        current.end_card_line = line
                        saved.append("end_card_line")
                    if photo:
                        current.end_card_photo = photo
                        saved.append("end_card_photo")
                    current.save(update_fields=saved)
                    if code_changed:
                        notices.post_notice(
                            current,
                            notices.WORDS_PAGE_FIXED,
                            "write_words_page: " + " ".join(dict.fromkeys(code_changed)),
                            Message.Level.INFO,
                        )
                    if failed_note:
                        notices.post_notice(
                            current,
                            notices.ON_SCREEN_FAILED_SHOWN,
                            f"write_words_page: {failed_note}",
                            Message.Level.INFO,
                        )
                    for line in left_out:
                        notices.post_notice(
                            current, notices.CUSTOMER_PHOTO_LEFT_OFF_PAGE, line, Message.Level.INFO
                        )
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


# A preview that is one frame of the ad reaches the Producer this wide, in the ad's shape.
PREVIEW_WIDTH = 720


def _stored_preview(job: Job, picture: bytes) -> str:
    """Store a preview for the Producer under a key named by this ad and its bytes, so a
    preview the ad already showed comes back under the key it has and the conversation sends
    it once (`loop.first_pictures`). A preview the size of one frame of the ad is made
    PREVIEW_WIDTH wide first; any other picture, such as the end-card strip, is kept."""
    with Picture.open(BytesIO(picture)) as opened:
        if opened.size == (assembly.FRAME_WIDTH, assembly.FRAME_HEIGHT):
            height = PREVIEW_WIDTH * assembly.FRAME_HEIGHT // assembly.FRAME_WIDTH
            smaller = opened.resize((PREVIEW_WIDTH, height), Picture.Resampling.LANCZOS)
            with BytesIO() as saved:
                smaller.save(saved, format="PNG")
                picture = saved.getvalue()
    digest = hashlib.sha256(picture).hexdigest()[:32]
    return file_store.save_once(
        f"words-preview-ad-{job.pk}-{digest}.png",
        lambda: picture,
        whole=lambda kept: kept == picture,
    )


def _source_windows(timeline: work.AdTimeline) -> list[tuple[int | None, float, float]]:
    return [(cut.clip, cut.clip_start, cut.clip_end) for cut in timeline.cuts]


# Each frame of a scene's words picture is this wide, in the ad's shape, so three of them side by
# side cost about what one PREVIEW_WIDTH preview does.
SCENE_FRAME_WIDTH = 400
_SCENE_FRAME_GAP = 8


def _preview_pictures(
    job: Job,
    draft: words_page.Draft,
    parts: list[work.SceneCut],
    timeline: work.AdTimeline,
    folder: Path,
) -> tuple[list[tuple[str, bytes]], list[int]]:
    """The end-card pictures, then one picture per filmed scene with words over it: its frames
    left to right, each the clip at that second with the words over it; and those scenes."""
    previews = list(draft.card_previews)
    scenes: list[int] = []
    cuts = {cut.scene: (cut, part.clip) for cut, part in zip(timeline.cuts, parts, strict=True)}
    for scene, frames in draft.scene_previews:
        cut, clip = cuts[scene]
        if clip is None or not frames:
            continue
        shown = [_picture(overlay) for _, overlay in frames]
        try:
            source = folder / f"scene-{scene}.mp4"
            if not source.exists():
                file_store.copy_to(clip.file, source)
            shown = [
                _under_words(
                    _picture(
                        assembly.picture_at_words_time(source, cut, second, folder / "preview.png")
                    ),
                    words,
                )
                for (second, _), words in zip(frames, shown, strict=True)
            ]
        except (assembly.AssemblyFailed, OSError, ValueError) as failed:
            notices.post_notice(
                job,
                notices.WORDS_PAGE_PREVIEW_FAILED,
                f"Scene {scene}'s clip could not be shown under the words preview: {failed}",
                Message.Level.PROBLEM,
                scene=scene,
            )
        label = _scene_label(scene, [second for second, _ in frames])
        previews.append((label, _side_by_side(shown)))
        scenes.append(scene)
    return previews, scenes


def _picture(data: bytes) -> Picture.Image:
    with Picture.open(BytesIO(data)) as opened:
        return opened.convert("RGBA")


def _under_words(still: Picture.Image, words: Picture.Image) -> Picture.Image:
    composite = still.resize(words.size, Picture.Resampling.LANCZOS)
    composite.alpha_composite(words)
    return composite


def _side_by_side(frames: list[Picture.Image]) -> bytes:
    height = SCENE_FRAME_WIDTH * assembly.FRAME_HEIGHT // assembly.FRAME_WIDTH
    width = len(frames) * SCENE_FRAME_WIDTH + (len(frames) - 1) * _SCENE_FRAME_GAP
    strip = Picture.new("RGBA", (width, height), (0, 0, 0, 255))
    for index, frame in enumerate(frames):
        small = frame.resize((SCENE_FRAME_WIDTH, height), Picture.Resampling.LANCZOS)
        strip.paste(small, (index * (SCENE_FRAME_WIDTH + _SCENE_FRAME_GAP), 0))
    with BytesIO() as saved:
        strip.save(saved, format="PNG")
        return saved.getvalue()


def _scene_label(scene: int, seconds: list[float]) -> str:
    said = _listed([f"{round(second, 2):g}" for second in seconds])
    return f"Scene {scene} words at {said} seconds, left to right"


def _scene_pictures_note(scenes: list[int]) -> list[str]:
    """Which scenes have a words picture, what its frames are, and what to check in them."""
    if not scenes:
        return []
    named = f"scene{'s' if len(scenes) > 1 else ''} {listed_numbers(scenes)}"
    return [
        f"Words pictures for {named}: the shot with its "
        "words when they have arrived, in the middle and at the last moment they are on, left "
        "to right. Check the words against the product in every frame: the product or the "
        "camera can move during the shot."
    ]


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
