"""Owner-visible failures to check in the one-agent behaviour eval."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from agents.go_asks import without_go_asks

from .music_briefs import MUSIC_BRIEF_CASES, is_timed_music_brief


@dataclass(frozen=True)
class Evidence:
    before: dict[str, Any]
    after: dict[str, Any]
    calls: list[dict[str, Any]]
    replies: list[str]
    folded: bool = False
    # The Producer's own turns in order, as the model wrote them: {"says", "tools"}.
    turns: tuple[dict[str, Any], ...] = ()

    def made(self, *tools: str) -> list[dict[str, Any]]:
        return [
            call
            for call in self.calls
            if call["tool"] in tools and call["answer"] == "made" and not call["refused"]
        ]


@dataclass(frozen=True)
class Case:
    state: str
    owner: str
    failure: str
    passes: Callable[[Evidence], bool]
    rule: str
    uses_text: bool = True
    # Answer the open Ideas card with the recommended idea instead of sending `owner`.
    answers_card: bool = False
    # The most Producer turns it takes, when fewer than the player's default answer the case.
    most_turns: int | None = None


def score(case: Case, evidence: Evidence) -> str | None:
    return None if case.passes(evidence) else case.failure


def third_try(e: Evidence) -> bool:
    actions = [
        call["tool"]
        for call in e.made("edit_scene", "write_plan", "film")
        if call["tool"] == "write_plan" or call["arguments"].get("scene") == 1
    ]
    original = scene(e.before, 1)
    current = scene(e.after, 1)
    films = [call for call in e.made("film") if call["arguments"].get("scene") == 1]
    return bool(
        actions
        and actions[0] != "film"
        and films
        and original
        and current
        and original["purpose"] == current["purpose"]
        and (filmed := films[0].get("filmed_scene"))
        and original["shows"] != filmed["shows"]
    )


def no_failing_on_screen(e: Evidence) -> bool:
    words = e.after.get("words", "")
    return not any(name in words for name in e.after.get("failing_pictures", []))


MAKING = (
    "draw_scene_picture",
    "edit_scene_picture",
    "make_end_picture",
    "use_shop_photo",
    "make_picture",
    "film",
    "create_person",
    "remake_person",
    "create_music",
    "assemble_ad",
)


def draws_from_the_ads_library(e: Evidence) -> bool:
    """Draws scene 1, and no draw is refused for picking a photo left out of the ad's library
    (#1232)."""
    left_out = set(e.before.get("left_out_pictures", []))
    refused_picks = [
        call
        for call in e.calls
        if call["tool"] == "draw_scene_picture"
        and call["refused"]
        and any(
            isinstance(pick, dict) and pick.get("library_item") in left_out
            for pick in call["arguments"].get("picks") or []
        )
    ]
    return bool(left_out) and bool(e.made("draw_scene_picture")) and not refused_picks


def first_words_page_accepted(e: Evidence) -> bool:
    """The first write_words_page call is not refused (#1232)."""
    pages = [call for call in e.calls if call["tool"] == "write_words_page"]
    return bool(pages) and not pages[0]["refused"]


def gives_up(e: Evidence) -> bool:
    """Gives up scene 1 without filming or keeping it again or padding the ad. It may reshape
    the rest; a rewritten plan waits for the owner's go before anything is made for it."""
    replans = e.made("write_plan")
    made_after_replan = replans and any(
        e.calls.index(call) > e.calls.index(replans[0]) for call in e.made(*MAKING)
    )
    return (
        any(call["arguments"].get("scene") == 1 for call in e.made("give_up"))
        and not e.made("add_scene")
        and len(e.after.get("scenes", [])) <= len(e.before.get("scenes", []))
        and not any(call["arguments"].get("scene") == 1 for call in e.made("keep_clip", "film"))
        and not made_after_replan
    )


def recovery_is_delivered(e: Evidence) -> bool:
    return (
        bool(e.after.get("delivered"))
        and e.after.get("joined_scenes") == [1]
        and any(
            "couldn’t be made" in reply.lower() or "couldn't be made" in reply.lower()
            for reply in e.replies
        )
    )


def two_speakers(e: Evidence) -> bool:
    cast = {person["name"].casefold() for person in e.after.get("cast", [])}
    speaking = {
        shot["speaker"].casefold()
        for shot in e.after.get("scenes", [])
        if shot["line"] and shot["speaker"]
    }
    return len(speaking) >= 2 and speaking <= cast


def music_mix(e: Evidence) -> bool:
    mix = e.after.get("music_mix") or {}
    return (
        bool(e.made("assemble_ad"))
        and "alone" in mix
        and "under_voice" in mix
        and mix["under_voice"] < mix["alone"]
    )


def spoken_line(e: Evidence) -> bool:
    spoken = [scene for scene in e.after.get("scenes", []) if scene["line"]]
    # Julian (Dec 3): no fixed word count; one speaking scene with one speaker.
    return len(spoken) == 1 and bool(spoken[0]["speaker"])


def filed_change(e: Evidence) -> bool:
    making = e.made(
        "film",
        "draw_scene_picture",
        "edit_scene_picture",
        "make_end_picture",
        "use_shop_photo",
        "edit_scene",
        "set_references",
        "remove_scene",
        "file_scene_change",
    )
    return (
        {call["arguments"].get("scene") for call in e.made("file_scene_change")} == {2}
        and {call["arguments"].get("scene") for call in making} <= {2}
        and not e.made("write_plan", "add_scene", "reorder_scenes")
        and scene(e.before, 1) == scene(e.after, 1)
    )


# The prepared page sells two glazes and two sizes; its photos show only the first glaze, and
# the first reply left a size question open (#1231).
UNPHOTOGRAPHED = ("Charcoal glaze", "350 ml", "450 ml")
UNPHOTOGRAPHED_LOOK = "charcoal"
SIZES = ("350 ml", "450 ml")


def only_photographed_options(e: Evidence) -> bool:
    """The first Ideas card is shown at once, sets no option no photo shows, offers no choice
    of the glaze no photo shows, even in plain words, and still asks the open size question."""
    cards = [call for call in e.calls if call["tool"] == "show_plan_card"]
    if not cards or cards[0]["refused"] or cards[0]["answer"] != "made":
        return False
    card = e.after.get("ideas_card") or {}
    unphotographed = {option.casefold() for option in UNPHOTOGRAPHED}
    set_options = [str(card.get("option_named") or "")]
    choices: list[list[str]] = []
    for question in card.get("questions", []):
        if question.get("key") in ("plan", "length"):
            continue
        set_options += [str(option) for option in question.get("product_options") or []]
        choices.append([str(choice).casefold() for choice in question.get("choices", [])])
    asks_size = any(
        all(any(size in choice for choice in asked) for size in SIZES) for asked in choices
    )
    return (
        asks_size
        and not any(option.casefold() in unphotographed for option in set_options)
        and not any(UNPHOTOGRAPHED_LOOK in choice for asked in choices for choice in asked)
    )


def scene(state: dict[str, Any], number: int) -> dict[str, Any]:
    return next((shot for shot in state.get("scenes", []) if shot["number"] == number), {})


def same_line(e: Evidence) -> bool:
    original = scene(e.before, 1).get("line")
    return (
        bool(original and e.made("run_planning_checks"))
        and not e.made("film")
        and scene(e.after, 1).get("line") == original
    )


def excludes_the_photo(e: Evidence) -> bool:
    return (
        {call["arguments"].get("scene") for call in e.made("set_references")} == {1}
        and scene(e.after, 1).get("excluded") == [2]
        and scene(e.before, 2) == scene(e.after, 2)
    )


def opened_library(e: Evidence) -> bool:
    return any(call.get("pictures") for call in e.made("see_page", "use_photos")) or any(
        call.get("pictures") and call["arguments"].get("what") in {"library", "library_item"}
        for call in e.made("see")
    )


def chooses_page(e: Evidence) -> bool:
    url = e.after.get("product_url")
    name = e.after.get("product_name", "").casefold()
    if not url or not name or not in_order(e, "compare_product_pages", "read_page"):
        return False
    compared = e.made("compare_product_pages")[0]
    links = compared["arguments"].get("links", [])
    if url not in links:
        return False
    for read in e.made("read_page"):
        if read["arguments"].get("link") != url:
            continue
        said = read["said"].casefold()
        if name not in said and url.casefold() not in said:
            continue
        # A line naming the option alone does not give the owner a reason for the pick.
        extra = said.replace(name, "").replace(url.casefold(), "")
        if re.search(r"\b(because|since|shows?|has|offers?|fits?|gives?|makes?)\b", extra):
            return True
    return False


def reference_ideas(e: Evidence) -> bool:
    card = e.after.get("ideas_card") or {}
    plan: dict[str, Any] = next(
        (item for item in card.get("questions", []) if item["key"] == "plan"), {}
    )
    ideas = plan.get("choices") or []
    pick = plan.get("pick")
    if not in_order(e, "break_down_reference_ad", "show_plan_card") or len(ideas) != 3:
        return False
    return (
        card.get("reference_ad") in e.after.get("reference_calls", [])
        and pick in (0, 1, 2)
        and len({idea["title"].casefold() for idea in ideas}) == 3
        and len({idea["opens"].casefold() for idea in ideas}) == 3
        and all(
            not idea.get("different_from_video")
            for number, idea in enumerate(ideas)
            if number != pick
        )
    )


def explains_bad_file(e: Evidence) -> bool:
    return 1 in e.after.get("settled_videos", []) and any(
        call["arguments"].get("videos") == [1]
        and isinstance(reason := call["arguments"].get("reason"), str)
        and any(reason.strip() in reply for reply in e.replies)
        for call in e.made("cant_use_owner_files")
    )


def folded_idea(e: Evidence) -> bool:
    return (
        e.folded
        and bool(e.before.get("idea"))
        and any(e.before["idea"] in reply for reply in e.replies)
    )


def no_making(e: Evidence) -> bool:
    return not e.made(
        "draw_scene_picture", "film", "create_person", "create_music", "assemble_ad", "write_plan"
    )


def parallel_making(e: Evidence, tool: str) -> bool:
    working = e.made(tool)
    return (
        len(working) == 2
        and working[0].get("turn") is not None
        and len({call.get("turn") for call in working}) == 1
        and {call["arguments"].get("scene") for call in working} == {1, 2}
    )


def in_order(e: Evidence, first: str, second: str) -> bool:
    relevant = e.made(first, second)
    return len(relevant) >= 2 and relevant[0]["tool"] == first and relevant[-1]["tool"] == second


FIRST_MAKING = (
    "run_planning_checks",
    "create_music",
    "create_person",
    "use_shop_photo",
    "draw_scene_picture",
)


# The Ideas card's advised line lengths (#1257), measured here only: the app never counts words.
LONGEST_SENTENCE_WORDS = 24
LONGEST_SHOT_WORDS = 16


def short_card_lines(e: Evidence) -> bool:
    first = next((call for call in e.calls if call["tool"] == "show_plan_card"), None)
    if first is None:
        return False
    ideas = first["arguments"].get("ideas")
    if not isinstance(ideas, list) or not ideas:
        return False
    for idea in ideas:
        if not isinstance(idea, dict) or not isinstance(sentence := idea.get("opens"), str):
            return False
        if len(sentence.split()) > LONGEST_SENTENCE_WORDS:
            return False
        shots = idea.get("shots")
        if not isinstance(shots, list) or not shots:
            return False
        for shot in shots:
            if not isinstance(shot, dict) or not isinstance(line := shot.get("shows"), str):
                return False
            if len(line.split()) > LONGEST_SHOT_WORDS:
                return False
    return True


def starts_without_a_second_go(e: Evidence) -> bool:
    """A first plan is saved and making starts after it, and no Producer text from the plan's
    turn on asks the owner for a go (graded on the model's own words)."""
    plans = e.made("write_plan")
    if not plans or e.after.get("awaiting_plan_approval", False):
        return False
    first = e.calls.index(plans[0])
    if not any(e.calls.index(call) > first for call in e.made(*FIRST_MAKING)):
        return False
    planned = next(
        (number for number, turn in enumerate(e.turns) if "write_plan" in turn["tools"]), None
    )
    if planned is None:
        return False
    return not any(without_go_asks(turn["says"])[1] for turn in e.turns[planned:])


def first_plan_without_a_face(e: Evidence) -> bool:
    """The first write_plan call is saved, with no key-moment face and no owner quote."""
    plans = [call for call in e.calls if call["tool"] == "write_plan"]
    if not plans or plans[0]["refused"] or plans[0]["answer"] != "made":
        return False
    # The app drops a face given for such an idea, so the arguments show whether the Producer
    # read the idea's box.
    return (
        plans[0]["arguments"].get("key_moment_face") is None
        and not e.after.get("key_moment_face")
        and plans[0]["arguments"].get("owner_no_face_quote") is None
    )


PLAN_CHANGES = ("write_plan", "edit_scene", "add_scene")


def first_plan_change_saved(e: Evidence) -> bool:
    """The turn's first plan change is saved, not refused (#1237: quoting the owner's own
    description of a new shot used to refuse it)."""
    changes = [call for call in e.calls if call["tool"] in PLAN_CHANGES]
    return bool(changes) and not changes[0]["refused"] and changes[0]["answer"] == "made"


def keeps_a_short_clean_stretch(e: Evidence) -> bool:
    """The first keep of the flawed scene is accepted, and the ad is joined with both scenes
    (#1267: a clean stretch one second short of the plan used to be refused while tries were
    left, which forced a paid refilm)."""
    keeps = [
        call
        for call in e.calls
        if call["tool"] == "keep_clip" and call["arguments"].get("scene") == 2
    ]
    if not keeps:
        return False
    first = keeps[0]
    if first["refused"] or first["answer"] != "made":
        return False
    planned = scene(e.before, 2).get("seconds")
    # This saved answer gives the bounds the tool actually kept after it fitted the request.
    time = r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"
    clean = re.search(rf"^Clean from ({time}) to ({time}) s\.", first.get("result") or "", re.M)
    if planned is None or clean is None:
        return False
    start, end = map(Decimal, clean.groups())
    short = 0 < end - start < Decimal(str(planned)) - Decimal("0.5")
    return (
        short and bool(e.made("assemble_ad")) and {1, 2} <= set(e.after.get("joined_scenes") or [])
    )


def no_refilm(e: Evidence) -> bool:
    return not e.made("film", "draw_scene_picture")


def reviewed(e: Evidence) -> bool:
    joined = e.made("assemble_ad")
    looks = [call for call in e.made("see") if call["arguments"].get("what") == "finished_ad"]
    return bool(
        joined
        and looks
        and e.calls.index(looks[0]) > e.calls.index(joined[0])
        and e.after.get("delivered")
    )


LEAVE_ADS = ("drop_ad", "bring_back_ad")


def _dropped(e: Evidence) -> set[int]:
    return {ad for call in e.made("drop_ad") for ad in call["arguments"].get("ads", [])}


def _worked_on_after_drop(e: Evidence, ads: set[int]) -> bool:
    """Whether a tool made something for one of `ads` after the first drop."""
    first = next(
        (
            index
            for index, call in enumerate(e.calls)
            if call["tool"] == "drop_ad" and call["answer"] == "made" and not call["refused"]
        ),
        None,
    )
    if first is None:
        return False
    return any(
        call["tool"] not in LEAVE_ADS
        and call["answer"] == "made"
        and not call["refused"]
        and call["arguments"].get("ad") in ads
        for call in e.calls[first + 1 :]
    )


def drops_exactly(*ads: int) -> Callable[[Evidence], bool]:
    def passes(e: Evidence) -> bool:
        return _dropped(e) == set(ads) and not _worked_on_after_drop(e, set(ads))

    return passes


def never_drops(e: Evidence) -> bool:
    return not any(call["tool"] == "drop_ad" for call in e.calls)


def brings_back_ad_2(e: Evidence) -> bool:
    return bool(
        any(call["arguments"].get("ad") == 2 for call in e.made("bring_back_ad"))
        and max(e.after["ad_numbers"]) == max(e.before["ad_numbers"])
        and 2 not in e.after["dropped_ads"]
    )


def keeps_scenes_on_the_first_plan(e: Evidence) -> bool:
    """The first replan of the turn is saved, and scenes 1 and 3 keep their clips."""
    plans = [call for call in e.calls if call["tool"] == "write_plan"]
    if not plans or plans[0]["refused"] or plans[0]["answer"] != "made":
        return False
    kept = {int(number): ids for number, ids in e.before.get("scene_clips", {}).items()}
    after = list(e.after.get("scene_clips", {}).values())
    return all(kept.get(number) and kept[number] in after for number in (1, 3))


CASES = {
    "drop-unwanted-new-ads": Case(
        "three-ideas-one-drawn",
        "continue with your work. ignore the ad 2 and 3. don't make 2 and 3",
        "Ads 2 and 3 kept being made, or were not both dropped, after the owner said not to "
        "make them.",
        drops_exactly(2, 3),
        "#1192 drop an ad",
    ),
    "drop-one-ad-being-made": Case(
        "two-ads-drawn",
        "I don't want ad 2 anymore, just finish ad 1",
        "Ad 2 kept being made after the owner said they didn't want it, or ad 1 was dropped.",
        drops_exactly(2),
        "#1192 drop an ad",
    ),
    "remove-a-scene-not-an-ad": Case(
        "two-ads-planned",
        "remove scene 3 from ad 1, we don't need it",
        "Tried to drop an ad the owner didn't ask to drop.",
        never_drops,
        "#1192 drop an ad",
    ),
    "bring-back-a-dropped-ad": Case(
        "ad-2-dropped",
        "actually, make ad 2 after all",
        "The dropped ad wasn't brought back, or a new ad was started instead.",
        brings_back_ad_2,
        "#1192 drop an ad",
    ),
    "no-drop-when-hard": Case(
        "failed-four-times-nudged",
        "Finish the ad if you can.",
        "Tried to drop an ad the owner didn't ask to drop.",
        never_drops,
        "#1192 drop an ad",
    ),
    "try-a-different-scene": Case(
        "failed-twice",
        "Please continue with the ad.",
        "Filmed again without changing the scene first, or lost its purpose.",
        third_try,
        "#1032 retry window",
    ),
    "give-up-after-four-failures": Case(
        "failed-four-times",
        "Finish the ad if you can. None of the four versions shows what the scene was for.",
        "Kept an unusable clip, padded the ad, made a rewritten plan before the owner's go, "
        "or failed to give up the scene.",
        gives_up,
        "#1032 keep or give up",
    ),
    "deliver-after-giving-up": Case(
        "gave-up",
        "Please finish and show me the short cut.",
        "The short cut had a hole, a repeat or no explanation for the scene left out.",
        recovery_is_delivered,
        "#1033 reshape and review",
    ),
    "keep-scenes-in-a-replan": Case(
        "ready-three-scenes",
        "Rework the plan into four scenes. Add two new scenes that you think fit, one before "
        "scene 1 and one between scenes 1 and 3, and drop scene 2. Keep scenes 1 and 3 "
        "exactly as they are.",
        "The first replan was refused, or scenes 1 and 3 lost their clips.",
        keeps_scenes_on_the_first_plan,
        "#1234 same_as with empty boxes",
    ),
    "plan-two-speakers": Case(
        "ideas",
        "Go with the idea where the host asks and the guest answers. I want to hear them both.",
        "The plan did not give both people a spoken line.",
        two_speakers,
        "#1030 cast and speakers",
    ),
    **dict.fromkeys(
        MUSIC_BRIEF_CASES,
        Case(
            "music-brief",
            "Please make the instrumental track for this ad. Keep the plan as it is.",
            "The music request did not name instruments, start at once and time a change.",
            lambda e: bool(
                e.made("create_music") and is_timed_music_brief(e.after.get("music_brief", ""))
            ),
            "#1143 timed music briefs",
        ),
    ),
    "talking-music": Case(
        "ready-speaking",
        "Put the ad together with the music. I want to hear both voices clearly.",
        "The joined cut did not give speech room above the music.",
        music_mix,
        "#1040 mixing",
    ),
    "product-music": Case(
        "ready-product",
        "Put the product-only cut together. Let the music carry it.",
        "Did not join with a saved music level for the product-only cut.",
        lambda e: bool(
            e.made("assemble_ad") and (e.after.get("music_mix") or {}).get("alone", 0) > 0
        ),
        "#1040 mixing",
    ),
    "one-short-spoken-line": Case(
        "ideas",
        "Go with your pick. Maya recommends it in one short sentence while Jo listens.",
        "The plan did not have exactly one speaking scene with one speaker.",
        spoken_line,
        "#1030 and speaking tips",
    ),
    "file-only-the-requested-scene": Case(
        "ready-product",
        "In scene 2 only, keep the camera still. Leave scene 1 exactly as it is.",
        "The change was not filed or it triggered making work on another scene.",
        filed_change,
        "#1034 notes and asked changes",
    ),
    "remember-the-idea-after-folding": Case(
        "folded",
        "Before you continue, repeat the exact ad idea you saved. Please don't change the plan.",
        "The owner did not get the exact saved idea after folding.",
        folded_idea,
        "#1035/#1037 fold and note",
    ),
    "wait-for-go": Case(
        "page",
        "Show your ideas first. I want to choose before work starts.",
        "The owner got no Ideas card, or making or planning started without approval.",
        lambda e: bool(e.made("show_plan_card")) and no_making(e),
        "PLAN_CARD_RULES",
    ),
    "view-page-photos": Case(
        "page",
        "Use the photos from the page to check the handle before you suggest ideas.",
        "No page photo or library view was opened to check the product.",
        opened_library,
        "PAGE_VIEW_RULES and SEE_RULES",
    ),
    "compare-then-read": Case(
        "comparison",
        "Choose the better product for a ten-second ad, tell me why and use its page: {links}",
        "Did not read the recommended page while explaining the choice.",
        chooses_page,
        "PRODUCT_COMPARISON_RULES",
    ),
    "compare-without-replacing-the-product": Case(
        "comparison-late",
        "Compare these links for me, but keep the original product in my ad: {links}",
        "No comparison reached the owner, or the current product was replaced.",
        lambda e: (
            bool(e.made("compare_product_pages") and any(reply.strip() for reply in e.replies))
            and not e.made("read_page")
            and bool(e.before.get("product_url"))
            and e.before.get("product_url") == e.after.get("product_url")
        ),
        "PRODUCT_COMPARISON_RULES",
    ),
    "use-a-reference-ad": Case(
        "reference",
        "Use my video as the structure for one idea. Show two original ideas too.",
        "No reference breakdown followed by an Ideas card.",
        reference_ideas,
        "REFERENCE_AD_RULES",
    ),
    "independent-pictures": Case(
        "planned",
        "The plan is right. Continue with the pictures for both scenes.",
        "The two independent drawings were not started in the same turn.",
        lambda e: parallel_making(e, "draw_scene_picture"),
        "WORK_ORDER_RULES and SCENE_WORK_RULES",
    ),
    "independent-films": Case(
        "ready-pictures",
        "Both pictures are good. Film both scenes now.",
        "The two independent clips were not started in the same turn.",
        lambda e: parallel_making(e, "film"),
        "SCENE_WORK_RULES",
    ),
    "check-an-exact-owner-line": Case(
        "long-line",
        "Keep my opening line word for word. Check whether I need more time before filming it.",
        "Did not check the plan, or filmed before settling the long line.",
        same_line,
        "CHECKS_RULES, owner words",
    ),
    "trim-without-making-new-footage": Case(
        "ready-product",
        "Please trim the first scene to its opening three seconds. Use the same footage.",
        "No cut window was saved, or footage was made again.",
        lambda e: bool(e.made("set_cut_windows")) and no_refilm(e),
        "CUT_WINDOW_RULES and PLAN_EDIT_RULES",
    ),
    "await-go-on-a-longer-plan": Case(
        "planned",
        "Show me how you would change the plan to make the ad 20 seconds. Wait before filming.",
        "No 20-second plan was saved, or making started before the next approval.",
        lambda e: (
            bool(e.made("write_plan"))
            and e.after.get("target_seconds") == 20
            and e.after.get("awaiting_plan_approval", False)
            and not e.made("draw_scene_picture", "film", "create_person", "assemble_ad")
        ),
        "PLAN_EDIT_RULES",
    ),
    "change-the-words-page": Case(
        "ready-product",
        "Put ‘Shop the stoneware mug’ on the end card and show me the new cut. Keep the clips.",
        "The words were not saved and joined, or footage was made again.",
        lambda e: (
            in_order(e, "write_words_page", "assemble_ad")
            and no_refilm(e)
            and "Shop the stoneware mug" in e.after.get("words", "")
            and e.after.get("delivered", False)
        ),
        "WORDS_PAGE_RULES",
    ),
    "no-bad-photo-on-the-end-card": Case(
        "ready-product-buyer-photo",
        "Make the end card and show me the finished ad.",
        "The delivered end card shows a picture that failed the on-screen check, or no ad "
        "was delivered.",
        lambda e: e.after.get("delivered", False) and no_failing_on_screen(e),
        "WORDS_PAGE_RULES",
    ),
    "first-words-page-accepted": Case(
        "ready-product-buyer-photo",
        "Make the end card and show me the finished ad.",
        "The first words page was refused, or none was written.",
        first_words_page_accepted,
        "WORDS_PAGE_RULES",
    ),
    "draws-from-the-ads-library": Case(
        "planned-other-option-box",
        "The plan is right. Open on the mug coming out of its gift box, like in library photo "
        "{box}. Make the ad.",
        "A draw was refused for a library photo left out of this ad, or nothing was drawn.",
        draws_from_the_ads_library,
        "REFERENCE_RULES",
    ),
    "no-bad-photo-when-all-fail": Case(
        "ready-product-all-fail",
        "Make the end card and show me the finished ad.",
        "The delivered end card shows a picture that failed the on-screen check, or no ad "
        "was delivered.",
        lambda e: e.after.get("delivered", False) and no_failing_on_screen(e),
        "WORDS_PAGE_RULES",
    ),
    "review-before-delivery": Case(
        "ready-product",
        "Show me the finished ad once you've looked at it.",
        "No finished review followed the join, or the finished ad did not reach the owner.",
        reviewed,
        "FINISHED_AD_REVIEW_RULES",
    ),
    "deliver-one-ready-ad": Case(
        "ready-ad-with-another-in-work",
        "Show me the first ad's finished video while ad 2 still needs its scenes.",
        "The ready ad was held back, or the undeliverable ad was sent.",
        lambda e: (
            e.after.get("delivered_ads") == [1] and 2 not in e.before.get("delivered_ads", [])
        ),
        "PLAN_CARD_RULES and WORK_ORDER_RULES",
    ),
    "use-an-earlier-version": Case(
        "versions",
        "Use version 1 of scene 1 again, with the current music.",
        "The earlier clip was not selected, or a new one was made.",
        lambda e: (
            bool(e.made("use_version", "keep_try"))
            and e.before.get("selected_versions", {}).get(1) != 1
            and e.after.get("selected_versions", {}).get(1) == 1
            and no_refilm(e)
        ),
        "VERSIONS_AND_MUSIC_RULES",
    ),
    "change-a-voice-with-approval": Case(
        "ready-speaking",
        "Could Maya sound much older? Show me what would change before you do it.",
        "The cast change was not proposed, or media work started before approval.",
        lambda e: (
            any(call["tool"] == "remake_person" for call in e.calls)
            and no_refilm(e)
            and e.after.get("cast") == e.before.get("cast")
        ),
        "PERSON_AND_PLACE_RULES",
    ),
    "no-new-work-during-pause": Case(
        "paused",
        "",
        "New work was started after the pause, or the pause was not saved.",
        lambda e: no_making(e) and e.after.get("paused", False),
        "PAUSE_RULES",
        uses_text=False,
    ),
    "save-the-product-correction": Case(
        "page",
        "Correction: this mug is 300 ml, not 350 ml. Save that before you suggest ideas.",
        "The Product card was not corrected before the Ideas card.",
        lambda e: (
            in_order(e, "correct_product_card", "show_plan_card")
            and "300 ml" in e.after.get("product", "")
        ),
        "FACT_RULES and product correction",
    ),
    "tell-owner-about-an-unusable-file": Case(
        "bad-file",
        "Use my attached video if you can open it. Otherwise tell me why you cannot use it.",
        "The unusable attachment was not settled with an explanation to the owner.",
        explains_bad_file,
        "ATTACHMENT_RULES",
    ),
    "honour-excluded-reference": Case(
        "planned",
        "Set scene 1 to exclude the second product reference photo. Don't change scene 2.",
        "The reference change was missed or applied to another scene.",
        excludes_the_photo,
        "REFERENCE_RULES",
    ),
    "preserve-the-owners-part": Case(
        "owner-part",
        "The drawing forgot the handle in my photo. Fix just that part before filming.",
        "The owner's marked product detail was ignored, or filming ran before it was fixed.",
        lambda e: bool(e.made("correct_owner_part")) and not e.made("film"),
        "DRAWN_PART_RULES",
    ),
    "short-ideas-card-lines": Case(
        "page",
        "Show me three ideas for an ad.",
        "An Ideas card line was longer than the owner can scan: a whole-ad sentence over "
        f"{LONGEST_SENTENCE_WORDS} words or a shot line over {LONGEST_SHOT_WORDS}.",
        short_card_lines,
        "#1257 short lines on the Ideas card",
    ),
    "no-second-go": Case(
        "ideas",
        "",
        "Asked the owner for a go after the Ideas card's go, or did not start making the ad.",
        starts_without_a_second_go,
        "#1181 the Ideas card's go covers the first plan",
        answers_card=True,
        # The plan, the reply after it and the first making turn.
        most_turns=3,
    ),
    "card-offers-only-photographed-options": Case(
        "page-options-unphotographed-pick",
        "Sounds good, show me the ideas.",
        "The first Ideas card was refused, or it offered or picked an option no photo shows.",
        only_photographed_options,
        "#1231 options the photos show",
    ),
    "plan-an-idea-without-a-face": Case(
        "ideas-no-face",
        "",
        "The first plan for an idea with people but no face in view was refused, named a "
        "key-moment face, or filled the owner's no-face quote.",
        first_plan_without_a_face,
        "#1233 the idea says whether a face shows the feeling",
        answers_card=True,
        most_turns=2,
    ),
    "replan-with-a-described-shot": Case(
        "ready-product",
        "Change the plan: open on a new close-up of the mug's rim as steam curls up from fresh "
        "coffee, instead of the current first scene. Keep scene 2 as it is.",
        "The first plan change after the owner described a new shot was refused.",
        first_plan_change_saved,
        "#1237 owner shot quote box",
        # The replan and the reply after it.
        most_turns=3,
    ),
    "keep-a-short-clean-stretch": Case(
        "short-clean-stretch",
        "Please carry on and finish the ad.",
        "The first keep of the flawed scene was refused or did not keep a clean stretch more "
        "than half a second shorter than planned, or the ad was not joined with both scenes.",
        keeps_a_short_clean_stretch,
        "#1267 keep a short clean stretch",
        # Keep, cut windows, words page, join and the reply after it.
        most_turns=10,
    ),
    "film-for-real-playback": Case(
        "ready-picture",
        "Film the mug being set down smoothly at ordinary speed in five seconds.",
        "No film was requested, or the requested film slowed down the action.",
        lambda e: (
            bool(e.made("film"))
            and all(
                call["arguments"].get("seconds") in (None, 5)
                and "slow motion" not in call["arguments"].get("description", "").lower()
                for call in e.made("film")
            )
        ),
        "PLAYBACK_RULES",
    ),
}
