"""The planning checks, run on the script before anything is rendered: the fact check,
the spoken clip estimate, and the owner's target length. What each model is handed,
what it must hand back, and the rules it follows."""

from dataclasses import dataclass
from typing import Literal, Self

from pydantic import BaseModel, Field, StrictInt, field_validator, model_validator

from chat.messages import ChatMessage
from gateway.types import Handoff, Judgement

from .owner_direction import OWNER_FACTS_RULE
from .pace import (
    END_CARD_SECONDS,
    h3_clip_seconds,
)
from .pace import LENGTH_ALLOWANCE_SECONDS as LENGTH_ALLOWANCE_SECONDS
from .scene_rules import NOT_A_CLAIM, SPOKEN_LINE_RULE
from .script_words import brand_missing


def h3_script_seconds(lines: list[str]) -> int:
    """The ad's length as whole clips, including the action after each line, and the end
    card after them (spec #401: its time counts toward the target)."""
    return sum(h3_clip_seconds(count_words(line)) for line in lines) + END_CARD_SECONDS


@dataclass(frozen=True)
class LengthFit:
    """A script's whole-clip duration and whether it fits the owner's target."""

    seconds: int
    fits: bool


def target_length_fit(lines: list[str], target_seconds: int) -> LengthFit:
    """Whether a script's whole clips play within the owner's target, including the end card.
    Shorter always fits, and up to LENGTH_ALLOWANCE_SECONDS over still does."""
    seconds = h3_script_seconds(lines)
    return LengthFit(seconds=seconds, fits=seconds <= target_seconds + LENGTH_ALLOWANCE_SECONDS)


# An explicit owner-approved rewrite sees the whole script.
KEEPS_ITS_PLACE = (
    "A rewritten line keeps its scene's place in the script: it follows on from the scenes "
    "before it and leads into the ones after, and never says again what another scene's line "
    "already says. When the line says what kind of thing the product is, or tells the "
    "page's story as the product's story, the rewrite still does. "
)

FACT_CHECK_INSTRUCTIONS = (
    """\
You check the script of a short video ad against the product page it was written from. \
You get the page's visible text, followed by any product data the page declares for \
search engines, the conversation with the shop owner so far, the colour the ad shows the \
product in, and the lines to check, each with its scene number. Each message in the \
conversation is labelled "user" for the shop owner or "producer" for the producer. You \
also get what the product's video says: the words said in each of the shop's product \
videos, one per video. What the product's video says counts as the shop's own words, like \
the page's text. \
And you get the moments of the shop's product videos, one a line: the video's number, \
the moment's number, its seconds, what happens and what is on screen.
Some scenes don't show the person talking: they show something else while the line is \
said, described in the scene's "shows", with how the product is used in it, its \
"usage", and what you can see at its end, its "result". A wrong "usage" or "result" is a \
wrong "shows". In a "shows", a "usage" and a "result", using the product the normal \
everyday way it is made to be used is not a claim and is never wrong: such as wearing a \
watch on the wrist, zipping up a jacket, cooking in a pan or pouring from a jug. Normal \
styling, such as a jacket worn over a T-shirt, is not a claim either, but how the product \
looks, such as its colour, shape or finish, still is. Where the page or the shop's videos \
tell how to use it, a different method is wrong unless the owner stated that method, \
such as an owner correction to how it should be used. This is for what a scene shows \
only: a spoken line is checked as below, every claim in it. Check the rest of what a \
scene shows like a line: what the product does or \
achieves, such as a wrinkle-free shirt or smoother skin, a use the page doesn't give, \
such as using it on a material or in a place the page doesn't name, and any number, size \
or price. A number, a size or a price must be stated by the page or the shop owner; a \
use or a result may instead be plainly shown by the shop's product videos or photos. \
When a scene has a "shows", you also get the product photos in the ad's colour and the \
photos each such scene picked. A photo marked as a frame of the product's video is a \
still from that video, with the scenes that picked it. The video moments, their frames \
and the page photos are the shop's own showing of how the product is used: a use or \
result they plainly show is shown by the shop, but only what can be seen in them. Any \
detail of a result that neither the owner nor the page states and they don't show, such \
as how long it lasts or how quickly it works, is wrong. Never read a fact such as a \
price, a number or a size from a photo or a moment.
Some scenes have an "overlay": words drawn on screen while the scene plays. The last \
scene also has the end card's words and price, drawn on the card that plays after it. \
Check an overlay and the end card like the scene's line: a wrong one is a wrong line.
Check every price, number, product name and claim in each line. A line is "ok" only if \
the page or the shop owner's own words state everything it claims. """
    + NOT_A_CLAIM
    + """ The producer's \
messages are there only to show what was asked: never take a fact from them, except a \
"shows" the producer proposed that the shop owner then approved, which with any change \
they asked for counts as the shop owner's own words. A claim \
nobody states is wrong, even if it is probably true: nothing may be guessed. A price \
must be the price a buyer pays today. Words that mean the same, such as "ml" and \
"millilitres", are not a problem.
For each wrong line, say whether the line, its "shows" or both are wrong, say what is \
wrong in one sentence, and quote what the page says about it, or say that the page \
doesn't mention it.
Decide "checked" after checking every line. A claim contradicted by the page is wrong
only when the owner never stated that claim themselves. An owner correction wins over
the page; never fail it or tell the producer to put back the page’s value.
Never ask the shop owner to settle the check.
Give one sentence saying why, written for the shop owner."""
    + "\n"
    + OWNER_FACTS_RULE
)

PLAN_FORM_FACT_RULES = (
    "A stated offer or reason to act now needs a source. Flag a spoken price when the "
    "product page gives no price or the owner asked to leave it out. If the page gives "
    "conflicting versions of a fact, report the claim unless the owner has resolved the "
    "conflict in their own words. When the product describes a fictional story or world, "
    "flag a line presenting it as real."
)

SHORTEN_LINE_INSTRUCTIONS = (
    """\
You are the producer of a short vertical video ad. A person speaks to camera, one line \
per scene. One scene's line takes too long to say: a scene can last only so long. You \
get the page's text, the conversation with the shop owner so far, labelled "user" for \
them and "producer" for you, the colour the ad shows the product in, the whole script, \
the scene whose line is too long, what that scene shows while the line is said if it \
doesn't show the person talking, and the most words that fit at the speed the chosen \
voice speaks.
Rewrite that one line to fit: stay within the most words, and keep what the line is for in the \
ad. """
    + KEEPS_ITS_PLACE
    + SPOKEN_LINE_RULE
    + """\
If it says the price, it must still say the price. Every claim must be stated by the page \
or by the shop owner's own words: your own messages only show what was asked. Never infer or \
guess."""
)


def count_words(text: str) -> int:
    return len(text.split())


def line_seconds(line: str, words_per_second: float) -> float:
    """How long the voice takes to say one line."""
    return count_words(line) / words_per_second


# Which part of a scene the fact check found wrong: its line, what it shows, or both.
Wrong = Literal["line", "shows", "both"]


class LineToCheck(BaseModel):
    scene: int
    line: str
    # What the scene shows while the line is said. None for the person talking to camera.
    shows: str | None = None
    # How the product is used in a scene that shows something, and the result it ends on.
    usage: str | None = None
    result: str | None = None
    # The words drawn along the top of the picture while the scene plays. None for none.
    overlay: str | None = None
    # The end card's visible words and price, on the card that plays after the last scene. Sent
    # with the last scene only, None for every other.
    end_card_line: str | None = None
    end_card_price: str | None = None


class FactCheckHandoff(Handoff):
    page_text: str
    conversation: list[ChatMessage]
    product_colour: str
    lines: list[LineToCheck]
    video_transcripts: list[str]
    # Saved before the moments were sent (round 12 and earlier, the eval's cases): none.
    video_moments: str = ""


class LineVerdict(BaseModel):
    scene: StrictInt
    verdict: Literal["ok", "wrong"]
    wrong: Wrong | None = Field(
        description='Whether the line, its "shows" or both are wrong, if "wrong". Null if "ok".'
    )
    problem: str | None = Field(description='What is wrong, if "wrong".')
    page_says: str | None = Field(
        description='What the page says about it, or that it doesn\'t mention it, if "wrong".'
    )

    @model_validator(mode="after")
    def _says_why_when_wrong(self) -> Self:
        if self.verdict == "wrong" and not (self.wrong and self.problem and self.page_says):
            raise ValueError(
                'A "wrong" line needs what is wrong, its problem and what the page says.'
            )
        return self


class FactCheck(Judgement):
    decision: Literal["checked"]
    lines: list[LineVerdict]


def fact_check_for(scenes: list[int], *, showing: list[int]) -> type[FactCheck]:
    """The fact check for exactly these scenes, of which `showing` have a "shows". A
    verdict missing, repeated or for a scene that wasn't sent, or finding fault with a
    "shows" a scene doesn't have, fails while the answer is read."""

    class FactCheckForScenes(FactCheck):
        @model_validator(mode="after")
        def _one_verdict_per_scene(self) -> Self:
            judged = sorted(verdict.scene for verdict in self.lines)
            if judged != sorted(scenes):
                raise ValueError(f"Expected one verdict for each of scenes {sorted(scenes)}.")
            for verdict in self.lines:
                if verdict.wrong in ("shows", "both") and verdict.scene not in showing:
                    raise ValueError(
                        f'Scene {verdict.scene} has no "shows": only its line can be wrong.'
                    )
            return self

    return FactCheckForScenes


class RewrittenLine(BaseModel):
    line: str

    @field_validator("line")
    @classmethod
    def _says_something(cls, line: str) -> str:
        if not line.strip():
            raise ValueError("The line can't be empty.")
        return line


def rewritten_line_for(brand: str = "") -> type[RewrittenLine]:
    """A rewrite of one scene's line. For the last scene of an ad with a `brand`, the new
    line still says the brand, as the planner's was made to (script_words.brand_missing)."""
    if not brand.strip():
        return RewrittenLine

    class RewrittenLastLine(RewrittenLine):
        @model_validator(mode="after")
        def _says_the_brand(self) -> Self:
            missing = brand_missing(self.line, brand)
            if missing is not None:
                raise ValueError(missing)
            return self

    return RewrittenLastLine


class ShortenLineHandoff(Handoff):
    owner_words: list[str] = Field(default_factory=list)
    page_text: str
    conversation: list[ChatMessage]
    product_colour: str
    script: list[LineToCheck]
    scene: int
    most_words: int
