"""The saved words page and the named files it may draw from."""

import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, NotRequired, TypedDict

from adforge import file_store
from chat.models import Message

from . import colours, library, notices, page_text, step_lines, words_page
from .models import Job

if TYPE_CHECKING:
    from .work import AdTimeline


class RenderedPage(TypedDict):
    timings: list[list[float]]
    layer: str
    text: list[str]
    findings: NotRequired[list[str]]


class Page(RenderedPage):
    html: str
    end_card_seconds: float
    pictures: dict[str, str]
    brand_colours: list[str]
    redrawn: NotRequired[RenderedPage]


class DrawingFailed(Exception):
    """The page could not be drawn for the current cut times."""


@dataclass(frozen=True)
class Assets:
    pictures: dict[str, str]
    colours: list[str]

    def describe(self) -> str:
        fonts = ", ".join(words_page.FONT_NAMES)
        pictures = ", ".join(self.pictures) or "none"
        colours = (
            ", ".join(
                f"--brand-{number}: {colour}" for number, colour in enumerate(self.colours, 1)
            )
            or "none"
        )
        return f"Fonts: {fonts}. Named pictures: {pictures}. Brand colours: {colours}."


_PICTURE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".bmp"}
_COLOUR = re.compile(r"#[0-9A-Fa-f]{6}")
_AMOUNT = r"\d+(?:[.,\u00a0\u202f]\d+)*"
_PRICE_AMOUNT = re.compile(_AMOUNT)
_RECORDED_PRICE = re.compile(rf"^{_AMOUNT}(?:\s+([A-Z]{{3}})\b)?")
_LABELLED_PRICE = re.compile(
    rf"\b(?:price|from|now|only)\s*:?\s*({_AMOUNT})(?![\w–-]|[.,]\d)", re.IGNORECASE
)
_CURRENCY_CODES = frozenset(
    "AUD BRL CAD CHF CNY DKK EUR GBP HKD INR JPY KRW MXN NOK NZD PLN SEK SGD USD ZAR".split()
)


def assets_for(job: Job) -> Assets:
    """The pictures in this ad's library and the branding kept from its shop."""
    pictures = {}
    for entry in library.library_of(job):
        name = _picture_name(f"picture-{entry.number}", entry.file)
        if name:
            pictures[name] = entry.file
    product = job.product
    logo = getattr(product, "shop_logo", None) or product.selling_facts.get("shop_logo")
    if isinstance(logo, str) and (name := _picture_name("shop-logo", logo)):
        pictures[name] = logo
    colours = getattr(product, "brand_colours", None) or product.selling_facts.get("brand_colours")
    return Assets(
        pictures,
        [colour for colour in colours if isinstance(colour, str) and _COLOUR.fullmatch(colour)]
        if isinstance(colours, list)
        else [],
    )


def _picture_name(named: str, key: str) -> str | None:
    suffix = Path(key).suffix.lower()
    return f"{named}{suffix}" if suffix in _PICTURE_SUFFIXES else None


def loads(pictures: dict[str, str]) -> dict[str, words_page.Picture]:
    return {name: partial(file_store.read, key) for name, key in pictures.items()}


def layer_of(page: Page | None) -> str | None:
    return page["layer"] if page else None


def timings_of(timeline: AdTimeline) -> list[list[float]]:
    """Only the ad's clock affects where page elements tied to a cut appear."""
    return [[cut.scene, cut.start, cut.end] for cut in timeline.cuts]


def findings_of(draft: words_page.Draft, job: Job, timeline: AdTimeline) -> list[str]:
    content = draft.content
    if content is None:
        return []
    findings = []
    product_pictures = {
        name
        for item in library.library_of(job)
        if item.colour != colours.NONE
        and item.kind not in {"chart", "how-to"}
        and not isinstance(item.source, (library.OwnerPart, library.Made))
        and (name := _picture_name(f"picture-{item.number}", item.file)) is not None
    }
    if not content.card_pictures.intersection(product_pictures):
        findings.append("The end card has no product photo. Show a library product photo on it.")
    if _missing_price(job, " ".join(content.card_text)):
        findings.append("The end card has no price, though the page gives one.")
    for index, cut in enumerate(timeline.cuts):
        if cut.clip is None or cut.start >= cut.end or index in content.cuts_with_text:
            continue
        if not any(
            caption.start < cut.end and cut.start < caption.end for caption in timeline.captions
        ):
            findings.append(
                f"Scene {cut.scene} has no speech or words on screen. Add one short text."
            )
    findings.extend(
        f'This text has no CSS entrance animation: "{text}".' for text in content.static_text
    )
    return findings


def _missing_price(job: Job, card_text: str) -> bool:
    page = job.product.page_text
    product_words, heading, prices = page.partition(page_text.PRICES_HEADING)
    product_words = product_words.partition(page_text.OFFERS_HEADING)[0]
    price_rows = prices.partition("\n\n")[0].splitlines()
    currencies = _CURRENCY_CODES | {
        code
        for row in price_rows
        if (recorded := _RECORDED_PRICE.match(row)) and (code := recorded[1])
    }
    codes = "|".join(sorted(currencies))
    marker = rf"(?:[$€£¥₹₩₽₺₫₪₱₦₴₲₡₵₸]|\b(?:{codes})\b)"
    money = re.compile(rf"(?:{marker}\s*{_AMOUNT}|{_AMOUNT}\s*{marker})")
    visible_prices = [match.group() for match in money.finditer(product_words)]
    has_price = bool(job.end_card_price or heading or visible_prices)
    if not has_price or money.search(card_text):
        return False
    amounts = {
        amount.group()
        for row in [job.end_card_price, *price_rows, *visible_prices]
        if (amount := _PRICE_AMOUNT.search(row))
    }
    return not amounts.intersection(_LABELLED_PRICE.findall(card_text))


def post_findings(job: Job, timeline: AdTimeline) -> None:
    page = job.words_page
    if page is not None and (rendered := _rendered_for(page, timeline)) is not None:
        for finding in rendered.get("findings", []):
            notices.post_notice(job, notices.WORDS_PAGE_FINDING, finding, Message.Level.PROBLEM)


TIMELINE_MOVED = (
    "The words page's timeline moved. Elements tied to a cut follow it automatically. "
    "Check the other times on the page."
)


def _rendered_for(page: Page, timeline: AdTimeline) -> RenderedPage | None:
    timings = timings_of(timeline)
    redrawn = page.get("redrawn")
    if redrawn is not None and redrawn["timings"] == timings:
        return redrawn
    return page if page["timings"] == timings else None


class _RedrawNeeded(Exception):
    def __init__(self, job: Job, timeline: AdTimeline, *, unreadable: bool = False) -> None:
        self.job = job
        self.timeline = timeline
        self.unreadable = unreadable


def drawing(job: Job) -> AbstractContextManager[None]:
    return step_lines.showing(job, "Drawing the words")


def with_current_drawing[Result](operation: Callable[[], Result]) -> Result:
    """Draw outside the job lock so the waiting bubble can show it, then recheck the edit."""
    try:
        return operation()
    except _RedrawNeeded as needed:
        _redraw(needed)
    try:
        return operation()
    except _RedrawNeeded as needed:
        raise DrawingFailed(
            "The ad changed while drawing the words, or the saved drawing could not be read. "
            "Try again with the current ad."
        ) from needed


def layer_for(job: Job, timeline: AdTimeline, path: Path) -> Path:
    page = job.words_page
    assert page is not None
    saved = _rendered_for(page, timeline)
    if saved is None:
        raise _RedrawNeeded(job, timeline)
    try:
        file_store.copy_to(saved["layer"], path)
    except OSError as error:
        raise _RedrawNeeded(job, timeline, unreadable=True) from error
    return path


def text_for(job: Job, timeline: AdTimeline) -> list[str]:
    page = job.words_page
    assert page is not None
    saved = _rendered_for(page, timeline)
    if saved is None:
        raise _RedrawNeeded(job, timeline)
    return saved["text"]


def _redraw(needed: _RedrawNeeded) -> None:
    job, timeline = needed.job, needed.timeline
    page = job.words_page
    assert page is not None
    if needed.unreadable:
        notices.post_notice(
            job,
            notices.WORDS_PAGE_LAYER_MISSING,
            "The saved words page drawing could not be read. Redrawing it from its HTML.",
            Message.Level.PROBLEM,
        )
    try:
        with TemporaryDirectory(prefix="ad-words-") as folder:
            with drawing(job):
                drawn = words_page.draw_words_draft(
                    page["html"],
                    seconds=timeline.seconds,
                    cuts=timeline.cuts,
                    output=Path(folder) / "words.mov",
                    files=loads(page["pictures"]),
                    brand_colours=page["brand_colours"],
                    sample_frames=False,
                )
            if drawn.value is None:
                raise DrawingFailed("\n".join(drawn.problems))
            layer = file_store.save_file("words-page.mov", drawn.value.path)
    except OSError as error:
        raise DrawingFailed("The words page drawing could not be saved.") from error
    redrawn: RenderedPage = {
        "timings": timings_of(timeline),
        "text": list(drawn.value.text),
        "layer": layer,
        "findings": findings_of(drawn.value, job, timeline),
    }
    updated = page.copy()
    updated["redrawn"] = redrawn
    # A new source saved while the old one was drawing owns the page from then on.
    # The render and readable text describe the same cut times even if the edit moves again.
    if Job.objects.filter(pk=job.pk, words_page=page).update(words_page=updated):
        job.words_page = updated
