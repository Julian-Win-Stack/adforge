"""The saved words page and the named files it may draw from."""

import re
import unicodedata
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from io import BytesIO
from itertools import batched
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Literal, NotRequired, TypedDict

from django.db.models import Q
from PIL import Image

from adforge import file_store
from chat.models import Message

from . import (
    cast,
    library,
    notices,
    on_screen_check,
    page_text,
    product_options,
    step_lines,
    words_page,
)
from .models import Job, Product
from .plan_checks import usable_shop_photos

if TYPE_CHECKING:
    from .work import AdTimeline


class RenderedPage(TypedDict):
    timings: list[list[float]]
    layer: str
    text: list[str]
    review: NotRequired[words_page.ReviewRecord | None]
    # True when the app's end card was drawn on a page of its own. A drawing from before that
    # let the caption rules restyle the card, so the next join draws it again.
    card_apart: NotRequired[bool]


class WordsAnswer(TypedDict):
    """The Producer's answer at a join for one scene with words, and what it was given for."""

    answer: str
    layer: str
    clip: int
    window: dict[str, Any] | None


class Page(RenderedPage):
    html: str
    end_card_seconds: float
    pictures: dict[str, str]
    brand_colours: list[str]
    redrawn: NotRequired[RenderedPage]
    recovered_scenes: NotRequired[dict[str, str]]
    # False once a page written before layout findings existed is first measured at a join,
    # until that join's answer tells the Producer; True from then on.
    layout_told: NotRequired[bool]
    # The same for a page written before still findings existed.
    still_told: NotRequired[bool]
    # Scene number (as text) to the Producer's words-and-product answer at a join. A new page
    # starts without any.
    words_and_product: NotRequired[dict[str, WordsAnswer]]
    # True when the app put its own end card after the Producer's words (`words_html`); False
    # or missing when the Producer typed the whole page, end card included.
    app_card: NotRequired[bool]
    words_html: NotRequired[str]
    # The end card changed after this page was drawn: the join draws the page again.
    card_changed: NotRequired[bool]


class DrawingFailed(Exception):
    """The page could not be drawn for the current cut times."""


@dataclass(frozen=True)
class Assets:
    pictures: dict[str, str]
    colours: list[str]
    # The named library pictures that failed the on-screen check, with its reasons.
    not_on_screen: dict[str, str] = field(default_factory=dict)

    def describe(self, *, product_colours: Sequence[str] | None = None) -> str:
        fonts = ", ".join(words_page.FONT_NAMES)
        pictures = ", ".join(self.pictures) or "none"
        colours = (
            ", ".join(
                f"--brand-{number}: {colour}" for number, colour in enumerate(self.colours, 1)
            )
            or "none"
        )
        resources = f"Fonts: {fonts}. Named pictures: {pictures}."
        for name, reason in self.not_on_screen.items():
            resources += f" {name}: {on_screen_check.not_for_on_screen_use(reason)}"
        if product_colours is None:
            return f"{resources} Brand colours: {colours}."
        product = (
            f"Product photo colours: {', '.join(product_colours)}."
            if product_colours
            else "No colours could be read from the product photos."
        )
        return f"{resources} {product} Shop website colours: {colours}."


_PICTURE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".bmp"}
_COLOUR = re.compile(r"#[0-9A-Fa-f]{6}")


def assets_for(job: Job) -> Assets:
    """The pictures in this ad's library and the branding kept from its shop."""
    pictures = {}
    failing = {}
    for entry in library.library_of(job):
        name = _picture_name(f"picture-{entry.number}", entry.file)
        if name:
            pictures[name] = entry.file
            if entry.on_screen == on_screen_check.FAILS:
                failing[name] = entry.on_screen_note
    product = job.product
    if logo := _logo(product):
        name, file = logo
        pictures[name] = file
    colours = getattr(product, "brand_colours", None) or product.selling_facts.get("brand_colours")
    return Assets(
        pictures,
        [colour for colour in colours if isinstance(colour, str) and _COLOUR.fullmatch(colour)]
        if isinstance(colours, list)
        else [],
        failing,
    )


def _logo(product: Product) -> tuple[str, str] | None:
    """The shop logo's picture name and file, when the shop has one."""
    logo = getattr(product, "shop_logo", None) or product.selling_facts.get("shop_logo")
    if isinstance(logo, str) and (name := _picture_name("shop-logo", logo)):
        return name, logo
    return None


# What `screen_states` says of each picture: its state, as screen_pictures' sentences name it.
MAY_BE_SHOWN = "may be shown"
FAILED = "failed the on-screen check"
NOT_CHECKED = "not checked yet"


@dataclass(frozen=True)
class ScreenPicture:
    name: str
    state: str
    # The failed check's first words, or "".
    reason: str = ""

    @property
    def named(self) -> str:
        return f"{self.name} ({self.reason})" if self.reason else self.name


def screen_states(product: Product) -> tuple[list[ScreenPicture], str]:
    """Each library picture that may go on screen with its on-screen state, by its exact
    words-page name, and the shop logo's name (or ""). Cast portraits are left out: they are
    drawn from, never shown as they are."""
    pictures = []
    for item in product.library.order_by("number"):
        name = _picture_name(f"picture-{item.number}", item.file)
        if name is None or cast.is_portrait_label(item.label):
            continue
        if item.source.get("came_from") == library.CUSTOMER_PHOTO_SOURCE:
            pictures.append(ScreenPicture(name, FAILED, library.CUSTOMER_PHOTO_ON_SCREEN_NOTE))
            continue
        # A picture of one product option is shown only in an ad featuring that option.
        if item.option:
            name += f" (shows {item.option})"
        if item.on_screen == on_screen_check.PASSES:
            pictures.append(ScreenPicture(name, MAY_BE_SHOWN))
        elif item.on_screen == on_screen_check.FAILS:
            words = item.on_screen_note.split()
            reason = " ".join(words[:_REASON_WORDS]).rstrip(".")
            more = "…" if len(words) > _REASON_WORDS else ""
            pictures.append(ScreenPicture(name, FAILED, f"{reason}{more}" if reason else ""))
        else:
            pictures.append(ScreenPicture(name, NOT_CHECKED))
    logo = _logo(product)
    return pictures, logo[0] if logo else ""


def screen_pictures(product: Product) -> str:
    """Which library pictures may be shown on screen as themselves, by their exact words-page
    names, which failed the on-screen check and why, and which are not checked yet (#1232)."""
    pictures, logo = screen_states(product)
    if not pictures:
        return ""

    def named(state: str) -> list[str]:
        return [picture.named for picture in pictures if picture.state == state]

    passed, failed, unchecked = named(MAY_BE_SHOWN), named(FAILED), named(NOT_CHECKED)
    lines = [
        "From the app, library pictures by their exact words-page names (picture-N is library "
        f"item N): may be shown: {', '.join(passed) or 'none yet'}."
    ]
    if failed:
        lines.append(f"Failed the on-screen check: {', '.join(failed)}.")
    if unchecked:
        lines.append(f"Not checked yet: {', '.join(unchecked)}.")
    if logo:
        lines.append(f"Shop logo: {logo}.")
    return " ".join(lines)


# A failed picture's reason is cut to its first words, to keep the list short.
_REASON_WORDS = 8


def product_photo_colours(job: Job, *, card_pictures: Sequence[str] = ()) -> list[str]:
    """Read colours from the end card's product photos or the ad's saved choices."""
    candidates = job.product.library.filter(
        Q(file__in=card_pictures) | Q(number__in=job.product_photos)
    )
    by_number = {
        photo.number: photo.file
        for photo in usable_shop_photos(
            [library.entry(row) for row in candidates], product_options.chosen(job)
        )
    }
    eligible = set(by_number.values())
    planned = (by_number[number] for number in job.product_photos if number in by_number)
    for key in dict.fromkeys((*card_pictures, *planned)):
        if key not in eligible:
            continue
        try:
            colours = photo_colours(file_store.read(key))
        except OSError, Image.DecompressionBombError:
            continue
        if colours:
            return colours
    return []


def photo_colours(data: bytes) -> list[str]:
    with Image.open(BytesIO(data)) as photo:
        limit = Image.MAX_IMAGE_PIXELS
        if limit is not None and photo.width * photo.height > limit:
            return []
        photo.thumbnail((128, 128), Image.Resampling.BOX)
        # Exclude transparent pixels and near-white backgrounds before quantizing.
        foreground = [
            (r, g, b)
            for r, g, b, alpha in batched(photo.convert("RGBA").tobytes(), 4, strict=True)
            if alpha >= 128 and min(r, g, b) < 235
        ]
    if not foreground:
        return []
    sample = Image.new("RGB", (len(foreground), 1))
    sample.putdata(foreground)
    swatches = sample.quantize(colors=3).convert("RGB").getcolors() or []
    ranked = sorted(((-count, rgb) for count, rgb in swatches if isinstance(rgb, tuple)))
    return ["#{:02x}{:02x}{:02x}".format(*rgb) for _, rgb in ranked]


def _picture_name(named: str, key: str) -> str | None:
    suffix = Path(key).suffix.lower()
    return f"{named}{suffix}" if suffix in _PICTURE_SUFFIXES else None


def customer_assets(product: Product) -> dict[str, int]:
    """Names reserved for customer photos, whose files the page may never load."""
    rows = product.library.filter(source__came_from=library.CUSTOMER_PHOTO_SOURCE)
    return {
        name: number
        for number, file in rows.values_list("number", "file")
        if (name := _picture_name(f"picture-{number}", file)) is not None
    }


def loads(pictures: dict[str, str]) -> dict[str, words_page.Picture]:
    return {name: partial(file_store.read, key) for name, key in pictures.items()}


def layer_of(page: Page | None) -> str | None:
    """The drawing an ad of this page is known by: the page's own, or the one that replaced it
    when the page was drawn before its card was kept apart."""
    if page is None:
        return None
    if not _card_sealed(page, page):
        redrawn = page.get("redrawn")
        if redrawn is not None and _card_sealed(page, redrawn):
            return redrawn["layer"]
    return page["layer"]


def timings_of(timeline: AdTimeline) -> list[list[float]]:
    """Only the ad's clock affects where page elements tied to a cut appear."""
    return [[cut.scene, cut.start, cut.end] for cut in timeline.cuts]


TIMELINE_MOVED = (
    "The words page's timeline moved. Elements tied to a cut follow it automatically. "
    "Check the other times on the page."
)


def _rendered_for(page: Page, timeline: AdTimeline) -> RenderedPage | None:
    timings = timings_of(timeline)
    redrawn = page.get("redrawn")
    if redrawn is not None and redrawn["timings"] == timings and _card_sealed(page, redrawn):
        return redrawn
    drawn = page["timings"] == timings and not page.get("card_changed")
    return page if drawn and _card_sealed(page, page) else None


def _card_sealed(page: Page, drawing: RenderedPage) -> bool:
    return not page.get("app_card") or drawing.get("card_apart", False)


# Parts the Producer's words from the app's card in a page's saved HTML.
_CARD_MARK = "\n<!-- The app's end card -->\n"


def with_card(words_html: str, card_html: str) -> str:
    """The page as saved: the Producer's words over the scenes, then the app's card. A mark the
    Producer copied back from the saved page is dropped, so only the app's own parts them."""
    return f"{words_html.replace(_CARD_MARK.strip(), '')}{_CARD_MARK}{card_html}"


def words_and_card(page: Page) -> tuple[str, str]:
    """The saved page's words HTML and its app card HTML ("" when the Producer typed the
    card), which are drawn apart."""
    html = page["html"]
    if not page.get("app_card"):
        return html, ""
    if _CARD_MARK in html:
        words_html, _, card_html = html.partition(_CARD_MARK)
        return words_html, card_html
    # A page saved before the mark: the card is its last section and that card's own styles.
    start = html.rfind('<section id="example-card"')
    if start < 0:
        return html, ""
    style = html.rfind("<style>", 0, start)
    if style >= 0 and "#example-card" in html[style:start]:
        start = style
    return html[:start], html[start:]


def card_by_app(job: Job) -> bool:
    """Whether the app puts its end card on this ad. An ad whose words page was written before
    the app placed its card keeps the card the Producer typed, until a change is saved."""
    page = job.words_page
    return page is None or page.get("app_card", False) or job.end_card_changes is not None


def card_drawn_by_app(job: Job) -> bool:
    """Whether the end card is the app's drawing, not the Producer's own whole-card HTML."""
    return card_by_app(job) and not (job.end_card_changes or {}).get("whole_card")


class _RedrawNeeded(Exception):
    def __init__(
        self,
        job: Job,
        timeline: AdTimeline,
        *,
        unreadable: bool = False,
        inspect_only: bool = False,
    ) -> None:
        self.job = job
        self.timeline = timeline
        self.unreadable = unreadable
        self.inspect_only = inspect_only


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


MEASURED_AT_JOIN = "Measured on the saved words page at this join:"
# Findings added after pages were already saved: the page's flag that says whether they were
# told, and the review's findings. A page saved before one existed is told it once at its next join.
_LATER_MEASURES: dict[
    Literal["layout_told", "still_told"], Literal["layout_findings", "still_findings"]
] = {
    "layout_told": "layout_findings",
    "still_told": "still_findings",
}


def _measured(
    job: Job, timeline: AdTimeline, saved: RenderedPage
) -> words_page.ReviewRecord | None:
    """The saved drawing's review, inspected first if it predates a check, and its layout and
    still findings told once for a page written before they were measured."""
    review = saved.get("review")
    if "review" not in saved or (
        review is not None
        and any(name not in review for name in ("card_findings", *_LATER_MEASURES.values()))
    ):
        raise _RedrawNeeded(job, timeline, inspect_only=True)
    page = job.words_page
    assert page is not None
    untold = [flag for flag in _LATER_MEASURES if page.get(flag) is False]
    if untold:
        if review is not None and (
            found := [
                finding for flag in untold for finding in review.get(_LATER_MEASURES[flag], ())
            ]
        ):
            timeline.closing.append(f"{MEASURED_AT_JOIN} {' '.join(found)}")
        told = page.copy()
        for flag in untold:
            told[flag] = True
        _save_render(job, page, told)
    return review


def measure_saved(job: Job, timeline: AdTimeline) -> None:
    """Before a join reuses an earlier render, measure a saved page drawn for this timeline. A
    page drawn before its card was kept apart is drawn again first, so the join makes the ad
    anew instead of keeping one whose card the captions restyled."""
    page = job.words_page
    if page is None:
        return
    if (saved := _rendered_for(page, timeline)) is not None:
        _measured(job, timeline, saved)
    elif not _card_sealed(page, page):
        raise _RedrawNeeded(job, timeline)


def review_for_join(job: Job, timeline: AdTimeline) -> words_page.ReviewRecord | None:
    """The review of the page drawn for this timeline, drawn first when none is saved yet."""
    page = job.words_page
    if page is None:
        return None
    saved = _rendered_for(page, timeline)
    if saved is None:
        raise _RedrawNeeded(job, timeline)
    return _measured(job, timeline, saved)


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
    review = _measured(job, timeline, saved)
    if findings := findings_for(job, review, card_by_app=card_drawn_by_app(job)):
        notices.post_notice(
            job,
            notices.WORDS_PAGE_FINDINGS,
            "Words page findings at the join. " + " ".join(findings),
            Message.Level.PROBLEM,
        )
    return path


def _redraw(needed: _RedrawNeeded) -> None:
    job, timeline = needed.job, needed.timeline
    page = job.words_page
    assert page is not None
    if needed.inspect_only:
        _inspect_saved(job, page, timeline)
        return
    if needed.unreadable:
        notices.post_notice(
            job,
            notices.WORDS_PAGE_LAYER_MISSING,
            "The saved words page drawing could not be read. Redrawing it from its HTML.",
            Message.Level.PROBLEM,
        )
    words_html, card_html = words_and_card(page)
    try:
        with TemporaryDirectory(prefix="ad-words-") as folder:
            with drawing(job):
                drawn = words_page.draw_words_draft(
                    words_html,
                    seconds=timeline.seconds,
                    cuts=timeline.cuts,
                    output=Path(folder) / "words.mov",
                    files=loads(page["pictures"]),
                    brand_colours=page["brand_colours"],
                    sample_frames=False,
                    card=card_html,
                )
            if drawn.value is None:
                raise DrawingFailed("\n".join(drawn.problems))
            layer = file_store.save_file("words-page.mov", drawn.value.path)
    except OSError as error:
        raise DrawingFailed("The words page drawing could not be saved.") from error
    redrawn: RenderedPage = {
        "timings": timings_of(timeline),
        "text": list(drawn.value.text),
        "review": drawn.value.review.record() if drawn.value.review is not None else None,
        "layer": layer,
        "card_apart": True,
    }
    updated = page.copy()
    updated["redrawn"] = redrawn
    _note_untold_measures(page, updated)
    _save_render(job, page, updated)


def _inspect_saved(job: Job, page: Page, timeline: AdTimeline) -> None:
    saved = _rendered_for(page, timeline)
    assert saved is not None
    words_html, card_html = words_and_card(page)
    with drawing(job):
        inspected = words_page.inspect_words_page(
            words_html,
            seconds=timeline.seconds,
            cuts=timeline.cuts,
            files=loads(page["pictures"]),
            brand_colours=page["brand_colours"],
            card=card_html,
        )
    review = inspected.value
    if review is None:
        notices.post_notice(
            job,
            notices.WORDS_PAGE_CHECK_FAILED,
            "The saved words page could not be inspected for the join. "
            + " ".join(inspected.problems),
            Message.Level.PROBLEM,
        )
    updated = page.copy()
    _note_untold_measures(page, updated)
    record = review.record() if review is not None else _kept_review(saved.get("review"))
    if saved is page:
        updated["review"] = record
    else:
        updated["redrawn"] = {**saved, "review": record}
    _save_render(job, page, updated)


def _kept_review(
    earlier: words_page.ReviewRecord | None,
) -> words_page.ReviewRecord | None:
    """When a saved page cannot be inspected again, its earlier findings stand, with the
    measures it predates left empty so the join goes on."""
    if earlier is None:
        return None
    kept = earlier.copy()
    kept.setdefault("card_findings", ())
    for findings in _LATER_MEASURES.values():
        kept.setdefault(findings, ())
    return kept


def _note_untold_measures(page: Page, updated: Page) -> None:
    """A page whose words-step answer had no layout or still findings gets them at its next
    join."""
    written = page.get("review")
    for flag, findings in _LATER_MEASURES.items():
        if flag not in page and (
            "review" not in page or (written is not None and findings not in written)
        ):
            updated[flag] = False


def _save_render(job: Job, page: Page, updated: Page) -> None:
    # A new source saved while the old one was drawing owns the page from then on.
    # The render and readable text describe the same cut times even if the edit moves again.
    if Job.with_dropped.filter(pk=job.pk, words_page=page).update(words_page=updated):
        job.words_page = updated


_CURRENCY = (
    r"(?:\$|\b(?:USD|CAD|AUD|NZD|GBP|EUR|JPY|CNY|INR|KRW|CHF|HKD|SGD|SEK|"
    r"NOK|DKK|PLN|MXN|BRL|AED|SAR|ZAR|THB|IDR|MYR|PHP|TWD|VND|dollars?|"
    r"euros?|pounds?|yen)\b)"
)
_AMOUNT = r"(?<!\d)\d+(?:[,.]\d+)*"
_PRICE = re.compile(
    rf"{_CURRENCY}[\s\u200e\u200f]*({_AMOUNT})|({_AMOUNT})[\s\u200e\u200f]*{_CURRENCY}"
    rf"|\b(?:price|costs?)\s*:?\s*({_AMOUNT})",
    re.IGNORECASE,
)
_BARE_AMOUNT = re.compile(_AMOUNT)
_SOURCE_PRICE = re.compile(rf"^({_AMOUNT})(?: ([A-Z]{{3}})\b)?")
_SHIPPING_THRESHOLD = re.compile(
    r"\b(?:shipping|delivery)(?:\s+(?:is\s+)?free)?(?:\s+on\s+orders?)?\s+"
    r"(?:over|above|from|of|at\s+least)\s+"
    rf"(?:{_CURRENCY}\s*)?{_AMOUNT}(?:\s*{_CURRENCY})?",
    re.IGNORECASE,
)


def _amount(word: str) -> Decimal:
    separator = max(word.rfind(","), word.rfind("."))
    decimal_places = len(word) - separator - 1
    digits = word.replace(",", "").replace(".", "")
    if separator >= 0 and decimal_places <= 2:
        return Decimal(digits[:-decimal_places] + "." + digits[-decimal_places:])
    return Decimal(digits)


def _marked_prices(text: str) -> set[Decimal]:
    return {
        _amount(next(amount for amount in match.groups() if amount))
        for match in _PRICE.finditer(text)
    }


def _product_prices(job: Job) -> tuple[set[Decimal], set[Decimal]]:
    """Known amounts and amounts that the source gives without a currency."""
    source = job.product.page_text.partition(page_text.PRICES_HEADING)[2].split("\n\n", 1)[0]
    recorded = [
        (_amount(match[1]), bool(match[2]))
        for line in source.splitlines()
        if (match := _SOURCE_PRICE.match(line))
    ]
    known = {amount for amount, _ in recorded}
    without_currency = {amount for amount, marked in recorded if not marked}
    planned = _standard_currency(job.end_card_price)
    if marked := _marked_prices(planned):
        return marked, marked & without_currency
    if match := _BARE_AMOUNT.search(planned):
        amount = _amount(match[0])
        return {amount}, {amount}
    return known, without_currency


def display_card_price(job: Job) -> str:
    """Use the plan's price or a price the shared shop record actually gives."""
    if job.end_card_price:
        return job.end_card_price
    source = job.product.page_text.partition(page_text.PRICES_HEADING)[2].split("\n\n", 1)[0]
    known = [(line, match) for line in source.splitlines() if (match := _SOURCE_PRICE.match(line))]
    if not known:
        return ""
    picked = product_options.chosen(job).casefold()
    if picked:
        matching = {
            match[0]
            for line, match in known
            if picked in {option.strip().casefold() for option in line.partition(":")[2].split(";")}
        }
        if len(matching) == 1:
            return matching.pop()
        return known[0][1][0] if len(known) == 1 and ":" not in known[0][0] else ""
    if len({match[2] for _, match in known}) > 1:
        return ""
    _, lowest = min(known, key=lambda entry: _amount(entry[1][1]))
    different_amounts = len({_amount(match[1]) for _, match in known}) > 1
    if different_amounts and not product_options.offered(job):
        return ""
    return f"From {lowest[0]}" if different_amounts else lowest[0]


def _standard_currency(text: str) -> str:
    return "".join("$" if unicodedata.category(char) == "Sc" else char for char in text)


def _shows_price(texts: Sequence[str], known: set[Decimal], without_currency: set[Decimal]) -> bool:
    for text in texts:
        product_text = _SHIPPING_THRESHOLD.sub("", _standard_currency(text))
        if (
            _marked_prices(product_text) & known
            or {_amount(word) for word in _BARE_AMOUNT.findall(product_text)} & without_currency
        ):
            return True
    return False


def card_prices(job: Job) -> tuple[frozenset[Decimal], frozenset[Decimal]]:
    """The amounts an end card may show as this ad's price, and those given without a currency."""
    known, without_currency = _product_prices(job)
    return frozenset(known), frozenset(without_currency)


def shows_price(
    texts: Sequence[str], prices: tuple[frozenset[Decimal], frozenset[Decimal]]
) -> bool:
    """Whether any of the texts shows one of the prices, as the words-page findings read it."""
    known, without_currency = prices
    return _shows_price(texts, set(known), set(without_currency))


def without_prices(text: str) -> str:
    """The text with every price and bare amount taken out."""
    return _BARE_AMOUNT.sub(" ", _PRICE.sub(" ", _standard_currency(text)))


_CARD_FINDING = "The end card"


def findings_for(
    job: Job, review: words_page.ReviewRecord | None, *, card_by_app: bool
) -> list[str]:
    """Find gaps in the rendered page without judging or changing the ad. The end card's
    findings are left out when the app drew the card: the Producer did not write it."""
    if review is None:
        return []
    if card_by_app:
        return [
            *(
                f"“{text[:120]}” has no entrance animation."
                for text in review["text_without_entrance"]
                if text not in review["card_text"]
            ),
            *(
                finding
                for finding in review.get("layout_findings", ())
                if not finding.startswith(_CARD_FINDING)
            ),
            *review.get("still_findings", ()),
        ]
    findings = []
    if not review["product_picture"]:
        findings.append(
            "The end card has no product picture. The end card always shows a photo of the "
            "product, even when the filmed shots show no people. A worn photo can be cropped "
            "to the product."
        )
    known, without_currency = _product_prices(job)
    if known and not _shows_price(review["card_text"], known, without_currency):
        findings.append("The end card has no price matching the product information.")
    findings.extend(
        f"“{text[:120]}” has no entrance animation." for text in review["text_without_entrance"]
    )
    findings.extend(review.get("card_findings", ()))
    findings.extend(review.get("layout_findings", ()))
    findings.extend(review.get("still_findings", ()))
    return findings
