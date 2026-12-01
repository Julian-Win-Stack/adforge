"""Which model does each job, and what each model costs. Change a model here, nowhere else."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings

# The producer's model: the producer's turns, and its look (spec #247 point 2, Julian 03:15:
# the look is the producer's own model).
PRODUCER_MODEL = "gpt-6.2-sol"
SCENE_PICTURE_VISION_MODEL = "gpt-6.2-sol"

MODEL_FOR_PURPOSE: dict[str, str] = {
    "eval_judge_P1": "gpt-6.2-sol",
    "eval_judge_P4": "gpt-6.2-sol",
    "eval_judge_A11": "gpt-6.2-sol",
    "eval_judge_C5": "gpt-6.2-sol",
    "eval_judge_C6": "gpt-6.2-sol",
    "eval_judge_C7": "gpt-6.2-sol",
    "eval_judge_C8": "gpt-6.2-sol",
    "eval_judge_C9": "gpt-6.2-sol",
    "eval_judge_C10": "gpt-6.2-sol",
    "eval_judge_C13": "gpt-6.2-sol",
    "eval_judge_C14": "gpt-6.2-sol",
    "eval_judge_N1": "gpt-6.2-sol",
    "check_scene_picture": SCENE_PICTURE_VISION_MODEL,
    "describe_product_logo": SCENE_PICTURE_VISION_MODEL,
    "produce": PRODUCER_MODEL,
    # The producer's look (agents/look.py): a sub-call shown pictures, frames and the sent
    # list that answers in words. A purpose of its own, so the producer's last turn is never
    # a look.
    "look": PRODUCER_MODEL,
    "file_regression_complaint": "gpt-6-luna",
    "check_page": "gpt-5-mini",
    # The copy test (docs/scraping-test/copy-test/results.md) kept 87% of the product's facts
    # and let no other product's sentence through at 0.2 cents a page.
    "copy_page_text": "gpt-6-luna",
    # The picker reads a marked screenshot of the page: 92% of its photos were the right
    # product's (docs/scraping-test/ref-photo-test/results.md).
    "pick_photos": "gpt-6.2-sol",
    # A photo the picker never saw gets its Face note from the same model, as the picker
    # gives it for the photos it picks.
    "note_face": "gpt-6.2-sol",
    # A photo the picker never saw gets the picker's fixed fields from the same model, as the
    # picker gives them for the photos it picks (spec #210 point 1).
    "label_photo": "gpt-6.2-sol",
    # The side picker (#524) sees the same photos as the labelling call, so the same model.
    "pick_side_photos": "gpt-6.2-sol",
    "plan_ad": "gpt-6.2-sol",
    # The watcher: watches a page video whole, sound and all (spec #210 point 3), as Gemini
    # Flash did in the watcher test (runs/watcher-test/results.md, Oct 27 2026).
    "watch_video": "gemini-3.8-flash",
    # The watcher's one-word probe of a part of a video its safety filter refused (spec #210
    # point 3): the watcher's own model, so its filter is the one probed.
    "probe_video": "gemini-3.8-flash",
    "fact_check": "gpt-5.6-terra",
    # Whether a scene agent's new action still matches the ad's other scenes (Julian, Nov 8
    # 2026): text only, on the planner's model.
    "check_scene_cohesion": "gpt-6.2-sol",
    "rewrite_line": "gpt-6.2-sol",
    "shorten_script": "gpt-6.2-sol",
    "shorten_line": "gpt-6.2-sol",
    "lengthen_line": "gpt-6.2-sol",
    "draw_person": "gpt-image-2.5-sunburst",
    # A B-roll scene's video prompt written again from a note, by the same model that wrote it.
    # A B-roll clip's first-send prompt (#210 point 16): written by the model that writes
    # B-roll video prompts today.
    "make_starting_picture": "gpt-image-2.5-sunburst",
    # A clean picture of only the thing a shop owner's photo is taken for (Reference photo,
    # CONTEXT.md), drawn as starting pictures are.
    "make_reference_photo_picture": "gpt-image-2.5-sunburst",
    # The product-only version of a library photo that shows the product with other things
    # (spec #210 point 6): drawn as the clean picture of a shop owner's thing is.
    "make_product_only": "gpt-image-2.5-sunburst",
    # The cut-out check (spec #210 point 6): the product-only version, or the clean picture of
    # a shop owner's thing, beside the photo it was cut from. The picture judges' model.
    "check_cut_out": "gpt-6.2-sol",
    # Before a product-only version is cut out (#273 point 6): which part of the product the
    # photo hides, and which library pictures show it.
    "pick_cut_out_helpers": "gpt-6.2-sol",
    # A picture the producer makes from its own prompt and library items (spec #247 point 5),
    # drawn as cut-outs are, and its check, asked once as the cut-out check is.
    "make_picture": "gpt-image-2.5-sunburst",
    "check_made_picture": "gpt-6.2-sol",
    # An owner part's own picture (spec #210 point 20): drawn from its sentence beside a
    # product photo, or changed from the shop owner's photo of it, as cut-outs are drawn; and
    # its check against the sentence, on the picture judges' model.
    "make_part_picture": "gpt-image-2.5-sunburst",
    "check_part_picture": "gpt-6.2-sol",
    # The ad's before-picture: planned from every B-roll scene, then drawn.
    "plan_before_picture": "gpt-6.2-sol",
    "make_before_picture": "gpt-image-2.5-sunburst",
    # The presenter in the ad's room, drawn in one go from the portrait and words (spec #401),
    # then the room alone, taken out of it once per ad (from the before-picture when the ad
    # has no presenter).
    "make_room_alone": "gpt-image-2.5-sunburst",
    # A library picture recoloured to a colour reference's colour (spec #210 point 8), on
    # the picture model that cleans the shop owner's photos, and its check, on the picture
    # judges' model.
    "recolour_picture": "gpt-image-2.5-sunburst",
    # A library photo's stranger's face redrawn as the presenter's (#275), on the picture model
    # that paints, and its face-only check, on the picture judges' model.
    "swap_face": "gpt-image-2.5-sunburst",
    "check_face_swap": "gpt-6.2-sol",
    "make_person_in_room": "gpt-image-2.5-sunburst",
    # The fixing agent's place_edit (#237), for one scene: a small edit of its room or
    # person-in-room picture, or a new place drawn fresh: a room alone from words, or the
    # presenter in it drawn in one go, then its room taken out of that picture.
    "edit_scene_place": "gpt-image-2.5-sunburst",
    "draw_scene_room": "gpt-image-2.5-sunburst",
    "make_scene_person_in_room": "gpt-image-2.5-sunburst",
    "make_scene_room": "gpt-image-2.5-sunburst",
    # Judges the starting picture beside its shop photo. With the photo, sol caught 7 of Julian's
    # 10 wrong pictures and failed none of 88 good ones; luna missed the bent neck, the bag clasp
    # and the logo (evals/picture-judge/wrong-pictures-and-photo-test.md; Julian 10 Oct 23:05).
    "check_starting_picture": "gpt-6.2-sol",
    # The fixing agent (agents/fixing_agent.py): owns one failed B-roll scene, films it again
    # and reads the judge's answer, until a try passes or it gives up. The picture judges'
    # model, as it is proven at seeing what our pictures show.
    "fix_scene": "gpt-6.2-sol",
    "scene_agent": "gpt-6.2-sol",
    "scene_picture_check": "gpt-6.2-sol",
    "draw_scene_picture": "gpt-image-2.5-sunburst",
    # A wide real product photo's background extended above and below it (#772).
    "extend_real_photo": "gpt-image-2.5-sunburst",
    # The B-roll clip judge's two checks (jobs/clip_judge.py). Tested on sol; the model check
    # of 2026-10-13 found luna matches it, at the edge, so stage 4 may move both to luna
    # (Claude Doc "Clip judge discussion", Results).
    "check_clip_motion": "gpt-6.2-sol",
    "check_clip_pass_through": "gpt-6.2-sol",
    # Judged against its sent list (#228): PRODUCT replaced SIDES, on the model the judge build
    # brief tested it on, and the first question asks whether the references show enough.
    "check_clip_product": "gpt-6.2-sol",
    "check_clip_references": "gpt-6.2-sol",
    "transcribe_line": "scribe_v2",
    "transcribe_product_video": "scribe_v2",
    # H3 renders are submitted, then collected; only submission is paid.
    "make_broll_clip": "creatify/boreal-h3",
    "make_end_picture": "gpt-image-2.5-sunburst",
    "collect_broll_clip": "creatify/boreal-h3",
    "make_music": "sonilo/v1.1/text-to-music",
}

# How long a model may take to answer, in seconds. A slow purpose has its own time, and once it
# has taken that long it isn't asked again (gateway.types.AnswerTookTooLong): the clip judge
# looks at up to 50 pictures and reasons over them (the harness waited up to 600), and the
# clip step waits on it.
ANSWER_SECONDS = 120
SLOW_ANSWER_SECONDS: dict[str, float] = {
    "eval_judge_P1": 600,
    "eval_judge_P4": 600,
    "eval_judge_A11": 600,
    "eval_judge_C5": 600,
    "eval_judge_C6": 600,
    "eval_judge_C7": 600,
    "eval_judge_C8": 600,
    "eval_judge_C9": 600,
    "eval_judge_C10": 600,
    "eval_judge_C13": 600,
    "eval_judge_C14": 600,
    "eval_judge_N1": 600,
    "check_clip_motion": 600,
    "check_clip_pass_through": 600,
    "check_clip_product": 600,
    "check_clip_references": 600,
    # A whole video, watched with thinking: the watcher test's calls took 31 to 55 s.
    "watch_video": 600,
    "probe_video": 600,
    # The producer's look is shown as many pictures as the clip judge (agents/look.py).
    "look": 600,
}

# How hard a Gemini model thinks before it answers, for a purpose that isn't to think as
# settings.GEMINI_THINKING_LEVEL says: the watcher's probe asks only whether the safety filter
# lets a part of a video through, in one word, and thinking is billed as output.
THINKING_LEVEL_FOR_PURPOSE: dict[str, str] = {
    "probe_video": "MINIMAL",
}


@dataclass(frozen=True)
class ContextWindow:
    """How many tokens a model takes in one call: input and output together (`context`), and
    of them at most `max_input` in."""

    context: int
    max_input: int


# The context window of each model an agent takes turns on, beside its prices: from the
# model's page (gpt-6.2-sol: developers.openai.com/api/docs/models/gpt-6.2-sol, 2026-11-25).
# The producer's conversation folds past a share of it (settings.FOLD_PAST_SHARE_OF_WINDOW).
CONTEXT_WINDOW: dict[str, ContextWindow] = {
    "gpt-6.2-sol": ContextWindow(context=1_050_000, max_input=922_000),
}


def max_input_tokens(model: str) -> int:
    """The most input tokens one call of `model` takes: its own window's, or our Azure
    deployment's limit when that is set and lower (settings.AZURE_OPENAI_MAX_INPUT_TOKENS)."""
    window = CONTEXT_WINDOW[model].max_input
    azure: int = settings.AZURE_OPENAI_MAX_INPUT_TOKENS
    return min(window, azure) if azure else window


# US dollars per million tokens: (input, output). From OpenAI's pricing page, and Gemini's
# from Google's (ai.google.dev/gemini-api/docs/pricing, 2026-10-29), whose output price
# includes thinking. Gemini 3.8 Flash's standard paid price holds through December 31, 2026,
# and doubles to $1.50 and $7.50 on January 1, 2027.
PRICE_PER_MILLION_TOKENS: dict[str, tuple[Decimal, Decimal]] = {
    "gpt-5-mini": (Decimal("0.25"), Decimal("2.00")),
    "gpt-6-luna": (Decimal("0.10"), Decimal("0.50")),
    "gpt-6.2-sol": (Decimal("2.00"), Decimal("10.00")),
    "gpt-6.1-sol": (Decimal("2.00"), Decimal("10.00")),
    "gpt-5.6-sol": (Decimal("4.00"), Decimal("20.00")),
    "gpt-5.6-terra": (Decimal("2.00"), Decimal("12.00")),
    "gemini-3.8-flash": (Decimal("0.75"), Decimal("3.75")),
}

# US dollars per million tokens for picture models: (text input, picture input, picture
# output). From OpenAI's pricing page. Pictures go in when one is made from others, such as
# a scene's starting picture from the portrait and a product photo.
PRICE_PER_MILLION_PICTURE_TOKENS: dict[str, tuple[Decimal, Decimal, Decimal]] = {
    "gpt-image-2.5-sunburst": (Decimal("5.00"), Decimal("8.00"), Decimal("30.00")),
}


# US dollars per hour of audio heard. From ElevenLabs' API pricing page (Scribe, not realtime).
PRICE_PER_HOUR_OF_AUDIO: dict[str, Decimal] = {
    "scribe_v2": Decimal("0.22"),
}

# US dollars per second of video made. Boreal-H3's from Creatify on 2026-10-03: 0.4 credits a
# second at the 768p the adapter asks for, at $99 for 500 credits (API Starter); up to 5
# example pictures are free; each second of reference video sent costs 0.4 credits too
# (spec #210, Further Notes), so it is billed at the same rate.
PRICE_PER_SECOND_OF_VIDEO: dict[str, Decimal] = {
    "creatify/boreal-h3": Decimal("0.0792"),
}


# US dollars per example picture a B-roll clip is sent past the free ones
# (gateway.types.FREE_EXAMPLE_PICTURES): Boreal-H3's 0.2 credits at $99 for 500 credits (spec
# #210, Further Notes).
PRICE_PER_EXAMPLE_PICTURE: dict[str, Decimal] = {
    "creatify/boreal-h3": Decimal("0.0396"),
}


# US dollars per second of music made. From fal's model page on 2026-09-17
# (docs/adr/0012-legacy/video-model-tests.md).
PRICE_PER_SECOND_OF_MUSIC: dict[str, Decimal] = {
    "sonilo/v1.1/text-to-music": Decimal("0.0025"),
}


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    input_price, output_price = PRICE_PER_MILLION_TOKENS[model]
    return (input_tokens * input_price + output_tokens * output_price) / 1_000_000


def picture_cost_usd(
    model: str, input_tokens: int, output_tokens: int, picture_input_tokens: int = 0
) -> Decimal:
    """What a picture cost. `picture_input_tokens` are the part of `input_tokens` that were
    pictures."""
    text_price, picture_in_price, output_price = PRICE_PER_MILLION_PICTURE_TOKENS[model]
    text_tokens = input_tokens - picture_input_tokens
    return (
        text_tokens * text_price
        + picture_input_tokens * picture_in_price
        + output_tokens * output_price
    ) / 1_000_000


def transcription_cost_usd(model: str, seconds: float) -> Decimal:
    """What transcribing `seconds` of audio costs, to the millionth of a dollar a bill is
    recorded to: an hour's price divided into seconds never ends."""
    cost = Decimal(str(seconds)) * PRICE_PER_HOUR_OF_AUDIO[model] / 3_600
    return cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def video_cost_usd(model: str, seconds: float) -> Decimal:
    return Decimal(str(seconds)) * PRICE_PER_SECOND_OF_VIDEO[model]


def example_pictures_cost_usd(model: str, pictures: int, free: int) -> Decimal:
    """What sending `pictures` example pictures costs past the first `free`."""
    return max(pictures - free, 0) * PRICE_PER_EXAMPLE_PICTURE[model]


def music_cost_usd(model: str, seconds: int) -> Decimal:
    return seconds * PRICE_PER_SECOND_OF_MUSIC[model]


# The picture model draws at any size whose sides are multiples of this, no longer than
# three times the other (OpenAI's image edit docs, gpt-image-2.5).
EDIT_SIDE_STEP = 16
EDIT_MOST_RATIO = 3
# A picture drawn at a photo's shape has about as many pixels as one drawn at the edit's own
# size, 1152 by 2048, and no side longer: sizes past it are the model's experimental ones.
EDIT_PIXELS = 1152 * 2048
EDIT_LONGEST_SIDE = 2048


def edit_size(width: int, height: int) -> str:
    """The size, "<width>x<height>", the picture model is asked to draw a picture of a
    `width` by `height` photo at, to keep its shape (#273 point 1): the photo's shape, held
    within EDIT_MOST_RATIO, at about EDIT_PIXELS, its longest side at most
    EDIT_LONGEST_SIDE, each side the nearest multiple of EDIT_SIDE_STEP."""
    ratio = min(max(width / height, 1 / EDIT_MOST_RATIO), EDIT_MOST_RATIO)
    wide, high = (EDIT_PIXELS * ratio) ** 0.5, (EDIT_PIXELS / ratio) ** 0.5
    shrink = min(1.0, EDIT_LONGEST_SIDE / max(wide, high))

    def side(length: float) -> int:
        steps: int = round(length * shrink / EDIT_SIDE_STEP)
        return steps * EDIT_SIDE_STEP

    return f"{side(wide)}x{side(high)}"
