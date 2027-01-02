"""Change a part of the app's end card on one ad: its photo as the Producer judges best, any other
part with the owner's words that asked for it."""

from typing import Literal

from django.db import transaction
from pydantic import BaseModel, Field

from chat.models import Message
from jobs import ad_words, end_card_example, notices, words_page
from jobs.end_card_example import (
    BUTTON_COLOUR,
    COLOURS,
    GROUND_COLOUR,
    HIDE_ONLY,
    HIDEABLE,
    PHOTO,
    RATING,
    WHOLE_CARD,
    WORDS_COLOUR,
)
from jobs.models import Job

from . import owner_quotes
from .loop import Refused
from .models import ToolCall
from .producer_common import AdTool, _a_planned_job

Part = Literal[
    "photo",
    "name",
    "fact",
    "price",
    "rating",
    "button",
    "website",
    "logo",
    "ground_colour",
    "words_colour",
    "button_colour",
    "whole_card",
]

NO_OWNER_WORDS = (
    "owner_words is empty. Quote the owner's words that asked for this change to the end card. "
    "Without them, the card stays as it is."
)

_COLOUR_NAMES = {
    GROUND_COLOUR: "ground colour",
    WORDS_COLOUR: "words colour",
    BUTTON_COLOUR: "button colour",
}


class CardChange(BaseModel):
    part: Part
    do: Literal["set", "hide", "put_back"] = Field(
        description="set: show `to` in its place. hide: leave the part off (price, rating, "
        "button, website or logo). put_back: back to the app's own; for the "
        "rating, show the page's rating, which the app leaves off when it is weak."
    )
    to: str = Field(
        default="",
        description="For set: a picture name from the may-be-shown list or one you made "
        "(photo); the words (name, fact, price, button); a #rrggbb colour (ground_colour, "
        "words_colour, button_colour); or your own end-card HTML and inline CSS for an ask "
        "the parts can't do (whole_card).",
    )


class ChangeEndCard(AdTool):
    """Change the end card the app puts on this ad, when the owner asked for that change.
    The owner asked when they named the end card or something on it: its price, button,
    photo, colour, logo, product name or website. A line about how the film ends, such as
    "end on the product and the shop name", is about the last shot: the card already shows
    the product and the shop, so it asks for nothing on the card to change. Change only the
    parts they named. Each ad keeps its own changes, through every later words page and join.
    The product photo is yours to choose from the shop's real ones, so setting it alone needs
    no owner's words, unless the photo on the card was set with them."""

    name = "change_end_card"
    runs_while_paused = True

    changes: list[CardChange] = Field(min_length=1)
    owner_words: str = Field(
        default="",
        description="The owner's exact words that asked for these changes. Empty only when "
        "setting nothing but the photo, by your own choice.",
    )

    def run(self, call: ToolCall) -> str:
        job = _a_planned_job(call, ad=self.ad)
        assets = ad_words.assets_for(job)
        customer = ad_words.customer_assets(job.product)
        for change in self.changes:
            _check(change, assets, customer)
        quote = self.owner_words.strip()
        if quote:
            try:
                owner_quotes.check_session_quotes(call.session, [quote], through=call.read_up_to)
            except owner_quotes.QuoteNotFound as error:
                raise Refused(str(error)) from error
        elif not _own_photo_choice(job, self.changes):
            raise Refused(NO_OWNER_WORDS)
        with transaction.atomic():
            current = Job.with_dropped.select_for_update().get(pk=job.pk)
            moved = not ad_words.card_by_app(current)
            if not quote and not _own_photo_choice(current, self.changes):
                raise Refused(NO_OWNER_WORDS)
            if quote:
                changes = dict(current.end_card_changes or {})
                for change in self.changes:
                    if change.do == "put_back" and change.part == RATING:
                        changes[RATING] = end_card_example.SHOWN
                    elif change.do == "put_back":
                        changes.pop(change.part, None)
                    else:
                        changes[change.part] = change.to.strip() if change.do == "set" else ""
                current.end_card_changes = changes
                fields = ["end_card_changes"]
            else:
                current.end_card_photo = self.changes[-1].to.strip()
                fields = ["end_card_photo"]
            # A photo just put back is not kept as the one already on the card.
            card = end_card_example.app_card(
                current,
                keep_photo=not any(
                    change.part == PHOTO and change.do == "put_back" for change in self.changes
                ),
            )
            page = current.words_page
            if page is not None:
                # A page from before the app placed its card loses the card it typed, so the
                # next join draws the app's card with this change.
                words_html = (
                    page["words_html"]
                    if page.get("app_card") and "words_html" in page
                    else end_card_example.without_typed_card(page["html"])[0]
                )
                html = ad_words.with_card(
                    words_page.without_named_pictures(words_html, customer)[0],
                    words_page.without_named_pictures(card.html, customer)[0],
                )
                newest = ad_words.assets_for(current)
                updated = page.copy()
                updated["html"] = html
                updated["words_html"] = words_html
                updated["app_card"] = True
                # A picture made after the page was written, such as a new card photo.
                updated["pictures"] = newest.pictures
                updated["brand_colours"] = newest.colours
                updated["card_changed"] = True
                updated.pop("redrawn", None)
                current.words_page = updated
                fields.append("words_page")
            current.save(update_fields=fields)
            said = (
                f" Owner's words: “{quote}”." if quote else " The Producer's own choice of photo."
            )
            for change in self.changes:
                notices.post_notice(
                    current,
                    notices.END_CARD_CHANGED,
                    f"{self.name}: {_described(change)}.{said}",
                    Message.Level.INFO,
                )
        done = "; ".join(_described(change) for change in self.changes)
        if moved:
            then = (
                "From now on the app puts its end card on this ad, in place of the card the "
                "words page typed; the next join draws it."
            )
        elif page is not None:
            then = (
                "The next join draws the ad with the changed card; write_words_page shows it "
                "first, with only the words over the scenes."
            )
        else:
            then = "The words page shows the changed card."
        return (
            f"Saved on the end card: {done}. {then}\n"
            f"{end_card_example.told(card, current.end_card_changes)}"
        )


def _check(change: CardChange, assets: ad_words.Assets, customer: dict[str, int]) -> None:
    to = change.to.strip()
    part = change.part.replace("_", " ")
    if change.do == "hide" and change.part not in HIDEABLE:
        raise Refused(f"the {part} can't be hidden: set it to something else or put it back.")
    if change.do == "set":
        if change.part in HIDE_ONLY:
            raise Refused(f"the {part} can only be hidden or put back.")
        if not to:
            raise Refused(f"`to` is empty for the {part}. Say what to show, or hide it.")
        if change.part in COLOURS and not end_card_example.is_colour(to):
            raise Refused(f"the {part} takes a #rrggbb colour, such as #2a2f3a.")
        if change.part == PHOTO:
            check_card_photo(to, assets, customer)


def check_card_photo(name: str, assets: ad_words.Assets, customer: dict[str, int]) -> None:
    """Refuse a photo the end card can't show: a customer's, or none of this ad's library."""
    if name in customer:
        raise Refused(
            f"{name} is a customer's photo and may not be shown on screen. Use a picture "
            "from the may-be-shown list."
        )
    if not name.startswith("picture-") or name not in assets.pictures:
        raise Refused(
            f"{name} isn't a picture of this ad's library. Use a picture name from the "
            "may-be-shown list."
        )


def _own_photo_choice(job: Job, changes: list[CardChange]) -> bool:
    """Whether these changes only choose the photo, on a card whose photo the owner did not."""
    return (
        ad_words.card_by_app(job)
        and all(change.part == PHOTO and change.do == "set" for change in changes)
        and not end_card_example.owners_photo(job.end_card_changes)
    )


def _described(change: CardChange) -> str:
    part = _COLOUR_NAMES.get(change.part, change.part.replace("_", " "))
    if change.do == "put_back" and change.part == RATING:
        return "rating put back"
    if change.do == "put_back":
        return f"{part} put back to the app's own"
    if change.do == "hide":
        return f"{part} hidden"
    if change.part == WHOLE_CARD:
        return "whole card set to your own HTML"
    return f"{part} set to “{change.to.strip()}”"
