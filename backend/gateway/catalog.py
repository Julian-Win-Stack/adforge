"""Which model does each job, and what each model costs. Change a model here, nowhere else."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings

from .types import AZURE_TEXT, BEDROCK_TEXT

DRAW_SIZE = "720x1280"

PRODUCER_MODEL = "claude-opus-5-5"
PRODUCER_MODELS = (PRODUCER_MODEL, "gpt-6.3-astra")
CLAUDE_MAX_OUTPUT_TOKENS = 64_000
# What Amazon Bedrock calls each GPT model we may ask it for. The global profile costs
# OpenAI's own price; the regional ones cost 10% more. gpt-6.2-sol isn't here: its terms
# aren't accepted on our AWS account, and a first call could accept them.
BEDROCK_GPT_MODELS = {"gpt-6.3-astra": "global.openai.gpt-6.3-astra"}
SCENE_PICTURE_VISION_MODEL = "gpt-6.2-sol"
CLIP_JUDGE_MODEL = "gpt-6.2-sol"
PHOTO_LABEL_MODEL = "gpt-6.2-sol"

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
    "pose_fit": SCENE_PICTURE_VISION_MODEL,
    "shot_side_check": SCENE_PICTURE_VISION_MODEL,
    "shot_side_after_draw": SCENE_PICTURE_VISION_MODEL,
    "look_at_product_colour": "gpt-6.2-sol",
    "mark_product_edges": "gpt-6.2-sol",
    "describe_product_logo": SCENE_PICTURE_VISION_MODEL,
    "produce": PRODUCER_MODEL,
    "summarize_producer": PRODUCER_MODEL,
    "file_regression_complaint": "gpt-6-luna",
    "check_page": "gpt-5-mini",
    "write_product_card": "gpt-5-mini",
    # Keep the same model as the earlier page copy step (#954).
    "filter_page_text": "gpt-6-luna",
    "write_first_reply": "gpt-6-luna",
    # The picker reads a marked screenshot of the page: 92% of its photos were the right
    # product's (docs/scraping-test/ref-photo-test/results.md).
    "pick_photos": "gpt-6.2-sol",
    # A photo the picker never saw gets its Face note from the same model, as the picker
    # gives it for the photos it picks.
    "note_face": "gpt-6.2-sol",
    # A photo the picker never saw gets the picker's fixed fields from the same model, as the
    # picker gives them for the photos it picks (spec #210 point 1).
    "label_photo": PHOTO_LABEL_MODEL,
    "screen_customer_photo": PHOTO_LABEL_MODEL,
    "label_photo_person": "gpt-6.2-sol",
    "cut_graphic": "gpt-6.2-sol",
    # The look line (jobs.product_look): the measuring photo and its box, then the writer, on
    # the labelling call's vision model.
    "pick_measuring_photo": "gpt-6.2-sol",
    "write_product_look": "gpt-6.2-sol",
    "read_listing_size": "gpt-6.2-sol",
    "guess_product_size": "gpt-6.2-sol",
    # The drawn product found in a picture (jobs.product_look.BOX_PURPOSE).
    "find_drawn_product": "gpt-6.2-sol",
    "count_shot_source_product": "gpt-6.2-sol",
    "look_for_bigger_shot_photo": "gpt-6.2-sol",
    # Whether a library picture may be shown on screen as it is (jobs.on_screen_check): the
    # labelling call's model, which sees the same pictures.
    "check_on_screen": "gpt-6.2-sol",
    "find_customer_head": "gpt-6.2-sol",
    # The side picker (#524) sees the same photos as the labelling call, so the same model.
    "pick_side_photos": "gpt-6.2-sol",
    # The watcher and its one-word safety probes see time-labelled sheets on the clip judge's
    # route (#820).
    "watch_video": CLIP_JUDGE_MODEL,
    "find_frame_words": CLIP_JUDGE_MODEL,
    "find_photo_words": CLIP_JUDGE_MODEL,
    "check_erased_frame_words": CLIP_JUDGE_MODEL,
    "check_erased_photo_words": CLIP_JUDGE_MODEL,
    "label_reference_ad": CLIP_JUDGE_MODEL,
    "probe_video": CLIP_JUDGE_MODEL,
    "fact_check": "gpt-5.6-terra",
    # A shop's own page for one product, found by searching the web (ADR 0054).
    "find_product_page": "gpt-5.6-terra",
    # Which pile a shop's email goes in (outreach/sorting.py).
    "sort_shop_reply": "gpt-6-luna",
    # An email to a shop, written for Julian to send (outreach/draft_writing.py).
    "write_shop_email": "gpt-5.6-terra",
    # Whether a scene agent's new action still matches the ad's other scenes (Julian, Nov 8
    # 2026): text only, on the planner's model.
    "check_scene_cohesion": "gpt-6.2-sol",
    "shorten_line": "gpt-6.2-sol",
    "draw_person": "gpt-image-2.6-sunburst",
    # A B-roll scene's video prompt written again from a note, by the same model that wrote it.
    # A B-roll clip's first-send prompt (#210 point 16): written by the model that writes
    # B-roll video prompts today.
    "make_starting_picture": "gpt-image-2.6-sunburst",
    # A clean picture of only the thing a shop owner's photo is taken for (Reference photo,
    # CONTEXT.md), drawn as starting pictures are.
    "make_reference_photo_picture": "gpt-image-2.6-sunburst",
    # The product-only version of a library photo that shows the product with other things
    # (spec #210 point 6): drawn as the clean picture of a shop owner's thing is.
    "make_product_only": "gpt-image-2.6-sunburst",
    # The cut-out check (spec #210 point 6): the product-only version, or the clean picture of
    # a shop owner's thing, beside the photo it was cut from. The picture judges' model.
    "check_cut_out": "gpt-6.2-sol",
    # Before a product-only version is cut out (#273 point 6): which part of the product the
    # photo hides, and which library pictures show it.
    "pick_cut_out_helpers": "gpt-6.2-sol",
    # A picture the producer makes from its own prompt and library items (spec #247 point 5),
    # drawn as cut-outs are, and its check, asked once as the cut-out check is.
    "make_picture": "gpt-image-2.6-sunburst",
    "check_made_picture": "gpt-6.2-sol",
    # An owner part's own picture (spec #210 point 20): drawn from its sentence beside a
    # product photo, or changed from the shop owner's photo of it, as cut-outs are drawn; and
    # its check against the sentence, on the picture judges' model.
    "make_part_picture": "gpt-image-2.6-sunburst",
    "check_part_picture": "gpt-6.2-sol",
    # The ad's before-picture: planned from every B-roll scene, then drawn.
    "plan_before_picture": "gpt-6.2-sol",
    "make_before_picture": "gpt-image-2.6-sunburst",
    # The presenter in the ad's room, drawn in one go from the portrait and words (spec #401),
    # then the room alone, taken out of it once per ad (from the before-picture when the ad
    # has no presenter).
    "make_room_alone": "gpt-image-2.6-sunburst",
    # A library picture recoloured to a colour reference's colour (spec #210 point 8), on
    # the picture model that cleans the shop owner's photos, and its check, on the picture
    # judges' model.
    "recolour_picture": "gpt-image-2.6-sunburst",
    # A library photo's stranger's face redrawn as the presenter's (#275), on the picture model
    # that paints, and its face-only check, on the picture judges' model.
    "swap_face": "gpt-image-2.6-sunburst",
    "check_face_swap": "gpt-6.2-sol",
    "make_person_in_room": "gpt-image-2.6-sunburst",
    # The fixing agent's place_edit (#237), for one scene: a small edit of its room or
    # person-in-room picture, or a new place drawn fresh: a room alone from words, or the
    # presenter in it drawn in one go, then its room taken out of that picture.
    "edit_scene_place": "gpt-image-2.6-sunburst",
    "draw_scene_room": "gpt-image-2.6-sunburst",
    "make_scene_person_in_room": "gpt-image-2.6-sunburst",
    "make_scene_room": "gpt-image-2.6-sunburst",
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
    "draw_scene_picture": "gpt-image-2.6-sunburst",
    # A wide real product photo's background extended above and below it (#772).
    "extend_real_photo": "gpt-image-2.6-sunburst",
    "draw_around_real_photo": "gpt-image-2.6-sunburst",
    "polish_real_photo": "gpt-image-2.6-sunburst",
    "pick_same_side": "gpt-6.2-sol",
    "pick_part_photo": "gpt-6.2-sol",
    "erase_frame_words": "gpt-image-2.6-sunburst",
    # A plain shop photo's product kept where it is, a place and light drawn around it (#1507).
    "new_place_real_photo": "gpt-image-2.6-sunburst",
    # One product shot drawn alone at full size from the real photos, the product bare and
    # whole (agents.product_shots).
    "draw_product_shot": "gpt-image-2.6-sunburst",
    # What touches, holds or lies on the product added to its bare shot (agents.product_shots).
    "draw_product_shot_add": "gpt-image-2.6-sunburst",
    # A tiny product's main part in each real photo, once per product (jobs.product_guides).
    "find_product_in_photo": "gpt-6.2-sol",
    # The picture model's copy of the product boxed in a drawing, from the shop photo it was
    # pasted from (jobs.copy_finder).
    "find_copy_in_drawing": "gpt-6.2-sol",
    # The person who wears or holds the product measured in a picture (jobs.body_measure).
    "measure_person_in_picture": "gpt-6.2-sol",
    "measure_product_beside": "gpt-6.2-sol",
    # A drawn picture's product patch redrawn, enlarged, after a product flag (ADR 0032).
    "redraw_product_patch": "gpt-image-2.6-sunburst",
    "fix_part_whole": "gpt-image-2.6-sunburst",
    "fix_part_zoom": "gpt-image-2.6-sunburst",
    "fix_part_put_back": "gpt-image-2.6-sunburst",
    "zoom_small_product": "gpt-image-2.6-sunburst",
    "zoom_small_put_back": "gpt-image-2.6-sunburst",
    # The B-roll clip judge's two checks (jobs/clip_judge.py). Tested on sol; the model check
    # of 2026-10-13 found luna matches it, at the edge, so stage 4 may move both to luna
    # (Claude Doc "Clip judge discussion", Results).
    "check_clip_motion": CLIP_JUDGE_MODEL,
    "check_clip_pass_through": CLIP_JUDGE_MODEL,
    # Judged against its sent list (#228): PRODUCT replaced SIDES, on the model the judge build
    # brief tested it on, and the first question asks whether the references show enough.
    "check_clip_product": CLIP_JUDGE_MODEL,
    "check_clip_references": CLIP_JUDGE_MODEL,
    "transcribe_line": "scribe_v2",
    "transcribe_product_video": "scribe_v2",
    "transcribe_reference_ad": "scribe_v2",
    # H3 renders are submitted, then collected; only submission is paid.
    "make_broll_clip": "creatify/boreal-h3",
    "make_end_picture": "gpt-image-2.6-sunburst",
    "collect_broll_clip": "creatify/boreal-h3",
    "make_music": "fal-ai/lyria3/pro",
    # The real product pasted into a drawn picture, relit to the picture's light (#1640 part 6).
    "relight_pasted_product": "fal-ai/nano-banana-pro/edit",
    "swap_customer_face": "ideogram-ai/ideogram-character",
}

# Purposes whose model may search the web before it answers. It is offered no other tool.
WEB_SEARCH_PURPOSES = frozenset({"find_product_page"})

# How long a model may take to answer, in seconds. A slow purpose has its own time, and once it
# has taken that long it isn't asked again (gateway.types.AnswerTookTooLong): the clip judge
# looks at up to 50 pictures and reasons over them (the harness waited up to 600), and the
# clip step waits on it.
ANSWER_SECONDS = 120
SLOW_ANSWER_SECONDS: dict[str, float] = {
    "write_first_reply": 20,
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
    # Each watcher part can contain as many sheets as a clip check.
    "watch_video": 600,
    "label_reference_ad": 600,
    "probe_video": 600,
}


# Purposes asked again sooner than ANSWER_SECONDS when no answer has come, in seconds: an
# ordinary photo label answers in 3 to 12 s (340 calls), while a stalled one held the page read
# for the whole 120 s before its retry answered in 4. Only the first of several tries is cut
# short (adforge.retry.first_of_several_tries), so a service slow every time costs one try.
ASKED_AGAIN_AFTER_SECONDS: dict[str, float] = {
    "label_photo": 20,
}


@dataclass(frozen=True)
class ContextWindow:
    """How many tokens a model takes in one call: input and output together (`context`), and
    of them at most `max_input` in."""

    context: int
    max_input: int


# The context window of each model an agent takes turns on, beside its prices: from the
# model's page (gpt-6.2-sol: developers.openai.com/api/docs/models/gpt-6.2-sol, 2026-11-25).
# Astra: developers.openai.com/api/docs/models/gpt-6.3-astra, 2026-12-18.
CONTEXT_WINDOW: dict[str, ContextWindow] = {
    "gpt-6.3-astra": ContextWindow(context=1_050_000, max_input=922_000),
    "gpt-6.2-sol": ContextWindow(context=1_050_000, max_input=922_000),
    "claude-opus-5-5": ContextWindow(
        context=1_000_000, max_input=1_000_000 - CLAUDE_MAX_OUTPUT_TOKENS
    ),
}


def text_service(*, on_gpt_bedrock: bool, on_openai: bool) -> str:
    """The service that answers a GPT agent's turn or summary, as its calls and its sealed
    summaries name it. `on_openai` is the fallback's route."""
    if on_openai:
        return "openai"
    if on_gpt_bedrock:
        return BEDROCK_TEXT
    return AZURE_TEXT if settings.OPENAI_TEXT_ON_AZURE else "openai"


def max_input_tokens(model: str) -> int:
    """The most input tokens one call of `model` takes: its own window's, or our Azure
    deployment's limit when that is set and lower (settings.AZURE_OPENAI_MAX_INPUT_TOKENS)."""
    window = CONTEXT_WINDOW[model].max_input
    azure: int = settings.AZURE_OPENAI_MAX_INPUT_TOKENS
    return min(window, azure) if azure and model.startswith("gpt-") else window


# US dollars per million tokens: (input, output). From each provider's pricing page.
PRICE_PER_MILLION_TOKENS: dict[str, tuple[Decimal, Decimal]] = {
    "claude-opus-5-5": (Decimal("4.00"), Decimal("20.00")),
    "gpt-5-mini": (Decimal("0.25"), Decimal("2.00")),
    "gpt-6-luna": (Decimal("0.10"), Decimal("0.50")),
    "gpt-6.3-astra": (Decimal("8.00"), Decimal("40.00")),
    "gpt-6.2-sol": (Decimal("2.00"), Decimal("10.00")),
    "gpt-6.1-sol": (Decimal("2.00"), Decimal("10.00")),
    "gpt-5.6-sol": (Decimal("4.00"), Decimal("20.00")),
    "gpt-5.6-terra": (Decimal("2.00"), Decimal("12.00")),
}

# US dollars per million tokens: (cache read, cache write). Claude writes for five
# minutes and Astra for at least 30 minutes.
CACHE_PRICE_PER_MILLION_TOKENS: dict[str, tuple[Decimal, Decimal]] = {
    "claude-opus-5-5": (Decimal("0.20"), Decimal("5.00")),
    "gpt-6.3-astra": (Decimal("0.40"), Decimal("10.00")),
}


# US dollars per million tokens for picture models: (text input, picture input, picture
# output). From OpenAI's pricing page. Pictures go in when one is made from others, such as
# a scene's starting picture from the portrait and a product photo.
PRICE_PER_MILLION_PICTURE_TOKENS: dict[str, tuple[Decimal, Decimal, Decimal]] = {
    "gpt-image-2.6-sunburst": (Decimal("5.00"), Decimal("8.00"), Decimal("30.00")),
    "gpt-image-2.5-sunburst": (Decimal("5.00"), Decimal("8.00"), Decimal("30.00")),
}

# The picture model on our Azure copy, which draws a session's pictures once OpenAI refused
# one for money. Azure has no 2.6 deployment, so it stays on 2.5 whatever the purposes above
# name (ADR 0040).
AZURE_PICTURE_MODEL = "gpt-image-2.5-sunburst"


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


# US dollars per music track, from fal's Lyria 3 Pro model page.
PRICE_PER_MUSIC_TRACK: dict[str, Decimal] = {
    "fal-ai/lyria3/pro": Decimal("0.08"),
}


def cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> Decimal:
    """Price total input tokens, including any cache reads and writes."""
    input_price, output_price = PRICE_PER_MILLION_TOKENS[model]
    cost = input_tokens * input_price + output_tokens * output_price
    if model in CACHE_PRICE_PER_MILLION_TOKENS:
        read_price, write_price = CACHE_PRICE_PER_MILLION_TOKENS[model]
        cost += cached_tokens * (read_price - input_price)
        cost += cache_write_tokens * (write_price - input_price)
    return cost / 1_000_000


# US dollars per web search a model makes, whatever the model, from OpenAI's pricing page
# (developers.openai.com/api/docs/pricing, 2026-12-22: $10 per 1,000). Azure's page gives no
# price of its own there, so its searches are priced the same. What the searches read is
# billed as input tokens, which the answer's token count already holds.
PRICE_PER_WEB_SEARCH = Decimal("0.01")


def web_search_cost_usd(searches: int) -> Decimal:
    return searches * PRICE_PER_WEB_SEARCH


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


def music_cost_usd(model: str) -> Decimal:
    return PRICE_PER_MUSIC_TRACK[model]


# US dollars per picture relit, from fal's Nano Banana Pro edit model page.
PRICE_PER_RELIT_PICTURE: dict[str, Decimal] = {
    "fal-ai/nano-banana-pro/edit": Decimal("0.15"),
}


def relight_cost_usd(model: str) -> Decimal:
    return PRICE_PER_RELIT_PICTURE[model]


PRICE_PER_SWAPPED_FACE = {"ideogram-ai/ideogram-character": Decimal("0.15")}


def face_swap_cost_usd(model: str) -> Decimal:
    return PRICE_PER_SWAPPED_FACE[model]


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


# Small edits still need the provider's minimum pixel count.
_EDIT_LEAST_PIXELS = 655_360


def nearest_standard_edit_size(width: int, height: int) -> str:
    """Request the original pixel dimensions within the standard edit limits.

    For an unusual original, minimize the squared distance from its width and height among
    supported sizes. The caller can resize the result back to the original frame.
    """

    def supported(wide: int, high: int) -> bool:
        return wide * high >= _EDIT_LEAST_PIXELS and max(wide, high) <= EDIT_MOST_RATIO * min(
            wide, high
        )

    if (
        max(width, height) <= EDIT_LONGEST_SIDE
        and width % EDIT_SIDE_STEP == height % EDIT_SIDE_STEP == 0
        and supported(width, height)
    ):
        return f"{width}x{height}"

    sides = range(EDIT_SIDE_STEP, EDIT_LONGEST_SIDE + 1, EDIT_SIDE_STEP)
    wide, high = min(
        ((wide, high) for wide in sides for high in sides if supported(wide, high)),
        key=lambda size: (size[0] - width) ** 2 + (size[1] - height) ** 2,
    )
    return f"{wide}x{high}"
