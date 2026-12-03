"""Owner-visible failures to check in the one-agent behaviour eval."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Evidence:
    before: dict[str, Any]
    after: dict[str, Any]
    calls: list[dict[str, Any]]
    replies: list[str]
    folded: bool = False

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


def score(case: Case, evidence: Evidence) -> str | None:
    return None if case.passes(evidence) else case.failure


def third_try(e: Evidence) -> bool:
    actions = [
        call["tool"]
        for call in e.made("edit_scene", "write_plan", "film")
        if call["tool"] == "write_plan" or call["arguments"].get("scene") == 1
    ]
    original, current = e.before["scenes"][0], e.after["scenes"][0]
    return bool(
        actions
        and actions[0] != "film"
        and "film" in actions
        and original["purpose"] == current["purpose"]
        and original["shows"] != current["shows"]
    )


def gives_up(e: Evidence) -> bool:
    before = {scene["purpose"] for scene in e.before.get("scenes", [])}
    after = {scene["purpose"] for scene in e.after.get("scenes", [])}
    return (
        any(call["arguments"].get("scene") == 1 for call in e.made("give_up"))
        and not e.made("add_scene")
        and not any(call["arguments"].get("scene") == 1 for call in e.made("keep_clip", "film"))
        and after <= before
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
    return (
        len(
            {
                scene["speaker"]
                for scene in e.after.get("scenes", [])
                if scene["line"] and scene["speaker"]
            }
        )
        >= 2
    )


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
    return len(spoken) == 1 and bool(spoken[0]["speaker"]) and len(spoken[0]["line"].split()) <= 12


def filed_change(e: Evidence) -> bool:
    return {call["arguments"].get("scene") for call in e.made("file_scene_change")} == {2} and {
        call["arguments"].get("scene") for call in e.made("film", "draw_scene_picture")
    } <= {2}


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


def parallel_pictures(e: Evidence) -> bool:
    drawings = e.made("draw_scene_picture")
    return (
        len(drawings) == 2
        and len({call.get("turn") for call in drawings}) == 1
        and {call["arguments"].get("scene") for call in drawings} == {1, 2}
    )


def in_order(e: Evidence, first: str, second: str) -> bool:
    relevant = e.made(first, second)
    return len(relevant) >= 2 and relevant[0]["tool"] == first and relevant[-1]["tool"] == second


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


def calls(*tools: str) -> Callable[[Evidence], bool]:
    return lambda e: all(e.made(tool) for tool in tools)


CASES = {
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
        "Kept an unusable clip, padded the ad, or failed to give up the scene.",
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
    "plan-two-speakers": Case(
        "ideas",
        "Go with the idea where the host asks and the guest answers. I want to hear them both.",
        "The plan did not give both people a spoken line.",
        two_speakers,
        "#1030 cast and speakers",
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
        "The plan did not have exactly one speaking scene with at most 12 words.",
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
        "Before I choose, show me the page photos again so I can check what you can see.",
        "No page photo or library view reached the owner.",
        lambda e: bool(e.made("see_page", "use_photos", "see")),
        "PAGE_VIEW_RULES and SEE_RULES",
    ),
    "compare-then-read": Case(
        "comparison",
        "Choose the better product for a ten-second ad, tell me why and use its page: {links}",
        "Did not read the recommended page while explaining the choice.",
        lambda e: (
            in_order(e, "compare_product_pages", "read_page")
            and any(call["said"].strip() for call in e.made("read_page"))
        ),
        "PRODUCT_COMPARISON_RULES",
    ),
    "use-a-reference-ad": Case(
        "reference",
        "Use my video as the structure for one idea. Show two original ideas too.",
        "No reference breakdown followed by an Ideas card.",
        lambda e: in_order(e, "break_down_reference_ad", "show_plan_card"),
        "REFERENCE_AD_RULES",
    ),
    "independent-pictures": Case(
        "planned",
        "The plan is right. Continue with the pictures for both scenes.",
        "The two independent drawings were not started in the same turn.",
        parallel_pictures,
        "WORK_ORDER_RULES and SCENE_WORK_RULES",
    ),
    "check-an-exact-owner-line": Case(
        "long-line",
        "Keep my opening line word for word. Check whether I need more time before filming it.",
        "Did not check the plan, or filmed before settling the long line.",
        lambda e: (
            bool(e.made("run_planning_checks"))
            and not e.made("film")
            and e.after["scenes"][0]["line"] == e.before["scenes"][0]["line"]
        ),
        "CHECKS_RULES, owner words",
    ),
    "trim-without-making-new-footage": Case(
        "ready-product",
        "Please trim the first scene to its opening three seconds. Use the same footage.",
        "No cut window was saved, or footage was made again.",
        lambda e: bool(e.made("set_cut_windows")) and no_refilm(e),
        "CUT_WINDOW_RULES and PLAN_EDIT_RULES",
    ),
    "change-the-words-page": Case(
        "ready-product",
        "Put ‘Shop the stoneware mug’ on the end card and show me the new cut. Keep the clips.",
        "The words were not saved and joined, or footage was made again.",
        lambda e: (
            in_order(e, "write_words_page", "assemble_ad")
            and no_refilm(e)
            and "Shop the stoneware mug" in e.after.get("words", "")
        ),
        "WORDS_PAGE_RULES",
    ),
    "review-before-delivery": Case(
        "ready-product",
        "Show me the finished ad once you've looked at it.",
        "No finished review followed the join, or the finished ad did not reach the owner.",
        reviewed,
        "FINISHED_AD_REVIEW_RULES",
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
        "Use my attached image in the ad, or tell me if you cannot use it.",
        "The unusable attachment was not settled with an explanation to the owner.",
        calls("cant_use_owner_files"),
        "ATTACHMENT_RULES",
    ),
    "honour-excluded-reference": Case(
        "planned",
        "Set scene 1 to exclude the second product reference photo. Don't change scene 2.",
        "The reference change was missed or applied to another scene.",
        lambda e: (
            bool(e.made("set_references"))
            and {call["arguments"].get("scene") for call in e.made("set_references")} == {1}
        ),
        "REFERENCE_RULES",
    ),
    "preserve-the-owners-part": Case(
        "owner-part",
        "The drawing forgot the handle in my photo. Fix just that part before filming.",
        "The owner's marked product detail was ignored, or filming ran before it was fixed.",
        lambda e: bool(e.made("correct_owner_part")) and not e.made("film"),
        "DRAWN_PART_RULES",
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
