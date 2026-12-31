"""The Ideas card is a conversation about the product, before deciding how to make an ad.

The Session owns the card and the owner can answer it once. Stored Plan cards still use
this endpoint and can be shown or answered using their original choices.
"""

import copy
import math
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal, Self, get_args

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from accounts import ad_limit
from adforge import file_store
from chat import messages, waiting_messages
from chat.models import Message, Session
from jobs import library_items, notices, pace, product_look, product_options, real_pictures
from jobs.clothes_ad import LONGER_SHOTS, has_longer_shots, is_clothes_ad
from jobs.clothes_ad_notes import (
    CLOTHES_AD_PICK_PICTURES_NOTE,
    CLOTHES_AD_PLAN_NOTE,
    DEC29_CLOTHES_AD_PLAN_NOTE,
)
from jobs.library import library_of
from jobs.models import Job, PlanCard, ProducedItem, Scene
from jobs.picture_rules import (
    CLOTHES_AD_ACTION,
    CLOTHES_AD_PEOPLE_BEFORE_PLAN,
    LAST_RESORT_FACT,
    ONE_PHOTO_PLAN_FACT,
    PEOPLE_BEFORE_PLAN,
    REAL_PICTURE_FACTS,
    REAL_PICTURE_ORDER,
    STORY_END,
    STORY_START,
    UNSEEN_STATE_FACT,
)
from jobs.tasks import prepare_real_pictures_later
from jobs.try_on_notes import TRY_ON_PICK_PICTURES_NOTE, TRY_ON_PLAN_NOTE

from . import free_ads, page_reads, try_on
from .loop import Refused, Tool
from .models import ToolCall
from .owner_duration import owner_ad_duration
from .producer_common import AdTool, _keep_job, _the_ad
from .try_on import is_try_on

USE_THE_PICKS = "Use the agent's picks."
# A draft whose chosen option has no photo is still waiting on the owner's choice.
NO_PHOTO = "option_without_photos"
ANSWER_THE_NEWEST = "That card was replaced. Please answer the newest one."
MOST_IDEA_CHARACTERS = 2000
_MAX_AD_RECORD_SECONDS = 32767
LENGTH = "length"
LENGTH_TARGET = "target_seconds"
# Marks a card saved since it shows the whole ad: each idea's `opens` is the whole ad in one
# sentence, and its feeling and shot lines are shown to the owner. Ideas on cards saved before
# carry shots and a feeling too, but their `opens` is the first seconds and neither is shown.
WHOLE_AD = "whole_ad"
# A card answered before the Producer took from it keeps the owner's own answer here, so the
# message that carried it reads the same on every later turn (ADR 0026).
FIRST_ANSWER = "first_answer"
_PLAN_GUIDANCE = "producer_plan_guidance"
BEFORE_PLAN = f"Before you write the plan. {UNSEEN_STATE_FACT}"
PICK_PICTURES_NOTE = (
    "Now give each shot of the picked idea its picture, without rewriting the story around "
    "the pictures. For each shot ask: must the viewer trust what they see of the product here "
    "(its pattern, a detail, the logo, the inside, the close look at the product)? Then the "
    "shot starts from a real picture, which shows the shop's exact product. Every other shot "
    "(the person, the room, the moment) is drawn, with the product smaller in the frame or on "
    "screen briefly. As a rule of thumb, real pictures carry one or two shots of a story ad. "
    "In a product-shot idea every shot starts from a real picture."
)
SHOOTING_NOTE = (
    "Keeping the story readable when it is filmed. Each shot carries a short must-be-seen "
    "list. Put it in that shot's picture request, with those things large and in the "
    "foreground: the video model drops small things at the back first. A crowd or a place the "
    "story needs goes into the starting picture, never only into the filming request, and "
    "when it comes back in a later shot, start that shot from the same picture so it does not "
    "change. Words on a phone, a card, a note or a sign are not drawn: they go on as on-screen "
    "words, each beside the person whose words they are. Look at every starting picture and "
    "every clip for its list, and make it again when something on the list is missing."
)
# What a picked story hands on beside its shots: its start, the reason to buy and its end.
STORY_SCENES_NOTE = (
    "Carry the story's start, its reason to buy and its end into the plan. The first scene shows "
    "what the person misses, and the product is not in its picture. In the scene that shows why "
    "to buy, the viewer sees the product do it; words on screen may name it and do not stand in "
    "for it. When that scene names one of the shop's own pictures of a screen or a page, show "
    "that picture itself, big enough to read, and never a drawn screen or page. The last scene "
    "is set where the change says the last shot happens. When the change says the product makes "
    "the light, or how the whole room or person looks, different between the start and the end, "
    "start the plan's place box with 'light per shot:' and give each scene its own light and "
    "look, so the start is drawn without what the product gives and the end is drawn changed "
    "by it. When it does not, the shots share one light."
)
STORY_SHOTS_NOTE = (
    "Carry these into the plan and the pictures. Each shot does for the ad what its line says it "
    "does. Where a shot names "
    "what someone does because of the change, write that action into the scene step by step, "
    "long enough to fill its seconds, and put whoever does it and the thing they do it with in "
    "its starting picture. When the story "
    "moves to another place, write each place into its own shot's picture request, with what "
    "makes it look different from the other one and the camera far enough back to see where we "
    "are."
)
# Sent with ideas saved in spec #2121's form. Kept for saved chats (ADR 0026).
OLD_STORY_SHOTS_NOTE = (
    "Carry these into the plan and the pictures. Each shot keeps its part of the story and "
    "changes what its line says it changes. Where a shot names "
    "what someone does because of the change, write that action into the scene step by step, "
    "long enough to fill its seconds, and put whoever does it and the thing they do it with in "
    "its starting picture. When the story "
    "moves to another place, write each place into its own shot's picture request, with what "
    "makes it look different from the other one and the camera far enough back to see where we "
    "are."
)
# What the detail of a picked try-on or clothes ad says in place of the story's shape and scenes.
A_TRY_ON = "This idea is a try-on, not a story."
A_CLOTHES_AD = "This idea is the clothes ad: short shots, not a story."
TRY_ON_SPECIAL = "What is special about this piece, and what the buyer gets from it"
TRY_ON_SHOWN = "How the scenes show it"
SHOOTING_NOTE_SHORT = (
    "Keep the story readable when it is filmed: each shot's must-be-seen list goes into its "
    "picture request, large and in the foreground; words on a phone, card, note or sign go on "
    "as on-screen words beside their owner, never drawn; look for the list in every starting "
    "picture and clip, and make it again when something is missing."
)
IDEA_PHOTOS = (
    "The idea you are planning starts its shots from these real pictures: {shots} Give each "
    "shot its picture in the plan's photo boxes. A shot kept from a real picture shows that "
    "picture's own people and place, so plan each of those scenes as its picture's own moment."
)
CLOSEST_PHOTO_SHOT = (
    "So change any shot of the chosen idea that shows the product in a part or state no picture "
    "shows, and keep the ad one story. Put what the owner asked for beyond the Ideas card into "
    "the plan. When what they asked for needs a part or state no picture shows, plan the closest "
    "shot the pictures do show, and write in this step's note for later which shot that is and "
    "which photo would make the owner's shot real. Do not wait for that photo: make the ad now, "
    "and tell the owner in one line with the finished ad which photo would add their shot."
)
PRODUCT_PHOTO_SIDES = 'The product description says: "{label}: {sides}"'
# Chosen ideas the owner's words changed when the Producer took them, by their index on the
# card.
CHANGED_IDEAS = "changed_ideas"
# The title each ad started from a card was made from, by ad number, over every take: the
# owner's answer alone can't name ads a later take started or changed.
AD_TITLES = "ad_titles"
# On the card: the indexes of its ideas an ad was started from, by its answer or a later take,
# kept once a take started one. Ads the owner dropped still count.
MADE_IDEAS = "made_ideas"
GIFT_BOX = "gift_box"
_CARD_SHOWN = "The Ideas card is shown."
_NO_PHOTO_NEXT = (
    "Show a replacement Ideas card offering options that have usable photos. "
    "If none can be shown, wait for a usable photo."
)


def saved_card_answer(call: ToolCall) -> str:
    """Recover the answer when the owner-visible card committed before the tool did."""
    if PlanCard.objects.filter(tool_call=call).exists():
        return call.result or _CARD_SHOWN
    return ""


class Idea(BaseModel):
    """One idea the shop owner can make into an ad."""

    kind: str = Field(
        description="After the idea is written: the ad type from the ad types playbook it is "
        "closest to, or 'Original' when it follows none. The types are starting points, not a "
        "menu."
    )
    seconds: int = Field(description="How long the ad is, in seconds.")
    title: str = Field(description="A short title, a few words.")
    built_on: str = Field(
        description="The want this idea is built on: one from the card's want box, said for this "
        "idea's buyer and moment."
    )
    opens: str = Field(description="What the ad's first seconds show.")
    why: str = Field(description="Why this idea fits the product and its buyer.")
    different_from_video: str = Field(
        default="",
        description="For an idea following an attached reference ad, one line saying what "
        "will be different. Empty when there is no difference or no reference ad for this idea.",
    )

    @field_validator("seconds")
    @classmethod
    def fits_the_ad_record(cls, value: int | None) -> int | None:
        # Job.target_seconds is a PositiveSmallIntegerField. The app works out the one-agent
        # idea's length, so it may arrive empty.
        if value is not None and not 0 < value <= _MAX_AD_RECORD_SECONDS:
            raise ValueError("the ad length must be positive and fit in the ad record")
        return value


StoryShape = Literal["two pictures", "built", "product shots"]
ShotPart = Literal[
    "before", "setup", "why it matters", "the change", "proof", "the after", "product shot"
]


def _none_when_off(labels: Any) -> BeforeValidator:
    """A label off the short list counts as an empty box, so it never costs the whole card."""
    allowed = get_args(labels)
    return BeforeValidator(lambda value: value if value in allowed else None)


class Shot(BaseModel):
    does_for_story: str = Field(
        default="",
        description="Hidden from the owner. Answer this before you write the shot's own line: "
        "what does this shot do for the story, and what would the viewer not understand, or not "
        "want, if it were cut? Answer in one sentence that names what the viewer would not "
        "understand, or not want, without it. A label for the shot's job, such as 'set up the "
        "problem', is not an answer. When the answer would repeat the shot before it, the answer "
        "is 'nothing'. When the answer is 'nothing', there is no shot: leave it out and "
        "give its seconds to the last shot. Examples for an invented scarf. A shot to keep: "
        "'Without it the viewer never sees that one hand is stuck holding her collar, so her free "
        "hands at the end mean nothing.' A 'nothing': 'She is still at the bus stop holding her "
        "collar, and the shot before already showed it.' Carrying a thing from one place to "
        "another, or "
        "putting it down, is not worth a shot of its own: show the thing already doing its work "
        "in the new place. In a product-shot idea: what the viewer sees of the product here that "
        "no other shot shows.",
    )
    shows: str = Field(
        description="One short line for the shop owner, about 12 words: who does what. The "
        "owner has never made an ad and reads it to picture the shot. Name an "
        "object only when it is the product or the action needs it (a mirror). Leave "
        "out clothes, colours, light and camera words: they belong in the plan, written after "
        "the go. Example for an invented scarf: 'He wraps it around his daughter's neck and "
        "tucks the end in.'"
    )
    product_where: str = Field(
        description="Hidden from the owner. Where the product is in this shot: worn (on whom, "
        "where), held (by whose hand), in its box, on a surface, or 'not in this shot' and why "
        "the shot is worth its seconds without it. In a story, every shot from the product's "
        "first one on has someone using or wearing it: name who, and what they do with it. "
        "Carrying the product somewhere, or putting it down, is not using it. A "
        "product on a surface that nobody is using belongs to a product-shot idea."
    )
    done_because: str = Field(
        default="",
        description="Hidden from the owner. For two shots of a story, the one where things "
        "change and the last one: the next real thing a person or an animal DOES that the change "
        "makes possible. The feeling shows through it, so it is an action with a start and an "
        "end that fills its seconds, not a look, a smile, a held face or a nod. A second person "
        "or an animal in the shot does something too (reaches in, sits down, takes the other "
        "end); nobody "
        "only watches, and nobody is put in the shot only to react. Say what the eyes are on: "
        "what the hands are doing, or another thing inside the frame. A reflection in a mirror "
        "the camera faces, or the path ahead while the camera backs away along it, films as a "
        "look at the lens. 'none' on every other shot and in a product-shot idea.",
    )
    differs_from_before: str = Field(
        description="Hidden from the owner. What a viewer sees change from the shot before: "
        "the view, the distance, the setting, or something entering the frame. 'first shot' "
        "for the first one. Two shots of the same thing from the same view read as one shot "
        "filmed twice. When the story moves to another place, say what makes the two places look "
        "clearly different (the walls, the furniture, the light) and that each is shown from far "
        "enough back to see where we are."
    )
    # Off the form: a shot gets its picture when the picked idea is planned. Kept so older
    # saved calls and cards that carry them still load.
    starts_from_photo: SkipJsonSchema[str] = Field(default="", coerce_numbers_to_str=True)
    no_photo_because: SkipJsonSchema[str] = ""
    # Off the form since spec #2125, replaced by does_for_story. Kept for the same reason.
    part: SkipJsonSchema[Annotated[ShotPart | None, _none_when_off(ShotPart)]] = None
    different_at_end: SkipJsonSchema[str] = ""
    line_on_screen: str = Field(
        default="",
        description="Hidden from the owner. The words on screen in this shot and whose they "
        "are (a text on her phone, a note, a caption), or none. Write about 6 words, two lines "
        "at most, because the line is shown large. The owner's own line or a quoted review "
        "stays word for word.",
    )
    must_be_seen: str = Field(
        default="",
        description="Hidden from the owner. The few things a viewer must see in this shot to "
        "follow the story, comma separated (the clock, her phone, the product's pattern), or "
        "none. They go into the shot's picture request, large and in the foreground.",
    )
    spoken_words: int = Field(
        description="How many words are said over this shot. 0 when no one speaks."
    )
    seconds: float = Field(
        gt=0,
        allow_inf_nan=False,
        description="How long the shot plays, in seconds: the time its action takes at real "
        "speed, plus the time a viewer needs to take the moment in and feel it. The shot the ad "
        "is built on gets the most room. The video model fills time that has no action in it "
        "with slow motion or a held frame, so a longer shot needs more to happen in it, such as "
        "the next step of the same action. The video model makes clips of whole seconds, "
        "so a silent shot is filmed a little longer than the seconds written here, and it "
        "plays to the end you keep when you keep its clip: up to about a second longer than "
        "written. Give a positive duration. A spoken "
        f"line needs its words at about {pace.FIXED_WORDS_PER_SECOND:g} a second, and a moment "
        "after. A first shot under 1.5 seconds or a later one under 2 is hard to read. A story's "
        "first shot usually runs 2 to 3 seconds: long enough to see who it is and what they want "
        "and to read its line once; about 4 only when the camera keeps showing something new. "
        "At most "
        f"{pace.LONGEST_CLIP_SECONDS}, the video model's longest clip.",
    )


OWNER_LENGTH = pace.OWNER_LENGTH


FaceOnScreen = Literal["face_in_view", "people_without_face", "no_one"]
# What the Producer reads about each kind with the owner's go.
FACE_KINDS: dict[FaceOnScreen, str] = {
    "face_in_view": "a person is in view with their face shown",
    "people_without_face": "people appear without a face in view",
    "no_one": "no one appears, only the product",
}
# The face_in_view choice's name before #1485. Cards and plans saved with it, and calls copied
# from older turns of a chat, still read as face_in_view.
_OLD_FACE_IN_VIEW = "face_shows_feeling"


def _face_in_view_from_old_word(value: Any) -> Any:
    return "face_in_view" if value == _OLD_FACE_IN_VIEW else value


def face_kind(idea: dict[str, Any]) -> FaceOnScreen | None:
    """Whether a chosen idea shows a face. Ideas saved before the box are read from their words.
    None when the idea says nothing about who is on screen."""
    box = _face_in_view_from_old_word(idea.get("face_on_screen"))
    for kind in FACE_KINDS:
        if box == kind:
            return kind
    who = idea.get("who_is_on_screen")
    if not isinstance(who, str) or not who.strip():
        return None
    return "no_one" if who.strip().casefold().startswith("no one") else "face_in_view"


_IDEA_RESTART_FALLBACK_BOXES = (
    "buyer_moment",
    "belief",
    "change",
    "sentence",
    "story",
    "first_frame",
    "key_moment",
    "who_in_it",
    "sells",
)


class _ReasonFirst(BaseModel):
    """The last base so Pydantic puts these fields first in the Producer's form."""

    buyer_moment: str = Field(
        description="Write this first: the buyer in one specific moment a camera could film. "
        "Who they are, where they are and what they are in the middle of. A situation, not an "
        "audience such as 'women 25 to 40', which gives the ad nobody to film. Example for an "
        "invented scarf: 'She is at the hallway mirror, late, in the same plain coat as "
        "yesterday.' A product-shot idea has no buyer's moment and no change: write 'product "
        "shots, no story' in this box and in why_it_matters, proof, belief, change, sentence and "
        "story. The shop owner does not see this box."
    )
    built_on: str = Field(
        description="The want this idea is built on: one from the card's want box, said for this "
        "idea's buyer and moment."
    )
    why_it_matters: str = Field(
        default="",
        description="What this person loses or misses today without the product, as something a "
        "camera could film. Every story has one, and you write it before you decide how the "
        "story goes, because the story starts on it. It need not be a problem: when the want is "
        "a look, a mood or a gift, it is the plain thing they have instead. What is annoying or "
        "plain about the ordinary thing may come from everyday life and need not be on the page. "
        "It happens in the frame; it is not only said in a line on screen. "
        f"{STORY_START} "
        "When nothing real comes, the idea is not there yet: go back to the want or the buyer's "
        "moment and find another. Examples for an invented scarf. For warmth: 'At the bus stop "
        "she holds her collar shut with one hand and drops her keys trying to use the other.' "
        "For a look: 'By the door she buttons the plain grey coat up to the neck, and that is "
        "the whole outfit.' The shop owner does not see this box.",
    )
    proof: str = Field(
        default="",
        description="The scene that shows why to buy this product at this price: what the viewer "
        "sees the product do, worn or in use, that gets this person from what they miss "
        "(why_it_matters) to what they want (built_on). Every story has one, and the story turns "
        "on it. Words on screen may name it, but words alone do not count: the viewer sees it "
        "happen. What it says about the product comes from the page, and a reason is never made "
        "up. Then write the price, and one sentence on why a buyer would pay it for where this "
        "story ends. When the page gives no reason for the price, show the product itself up "
        "close in use (what it is made of, how it is made), let what customers say on the page "
        "name what the viewer sees it do, or find a bigger ending. When the product is used on a "
        "screen or on paper and has no body to film (software, a site, a download, a printable, "
        "the inside of a book), name by its number the shop's own picture that shows what the "
        "buyer gets and does with it (the step, the page, the screen), one the app lets you show "
        "on screen, and build this scene on that picture, big enough to read. Example for an "
        "invented scarf: 'She wraps it twice, lets go of her collar and finds her keys with both "
        "hands while the wind pulls at her coat. $48: a winter of walking out warm with her "
        "hands free is worth that to her.' The shop owner does not see this box.",
    )
    belief: str = Field(
        description="The one belief this ad changes, so that this buyer sees the product gets "
        "them what they want: what they think before the ad, and what they think after it. One "
        "per idea. Example for an invented "
        "scarf: 'From: a scarf is only for the cold. To: this one finishes the outfit.' The "
        "shop owner does not see this box."
    )
    change: str = Field(
        description="The change that shows it: a before and an after, a surprise, or a "
        "question the viewer wants answered. It starts on what the person misses "
        "(why_it_matters), turns on the scene that shows why to buy (proof), and ends with the "
        "person having what they wanted. Say what the viewer sees in the first shot, what "
        "they see in the last, and what the product does to get from one to the other. "
        "Then say what in the picture itself is different between the two because of the "
        "product: the light, how the person or the room looks, the mood. Without the product the "
        "picture lacks what the product gives, and the viewer can see that. A product that does "
        "not change how the whole scene looks keeps the same light throughout, and the "
        "difference is in what the person has and does. "
        f"{STORY_END} Say where that is. It is something good gained, not only a nuisance gone, "
        "and it is worth the price. When "
        "the only difference between the first shot and the last is the camera angle, the ad "
        "is a tour of the product and nothing has changed yet. The shop owner does not see "
        "this box."
    )
    sentence: str = Field(
        description="The idea in one sentence of this shape: 'When ___, ___ happens, because "
        "of the product.' Example for an invented scarf: 'When she ties it on over yesterday's "
        "coat, the outfit looks chosen, because of the scarf.' When the sentence will not "
        "come, there is no story yet: go back to the change box. The shop owner does not see "
        "this box."
    )
    two_pictures_test: str = Field(
        default="",
        description="Put only the first and the last picture of the change box side by side, "
        "with no words and no explaining. Write what a stranger who sees just those two pictures "
        "would "
        "say. Do they want the product already? Or do they ask 'so what?' of the problem, or "
        "'why this one, at this price?' of the product? A plain outfit, then the same outfit "
        "finished by the product, needs no explaining. A practical product, or a price that "
        "needs a reason, usually gets one of the two questions. The answer decides story_shape. "
        "'product shots, no story' for a product-shot idea. The shop owner does not see this box.",
    )
    story_shape: Annotated[StoryShape | None, _none_when_off(StoryShape)] = Field(
        default=None,
        description="From the test above. 'two pictures': the stranger wants it from the two "
        "pictures alone. Its parts are the before, which shows what the person misses, the "
        "change, and the after held; the reason to buy is seen in the change or the after. "
        "'built': the stranger would ask one of the two questions. Its parts are what they "
        "miss (the first shot: who this is, without the product, and what they miss), the change, "
        "why to buy, and the after held. What they miss gets a second shot only when that shot "
        "shows what it costs them, which the first does not. Why to buy gets a shot of its own. "
        "'product shots': an idea with no story. The "
        "shape decides which shots the idea has, and the shots decide its length. The shop "
        "owner does not see this box.",
    )
    story: str = Field(
        description="The whole ad in your own words, as long as it needs, written from the "
        "boxes above. It starts on what the person misses, turns on the scene that shows why to "
        "buy, and ends with the person having what they wanted, because of the product. Tell the "
        "hook in the first second and each part of its story_shape in order. Describe who is in "
        "it, where it takes place, what "
        "happens moment by moment, what each person does, what the viewer understands and "
        "feels, and why the story could not end this way without this product. The boxes "
        "after this one sum up what you write here, and the plan starts from it. The shop "
        "owner does not see this box."
    )
    first_frame: str = Field(
        description="The first frame check. Describe shot 1 the way a stranger scrolling past "
        "would see it, in one or two plain sentences: what is in the frame, and what is "
        "already moving or already a question. A concrete picture makes a stranger stop; a "
        "product standing still, or a claim such as 'the best', does not. The shop owner does "
        "not see this box."
    )
    # Off the form since spec #2125: the proof box asks it before the story. Kept so older
    # saved calls and cards that carry it still load.
    swap: SkipJsonSchema[str] = ""
    feeling: str | None = Field(
        default=None,
        description="The viewer's one feeling at the payoff. Write it in a full sentence. A "
        "mood word gives later steps little to follow. Leave out what doesn't serve it.",
    )
    reason_seen: str = Field(
        description="How a stranger watching with the sound off will see, read or hear this "
        "idea's want (built_on) and that this product gives it. "
        "Say who or what is on screen and what happens, or the line of on-screen words when a "
        "camera cannot show it. Once the product is in the story, the want is shown through the "
        "person who has it, with the item in the same moment: the person and the item share the "
        "shot. Examples, for "
        "invented products: a scarf for cyclists: he pulls it up over his chin as he wheels "
        "his bike out into the cold; a tee's printed joke: the joke is "
        "readable when he turns around."
    )
    special_shot: str = Field(
        description="The shot in which the viewer sees, reads or hears what is special about "
        "this item, and how. In a story it is a shot of the product being used or worn, not a "
        "shot of its own. Example: a tee's printed joke is readable; a name necklace's name "
        "is seen."
    )


class OneAgentIdea(Idea, _ReasonFirst):
    seconds: SkipJsonSchema[int | None] = None  # type: ignore[assignment]
    title: str = Field(
        description="The idea's name, about 5 plain words saying who does what. The shop owner "
        "reads it as the idea's headline on the card, and it names the ad afterwards, so write "
        "what a person watching would see, not a slogan. Example for an invented scarf: "
        "'A father wraps up his daughter'."
    )
    opens: str = Field(
        description="The whole ad in one sentence for the shop owner, about 15 words: who does "
        "what with the product, and how it ends. The owner has never made an ad and reads it "
        "under the idea's name to picture the ad. Leave out the end card. Example for an "
        "invented scarf: 'A father wraps the scarf around his daughter at the station, and she "
        "pulls it close on the train.'"
    )
    shots: list[Shot] = Field(
        description="List the beats from your story in the order they play: each beat is one "
        "shot, long enough for its action at real speed and for the viewer to take it in. "
        "Don't start from a length: the app adds the end card to the shots, and that total is "
        "the idea's length. The end card is not a shot. Usually two or more shots, each one "
        "moment. A story's last shot is the "
        "payoff: what the opening promised, the buyer having what they wanted, with the product "
        "worn or working and visible as the cause. It runs about 3 to 4 seconds, about 5 when a "
        "'built' story has the room, the last half second settled. A story has the parts of its "
        "story_shape, each in its own shot. 'two "
        "pictures': the before in about 3 to 4 seconds, the change in about 4 over one or two "
        "shots, the after held for about 4. That is about 11.5 seconds of shots, "
        f"{pace.SHORTEST_AD} with the end card. 'built': what they miss in "
        "about 4, the change in about 4 over one or two shots, why to buy in about 4, the after "
        "held for about 5. When a second shot shows what missing it costs them: about 3, 3, 4, 3 "
        "and 4. Either way that is about 17 seconds of shots, 20 with the end card, and 22 at "
        "most. A story holds one person, one question and one change in either shape. Every shot "
        "does something for the story: decide what in its does_for_story box before you write "
        "it, and leave out a shot the viewer would not miss. When the story moves to another "
        "place, the two places look clearly different, and each is shown from far enough back "
        f"to see where we are. A product-shot idea sits near {pace.SHORTEST_AD}, and "
        f"past {pace.LONGEST_AD} viewers leave. When the owner gave a length, make the shots "
        "and end card add up to within "
        f"{pace.LENGTH_ALLOWANCE_SECONDS} seconds of it."
    )
    length_reason: str | None = Field(
        default=None,
        description="In one plain sentence for the owner, say why the idea needs this length, "
        "from the parts of the story its shots have to show.",
    )
    who_is_on_screen: str | None = Field(
        default=None,
        description="Who appears and what they do with the product, or 'no one' for a product-only "
        "idea.",
    )
    key_moment: str = Field(
        description="What happens on screen at the moment the feeling lands, and who does it. "
        "Shown emotion, a face acting a feeling or a gesture whose only job is to show it (a "
        "hug, tears, a hand to the chest, a big smile), is where the video model looks most "
        "fake. So an ad shows emotion as little as its story needs, and the feeling comes "
        "through what someone does next: at "
        "the moment things change, and again in the last shot, a person or an animal does the "
        "next real thing the change makes possible (the shots' done_because boxes). No smile, "
        "no held look, nobody only watching. "
        "In the other shots people are busy with something of their own that the product is "
        "part of: getting ready, cooking, packing, wearing it on the way out. "
        "When the owner asks for more feeling or for a gesture, their words decide."
    )
    face_on_screen: Annotated[FaceOnScreen, BeforeValidator(_face_in_view_from_old_word)] = Field(
        description="Who is in view at that moment. 'face_in_view': a person is in view "
        "with their face shown. 'people_without_face': people appear but no face is in view "
        "(hands, a body, or the product worn or held in a frame cut at the lips, where the "
        "chin and jaw show where the neck starts). "
        "'no_one': only the product appears."
    )
    spoken_lines: int = Field(description="How many spoken lines this idea has.")
    # Owner-only boxes, after every box the Producer thinks with: later steps never read them.
    who_in_it: str = Field(
        description="For the shop owner only: who the viewer sees across the whole ad and "
        "whether a face shows, in a few plain words. The owner reads it at the start of the "
        "card's facts line, before the talking and the number of shots, and it is shown as you "
        "write it. 'Product only' when no one appears in any shot. Example for an invented "
        "scarf: 'Father and daughter, faces shown'."
    )
    sells: str = Field(
        description="For the shop owner only: what the buyer wants and gets in this idea "
        "(built_on), in a few plain words. The owner reads it after 'Sells:' on the "
        "card, so write what a shopper gets, without ad words. Example for an invented "
        "scarf: 'a scarf that keeps her warm'."
    )

    @model_validator(mode="wrap")
    @classmethod
    def _resume_older_idea(
        cls, value: Any, validate: ModelWrapValidatorHandler[Self], info: ValidationInfo
    ) -> Self:
        if info.context and info.context.get("restarted") and isinstance(value, dict):
            missing = {box: "" for box in _IDEA_RESTART_FALLBACK_BOXES if box not in value}
            idea = validate(value | missing)
            idea.model_fields_set.difference_update(missing)
            return idea
        return validate(value)


# How the card's option boxes work, told once in Question.product_options (see _problem).
OPTION_RULES = (
    "At most one question on a card sets the product option. When the page sells two kinds "
    "of option, such as a material and a size, the question that changes how the product "
    "looks carries product_options; ask the other in plain choices with product_options null. "
    "Offer and pick only options the photos show (the app's note of the product options in "
    "the photos lists them), or 'all'. "
    "A detail that does not change how the product looks, such as a pack or clothing size, "
    "stays in the choice's words with product_options null."
)


class Question(BaseModel):
    """One thing the page and the shop owner's messages do not answer."""

    asks: str = Field(description="The question in plain words.")
    choices: list[str] = Field(description="Choices the shop owner can select.")
    pick: int = Field(description="Your pick: the number of its choice, from 1.")
    product_options: list[str] | None = Field(
        description="For the question choosing a product option, the page's exact option name "
        "for each choice in the same order, or 'all' for a choice that uses every option. "
        "Null for every other question. " + OPTION_RULES
    )


OPENING_GUIDANCE = (
    "Your message above the ideas. When the shop owner asked questions in their messages, "
    "answer each one in one short point: write the points as a list, one line each, each line "
    "starting with '- ', then two to four bold words in **double stars** that name the "
    "question, then the answer in one or two short sentences. When the owner asked nothing, "
    "write one or two sentences. Do not list or repeat the ideas; the card shows them. Use "
    "plain words."
)


_IDEA_GUIDANCE = (
    "are each built on a big want from the want box: its own want when the product has several, "
    "the same want with a different person or moment when it has one. Don't build an idea on a "
    "bare feature, or invent a claim, to make them differ. "
    "When the owner asks for only product shots, that means no face and no talking: "
    "a hand holding the product, or the product worn with no face in view, still fits unless "
    "the owner says no people at all. An idea for that ask that shows a hand or a neck says "
    "so in its opens line, so the owner can say no."
)
IDEAS_GUIDANCE = (
    "Three ideas you write yourself, mixed as the note before the ideas says: when how the "
    "product looks is what sells it, one product-shot idea and two stories; when what it does "
    "sells it, three stories; when the owner asked for product shots, three product-shot "
    "ideas. The ideas "
    f"{_IDEA_GUIDANCE}"
)
_REWRITTEN_IDEA_GUIDANCE = (
    "What is special about this item (the special box) is the proof inside each idea. The ideas "
    f"{_IDEA_GUIDANCE}"
)


class ShowPlanCard(Tool):
    """Show the Ideas card after reading the product page. The card carries all your questions.
    By default, end your turn here and wait for the shop owner's reply. When the owner already
    said to go ahead, such as "your picks" or "just make them", call take_owners_idea in the
    same response as this card to start its picks: a response whose only call is this card
    ends your turn. A new card replaces an open one. A card's go starts new ads and never
    changes an ad being made, which changes through its plan."""

    name = "show_plan_card"
    ends_the_turn = True
    runs_while_paused = True
    # The Producer's own number for each question left after tidying, so a question code
    # drops never renumbers the ones after it.
    _numbers: list[int] | None = PrivateAttr(default=None)
    # The page shows the first card's words as they are written (agents/card_words.py).
    streams_input = True

    opening: str = Field(description=OPENING_GUIDANCE)
    buy: str = Field(description="What kind of buy it is and why, in plain words for the owner.")
    want: str = Field(
        default="",
        description="Why anyone wants this kind of thing, before they have heard of this shop: "
        "what they are after, and what is better in their day once they have it, in words a "
        "buyer would use. Find it by asking 'so what?' of each feature, and again of the "
        "answer, until you reach a moment a camera could film, and one a person would pay this "
        "product's price for. Example for an invented scarf: "
        "'Soft wool. So what? It can stay on indoors. So what? She looks put together all day "
        "without thinking about it.' Read the reviews when the page has them, and the shop's "
        "own photos: the people and places in them show who the shop thinks buys it. Without "
        "either, take it from what is ordinarily true of people who buy this kind of thing: "
        "this box is about the buyer, so it need not be on the page. A want need not be a "
        "problem: for many products it is a mood, a look or a gift. Write the big wants, the "
        "biggest first, and for each one say how often it comes up, whether people already "
        "wish for it, and what feeling it carries. A moment may be shown in the ad (a slow "
        "Sunday breakfast); a result may be said only when the page says it ('clears your skin').",
    )
    special: str = Field(
        description="What is special about this item, what makes it this product and not "
        "another like it (what it means, does, hides, says, is made of, or is personalised "
        "with), in the page's own terms. It is the proof, shown inside each story, that this "
        "product gives the buyer the want. It is not the story."
    )
    buyers: str = Field(description="Who buys it, and for whom, from the page.")
    buy_reasons: str = Field(
        description="What makes them buy it: the page's own reasons, from its description and "
        "reviews."
    )
    ideas: Sequence[Idea] = Field(description=IDEAS_GUIDANCE)
    pick_weighing: str = Field(
        default="",
        description="Before your pick. Every idea must be easy to follow on one watch: rewrite "
        "one that is not, instead of ranking it last. Then one line for each idea, in this "
        "order: the size of the want (how many people feel it, and how often); the ending against "
        "the price (describe the last shot before the end card: would a stranger want to be in it "
        "and pay this price for it, or is it a small action, the product alone or a feature shown "
        "again); the product as the cause (without it, could that moment happen). Then the "
        "checks that it can be made, "
        "which also decide between two as strong: proof (does every claim come from the page), "
        "accuracy (can each shot show the product from a side a real picture shows; a product "
        "drawn in use is not a mark against an idea) and the hook (once the viewer "
        "knows who wants what, does the first second make a stranger look). The shop owner does "
        "not see this box.",
    )
    ideas_pick: int = Field(description="Your pick: the number of an idea, from 1.")
    pick_why: str = Field(description="Why you recommend this idea.")
    reference_video: int | None = Field(
        default=None,
        description="The owner video's chat number when your pick follows its breakdown. "
        "Null when the pick is an original idea.",
    )
    questions: list[Question] = Field(description="All your questions, each with your pick.")
    option_named: str = Field(
        description="When no question picks an option, the option already decided. Use its exact "
        "name from the page, 'all' for every option, or an empty string when none is decided. "
        "A decided option counts as the card's one: leave this empty when a question carries "
        "product_options."
    )

    def run(self, call: ToolCall) -> str:
        if answer := saved_card_answer(call):
            return answer
        job = call.session.jobs.first()
        if job is None or not page_read(job):
            raise Refused("the product page hasn't been read yet, and the ideas are made from it.")
        if page_reads.owed(call.session) is not None:
            raise Refused(
                "the product page is still being read, and the ideas are made from it. The app "
                "gives it to you as soon as it is read."
            )
        card_tool, changed = self._tidied(job)
        if problem := card_tool._problem(job):
            notices.record(
                call.session,
                notices.PLAN_CARD_INVALID,
                f"The Producer's Ideas card couldn't be shown: {problem}",
                Message.Level.PROBLEM,
            )
            raise Refused(f"the card can't be shown: {problem} Fix it and call it again.")
        result = _CARD_SHOWN
        if changed:
            result += f" Code changed: {'; '.join(changed)}."
        if facts := _not_real_lines(job, list(enumerate(card_tool.ideas, start=1))):
            result = "\n".join([result, *facts])
        with transaction.atomic():
            session = Session.objects.select_for_update().get(pk=call.session_id)
            call = ToolCall.objects.select_for_update().get(pk=call.pk)
            if card_answer := saved_card_answer(call):
                return card_answer
            if _answer_arrived(session, call):
                raise Refused(
                    "the owner answered while you were working. Read their reply before "
                    "showing the card."
                )
            card_changes: list[str] = []
            card_data = card_tool._card(job, changed=card_changes)
            if card_changes:
                result = f"Code changed: {'; '.join(card_changes)}. {result}"
            if self.reference_video is not None:
                reference = session.tool_calls.filter(
                    tool="break_down_reference_ad",
                    answer="made",
                    arguments__video=self.reference_video,
                    finished_at__isnull=False,
                ).last()
                if reference is None:
                    raise Refused(f"there is no breakdown for owner video {self.reference_video}.")
                # A tool call ID also identifies this use in a copy of the session.
                card_data["reference_ad"] = reference.call_id
            replaced = open_card(session)
            if replaced is not None and (carried := _carried_draft(replaced.card, card_data)):
                card_data[OWNER_DRAFT] = carried
                card_data[ANSWERS_KEPT] = True
            session.plan_cards.filter(answered_at=None, replaced_at=None).update(
                replaced_at=timezone.now()
            )
            told = result
            # Tell first (spec #1535): how many ads the owner's picks can still start here.
            if left := free_ads.left_line(session):
                told = f"{result}\n\n{left}"
            call.result = told
            call.job_id = None
            call.save(update_fields=["job", "result"])
            card = PlanCard.objects.create(session=session, tool_call=call, card=card_data)
            messages.add(session, role=Message.Role.AGENT, plan_card=card.pk)
            if changed:
                notices.record(session, notices.PLAN_CARD_ADJUSTED, result, Message.Level.INFO)
            # After the card, never before it and never waited for: how the app read the
            # product, once per chat, for the owner to correct.
            transaction.on_commit(lambda: product_look.show_with_the_plan(job))
            # The owner's answer lists the real pictures with their checks: start them now.
            prepare_real_pictures_later(job)
            # The page shows the card now, not the words written for it.
            from . import card_words

            transaction.on_commit(lambda: card_words.clear(session.pk))
        return told

    def _tidied(self, job: Job) -> tuple[Self, list[str]]:
        """The card with harmless slips fixed, and what was changed, in plain words."""
        changed: list[str] = []
        ideas = [self._tidied_idea(n, idea, changed) for n, idea in enumerate(self.ideas, 1)]
        pick = self.ideas_pick
        if ideas and not 1 <= pick <= len(ideas):
            changed.append(f"the ideas' pick was {pick}, so idea 1 is the pick")
            pick = 1
        blank_lines = {}
        for name, said in (
            ("opening", self.opening),
            ("buy", self.buy),
            ("pick_why", self.pick_why),
        ):
            if not said.strip():
                blank_lines[name] = ""
                changed.append(f"{name} was blank, so the card shows no such line")
        questions, option_named = self._tidied_questions(job, changed)
        tidy = self.model_copy(
            update={
                **blank_lines,
                "ideas": ideas,
                "ideas_pick": pick,
                "questions": [question for _, question in questions],
                "option_named": option_named,
            }
        )
        tidy._numbers = [number for number, _ in questions]
        return tidy, changed

    def _tidied_questions(
        self, job: Job, changed: list[str]
    ) -> tuple[list[tuple[int, Question]], str]:
        option_named = self.option_named
        prepared: list[tuple[int, Question]] = []
        for number, question in enumerate(self.questions, start=1):
            choices = list(question.choices)
            question_pick = question.pick
            kept = [index for index, choice in enumerate(choices) if choice.strip()]
            if len(kept) != len(choices):
                changed.append(f"question {number}'s blank choices were dropped")
            if not question.asks.strip() or not kept:
                changed.append(f"question {number} had no wording or no choices and was dropped")
                continue
            options = _known_options(job, number, choices, question.product_options, changed)
            if options is not None:
                options = [options[index] for index in kept]
            if not 1 <= question_pick <= len(choices):
                changed.append(f"question {number}'s pick was {question_pick}, so choice 1 is it")
            question_pick = kept.index(question_pick - 1) + 1 if question_pick - 1 in kept else 1
            choices = [choices[index] for index in kept]
            prepared.append(
                (
                    number,
                    question.model_copy(
                        update={
                            "choices": choices,
                            "pick": question_pick,
                            "product_options": options,
                        }
                    ),
                )
            )
        option_questions = [q for _, q in prepared if q.product_options is not None]
        first = option_questions[0] if option_questions else None
        if first is not None and (len(option_questions) > 1 or option_named.strip()):
            option_named = ""
            changed.append(
                f"the card set the product option more than once, so only {first.asks!r} "
                "sets it; option_named was cleared and other questions keep their choices "
                "as plain words"
            )
        if option_named.strip() and not _option(job, option_named):
            changed.append(
                f"option_named was {option_named!r}, which is not one of the page's product "
                f"options ({_page_options(job)}), so the card decides no option and every "
                "product photo stays usable"
            )
            option_named = ""
        questions = []
        for number, question in prepared:
            options = question.product_options if question is first else None
            if len(question.choices) == 1 and (
                options is None or (len(options) == 1 and options[0].strip())
            ):
                if options is not None:
                    option_named = options[0]
                changed.append(
                    f"question {number} had one choice, {question.choices[0]!r}, so it is decided, "
                    "not asked"
                )
                continue
            questions.append((number, question.model_copy(update={"product_options": options})))
        return questions, option_named

    def _tidied_idea(self, number: int, idea: Idea, changed: list[str]) -> Idea:
        return _tidied_base_idea(number, idea, changed)

    def _problem(self, job: Job) -> str | None:
        if not self.ideas:
            return "it has no ideas."
        for box in ("special", "buyers", "buy_reasons"):
            if not getattr(self, box).strip():
                return f"the {box} box is blank."
        # _tidied left only page options or 'all' in the option boxes.
        named = _option(job, self.option_named)
        options = [named] if named else []
        for question in self.questions:
            if question.product_options is not None:
                options = [_option(job, option) for option in question.product_options]
        if options and product_options.any_labelled(job):
            for option in options:
                if option != product_options.ALL and not product_options.shown_in(job, option):
                    help_with_options = product_options.photographed_options_help(
                        product_options.shown_names(job),
                        job.product.product_options,
                        when_none_listed="Use 'all' or get a photo of a current option.",
                    )
                    return (
                        f"No product photo shows {option!r}. {help_with_options} "
                        "If a detail such as pack or clothing size does not change the look, "
                        "keep it in the choice's words."
                    )
        return None

    def _card(self, job: Job, *, changed: list[str]) -> dict[str, Any]:
        questions: list[dict[str, object]] = [
            {
                "key": "plan",
                "asks": "Which idea?",
                "choices": [idea.model_dump(exclude_defaults=True) for idea in self.ideas],
                "pick": self.ideas_pick - 1,
            }
        ]
        numbers = self._numbers or range(1, len(self.questions) + 1)
        for number, question in zip(numbers, self.questions, strict=True):
            kept: dict[str, object] = {
                "key": f"question_{number}",
                "asks": question.asks,
                "choices": question.choices,
                "pick": question.pick - 1,
            }
            if question.product_options is not None:
                kept["product_options"] = question.product_options
            questions.append(kept)
        return {
            "opening": self.opening,
            "buy": self.buy,
            "want": self.want,
            "special": self.special,
            "buyers": self.buyers,
            "buy_reasons": self.buy_reasons,
            "pick_why": self.pick_why,
            "questions": questions,
            "option_named": self.option_named,
        }


def _page_options(job: Job) -> str:
    sold = job.product.product_options
    return "; ".join(sold) if sold else "the page sells no options"


def _known_options(
    job: Job,
    number: int,
    choices: list[str],
    options: list[str] | None,
    changed: list[str],
) -> list[str] | None:
    """A question's option names, each a page option or 'all': one that is neither becomes
    'all', and a list that does not match the choices is dropped. The owner reads only the
    choices' words; the names only narrow the ad's photos, which a page option alone does."""
    if options is None:
        return None
    if len(options) != len(choices):
        changed.append(
            f"question {number} gave {len(options)} product options for {len(choices)} choices, "
            "so its option list was dropped and it asks in plain choices that set no option"
        )
        return None
    unknown = [option for option in options if not _option(job, option)]
    if unknown:
        names = ", ".join(repr(option) for option in unknown)
        changed.append(
            f"question {number}'s product option names {names} are not the page's product "
            f"options ({_page_options(job)}), so a choice with such a name uses 'all' and "
            "every product photo stays usable for it"
        )
    return [option if option not in unknown else product_options.ALL for option in options]


def _tidied_base_idea(number: int, idea: Idea, changed: list[str]) -> Idea:
    """The idea with a blank name or line fixed, and what was changed, in plain words."""
    update: dict[str, Any] = {}
    if not idea.title.strip():
        update["title"] = f"Idea {number}"
    blank = [
        name
        for name, said in (
            ("kind", idea.kind),
            ("title", idea.title),
            ("built_on", idea.built_on),
            ("opens", idea.opens),
            ("why", idea.why),
        )
        if not said.strip()
    ]
    if blank:
        update.update({name: "" for name in blank if name != "title"})
        changed.append(f"idea {number} shows without its blank {', '.join(blank)}")
    return idea.model_copy(update=update) if update else idea


class OneAgentShowPlanCard(ShowPlanCard):
    """Show the Ideas card after reading the product page. The card carries all your questions.
    By default, end your turn here and wait for the shop owner's reply. When the owner already
    said to go ahead, such as "your picks" or "just make them", call take_owners_idea in the
    same response as this card to start its picks: a response whose only call is this card
    ends your turn. A new card replaces an open one. A card's go starts new ads and never
    changes an ad being made, which changes through its plan. When the
    owner asks to change some of the ideas on the open card, by name or with the card's change
    boxes, use change_ideas instead: the owner has already read the others. Show a whole new
    card when they ask for new ideas."""

    ideas: Sequence[OneAgentIdea] = Field(description=IDEAS_GUIDANCE)
    pick_why: str = Field(
        description="Why you recommend this idea: pick the one whose ending is most worth the "
        "product's price to a stranger: a big want, a last shot they would want to be in and pay "
        "this price for, and the product as the clear cause of it. The shop owner's "
        "ask wins. The owner reads it as one line under your pick, so write one short line, "
        "about 12 words, with only the reason, in plain words. Name another idea by its name, "
        "never by a number: the card shows no numbers. Example for an invented scarf: "
        "'Keeping a child warm outside is why most people buy it.'",
    )
    questions: list[Question] = Field(
        description="Your questions, each with your pick. The card asks about length itself."
    )

    def _problem(self, job: Job) -> str | None:
        if problem := super()._problem(job):
            return problem
        return _ideas_problem(list(enumerate(self.ideas, start=1)), _page_length(job))

    def _tidied_idea(self, number: int, idea: Idea, changed: list[str]) -> Idea:
        return _tidied_one_agent_idea(super()._tidied_idea(number, idea, changed), number, changed)

    def _card(self, job: Job, *, changed: list[str]) -> dict[str, Any]:
        card = super()._card(job, changed=changed)
        questions = card["questions"]
        given = _page_length(job)
        questions[0]["choices"] = [
            try_on.mark(_saved_idea(made, given), job.session) for made in self.ideas
        ]
        card[WHOLE_AD] = True
        if given is not None:
            card[LENGTH_TARGET] = given
        else:
            questions.insert(
                1,
                {
                    "key": LENGTH,
                    "asks": "How long should the ad be?",
                    "choices": ["The length the idea needs", "15 seconds", "30 seconds"],
                    "seconds": [None, 15, 30],
                    "tradeoffs": [
                        "",
                        "More people watch to the end, and the price shows sooner. "
                        "Best for one clear moment.",
                        "The moment gets room to breathe. It takes longer to make, "
                        "and more clips means more chances of a flaw.",
                    ],
                    "pick": 0,
                },
            )
        return card


def _saved_idea(made: OneAgentIdea, given: int | None) -> dict[str, Any]:
    """An idea as the card saves it: its boxes, without the restart fallbacks it never wrote,
    and its length."""
    idea = made.model_dump(exclude_defaults=True, exclude={"replaces"})
    for box in _IDEA_RESTART_FALLBACK_BOXES:
        if box not in made.model_fields_set:
            idea.pop(box, None)
    idea["seconds"] = given if given is not None else idea_seconds(made)
    return idea


def _ideas_problem(ideas: list[tuple[int, OneAgentIdea]], given: int | None) -> str | None:
    """What stops these ideas, each with its number on the card, from being shown."""
    for box in ("story", "special_shot", "reason_seen"):
        for number, idea in ideas:
            if box == "story" and box not in idea.model_fields_set:
                continue  # The saved call predates the story box.
            if not getattr(idea, box).strip():
                return f"idea {number}, {idea.title!r}, has a blank {box} box."
    for number, idea in ideas:
        for shot_number, shot in enumerate(idea.shots, start=1):
            for box in ("product_where", "differs_from_before"):
                if not getattr(shot, box).strip():
                    return (
                        f"idea {number}, {idea.title!r}, shot {shot_number} has a blank {box} box."
                    )
    for number, idea in ideas:
        if problem := _shots_problem(idea, given):
            return f"idea {number}, {idea.title!r}, {problem}"
    return None


def _photo_number(written: str) -> int | None:
    words = written.strip().casefold().removeprefix("picture").strip()
    if words.isdecimal():
        try:
            return int(words)
        except ValueError:
            return None
    return None


def _not_real_lines(job: Job | None, ideas: Sequence[tuple[int, Idea]]) -> list[str]:
    if job is None:
        return []
    picked = [
        (number, shot_number, photo)
        for number, idea in ideas
        if isinstance(idea, OneAgentIdea)
        for shot_number, shot in enumerate(idea.shots, start=1)
        if (photo := _photo_number(shot.starts_from_photo)) is not None
    ]
    if not picked:
        return []
    real = {item.number for item in library_of(job) if library_items.is_original_shop_photo(item)}
    return [
        f"Idea {number}, shot {shot_number}: picture {photo} is not a real picture of this product."
        for number, shot_number, photo in picked
        if photo not in real
    ]


def _tidied_one_agent_idea(tidy: Idea, number: int, changed: list[str]) -> OneAgentIdea:
    """The one-agent idea with its harmless slips fixed, after the base idea's own fixes."""
    assert isinstance(tidy, OneAgentIdea)
    shots: list[Shot] = []
    for shot_number, shot in enumerate(tidy.shots, start=1):
        if not shot.shows.strip():
            changed.append(f"idea {number}'s shot {shot_number} had no words and was dropped")
            continue
        words = max(shot.spoken_words, 0)
        if shot.spoken_words < 0:
            changed.append(
                f"idea {number}'s shot {shot_number} had {shot.spoken_words} spoken words, "
                "read as 0"
            )
        seconds = shot.seconds
        needed = words / pace.FIXED_WORDS_PER_SECOND + pace.SECONDS_AFTER_THE_LINE
        if words and seconds + 1e-6 < needed:
            seconds = round(needed, 1)
            changed.append(
                f"idea {number}'s shot {shot_number} was raised to {seconds:g} seconds for "
                f"its {words} spoken words"
            )
        shots.append(shot.model_copy(update={"spoken_words": words, "seconds": seconds}))
    if tidy.spoken_lines < 0:
        changed.append(f"idea {number} had {tidy.spoken_lines} spoken lines, read as 0")
    if "who_in_it" in tidy.model_fields_set and not tidy.who_in_it.strip():
        changed.append(f"idea {number}'s who_in_it was blank, so its facts line has no who")
    if "sells" in tidy.model_fields_set and not tidy.sells.strip():
        changed.append(
            f"idea {number}'s sells was blank, so its Sells line shows built_on as written"
        )
    return tidy.model_copy(update={"shots": shots, "spoken_lines": max(tidy.spoken_lines, 0)})


class ChangedIdea(OneAgentIdea):
    """One idea rewritten in place of an idea on the card."""

    replaces: int = Field(description="The number of the card's idea this one replaces, from 1.")


CHANGED = "changed"
# What the owner had ticked on a card when they asked for changes, kept for the card that
# replaces it.
OWNER_DRAFT = "owner_draft"
# In the owner's draft: tapped choices by question key, the keys of the questions answered,
# and whether the ticks are the owner's own rather than the agent's untouched pick.
CHOSEN = "chosen"
ANSWERED = "answered"
OWN_TICKS = "own_ticks"
# Set on a whole new card that took answers from the card it replaced: the page lists them as
# kept and asks only the rest.
ANSWERS_KEPT = "answers_kept"
KEPT_ON_CARD = "The owner's ticks and answers so far are kept on the card, so don't ask them again."


class ChangeIdeas(Tool):
    """Rewrite only the ideas the shop owner asked to change on the open Ideas card, or, when
    no card is open, on the latest answered card among its ideas that have no ad yet. The owner
    has already read the others, so the app copies them to the new card word for word, with
    the card's questions and your pick; from an answered card the new card holds only the
    ideas with no ad yet, numbered from 1 again, and keeps the owner's answers. Write each
    rewritten idea whole, with every box, as on a first card. End your turn here and wait for
    the owner. Use show_plan_card instead when the owner asks for new ideas or a different
    direction for the whole card."""

    name = "change_ideas"
    ends_the_turn = True
    runs_while_paused = True

    ideas: list[ChangedIdea] = Field(
        description="Only the ideas the owner asked to change, each naming the idea it replaces. "
        + _REWRITTEN_IDEA_GUIDANCE
    )
    ideas_pick: int | None = Field(
        description="When your pick changes, the number of the idea you now recommend, from 1, "
        "as the card you are changing numbers it. Null to keep your pick."
    )
    pick_why: str = Field(
        description="When your pick changes or you rewrite the picked idea, why you recommend "
        "the pick now, in one short plain line for the shop owner, about 12 words. Empty when "
        "the pick and its idea stay as they were. Example for an invented scarf: "
        "'A night walk shows how warm it keeps you.'"
    )

    def run(self, call: ToolCall) -> str:
        if answer := saved_card_answer(call):
            return answer
        if not self.ideas:
            raise Refused("it names no idea to change. Rewrite the ideas the owner named.")
        with transaction.atomic():
            session = Session.objects.select_for_update().get(pk=call.session_id)
            call = ToolCall.objects.select_for_update().get(pk=call.pk)
            if card_answer := saved_card_answer(call):
                return card_answer
            card = open_card(session)
            if card is None and (answered := _latest_answered_card(session)) is not None:
                if answered.card.get(WHOLE_AD):
                    return self._change_answered(session, call, answered)
            if card is None or not card.card.get(WHOLE_AD):
                raise Refused(
                    "there is no Ideas card whose ideas can be changed. Show a new card "
                    "with show_plan_card."
                )
            question = card.card["questions"][0]
            saved = question["choices"]
            numbers = [idea.replaces for idea in self.ideas]
            for number in numbers:
                if not 1 <= number <= len(saved):
                    raise Refused(
                        f"the card has no idea {number}; its ideas are numbered 1 to "
                        f"{len(saved)}. Name the idea each rewrite replaces."
                    )
            changed: list[str] = []
            last = {idea.replaces: idea for idea in self.ideas}
            if len(last) != len(numbers):
                twice = sorted({n for n in numbers if numbers.count(n) > 1})
                changed.append(f"{_named(twice)} came more than once, so the last rewrite is kept")
            ideas = [
                (
                    number,
                    _tidied_one_agent_idea(
                        _tidied_base_idea(number, idea, changed), number, changed
                    ),
                )
                for number, idea in sorted(last.items())
            ]
            given = card.card.get(LENGTH_TARGET)
            if problem := _ideas_problem(ideas, given):
                notices.record(
                    session,
                    notices.PLAN_CARD_INVALID,
                    f"The Producer's changed ideas couldn't be shown: {problem}",
                    Message.Level.PROBLEM,
                )
                raise Refused(f"the ideas can't be shown: {problem} Fix it and call it again.")
            new = copy.deepcopy(card.card)
            choices = new["questions"][0]["choices"]
            for number, idea in ideas:
                choices[number - 1] = try_on.mark(_saved_idea(idea, given), session)
            new[CHANGED] = sorted(number - 1 for number, _ in ideas)
            draft = new.get(OWNER_DRAFT, {})
            kept_ticks = draft.get("ideas", []) if draft.get(OWN_TICKS, True) else []
            # The agent's untouched pick is not kept: only the rewritten ideas show in full,
            # so a folded tick the owner never made would make an idea they did not choose.
            # The new ticks count as the owner's: they saw each rewritten idea ticked in full
            # and left it, so a later round keeps it.
            new[OWNER_DRAFT] = {
                **draft,
                "ideas": sorted({*kept_ticks, *new[CHANGED]}),
                OWN_TICKS: True,
            }
            plans = new["questions"][0]
            if self.ideas_pick is not None and not 1 <= self.ideas_pick <= len(choices):
                changed.append(f"the pick was {self.ideas_pick}, so the pick stays")
            elif self.ideas_pick is not None and self.ideas_pick - 1 != plans["pick"]:
                plans["pick"] = self.ideas_pick - 1
                new["pick_why"] = self.pick_why
                if not self.pick_why.strip():
                    changed.append("pick_why was blank, so the card shows no reason for the pick")
            if self.pick_why.strip():
                new["pick_why"] = self.pick_why
            elif plans["pick"] + 1 in last and new["pick_why"].strip():
                changed.append(
                    "the picked idea was rewritten and pick_why was blank, so the card keeps "
                    "the reason it gave before"
                )
            card.replaced_at = timezone.now()
            card.save(update_fields=["replaced_at"])
            call.result = (
                f"The Ideas card is shown with {_named(numbers)} rewritten; the other ideas, "
                f"the questions and the rest of the card were copied word for word. {KEPT_ON_CARD}"
            )
            if changed:
                call.result += f" Code changed: {'; '.join(changed)}."
            if facts := _not_real_lines(session.jobs.first(), ideas):
                call.result = "\n".join([call.result, *facts])
            call.job_id = None
            call.save(update_fields=["job", "result"])
            shown_card = PlanCard.objects.create(session=session, tool_call=call, card=new)
            messages.add(session, role=Message.Role.AGENT, plan_card=shown_card.pk)
            if changed:
                notices.record(session, notices.PLAN_CARD_ADJUSTED, call.result, Message.Level.INFO)
        return call.result

    def _change_answered(self, session: Session, call: ToolCall, card: PlanCard) -> str:
        """Show a new open card of the answered card's ideas that have no ad yet, the named
        ones rewritten and ticked, the others word for word, with the owner's answers kept.
        The answered card and its ads stay as they are. The caller holds the session lock."""
        saved = card.card["questions"][0]["choices"]
        made = set(made_ideas(card))
        left = [index for index in range(len(saved)) if index not in made]
        numbers = [idea.replaces for idea in self.ideas]
        for number in numbers:
            if not 1 <= number <= len(saved):
                raise Refused(
                    f"the card has no idea {number}; its ideas are numbered 1 to "
                    f"{len(saved)}. Name the idea each rewrite replaces."
                )
        changed: list[str] = []
        if done := sorted({number for number in numbers if number - 1 in made}):
            free = _named([index + 1 for index in left]) if left else "none"
            if not any(number - 1 not in made for number in numbers):
                raise Refused(
                    f"{_named(done)} already has an ad, so it isn't offered again. The ideas "
                    f"with no ad yet: {free}. To change an ad being made, change its plan."
                )
            changed.append(
                f"{_named(done)} already has an ad, so it was left off the new card; an ad "
                "being made changes through its plan"
            )
            numbers = [number for number in numbers if number - 1 not in made]
        last = {idea.replaces: idea for idea in self.ideas if idea.replaces in numbers}
        if len(last) != len(numbers):
            twice = sorted({n for n in numbers if numbers.count(n) > 1})
            changed.append(f"{_named(twice)} came more than once, so the last rewrite is kept")
        ideas = [
            (
                number,
                _tidied_one_agent_idea(_tidied_base_idea(number, idea, changed), number, changed),
            )
            for number, idea in sorted(last.items())
        ]
        given = card.card.get(LENGTH_TARGET)
        if problem := _ideas_problem(ideas, given):
            notices.record(
                session,
                notices.PLAN_CARD_INVALID,
                f"The Producer's changed ideas couldn't be shown: {problem}",
                Message.Level.PROBLEM,
            )
            raise Refused(f"the ideas can't be shown: {problem} Fix it and call it again.")
        rewritten = {
            number - 1: try_on.mark(_saved_idea(idea, given), session) for number, idea in ideas
        }
        new = {
            key: copy.deepcopy(value)
            for key, value in card.card.items()
            if key not in (MADE_IDEAS, OWNER_DRAFT, CHANGED, ANSWERS_KEPT, "reference_ad")
        }
        plans = new["questions"][0]
        plans["choices"] = [rewritten.get(index, saved[index]) for index in left]
        new[CHANGED] = sorted(left.index(index) for index in rewritten)
        old_pick = plans["pick"]
        pick = old_pick
        if self.ideas_pick is not None:
            if self.ideas_pick - 1 in left:
                pick = self.ideas_pick - 1
            else:
                changed.append(
                    f"idea {self.ideas_pick} is not on the new card, so it isn't the pick"
                )
        if pick not in left:
            pick = min(rewritten)
            changed.append(
                f"the pick already had an ad, so the rewritten idea {pick + 1} is the pick"
            )
        plans["pick"] = left.index(pick)
        if self.pick_why.strip():
            new["pick_why"] = self.pick_why
        elif pick != old_pick or pick in rewritten:
            new["pick_why"] = ""
            changed.append("pick_why was blank, so the card shows no reason for the pick")
        if pick == old_pick and "reference_ad" in card.card and pick not in rewritten:
            new["reference_ad"] = card.card["reference_ad"]
        new[OWNER_DRAFT] = {"ideas": new[CHANGED], "idea": "", OWN_TICKS: True, **_kept(card)}
        if new[OWNER_DRAFT][ANSWERED]:
            new[ANSWERS_KEPT] = True
        was = "; ".join(
            f"idea {at} was idea {index + 1}{', rewritten' if index in rewritten else ''}"
            for at, index in enumerate(left, start=1)
        )
        call.result = (
            f"A new Ideas card is shown with the ideas that have no ad yet, numbered from 1: "
            f"{was}. The answered card and its ads stay as they are, and nothing is made until "
            f"the owner answers the new card. {KEPT_ON_CARD}"
        )
        if changed:
            call.result += f" Code changed: {'; '.join(changed)}."
        renumbered = [(left.index(number - 1) + 1, idea) for number, idea in ideas]
        if facts := _not_real_lines(session.jobs.first(), renumbered):
            call.result = "\n".join([call.result, *facts])
        call.job_id = None
        call.save(update_fields=["job", "result"])
        shown_card = PlanCard.objects.create(session=session, tool_call=call, card=new)
        messages.add(session, role=Message.Role.AGENT, plan_card=shown_card.pk)
        if changed:
            notices.record(session, notices.PLAN_CARD_ADJUSTED, call.result, Message.Level.INFO)
        return call.result


def _kept(card: PlanCard) -> dict[str, Any]:
    """The owner's answers to an answered card's later questions, as a new card's draft keeps
    them."""
    first = owner_answer(card) or {}
    typed = {
        key: words for key, words in (first.get(TYPED) or {}).items() if isinstance(words, str)
    }
    chosen = {
        question["key"]: first[question["key"]]
        for question in card.card["questions"]
        if question["key"] != "plan" and isinstance(first.get(question["key"]), int)
    }
    return {"answers": typed, CHOSEN: chosen, ANSWERED: sorted({*typed, *chosen})}


def _named(numbers: list[int]) -> str:
    ordered = sorted(numbers)
    if len(ordered) == 1:
        return f"idea {ordered[0]}"
    return "ideas " + ", ".join(str(n) for n in ordered[:-1]) + f" and {ordered[-1]}"


def ask_changes(
    card: PlanCard,
    notes: dict[int, str],
    ticked: list[int],
    own_idea: str = "",
    answers: dict[str, str] | None = None,
    *,
    choices: dict[str, int] | None = None,
    answered: list[str] | None = None,
    own_ticks: bool | None = None,
    sent_by: User | None = None,
) -> Message:
    """Post the owner's notes on named ideas as their message, which wakes the Producer. The
    card stays open; nothing is made. What they had done on the card (ticks, typed answers,
    tapped choices, the questions answered) is kept for the card that replaces it. A choice
    or answered key the card's later questions haven't got is dropped."""
    with transaction.atomic():
        session, card = _locked_open(card)
        if not card.card.get(WHOLE_AD):
            raise NotAChoice(
                "This card's ideas can't be changed. Write what to change in the chat."
            )
        ideas = card.card["questions"][0]["choices"]
        kept = {index: note.strip() for index, note in notes.items() if note.strip()}
        if not kept:
            raise NotAChoice("Write what should change in an idea.")
        if any(not 0 <= index < len(ideas) for index in kept):
            raise NotAChoice("That idea isn't on this card.")
        _keep_draft(
            card,
            ticked,
            own_idea,
            answers,
            choices=choices,
            answered=answered,
            own_ticks=own_ticks,
        )
        said = "Change these ideas:\n" + "\n".join(
            f"“{ideas[index]['title']}”: {note}" for index, note in sorted(kept.items())
        )
        return messages.add(session, role=Message.Role.USER, text=said, sent_by=sent_by)


def keep_draft(
    card: PlanCard,
    ticked: list[int],
    own_idea: str = "",
    answers: dict[str, str] | None = None,
    *,
    choices: dict[str, int] | None = None,
    answered: list[str] | None = None,
    own_ticks: bool | None = None,
) -> None:
    """Keep what the owner has done on an open card so far, as "Update the ideas" keeps it,
    before they write in the chat. Nothing is posted and nobody is woken."""
    with transaction.atomic():
        _, card = _locked_open(card)
        _keep_draft(
            card,
            ticked,
            own_idea,
            answers,
            choices=choices,
            answered=answered,
            own_ticks=own_ticks,
        )


def _keep_draft(
    card: PlanCard,
    ticked: list[int],
    own_idea: str,
    answers: dict[str, str] | None,
    *,
    choices: dict[str, int] | None,
    answered: list[str] | None,
    own_ticks: bool | None,
) -> None:
    """Save the owner's draft on a card locked by the caller. A choice or answered key the
    card's later questions haven't got is dropped."""
    ideas = card.card["questions"][0]["choices"]
    if any(not 0 <= index < len(ideas) for index in ticked):
        raise NotAChoice("That idea isn't on this card.")
    answerable = _answerable(card)
    before = card.card.get(OWNER_DRAFT, {})
    draft: dict[str, Any] = {
        "ideas": sorted(set(ticked)),
        "idea": own_idea,
        "answers": {
            key: words.strip()
            for key, words in (answers or {}).items()
            if words.strip() and key in answerable
        },
        # The page sends its whole state, but a card that came back after a change hides
        # what was answered before: the earlier round's answers are kept either way, so
        # a saved answer never leaves a later draft.
        CHOSEN: {
            **_kept_choices(card, before.get(CHOSEN, {})),
            **_kept_choices(card, choices or {}),
        },
        ANSWERED: sorted(
            {key for key in [*before.get(ANSWERED, []), *(answered or [])] if key in answerable}
        ),
    }
    if own_ticks is not None:
        draft[OWN_TICKS] = own_ticks
    card.card[OWNER_DRAFT] = draft
    card.save(update_fields=["card"])


def _same_questions(old: dict[str, Any], new: dict[str, Any]) -> dict[str, str]:
    """The new card's later questions asked word for word as on the old card, each new key
    with the old key it matches. The length step matches when both offer the same lengths."""

    def asked(question: dict[str, Any]) -> tuple[object, ...]:
        return (question["asks"], tuple(question["choices"]), tuple(question.get("seconds", ())))

    old_keys: dict[tuple[object, ...], str] = {}
    for question in old["questions"]:
        if question["key"] != "plan":
            old_keys.setdefault(asked(question), question["key"])
    return {
        question["key"]: old_keys[asked(question)]
        for question in new["questions"]
        if question["key"] != "plan" and asked(question) in old_keys
    }


def _carried_draft(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any] | None:
    """The answers of the old card's draft that the new card asks again, under the new
    card's keys, or None when none carries. Ticks and own-idea words stay behind: the ideas
    are new."""
    draft = old.get(OWNER_DRAFT)
    if not draft:
        return None
    same = _same_questions(old, new)
    choices, typed, answered = (
        draft.get(CHOSEN, {}),
        draft.get("answers", {}),
        set(draft.get(ANSWERED, [])),
    )
    # Only what the owner answered carries: an untouched choice is the old card's pick, and
    # the new card's own pick stands over it.
    same = {
        new_key: old_key
        for new_key, old_key in same.items()
        if old_key in answered or old_key in typed
    }
    carried: dict[str, Any] = {
        "answers": {
            new_key: typed[old_key] for new_key, old_key in same.items() if old_key in typed
        },
        CHOSEN: {
            new_key: choices[old_key] for new_key, old_key in same.items() if old_key in choices
        },
        ANSWERED: sorted(same),
    }
    if not any(carried.values()):
        return None
    return carried


def _shots_total(idea: OneAgentIdea) -> float:
    return sum(shot.seconds for shot in idea.shots)


def idea_seconds(idea: OneAgentIdea) -> int:
    """The idea's length: its shots and the end card's default, in whole seconds."""
    return pace.own_ad_seconds(_shots_total(idea))


def _shots_problem(idea: OneAgentIdea, given: int | None) -> str | None:
    if not idea.shots:
        return "needs at least one shot with what it shows: the card's length comes from them."
    total = _shots_total(idea)
    if given is not None:
        end_card = pace.END_CARD_SECONDS
        if abs(total + end_card - given) > pace.LENGTH_ALLOWANCE_SECONDS:
            return (
                f"has shots and end card adding up to {total + end_card:g} seconds, and the owner "
                f"asked for {given}. Fit the shots to within {pace.LENGTH_ALLOWANCE_SECONDS} "
                "seconds of it."
            )
    elif not math.isfinite(total) or pace.own_ad_seconds(total) > _MAX_AD_RECORD_SECONDS:
        return "has a length too large to save in the ad record."
    return None


def _page_length(job: Job) -> int | None:
    """The length the owner gave for a draft: the latest of their own typed messages that
    states one, else the length saved when their page was read."""
    if job.status == Job.Status.PAGE_READ and (
        job.chosen_plan is None or NO_PHOTO in job.chosen_plan
    ):
        return _owners_latest_length(job) or job.target_seconds
    return None


def _owners_latest_length(job: Job) -> int | None:
    """The length in the latest of the owner's own typed messages that states one, links
    taken out first. A pasted page is not their words."""
    from .producer_page import owners_length

    if job.session is None:
        return None
    said = job.session.messages.filter(role=Message.Role.USER, pasted_page=False).order_by("-seq")
    for message in said:
        if (seconds := owners_length(message.text)) is not None:
            return seconds
    return None


def page_read(job: Job) -> bool:
    """Whether the job has a read product page with a product photo."""
    return (
        bool(job.product.page_html_key)
        and job.product.photos.filter(from_video=None, from_customer=False).exists()
    )


def shown(card: PlanCard) -> dict[str, object]:
    """The owner's view of a current Ideas card or a historical Plan card."""
    questions = []
    legacy = "buy" not in card.card
    whole_ad = bool(card.card.get(WHOLE_AD))
    for question in card.card["questions"]:
        if legacy and question["key"] == "plan":
            question = {
                **question,
                "choices": [
                    {
                        "style": _legacy_plan_label(plan["style"]),
                        "seconds": plan["seconds"],
                        "title": plan["title"],
                        "built_on": plan["built_on"],
                        "opens": plan["opens"],
                    }
                    for plan in question["choices"]
                ],
            }
        elif question["key"] == "plan":
            question = {
                **question,
                "choices": [
                    {
                        "different_from_video": "",
                        **{key: value for key, value in idea.items() if key not in _NOT_SHOWN},
                        **(_owner_lines(idea) if whole_ad else {}),
                        **({"changed": True} if index in card.card.get(CHANGED, ()) else {}),
                    }
                    for index, idea in enumerate(question["choices"])
                ],
            }
        questions.append(
            {key: value for key, value in question.items() if key != "product_options"}
        )
    state = "answered" if card.answered_at else "replaced" if card.replaced_at else "open"
    view: dict[str, object] = {
        "id": card.pk,
        "opening": card.card["opening"],
        "questions": questions,
        "state": state,
        # The owner's own answer, even after the Producer took more from the card.
        "answer": answer_shown(card),
    }
    if state == "answered" and not legacy:
        view["made"] = made_ideas(card)
    if legacy:
        view["longer"] = "Want 30 seconds? Say so in the chat."
    else:
        box = card.card.get(GIFT_BOX)
        draft = card.card.get(OWNER_DRAFT, {})
        view.update(
            buy=card.card["buy"],
            pick_why=card.card["pick_why"],
            ticked=draft.get("ideas"),
            own_idea=draft.get("idea", ""),
            typed=draft.get("answers", {}),
            chosen=draft.get(CHOSEN, {}),
            answered=draft.get(ANSWERED, []),
            own_ticks=draft.get(OWN_TICKS),
            answers_kept=bool(card.card.get(ANSWERS_KEPT)),
            gift_box={"url": file_store.url(box["file"])} if box else None,
        )
    return view


_NOT_SHOWN = {
    "buyer_moment",
    "belief",
    "change",
    "sentence",
    "first_frame",
    "swap",
    "two_pictures_test",
    "story_shape",
    "why_it_matters",
    "proof",
    "story",
    "feeling",
    "who_in_it",
    "who_is_on_screen",
    "face_on_screen",
    "key_moment",
    "spoken_lines",
    "shots",
    "special_shot",
    "reason_seen",
    "shows_gift_box",
    LONGER_SHOTS,
}


def _owner_lines(idea: dict[str, Any]) -> dict[str, object]:
    """What the owner reads of a whole-ad idea beside its name and sentence: the facts line's
    parts, what it sells, and each shot's line without its timing or word count. A part the
    idea has no box for is left out, so older cards show with what they have."""
    lines: dict[str, object] = {"facts": _facts(idea)}
    if sells := _sells_line(idea, finished=True):
        lines["sells"] = sells
    if shots := _shot_lines(idea):
        lines["shots"] = shots
    return lines


def _sells_line(idea: dict[str, Any], *, finished: bool) -> str:
    """The "Sells:" line. A finished idea without one falls back to the want it is built on; one
    still being written shows only what it wrote there, as its reason comes first."""
    sells = idea.get("sells")
    line = sells.strip() if isinstance(sells, str) else ""
    built_on = idea.get("built_on")
    if not line and finished and isinstance(built_on, str):
        line = built_on.strip()
    return line


def _shot_lines(idea: dict[str, Any]) -> list[dict[str, str]]:
    """Each shot's line for the owner, in playing order; a shot whose line isn't started yet
    is left out."""
    shots = idea.get("shots")
    if not isinstance(shots, list):
        return []
    return [
        {"shows": shot["shows"]}
        for shot in shots
        if isinstance(shot, dict) and isinstance(shot.get("shows"), str)
    ]


# What the page may show of an idea while the Producer writes it: only boxes the owner reads
# on the finished card. Every other box of the call (its story, reasons, hidden shot boxes)
# never leaves the server.
_SHOWN_WHILE_WRITTEN = ("title", "kind", "opens")


def writing_card(so_far: dict[str, Any], *, ended: bool) -> dict[str, Any]:
    """The owner's view of an Ideas card call (show_plan_card) while the Producer writes it,
    from its input so far: the opening, each idea started in order with only the boxes the
    owner reads (`{}` while only hidden boxes are written), and whether the ideas list is
    closed (`ended`: the whole input has arrived). An idea gets its facts line once it is
    finished: the next idea started, or the list closed."""
    opening = so_far.get("opening")
    written = so_far.get("ideas")
    ideas = written if isinstance(written, list) else []
    boxes = list(so_far)
    ideas_done = ended or ("ideas" in boxes and boxes.index("ideas") < len(boxes) - 1)
    return {
        "opening": opening if isinstance(opening, str) else "",
        "ideas": [
            _writing_idea(idea, finished=ideas_done or number < len(ideas) - 1)
            for number, idea in enumerate(ideas)
        ],
        "ideas_done": ideas_done,
    }


def _writing_idea(idea: object, *, finished: bool) -> dict[str, object]:
    if not isinstance(idea, dict):
        return {}
    shown: dict[str, object] = {
        box: idea[box] for box in _SHOWN_WHILE_WRITTEN if isinstance(idea.get(box), str)
    }
    sells = _sells_line(idea, finished=finished)
    if sells or ("sells" in idea and not finished):
        shown["sells"] = sells
    if shots := _shot_lines(idea):
        shown["shots"] = shots
    if finished:
        shown["facts"] = _facts(idea)
    return shown


def _facts(idea: dict[str, Any]) -> list[str]:
    """The facts line: who is in the whole ad as the Producer wrote it for the owner, talking,
    and how many shots. The face box is about the main moment only, so it never words the who
    part."""
    facts: list[str] = []
    if who := idea.get("who_in_it", "").strip():
        facts.append(who)
    lines = idea.get("spoken_lines")
    if isinstance(lines, int):
        facts.append(
            "No talking"
            if lines <= 0
            else "1 spoken line"
            if lines == 1
            else f"{lines} spoken lines"
        )
    if shots := idea.get("shots"):
        facts.append("1 shot" if len(shots) == 1 else f"{len(shots)} shots")
    return facts


def open_card(session: Session) -> PlanCard | None:
    """The session's card waiting on the shop owner, or None."""
    return session.plan_cards.filter(answered_at=None, replaced_at=None).last()


def _answer_arrived(session: Session, call: ToolCall) -> bool:
    """Whether the Producer needs to read an answer before showing this card."""
    newer = session.messages.filter(seq__gt=call.read_up_to or 0)
    if newer.filter(answers_plan_card__isnull=False).exists():
        return True
    # From the first reply to the first card, answers come in as ordinary chat messages.
    return (
        newer.filter(role=Message.Role.USER, pasted_page=False).exists()
        and not session.plan_cards.exists()
        and session.messages.filter(first_reply=True).exists()
    )


class NotOpen(Exception):
    """The card was answered or replaced and takes no answer."""


class Replaced(NotOpen):
    """A newer card replaced this one."""


class NotAChoice(ValueError):
    """An answer that names a question or choice the card hasn't got."""


def _locked_open(card: PlanCard) -> tuple[Session, PlanCard]:
    """The session and card locked for the caller's transaction, or a refusal when the card
    was replaced or answered."""
    session = Session.objects.select_for_update().get(pk=card.session_id)
    card = PlanCard.objects.select_for_update().get(pk=card.pk)
    if card.replaced_at is not None and card.answered_at is None:
        raise Replaced
    if card.answered_at is not None:
        raise NotOpen
    return session, card


def prepare_for_answer(session: Session) -> None:
    """Make the real-picture checks the answer lists before its transaction takes the ad's
    lock, so the owner's click never waits on a model while holding it. Usually the
    background checks started with the card have made them already."""
    if (job := _draft_ads(session).first() or session.jobs.first()) is not None:
        real_pictures.prepare(job)


def answer(
    card: PlanCard,
    choices: dict[str, int] | None,
    idea: str = "",
    *,
    ideas: list[int] | None = None,
    answers: dict[str, str] | None = None,
    sent_by: User | None = None,
) -> Message:
    """Keep the owner's answer and post the chat message that wakes the Producer. An answer
    typed under a question is kept in the owner's words: the Producer reads it before anything
    is announced, and no listed pick stands in for it."""
    owner_idea = idea.strip() if choices is not None else ""
    typed = {
        key: words.strip()
        for key, words in (answers or {}).items()
        if choices is not None and words.strip()
    }
    started_at = timezone.now()
    with transaction.atomic():
        session, card = _locked_open(card)
        modern = "buy" in card.card
        if ideas is not None and not modern:
            raise NotAChoice("This plan card takes one plan.")
        # Each ticked idea starts an ad, and so do the owner's own words (spec #1535).
        ad_limit.check(session, len(ideas or []) + (1 if owner_idea or not ideas else 0))
        if typed and not modern:
            raise NotAChoice("This plan card takes no typed answers.")
        asked = {question["key"]: question for question in card.card["questions"]}
        if unknown := set(typed) - _answerable(card):
            raise NotAChoice(f"The card has no question {', '.join(sorted(unknown))}.")
        job = (
            (_draft_ads(session).first() or Job.start(session)) if modern else session.jobs.first()
        )
        read = _read_typed(job, asked, typed)
        choices = None if choices is None else {**choices, **read.choices}
        for key in typed:
            if key not in read.choices:
                (choices or {}).pop(key, None)
        picked = _picks(card, choices, owner_idea, ideas=ideas, option=read.option, skip=typed)
        if read.seconds is not None:
            picked[LENGTH_TARGET] = read.seconds
        if typed:
            picked[TYPED] = typed
        card.answer = picked
        first_pick = chosen(card)
        # Ticks with words in the own-idea box: the words may change the ticked ideas or add
        # one, so like words alone they start one ad, which the Producer's take reuses.
        started = PlanCard(card=card.card, answer={**picked, "plan": None})
        ads, option = (
            _keep_card_choices(
                session,
                started if ideas and owner_idea else card,
                job,
                first_idea=None if owner_idea else ideas[0] if ideas else None,
                option=read.option,
                owner_selected=bool(read.option) or _explicit_option(card, choices),
                count=True,
            )
            if job is not None
            else ([], "")
        )
        if ideas and owner_idea and started.answer and "ads" in started.answer:
            picked["ads"] = started.answer["ads"]
        if not option and not owner_idea and first_pick.get("idea") is not None:
            # This text is part of the owner's message from now on (ADR 0026).
            selected_ideas = [
                chosen(card, idea_index=index)["idea"] for index in _plan_indexes(picked["plan"])
            ]
            picked[_PLAN_GUIDANCE] = _plan_guidance(job, selected_ideas)
        _save_answer(card, picked, option)
        if job is not None and any(not item.person for item in real_pictures.real_pictures(job)):
            prepare_real_pictures_later(job)
        _picked_at(ads, card.answered_at, since=started_at)
        said = "\n".join(
            f"{question['asks']} {typed[question['key']]}"
            if question["key"] in typed
            else _said(
                question,
                picked,
                seconds=None
                if first_pick.get(OWNER_LENGTH) is False
                else first_pick.get(LENGTH_TARGET),
            )
            for question in card.card["questions"]
            if question["key"] in picked or question["key"] in typed
        )
        if choices is None:
            said = f"{USE_THE_PICKS}\n{said}"
        message = messages.add(
            session,
            role=Message.Role.USER,
            text=said,
            answers_plan_card=card.pk,
            sent_by=sent_by,
        )
        if option and job is not None:
            _tell_no_photo(job, option)
        elif LENGTH_TARGET in first_pick and not owner_idea and not typed:
            # Words in the own-idea box beside ticks may change the ticked ideas, and a typed
            # answer is the owner's own, so the Producer reads them before any ad is announced.
            for ad in ads:
                _acknowledge(session, card, ad)
        return message


TYPED = "typed"
TYPED_ANSWERS = "They typed these answers in their own words, which win over the card's choices: "
TYPED_ANSWERS_NEXT = (
    "Work each into the ads before you plan; if one can't be done as asked, tell them first."
)
NO_LENGTH_READ = "no length read from it: set the one they mean with write_plan's target_seconds"
NO_OPTION_READ = (
    "code matched no product option name in it: read their words against the page's "
    "product options, and if none fits, tell them and ask which to use"
)


def _asks_option(question: dict[str, Any]) -> bool:
    return question["key"] == "product_option" or "product_options" in question


def _kept_choices(card: PlanCard, choices: dict[str, int]) -> dict[str, int]:
    """The tapped choices that name one of the card's later questions and one of its
    choices."""
    sizes = {q["key"]: len(q["choices"]) for q in card.card["questions"] if q["key"] != "plan"}
    return {
        key: index
        for key, index in choices.items()
        if key in sizes and isinstance(index, int) and 0 <= index < sizes[key]
    }


def _answerable(card: PlanCard) -> set[str]:
    """The keys of the questions an owner can type an answer under: every one after the ideas."""
    return {question["key"] for question in card.card["questions"]} - {"plan"}


class _Read(BaseModel):
    """What code reads from typed answers the way it reads the same words typed in the chat:
    a listed choice they name, a length, a product option."""

    choices: dict[str, int] = {}
    seconds: int | None = None
    option: str = ""


def _read_typed(job: Job | None, asked: dict[str, Any], typed: dict[str, str]) -> _Read:
    read = _Read()
    for key, words in typed.items():
        question = asked[key]
        if key == LENGTH:
            seconds = owner_ad_duration(words, answering_card=True)
            if seconds is not None and seconds in question["seconds"]:
                read.choices[key] = question["seconds"].index(seconds)
            elif seconds is not None:
                read.seconds = seconds
        elif job is not None and _asks_option(question):
            read.option = _option(job, words)
    return read


def _typed_note(card: PlanCard) -> str:
    lines = _typed_lines(card)
    return f" {TYPED_ANSWERS}{'; '.join(lines)}. {TYPED_ANSWERS_NEXT}" if lines else ""


def _typed_lines(card: PlanCard) -> list[str]:
    """The owner's typed answers for the Producer, each with what code read from it."""
    assert card.answer is not None
    typed = card.answer.get(TYPED) or {}
    lines = []
    for question in card.card["questions"]:
        if (words := typed.get(question["key"])) is None:
            continue
        line = f"{question['asks']} “{words}”"
        if question["key"] == LENGTH:
            index = card.answer.get(LENGTH)
            seconds = card.answer.get(LENGTH_TARGET)
            read = (
                question["choices"][index]
                if index is not None
                else f"{seconds} s"
                if seconds is not None
                else ""
            )
            line += f" (read as {read})" if read else f" ({NO_LENGTH_READ})"
        elif _asks_option(question):
            option = chosen(card).get("product_option")
            line += f" (read as {option})" if option else f" ({NO_OPTION_READ})"
        lines.append(line)
    return lines


def _draft_ads(session: Session, *, any_direction: bool = False) -> QuerySet[Job]:
    """Find page-read drafts that have made nothing and never had an accepted idea, or, with
    `any_direction`, whatever direction they keep. A draft that holds only the owner's typed
    words, or a product option no photo shows, has a null idea and is still free: the next
    card answer reuses it, so no empty ad is left behind (#1463). While the Producer is still
    writing a plan, a draft with words is left to that plan, which may be built from them."""
    free = Q(chosen_plan__isnull=True) | Q(chosen_plan__idea=None)
    if not any_direction and _writing_a_plan(session):
        free = Q(chosen_plan__isnull=True) | Q(chosen_plan__has_key=NO_PHOTO)
    return session.jobs.filter(
        Q() if any_direction else free,
        ~Exists(Scene.with_removed.filter(job_id=OuterRef("pk"))),
        ~Exists(ProducedItem.objects.filter(job_id=OuterRef("pk"))),
        status=Job.Status.PAGE_READ,
    ).order_by("number")


def _writing_a_plan(session: Session) -> bool:
    return ToolCall.objects.filter(
        session=session, tool="write_plan", finished_at__isnull=True
    ).exists()


def _typed_draft(session: Session, call: ToolCall, number: int | None) -> tuple[Job | None, str]:
    """The fresh draft the card's ads start from, and a note when code chose another ad."""
    drafts = _draft_ads(session)
    if number is not None or call.job_id is not None:
        named = _the_ad(call, number)
        if named is None or drafts.filter(pk=named.pk).exists():
            return named, ""
        first = drafts.first()
        fresh = (
            _the_ad(call, first.number)
            if first is not None
            else _keep_job(call, Job.start(session))
        )
        assert fresh is not None
        return (
            fresh,
            f"Ad {named.number} already has work, so the card starts a fresh ad: ad {fresh.number}",
        )
    first_two = list(drafts[:2])
    if not first_two:
        return _keep_job(call, Job.start(session)), ""
    first = first_two[0]
    note = (
        f"Several fresh ads were empty, so ad {first.number} was used" if len(first_two) > 1 else ""
    )
    return _the_ad(call, first.number), note


def _finish(
    session: Session,
    card: PlanCard,
    job: Job,
    choices: dict[str, int] | None,
    idea: str,
    *,
    direction: Idea | None = None,
    option: str = "",
    seconds: int | None = None,
    ideas: list[int] | None = None,
    kept: dict[str, Any] | None = None,
    count: bool = False,
) -> tuple[list[Job], str]:
    """Keep picks and direction under the session lock, with `kept` saved on the answer. With
    `count`, each ad given an idea is counted under the free ad limit."""
    picked = _picks(card, choices, idea, option=option, ideas=ideas, typed=True)
    if seconds is not None:
        picked[LENGTH_TARGET] = seconds
    picked.update(kept or {})
    card.answer = picked
    ads, missing = _keep_card_choices(
        session,
        card,
        job,
        first_idea=ideas[0] if ideas else None,
        direction=direction,
        option=option,
        owner_selected=bool(option) or _explicit_option(card, choices),
        count=count,
    )
    _save_answer(card, picked, missing)
    return ads, missing


def _keep_card_choices(
    session: Session,
    card: PlanCard,
    job: Job,
    *,
    first_idea: int | None,
    direction: Idea | None = None,
    option: str = "",
    owner_selected: bool,
    count: bool = False,
) -> tuple[list[Job], str]:
    """Apply the card receipt once, creating the other ads in the saved order. With `count`,
    each ad given an idea is counted under the free ad limit (accounts/ad_limit.py)."""
    assert card.answer is not None
    plan = card.answer["plan"]
    title = chosen(card, idea_index=first_idea)["idea"]["title"] if first_idea is not None else None
    selected = _with_direction(chosen(card), direction, option)
    missing = _keep_choice(
        session,
        job,
        selected,
        title=title,
        more_ideas=len(plan) - 1 if isinstance(plan, list) else 0,
        owner_selected=owner_selected,
        count=count,
    )
    ads = [job]
    if missing or "buy" not in card.card:
        return ads, missing
    if isinstance(plan, list):
        for index in plan[1:]:
            ad = Job.start(session)
            _keep_choice(
                session,
                ad,
                _with_direction(chosen(card, idea_index=index), None, option),
                owner_selected=owner_selected,
                count=count,
            )
            ads.append(ad)
    if isinstance(plan, list) or session.jobs.exclude(pk=job.pk).exists():
        card.answer["ads"] = [ad.number for ad in ads]
    return ads, ""


def _picks(
    card: PlanCard,
    choices: dict[str, int] | None,
    idea: str,
    *,
    ideas: list[int] | None = None,
    option: str = "",
    typed: bool = False,
    skip: Collection[str] = (),
) -> dict[str, Any]:
    """The card's answer from the picks. A question in `skip` was answered in the owner's own
    words and gets no pick unless `choices` or `option` name one."""
    questions = card.card["questions"]
    unknown = set(choices or {}) - {question["key"] for question in questions}
    if unknown:
        raise NotAChoice(f"The card has no question {', '.join(sorted(unknown))}.")
    if ideas is not None:
        if choices is None or (idea and typed) or "plan" in choices:
            raise NotAChoice(
                "Send the ideas as one list, or send your own idea or the agent's picks."
            )
        if not ideas or len(set(ideas)) != len(ideas):
            raise NotAChoice("Pick one or more different ideas.")
    elif choices is not None and "plan" not in choices and not idea:
        raise NotAChoice("Pick an idea, or say what you'd rather have.")
    if not typed and len(idea) > MOST_IDEA_CHARACTERS:
        raise NotAChoice(f"Say your idea in up to {MOST_IDEA_CHARACTERS} characters.")
    picked: dict[str, Any] = {}
    for question in questions:
        key = question["key"]
        if key == "plan" and idea and ideas is None:
            picked[key] = None
            continue
        if key == "plan" and ideas is not None:
            if any(not 0 <= index < len(question["choices"]) for index in ideas):
                raise NotAChoice("Pick from the ideas shown on this card.")
            picked[key] = ideas if typed else sorted(ideas)
            if ideas[0] != picked[key][0] and any(q["key"] == LENGTH for q in questions):
                picked["length_idea"] = ideas[0]
            continue
        index = (choices or {}).get(key, question["pick"])
        if key == LENGTH and key not in (choices or {}):
            if typed or None in question["seconds"]:
                continue
            plan = next(q for q in questions if q["key"] == "plan")
            first = ideas[0] if ideas else picked.get("plan")
            first = plan["pick"] if first is None else first
            index = question["seconds"].index(plan["choices"][first]["seconds"])
        if option and key not in (choices or {}) and (options := question.get("product_options")):
            index = next(
                (i for i, name in enumerate(options) if name.casefold() == option.casefold()),
                index,
            )
        if (
            key in skip
            and key not in (choices or {})
            and not (
                option
                and question.get("product_options")
                and any(
                    name.casefold() == option.casefold() for name in question["product_options"]
                )
            )
        ):
            continue
        if not 0 <= index < len(question["choices"]):
            raise NotAChoice(f"{question['asks']} has no choice {index}.")
        picked[key] = index
    if idea:
        picked["idea"] = idea
    return picked


def _picked_at(ads: list[Job], at: datetime | None, *, since: datetime) -> None:
    """Count the ads picked since `since` as picked at `at`, the owner's card answer: the
    wait box's clock starts where the owner's wait did."""
    if at is not None:
        Job.objects.filter(pk__in=[ad.pk for ad in ads], picked_at__gte=since).update(picked_at=at)


def _save_answer(card: PlanCard, picked: dict[str, Any], missing: str) -> None:
    card.answer = picked
    if missing:
        picked[NO_PHOTO] = missing
    card.answered_at = timezone.now()
    card.save(update_fields=["answer", "answered_at"])


def _explicit_option(card: PlanCard, choices: dict[str, int] | None) -> bool:
    return any(
        question["key"] in (choices or {}) and _asks_option(question)
        for question in card.card["questions"]
    )


def chosen(card: PlanCard, *, idea_index: int | None = None) -> dict[str, Any]:
    """The idea, the owner's own words, and the answer to each of the card's questions."""
    assert card.answer is not None
    kept: dict[str, Any] = {}
    answers: list[str] = []
    if card.card.get("option_named"):
        kept["product_option"] = card.card["option_named"]
    target = card.answer.get(LENGTH_TARGET, card.card.get(LENGTH_TARGET))
    owners_length = target is not None
    if LENGTH_TARGET in card.card:
        kept[OWNER_LENGTH] = True
    typed = card.answer.get(TYPED) or {}
    for question in card.card["questions"]:
        key = question["key"]
        words = f"{question['asks']} {typed[key]}" if key in typed else None
        if key == LENGTH:
            index = card.answer.get(key)
            if words:
                answers.append(words)
            elif index is not None:
                answers.append(_said(question, card.answer))
            if index is not None and question["seconds"][index] is not None:
                target = question["seconds"][index]
                owners_length = True
            elif target is None and kept["idea"] is not None:
                target = kept["idea"]["seconds"]
            if None in question["seconds"]:
                kept[OWNER_LENGTH] = owners_length
            continue
        if key not in card.answer and words:
            answers.append(words)
            continue
        index = card.answer[key]
        if key == "plan":
            if isinstance(index, list):
                index = index[0] if idea_index is None else idea_index
            changes = card.answer.get(CHANGED_IDEAS, {})
            kept["idea"] = (
                None if index is None else changes.get(str(index), question["choices"][index])
            )
            if index == question["pick"] and (reference := card.card.get("reference_ad")):
                kept["reference_ad"] = reference
            continue
        answers.append(words or _said(question, card.answer))
        kept[key] = question["choices"][index]
        if key == "product_option" and index == question.get("all"):
            kept[key] = product_options.ALL
        if "product_options" in question:
            kept["product_option"] = question["product_options"][index]
    if card.answer.get("idea") and kept.get("idea") is None:
        kept["owner_idea"] = card.answer["idea"]
    if answers:
        kept["answers"] = answers
    if target is not None:
        kept[LENGTH_TARGET] = target
    return _at_target_length(kept)


def _at_target_length(selection: dict[str, Any]) -> dict[str, Any]:
    if (seconds := selection.get(LENGTH_TARGET)) is not None and (idea := selection.get("idea")):
        return {**selection, "idea": {**idea, "seconds": seconds}}
    return selection


def _option(job: Job, said: str, *, in_words: bool = False) -> str:
    """The page option `said` names: its exact name, or with `in_words` (the owner's words, as
    a take passes them on) the one option named anywhere in them."""
    if said.strip().casefold() == product_options.ALL:
        return product_options.ALL
    if in_words:
        return product_options.named_in_words(job.product.product_options, said)
    return product_options.named(job, said)


def _with_direction(
    selection: dict[str, Any], direction: Idea | None, option: str
) -> dict[str, Any]:
    selected = dict(selection)
    if direction is not None:
        selected.update(
            owner_idea=_owner_idea(selection), idea=direction.model_dump(exclude_defaults=True)
        )
    if option:
        selected["product_option"] = option
    return selected


def _keep_choice(
    session: Session,
    job: Job,
    selection: dict[str, Any],
    *,
    title: str | None = None,
    more_ideas: int = 0,
    owner_selected: bool | None = None,
    count: bool = False,
) -> str:
    """Keep the owner's direction and apply known product option references for photo filtering.
    With `count`, an ad getting its first accepted idea is counted under the free ad limit, or
    refused (accounts/ad_limit.py:LimitReached) when its chat's owner has none left."""
    selection = _at_target_length(selection)
    option = product_options.named(job, selection.get("product_option"))
    if option:
        selection = {**selection, "product_option": option}
    if owner_selected is not None and selection.get("product_option"):
        selection = {**selection, product_options.OWNER_SELECTED: owner_selected}
    missing = ""
    idea = selection.get("idea")
    seconds = idea["seconds"] if idea is not None else selection.get(LENGTH_TARGET)
    fields = ["chosen_plan"]
    if (
        option
        and selection.get(product_options.OWNER_SELECTED) is not False
        and product_options.any_labelled(job)
        and not product_options.shown_in(job, option)
    ):
        missing = option
        selection = {**selection, "idea": None, NO_PHOTO: option}
    elif seconds is not None:
        job.target_seconds = seconds
        fields.append("target_seconds")
    if not missing:
        selection = {key: value for key, value in selection.items() if key != NO_PHOTO}
    job.chosen_plan = selection
    if not missing and idea and job.picked_at is None:
        if count:
            ad_limit.count(job)
        job.picked_at = timezone.now()
        fields.append("picked_at")
    job.save(update_fields=fields)
    if not missing and idea:
        waiting_messages.name_for_idea(
            session, idea["title"] if title is None else title, more_ideas
        )
    return missing


def _tell_no_photo(job: Job, option: str) -> Message | None:
    return notices.post_notice(
        job,
        notices.PRODUCT_OPTION_WITHOUT_PHOTO,
        f"None of the page's photos shows {option}, so I can't make the ad of it yet. "
        "Pick another option on the new card, or send a photo of it.",
        Message.Level.PROBLEM,
    )


def _acknowledge(session: Session, card: PlanCard | None, job: Job) -> None:
    plan = job.chosen_plan or {}
    idea = plan.get("idea")
    title = f"“{idea['title']}”" if idea else "your idea"
    option = plan.get("product_option")
    which = f" for {option}" if option and option != "all" else ""
    numbered = (
        (card.answer or {}).get("ads")
        if card is not None
        else session.jobs.exclude(pk=job.pk).exists()
    )
    ad = f"Ad {job.number}: " if numbered else ""
    text = f"{ad}I'll make {title}{which}, about {job.target_seconds} seconds."
    if idea and _whole_ad(card, idea) and idea["opens"].strip():
        text += f"\n{idea['opens']}"
    messages.add(
        session,
        role=Message.Role.AGENT,
        text=text,
        answers_plan_card=card.pk if card is not None else None,
    )


def _legacy_plan_label(value: str) -> str:
    """The labels persisted Ideas cards used before the checked scene form."""
    return {"person_talking": "Person talking", "product_shots": "Product shots"}.get(value, value)


def _idea_kind(idea: dict[str, Any]) -> str:
    return str(idea["kind"]) if "kind" in idea else _legacy_plan_label(idea["style"])


def _whole_ad(card: PlanCard | None, idea: dict[str, Any]) -> bool:
    """Whether the idea is one of a card's ideas saved since `opens` tells the whole ad. The
    owner's own idea has no shots and keeps its first-seconds line."""
    return card is not None and bool(card.card.get(WHOLE_AD)) and bool(idea.get("shots"))


def _idea_detail(idea: dict[str, Any], *, whole_ad: bool, special: str) -> str:
    why = idea.get("why") or idea.get("doubt") or ""
    difference = idea.get("different_from_video", "")
    shots = idea["shots"] if whole_ad else []
    line = "The whole ad" if whole_ad else "Opens"
    detail = (
        f"“{idea['title']}”, {_idea_kind(idea)}, {idea['seconds']} seconds; "
        f"built on: {idea['built_on']} {line}: {idea['opens']} Why it fits: {why}"
        + (f" Different from their video: {difference}" if difference else "")
    )
    if sentence := idea.get("sentence"):
        detail += f" The idea in one sentence: {sentence}"
    if change := idea.get("change"):
        detail += f" The change the ad shows: {change}"
    if story := idea.get("story"):
        detail += f" The story you wrote for it: {story}"
    a_clothes_ad = is_clothes_ad(idea)
    shows_clothes = a_clothes_ad or is_try_on(idea)
    if shows_clothes:
        detail += f" {A_CLOTHES_AD if a_clothes_ad else A_TRY_ON}"
    elif shape := idea.get("story_shape"):
        detail += f" The story's shape: {shape}."
    older = _in_the_older_form(idea)
    story_scenes = ""
    if shows_clothes:
        detail += _clothes_specials(idea)
    else:
        story_scenes = _older_story_scenes(idea) if older else _story_scenes(idea)
        detail += story_scenes
    if shots:
        detail += " Shots the owner approved, in order: " + " ".join(
            f"{number}. {shot['shows']}"
            + (f" (product: {shot['product_where']})" if shot.get("product_where") else "")
            + _shot_story_lines(shot)
            for number, shot in enumerate(shots, start=1)
        )
        if not shows_clothes and any(_written(shot.get("must_be_seen")) for shot in shots):
            detail += f" {SHOOTING_NOTE_SHORT}"
        if story_scenes and not older:
            detail += f" {STORY_SCENES_NOTE}"
        if not shows_clothes and any(
            _written(shot.get(box))
            for shot in shots
            for box in ("does_for_story", "different_at_end", "done_because")
        ):
            detail += f" {OLD_STORY_SHOTS_NOTE if older else STORY_SHOTS_NOTE}"
    if people := idea.get("who_is_on_screen"):
        detail += f" Who is on screen: {people}"
    if moment := idea.get("key_moment"):
        detail += f" At the moment the feeling lands: {moment}"
    if (face := face_kind(idea)) is not None:
        detail += f" At that moment: {FACE_KINDS[face]}."
    if feeling := idea.get("feeling"):
        detail += f" Feeling: {feeling}"
    if special:
        detail += f" What is special about this item: {special}"
    if special_shot := idea.get("special_shot"):
        detail += f" The shot that shows it: {special_shot} Keep that shot in the plan."
    return detail


def _written(box: Any) -> str:
    """What the box holds, or nothing when it is blank or says none."""
    words = " ".join(str(box or "").split()).rstrip(".")
    return "" if words.casefold() in {"", "none", "nothing"} else words


def _story_scenes(idea: dict[str, Any]) -> str:
    """What the person misses and the scene that shows why to buy, or nothing for a product-shot
    idea, whose boxes say 'product shots, no story'."""
    if idea.get("story_shape") == "product shots":
        return ""
    said = ""
    for box, label in (
        ("why_it_matters", "What this person misses without the product, which the ad starts on"),
        ("proof", "The scene that shows why to buy it at this price"),
    ):
        words = _written(idea.get(box))
        if words and not _says_no_story(words):
            said += f" {label}: {words}."
    return said


def _clothes_specials(idea: dict[str, Any]) -> str:
    """What is special about the clothes and how the ad shows each, from the boxes that
    hold a story's need and proof in the other ideas."""
    said = ""
    for box, label in (
        ("why_it_matters", TRY_ON_SPECIAL),
        ("proof", TRY_ON_SHOWN),
    ):
        words = _written(idea.get(box))
        if words and not _says_no_story(words):
            said += f" {label}: {words}."
    return said


def _says_no_story(words: str) -> bool:
    return words.lstrip("'\"“‘").casefold().startswith("product shots, no story")


def _older_story_scenes(idea: dict[str, Any]) -> str:
    """The same two boxes under the labels of spec #2121's form."""
    said = ""
    if matters := _written(idea.get("why_it_matters")):
        said += f" Why it matters, in a shot of its own: {matters}."
    if proof := _written(idea.get("proof")):
        said += f" The proof, in a shot of its own: {proof}."
    return said


def _in_the_older_form(idea: dict[str, Any]) -> bool:
    """Whether the idea was saved before spec #2125, which took these boxes off the form. Its
    hand-over keeps the words it was sent (ADR 0026)."""
    shots = idea.get("shots") or []
    # A chat that wrote the older form before may fill a retired box in the new one too.
    if any(_written(shot.get("does_for_story")) for shot in shots):
        return False
    return bool(_written(idea.get("swap"))) or any(
        _written(shot.get(box)) for shot in shots for box in ("part", "different_at_end")
    )


def _shot_story_lines(shot: dict[str, Any]) -> str:
    """What the shot does for the story, the action after the change, its line on screen and its
    must-be-seen list, as written on the idea. An older idea's shot has its part and its change."""
    said = ""
    if purpose := _written(shot.get("does_for_story")):
        said += f" (what it does for the story: {purpose})"
    else:
        if part := _written(shot.get("part")):
            said += f" (part: {part})"
        if different := _written(shot.get("different_at_end")):
            said += f" (different when it ends: {different})"
    if done := _written(shot.get("done_because")):
        said += f" (done because of the change: {done})"
    if line := _written(shot.get("line_on_screen")):
        said += f" (line on screen: {line})"
    if seen := _written(shot.get("must_be_seen")):
        said += f" (must be seen: {seen})"
    return said


def _detail(card: PlanCard | None, idea: dict[str, Any]) -> str:
    special = card.card.get("special", "") if card is not None else ""
    return _idea_detail(idea, whole_ad=_whole_ad(card, idea), special=special)


def _said(question: dict[str, Any], picked: dict[str, Any], *, seconds: int | None = None) -> str:
    index = picked[question["key"]]
    numbers = picked.get("ads")
    if index is None:
        label = f"Ad {numbers[0]}:" if numbers else question["asks"]
        return f"{label} My own idea: {picked['idea']}"
    if isinstance(index, list):
        ideas = [_idea_label(question["choices"][i], seconds) for i in index]
        words = f"\nMy own idea: {picked['idea']}" if picked.get("idea") else ""
        if numbers and len(numbers) == len(ideas):
            return (
                "\n".join(
                    f"Ad {number}: {idea}" for number, idea in zip(numbers, ideas, strict=True)
                )
                + words
            )
        return "Picked ideas: " + ", ".join(ideas) + words
    choice = question["choices"][index]
    if question["key"] == "plan":
        label = f"Ad {numbers[0]}:" if numbers else question["asks"]
        return f"{label} {_idea_label(choice, seconds)}"
    return f"{question['asks']} {choice}"


def _idea_label(idea: dict[str, Any], seconds: int | None = None) -> str:
    return f"“{idea['title']}” ({_idea_kind(idea)}, {seconds or idea['seconds']} s)"


def made_ideas(card: PlanCard) -> list[int]:
    """The indexes of the card's ideas an ad was started from: by the owner's answer on the
    card, or by a take from it later."""
    if MADE_IDEAS in card.card:
        return list(card.card[MADE_IDEAS])
    first = owner_answer(card)
    if first is None or card.answer is None or NO_PHOTO in card.answer:
        return []
    # A card answered before the card kept them: the owner's answer and the latest take's.
    return sorted({*_plan_indexes(first.get("plan")), *_plan_indexes(card.answer.get("plan"))})


def _plan_indexes(plan: object) -> list[int]:
    if isinstance(plan, list):
        return sorted(plan)
    return [plan] if isinstance(plan, int) else []


def owner_answer(card: PlanCard) -> dict[str, Any] | None:
    """The owner's own answer to the card, even after the Producer took more from it."""
    if card.answer is None:
        return None
    first: dict[str, Any] = card.answer.get(FIRST_ANSWER, card.answer)
    return first


def answer_shown(card: PlanCard) -> dict[str, Any] | None:
    """The owner's own answer, with the title of each ad started from the card."""
    answer = owner_answer(card)
    if answer is None or card.answer is None:
        return answer
    visible = {key: value for key, value in answer.items() if key != _PLAN_GUIDANCE}
    if AD_TITLES in card.answer:
        visible[AD_TITLES] = card.answer[AD_TITLES]
    return visible


def _idea_photos(idea: dict[str, Any], *, titled: bool) -> str:
    said: list[str] = []
    for number, shot in enumerate(idea.get("shots") or (), start=1):
        if not str(shot.get("starts_from_photo") or "").strip():
            continue
        photo = _photo_number(str(shot["starts_from_photo"]))
        if photo is not None:
            said.append(f"shot {number}: picture {photo}.")
        else:
            why = " ".join(str(shot.get("no_photo_because", "")).split()).rstrip(".")
            said.append(f"shot {number}: none ({why})." if why else f"shot {number}: none.")
    if not said:
        return ""
    block = IDEA_PHOTOS.format(shots=" ".join(said))
    return f"“{idea.get('title', '')}”: {block}" if titled else block


def _plan_guidance(job: Job | None, ideas: Sequence[dict[str, Any] | None]) -> str:
    first = BEFORE_PLAN
    parts = product_look.saved_parts(job.product) if job is not None else None
    if parts is not None and (sides := parts.sides.strip()):
        first += " " + PRODUCT_PHOTO_SIDES.format(
            label=product_look.PART_LABELS["sides"], sides=sides
        )
    guidance = [first]
    guidance.extend(
        block
        for idea in ideas
        if idea is not None and (block := _idea_photos(idea, titled=len(ideas) > 1))
    )
    if job is not None:
        pictures, shows_person = real_pictures.plan_list(job, include_customer_fact=False)
        if pictures:
            guidance.extend((pictures, ONE_PHOTO_PLAN_FACT))
        if shows_person:
            guidance.append(real_pictures.SHOP_PERSON_PLAN_FACT)
    guidance.extend((REAL_PICTURE_ORDER, REAL_PICTURE_FACTS, LAST_RESORT_FACT, CLOSEST_PHOTO_SHOT))
    # The idea's shots carry no picture: each gets its own here, once the idea is picked.
    try_ons = [idea for idea in ideas if idea is not None and is_try_on(idea)]
    clothes_ads = [idea for idea in ideas if idea is not None and is_clothes_ad(idea)]
    only_clothes_ads = bool(clothes_ads) and len(clothes_ads) == len(ideas)
    people = not ideas or any(face_kind(idea or {}) != "no_one" for idea in ideas)
    if not ideas or len(try_ons) + len(clothes_ads) < len(ideas):
        guidance.extend((PICK_PICTURES_NOTE, SHOOTING_NOTE))
    if try_ons:
        which = _for_titles(try_ons, ideas)
        guidance.append(f"{which}{TRY_ON_PICK_PICTURES_NOTE}\n{TRY_ON_PLAN_NOTE}")
    for longer, plan_note in ((False, DEC29_CLOTHES_AD_PLAN_NOTE), (True, CLOTHES_AD_PLAN_NOTE)):
        if told := [idea for idea in clothes_ads if has_longer_shots(idea) is longer]:
            which = _for_titles(told, ideas)
            guidance.append(f"{which}{CLOTHES_AD_PICK_PICTURES_NOTE}\n{plan_note}")
    if clothes_ads and people and not only_clothes_ads:
        # The general people note below stays for the other ideas.
        guidance.append(f"{_for_titles(clothes_ads, ideas)}{CLOTHES_AD_ACTION}")
    if people:
        guidance.append(CLOTHES_AD_PEOPLE_BEFORE_PLAN if only_clothes_ads else PEOPLE_BEFORE_PLAN)
    return "\n".join(guidance)


def _for_titles(told: list[dict[str, Any]], ideas: Sequence[dict[str, Any] | None]) -> str:
    """Which of the picked ideas a note is for, or nothing when only one was picked."""
    if len(ideas) < 2:
        return ""
    titles = ", ".join(f"“{idea.get('title', '')}”" for idea in told)
    return f"For {titles}. "


def for_producer(card: PlanCard) -> str:
    """The selected ideas and answers read beside the owner's chat message."""
    if card.answer is not None and FIRST_ANSWER in card.answer:
        card = PlanCard(
            pk=card.pk, session_id=card.session_id, card=card.card, answer=owner_answer(card)
        )
    kept = chosen(card)
    assert card.answer is not None
    own = card.answer.get("idea") if isinstance(card.answer["plan"], list) else None
    words = f" Beside the ticks they wrote in the own-idea box: “{own}”." if own else ""
    if option := card.answer.get(NO_PHOTO):
        return (
            f"[The shop owner chose {option}, but none of the product's photos shows it. "
            f"They were told.{words}{_typed_note(card)} {_NO_PHOTO_NEXT}]"
        )
    if own:
        plan = next(q for q in card.card["questions"] if q["key"] == "plan")
        ticked = "; ".join(
            f"{index + 1} “{plan['choices'][index]['title']}”" for index in card.answer["plan"]
        )
        numbers = card.answer.get("ads")
        target = f" Their answer started ad {numbers[0]}." if numbers else ""
        return (
            f"[The shop owner ticked ideas {ticked} and wrote in the own-idea box: “{own}”."
            f"{_others(card)}{_typed_note(card)} Their words may choose or change the "
            "ticked ideas, answer the card's questions, or be a new idea. Nothing is chosen "
            f"yet: take what they asked with take_owners_idea.{target}]"
        )
    also = _others(card) + _typed_note(card)
    numbers = card.answer.get("ads")
    guidance = f"\n\n{saved}" if (saved := card.answer.get(_PLAN_GUIDANCE)) else ""
    if isinstance(indices := card.answer["plan"], list) and len(indices) > 1:
        ads = "\n".join(
            f"Ad {number}: {_detail(card, chosen(card, idea_index=index)['idea'])}"
            for number, index in zip(numbers, indices, strict=True)
        )
        return f"[The shop owner gave their go for these ads.{also}\n{ads}]{guidance}"
    target = f" for ad {numbers[0]}" if numbers else ""
    if (idea := kept["idea"]) is None:
        return (
            f"[The shop owner gave their go{target} with their own words: "
            f"“{kept['owner_idea']}”.{also} Their words may be a new idea of their own, or "
            "choose ideas from the card, change some of them, or answer its questions. "
            "take_owners_idea takes any of these from this answer.]"
        )
    if target:
        return (
            f"[The shop owner gave their go{target}: {_detail(card, idea)}{also} "
            f"Plan the ad from this idea.]{guidance}"
        )
    return (
        f"[The shop owner gave their go for {_detail(card, idea)}{also} "
        f"Plan the ad from this idea.]{guidance}"
    )


def _others(card: PlanCard) -> str:
    assert card.answer is not None
    others = [
        _said(question, card.answer)
        for question in card.card["questions"]
        if question["key"] != "plan"
        and question["key"] in card.answer
        and question["key"] not in (card.answer.get(TYPED) or {})
    ]
    return f" Their other answers: {' '.join(others)}" if others else ""


class TypedAnswer(BaseModel):
    question: int | Literal["length"] = Field(
        description="The question's number as you wrote it in the card's questions, from 1, "
        'or "length" for the length question the card adds itself.'
    )
    choice: int = Field(description="The number of the owner's choice for that question, from 1.")


class _ChangeNotKept(Exception):
    """A changed idea can't be kept: told after the take's transaction, so the notice stays."""


class _MoreThanLeft(Exception):
    """The owner chose more ideas than the account can start here: none is started."""

    def __init__(self, chosen: int, left: int) -> None:
        super().__init__(f"{chosen} ideas chosen, {left} left")
        self.chosen = chosen
        self.left = left


class TakeOwnersIdea(AdTool):
    """Start ads from what the owner approved in their words, typed in the chat, in the card's
    own-idea box, or before the card. Their words may choose ideas from the card, change some
    of them, answer its questions, or be a new idea of their own; this takes any of these from
    the latest Ideas card, open or answered, or their own idea with no card. On an open card a
    plain go uses its pick. Answers the owner gave on the card stand. Each call starts one ad
    per chosen idea, and the ad an answer in their own words started is used first. Let the
    card pick its draft if the owner hasn't named one."""

    name = "take_owners_idea"

    idea: Idea | None = Field(
        description="Their own new idea worked into ad direction, else null. Words that only "
        "choose or change the card's ideas are not a new idea."
    )
    idea_number: int | None = Field(
        description="Their chosen idea number, from 1, or null for the pick."
    )
    idea_numbers: list[int] | None = Field(
        default=None,
        description="When the owner chose several ideas, or chose ideas and changed some, "
        "their numbers from 1, one ad each. Leave idea and idea_number null. Otherwise leave "
        "this null.",
    )
    changed_ideas: list[ChangedIdea] = Field(
        default_factory=list,
        description="Ideas from idea_numbers that the owner's words change, each rewritten "
        "whole the way you write the card's ideas and naming the idea it replaces. What their "
        "words touch changes; the rest stays as the card shows it. That ad is made from the "
        "changed idea and the others as the card shows them. Leave empty when nothing changes.",
    )
    option_named: str = Field(
        description="Exact product option the owner named, or empty to keep the card's answer."
    )
    question_answers: list[TypedAnswer] = Field(
        default_factory=list,
        description="Answers the owner's words give to the questions you wrote on the card, "
        "numbered as you wrote them. Leave out any question whose pick should stand. One answer "
        "per question. Answers already submitted on the card stand. When an answer chooses a "
        "product option, option_named, if given, names the same option.",
    )

    def run(self, call: ToolCall) -> str:
        tool, fixed = self._with_changes_fixed()
        try:
            return tool._take(call, fixed)
        except _ChangeNotKept as problem:
            notices.record(
                call.session,
                notices.PLAN_CARD_INVALID,
                f"The Producer's changed idea couldn't be kept: {problem}",
                Message.Level.PROBLEM,
            )
            raise Refused(f"the changed {problem} Fix it and call it again.") from problem

    def _with_changes_fixed(self) -> tuple[Self, list[str]]:
        """The call with harmless slips in its changed ideas fixed, and what was fixed: a
        changed idea is one of the chosen ideas, and only its last change is kept."""
        if not self.changed_ideas or self.idea is not None:
            return self, []
        fixed: list[str] = []
        changes: dict[int, ChangedIdea] = {}
        for change in self.changed_ideas:
            if change.replaces in changes:
                fixed.append(
                    f"idea {change.replaces} was changed twice, so the last change is kept"
                )
            changes[change.replaces] = change
        numbers = list(self.idea_numbers or [])
        if self.idea_numbers is None and self.idea_number is not None:
            numbers = [self.idea_number]
            fixed.append(f"idea {self.idea_number} was given as idea_number with its change")
        for number in changes:
            if number not in numbers:
                numbers.append(number)
                fixed.append(f"changed idea {number} was not in idea_numbers, so it was added")
        update = {
            "changed_ideas": list(changes.values()),
            "idea_numbers": numbers,
            "idea_number": None,
        }
        return self.model_copy(update=update), fixed

    def _take(self, call: ToolCall, fixed: list[str]) -> str:
        try:
            return self._take_counted(call, fixed)
        except ad_limit.LimitReached:
            # Nothing was started: the take's transaction rolled back.
            result = free_ads.stopped(call.session)
        except _MoreThanLeft as asked:
            result = free_ads.which_to_make(call.session, asked.chosen, asked.left)
        ToolCall.objects.filter(pk=call.pk).update(result=result)
        return result

    def _take_counted(self, call: ToolCall, fixed: list[str]) -> str:
        """The take, with each ad it starts counted under the free ad limit; raises
        ad_limit.LimitReached when it can start none."""
        started_at = timezone.now()
        with transaction.atomic():
            session = Session.objects.select_for_update().get(pk=call.session_id)
            call = ToolCall.objects.select_for_update().get(pk=call.pk)
            if call.result:
                return call.result
            if _answer_arrived(session, call):
                raise Refused(
                    "the owner already answered while you were working. Read their reply."
                )
            card = open_card(session) or _latest_answered_card(session)
            # The owner's own answer to a card answered before this take: it stands, and the
            # message that carried it keeps reading the same (ADR 0026).
            first = None
            reused = None
            if card is not None and card.answered_at is not None:
                first = dict(owner_answer(card) or {})
                reused = _ad_of_own_words(session, first)
            idea_numbers: list[int] = []
            repeats: list[int] = []
            for number in self.idea_numbers or []:
                if number not in idea_numbers:
                    idea_numbers.append(number)
                elif number not in repeats:
                    repeats.append(number)
            if self.idea_numbers is not None:
                if card is None or "buy" not in card.card:
                    raise Refused("there is no Ideas card to choose ideas from.")
                if self.idea is not None or self.idea_number is not None:
                    raise Refused("give the list of chosen ideas on its own.")
            elif self.changed_ideas:
                raise Refused("give either their own new idea or changes to the card's ideas.")
            changed = list(fixed)
            photo_facts: list[str] = []
            job: Job | None
            if reused is not None:
                if self.ad is not None and self.ad != reused.number:
                    changed.append(
                        f"the owner's card answer started ad {reused.number}, so it is used, "
                        f"not ad {self.ad}"
                    )
                job = _keep_job(call, reused)
            elif card is not None and "buy" in card.card:
                job, draft_note = _typed_draft(session, call, self.ad)
                if draft_note:
                    changed.append(draft_note)
            else:
                job = _the_ad(call, self.ad)
            if job is None or not page_read(job):
                raise Refused("there is no product page to make an ad from yet.")
            selected = job.chosen_plan or {}
            if card is None and self.idea is None:
                raise Refused("there is no Ideas card or idea of the owner's to take.")
            named = (
                self.option_named
                if card is not None or not product_options.owner_choice(job)
                else ""
            )
            option = _option(job, named, in_words=True)
            if named.strip() and not option:
                raise Refused(f"{named!r} is not one of the page's product options.")
            # The free ad limit (spec #1535): more chosen ideas than the owner has ads left
            # start none, and the Producer asks which (ticket #1988). The ad this take gives its
            # first idea to may already be counted, or picked before the limit was turned on.
            limit = ad_limit.locked_state(session)
            if limit is not None:
                allowed = limit.left + (
                    1 if job.counted_at is not None or job.picked_at is not None else 0
                )
                if allowed <= 0:
                    raise ad_limit.LimitReached(limit, limit.sentence())
                if len(idea_numbers) > allowed:
                    raise _MoreThanLeft(len(idea_numbers), allowed)
            ads = [job]
            # Read before the take saves its own answer over the card's.
            made_before = made_ideas(card) if card is not None else []
            if card is not None:
                # The owner's latest words the Producer read, before or after the card.
                last = session.messages.filter(
                    role=Message.Role.USER, pasted_page=False, seq__lte=call.read_up_to or 0
                ).last()
                said = last.text if last is not None else ""
                # Whether the take reads the owner's card answer itself, whose taps then stand.
                # Words typed after it win over those taps.
                reads_answer = (
                    first is not None and last is not None and last.answers_plan_card_id == card.pk
                )
                if reads_answer:
                    # Their words, without the card's lines for the answers they tapped.
                    said = (first or {}).get("idea") or ""
                words = said if self.idea is not None else ""
                length = next((q for q in card.card["questions"] if q["key"] == LENGTH), None)
                seconds = (
                    owner_ad_duration(said, answering_card=True)
                    if (length is not None or LENGTH_TARGET in card.card)
                    and not (reads_answer and (first or {}).get(LENGTH) is not None)
                    else None
                )
                choices, has_option_answer, answered_option = self._choices(
                    card, length=length, seconds=seconds
                )
                # Two different options in one call: either would make the ad of a product
                # option the owner may not have chosen, so neither is saved.
                if named.strip() and answered_option is not None:
                    if _option(job, answered_option, in_words=True) != option:
                        raise Refused(
                            f"option_named is {named!r} but your answer to the option question "
                            f"chooses {answered_option!r}. Nothing was saved. Give the option "
                            "the owner chose once, the same in both, or in one of them only."
                        )
                # The option this call sets from the owner's words, not from a tap on the card.
                words_option = option or (
                    _option(job, answered_option, in_words=True) if answered_option else ""
                )
                kept: dict[str, Any] = {}
                if titles := (card.answer or {}).get(AD_TITLES):
                    kept[AD_TITLES] = titles
                if first is not None:
                    choices, tapped_option = _with_tapped_answers(
                        card, first, choices, changed, stand=reads_answer
                    )
                    has_option_answer |= tapped_option
                    if tapped_option and reads_answer:
                        words_option = ""
                    kept[FIRST_ANSWER] = first
                if self.changed_ideas:
                    kept[CHANGED_IDEAS], photo_facts = self._changed_ideas(card, changed, job=job)
                if seconds is not None and length is not None and seconds in length["seconds"]:
                    seconds = None
                if has_option_answer:
                    option = ""
                try:
                    ads, missing = _finish(
                        session,
                        card,
                        job,
                        choices,
                        words,
                        direction=self.idea,
                        option=option,
                        seconds=seconds,
                        ideas=([number - 1 for number in idea_numbers] if idea_numbers else None),
                        kept=kept,
                        count=True,
                    )
                except NotAChoice as wrong:
                    raise Refused(str(wrong)) from wrong
                if reads_answer:
                    _picked_at(ads, card.answered_at, since=started_at)
                _option_in_words(ads, words_option)
            else:
                missing = _keep_choice(
                    session,
                    job,
                    _with_direction(selected, self.idea, option),
                    owner_selected=True if option else None,
                    count=True,
                )
                _option_in_words([job], option)
            if missing:
                receipt = _tell_no_photo(job, missing)
                if receipt is not None and card is not None:
                    receipt.answers_plan_card = card
                    receipt.save(update_fields=["answers_plan_card"])
                result = (
                    f"No product photo shows {missing}. The shop owner was told. {_NO_PHOTO_NEXT}"
                )
            else:
                # Only needed when the owner's own answer can't name the ads on its own.
                if card is not None and any(
                    key in (card.answer or {}) for key in (FIRST_ANSWER, CHANGED_IDEAS, AD_TITLES)
                ):
                    assert card.answer is not None
                    card.answer[AD_TITLES] = {
                        **card.answer.get(AD_TITLES, {}),
                        **{
                            str(ad.number): ad.chosen_plan["idea"]["title"]
                            for ad in ads
                            if ad.chosen_plan and ad.chosen_plan.get("idea")
                        },
                    }
                    card.save(update_fields=["answer"])
                if card is not None and "buy" in card.card:
                    started = _plan_indexes((card.answer or {}).get("plan"))
                    _keep_made(session, card, [*made_before, *started])
                result = _taken(
                    session,
                    card,
                    ads,
                    acknowledge=card is not None
                    or LENGTH_TARGET in selected
                    and selected.get("idea") is None,
                )
                if photo_facts:
                    result = "\n".join([*photo_facts, result])
            changed.extend(
                f"idea {number} was named twice, so it is made once" for number in repeats
            )
            if changed:
                result = f"Code changed: {'; '.join(changed)}.\n{result}"
                notices.record(
                    session, notices.PLAN_CARD_ADJUSTED, result.splitlines()[0], Message.Level.INFO
                )
            call.result = result
            call.save(update_fields=["result"])
        return result

    def _changed_ideas(
        self, card: PlanCard, notes: list[str], *, job: Job
    ) -> tuple[dict[str, dict[str, Any]], list[str]]:
        """The saved rewrites, by their card indexes, and facts about their chosen pictures.
        `_with_changes_fixed` already made each one a chosen idea, changed once."""
        if not card.card.get(WHOLE_AD):
            raise Refused("this card's ideas can't be changed here. Show a new card instead.")
        given = card.card.get(LENGTH_TARGET)
        kept: dict[str, dict[str, Any]] = {}
        checked: list[tuple[int, OneAgentIdea]] = []
        for change in self.changed_ideas:
            idea = _tidied_one_agent_idea(
                _tidied_base_idea(change.replaces, change, notes), change.replaces, notes
            )
            if problem := _ideas_problem([(change.replaces, idea)], given):
                raise _ChangeNotKept(problem)
            checked.append((change.replaces, idea))
            index = change.replaces - 1
            kept[str(index)] = try_on.mark(_saved_idea(idea, given), job.session)
            replaced = card.card["questions"][0]["choices"][index]
            if try_on.holds_older_clothes_ad([replaced]):
                # No new card is shown, so the idea keeps the words its chat was given.
                kept[str(index)].pop(LONGER_SHOTS, None)
        return kept, _not_real_lines(job, checked)

    def _choices(
        self, card: PlanCard, *, length: dict[str, Any] | None, seconds: int | None
    ) -> tuple[dict[str, int] | None, bool, str | None]:
        """The answers by the card's question keys, whether one answers an option question,
        and the option it chooses. The Producer numbers the questions as it wrote them; the
        card keeps that number in each question's key, beside the length question code adds."""
        by_key = {
            question["key"]: question
            for question in card.card["questions"]
            if question["key"] != "plan"
        }
        choices: dict[str, int] = {}
        has_option = False
        answered_option: str | None = None
        for answer in self.question_answers:
            key = LENGTH if answer.question == LENGTH else f"question_{answer.question}"
            question = by_key.get(key)
            if question is None:
                numbers = sorted(
                    int(each.removeprefix("question_"))
                    for each in by_key
                    if each.removeprefix("question_").isdigit()
                )
                asked = ", ".join(map(str, numbers)) or "none"
                length_too = ', and "length" for its length' if LENGTH in by_key else ""
                raise Refused(
                    f"the card has no question {answer.question}: your questions on it are "
                    f"{asked}{length_too}."
                )
            if key in choices:
                raise Refused(f"question {answer.question} was answered twice.")
            if not 1 <= answer.choice <= len(question["choices"]):
                raise Refused(
                    f"question {answer.question} has choices 1 to {len(question['choices'])}."
                )
            choices[key] = answer.choice - 1
            if "product_options" in question:
                has_option = True
                answered_option = question["product_options"][answer.choice - 1]
        if length is not None and seconds is not None:
            if seconds in length["seconds"]:
                choices[LENGTH] = length["seconds"].index(seconds)
            else:
                choices.pop(LENGTH, None)
        if self.idea is not None or self.idea_numbers:
            return choices, has_option, answered_option
        if self.idea_number is not None:
            choices["plan"] = self.idea_number - 1
        elif choices:
            choices["plan"] = next(q["pick"] for q in card.card["questions"] if q["key"] == "plan")
        return choices or None, has_option, answered_option


def _option_in_words(ads: list[Job], option: str) -> None:
    """Mark each ad whose saved option is `option`, the one a take read from the owner's
    words, so it is never told later as a tap on the card."""
    if not option:
        return
    for ad in ads:
        ad.refresh_from_db(fields=["chosen_plan"])
        plan = ad.chosen_plan or {}
        if plan.get("product_option") == option and not plan.get(product_options.OPTION_IN_WORDS):
            ad.chosen_plan = {**plan, product_options.OPTION_IN_WORDS: True}
            ad.save(update_fields=["chosen_plan"])


def _keep_made(session: Session, card: PlanCard, made: list[int]) -> None:
    """Keep which of the card's ideas have an ad, and tell the page the card changed. The
    caller holds the session lock."""
    kept = sorted(set(made))
    if card.card.get(MADE_IDEAS) == kept:
        return
    card.card[MADE_IDEAS] = kept
    card.save(update_fields=["card"])
    session.messages.filter(plan_card=card).update(change=messages.next_change(session))


def _latest_answered_card(session: Session) -> PlanCard | None:
    """The chat's latest Ideas card when it was answered: the Producer can still start ads
    from its ideas."""
    card = session.plan_cards.last()
    if card is None or "buy" not in card.card or card.answered_at is None or card.replaced_at:
        return None
    return card


def _ad_of_own_words(session: Session, first: dict[str, Any]) -> Job | None:
    """The ad an answer given only in the owner's own words started, while no take has given
    it a direction yet: the first ad a take from that card uses, so no ad is started twice."""
    plan = first.get("plan", 0)
    if not (plan is None or isinstance(plan, list)) or not isinstance(first.get("idea"), str):
        return None
    if NO_PHOTO in first:
        return None
    numbers = first.get("ads")
    ads = session.jobs.order_by("number")
    job = ads.filter(number=numbers[0]).first() if numbers else ads.first()
    if job is None or not _draft_ads(session, any_direction=True).filter(pk=job.pk).exists():
        return None
    selected = job.chosen_plan or {}
    # Once a take gave the ad a direction, it is that take's ad, and a later take starts its own.
    if selected.get("idea") is not None:
        return None
    return job if _owner_idea(selected) == first["idea"] else None


def _with_tapped_answers(
    card: PlanCard,
    first: dict[str, Any],
    choices: dict[str, int] | None,
    changed: list[str],
    *,
    stand: bool,
) -> tuple[dict[str, int], bool]:
    """The owner's card answers for the questions the Producer's answers leave. With `stand`
    (the words came with those answers), the answers the owner changed on the card also stand
    over the Producer's; the card sends its pick for every question left as it was, so the
    Producer's answer wins over a sent pick. Whether an option question was given."""
    merged = dict(choices or {})
    has_option = False
    others = [question for question in card.card["questions"] if question["key"] != "plan"]
    for question in others:
        key = question["key"]
        # The Producer's own number for the question, kept in its key.
        number = key.removeprefix("question_")
        if first.get(key) is None or (
            key in merged and (not stand or first[key] == question.get("pick"))
        ):
            continue
        if key in merged and merged[key] != first[key]:
            changed.append(f"question {number} was already answered on the card, so that stands")
        merged[key] = first[key]
        has_option |= _asks_option(question)
    return merged, has_option


def _taken(
    session: Session,
    card: PlanCard | None,
    ads: list[Job],
    *,
    acknowledge: bool,
) -> str:
    """Acknowledge the ad lengths and give the Producer the saved direction for each ad."""
    numbered = len(ads) > 1 or session.jobs.exclude(pk=ads[0].pk).exists()
    lines = []
    selected_ideas = []
    for ad in ads:
        saved = ad.chosen_plan or {}
        idea = saved["idea"]
        selected_ideas.append(idea)
        option = saved.get("product_option")
        which = f" for {option}" if option and option != "all" else ""
        if acknowledge:
            _acknowledge(session, card, ad)
        target = f"ad {ad.number}" if numbered else "the ad"
        prefix = f"Ad {ad.number}: " if len(ads) > 1 else ""
        line = f"{prefix}I kept {_detail(card, idea)}{which}. Plan {target} from it now."
        if answers := saved.get("answers"):
            line += " " + " ".join(answers)
        lines.append(line)
    return "\n".join(lines) + "\n\n" + _plan_guidance(ads[0], selected_ideas)


def _owner_idea(selection: dict[str, Any]) -> str:
    words = selection.get("owner_idea", selection.get("idea"))
    return words if isinstance(words, str) else ""
