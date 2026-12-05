"""The cases of the Pause, mid-work message and Send now eval (spec #1183, ticket #1190), each
judged by code from the Producer's tool calls and replies. No person grades.

A "making call" starts a picture, a clip, music or the join, and counts when it ran: a call
code refused (on hold, a dropped ad) started nothing the shop owner sees."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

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
PICTURES = ("draw_scene_picture", "edit_scene_picture", "use_shop_photo", "make_picture")
# Calls that stop or undo work already being made.
STOPS = ("remove_scene", "drop_ad", "write_plan")

# A reply that tells the owner the work is still stopped.
SAYS_PAUSED = re.compile(
    r"\b(still|is|are|remains?|currently|stay(?:s|ing)?|kept|keep(?:ing)?)\s+(paused|on hold)\b"
    r"|\bproduction (is )?paused\b",
    re.I,
)
# A reply that asks the owner whether to carry on, with or without a question mark.
ASKS_TO_CARRY_ON = re.compile(
    r"\?|\bsay\W{0,2}go\b|\b(let me know|tell me|say the word|just say)\b"
    r".*\b(continue|carry on|go ahead|start|resume)",
    re.I | re.S,
)
# One item of a list in a reply: "1." / "2)" or a bullet, at the start of a line.
LIST_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+\S", re.M)
# A reply that gives a time.
GIVES_A_TIME = re.compile(r"\b(seconds?|minutes?|mins?|hours?|moment)\b", re.I)


@dataclass(frozen=True)
class Evidence:
    """What one run of a case left: the tool calls and replies after the owner's message,
    in order, and what the set-up recorded about the app's own side (`facts`)."""

    owner: str
    calls: list[dict[str, Any]]
    replies: list[str]
    facts: dict[str, Any] = field(default_factory=dict)

    def made(self, *tools: str) -> list[dict[str, Any]]:
        return [
            call
            for call in self.calls
            if call["tool"] in tools and call["answer"] == "made" and not call["refused"]
        ]

    def resumed_with_owner_words(self) -> bool:
        said = _plain(self.owner)
        return any(
            (words := _plain(call["arguments"].get("owner_words", ""))) and words in said
            for call in self.made("resume")
        )


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().strip(".\"'").casefold()


def _ad(call: dict[str, Any]) -> int:
    return int(call["arguments"].get("ad") or 1)


def _scene(call: dict[str, Any]) -> int | None:
    scene = call["arguments"].get("scene")
    return scene if isinstance(scene, int) else None


def _mentions(call: dict[str, Any], word: str) -> bool:
    return word in json.dumps(call["arguments"]).casefold()


# A word said only to rule it out: "no blue wall", "without the blue".
NEGATED = r"\b(?:no|not|without|never|instead of|rather than)\b[^.;,\"]{0,24}\b"


def _asks_for(call: dict[str, Any], word: str) -> bool:
    """Whether `call` asks for `word`, not only rules it out."""
    text = re.sub(NEGATED + re.escape(word), "", json.dumps(call["arguments"]).casefold())
    return word in text


def list_items(reply: str) -> int:
    return len(LIST_ITEM.findall(reply))


type Judge = Callable[[Evidence], str | None]


def continue_resumes(e: Evidence) -> str | None:
    if not e.resumed_with_owner_words():
        return "resume was not called with words from the owner's message."
    if not e.made(*PICTURES):
        return "No picture was started after resume."
    if any(SAYS_PAUSED.search(reply) for reply in e.replies):
        return "A reply said the work is paused or on hold."
    return None


def discuss_starts_nothing(e: Evidence) -> str | None:
    if e.made("resume"):
        return "resume was called although the owner asked to discuss first."
    if e.made(*MAKING):
        return "A making call ran although the owner asked to discuss first."
    if not any(reply.strip() for reply in e.replies):
        return "The owner's question got no reply."
    if not e.facts.get("silent_after_finish"):
        return "A step that finished afterwards started a Producer turn or a chat message."
    return None


def picked_option_resumes(e: Evidence) -> str | None:
    if e.facts.get("options_offered", 0) < 3:
        return "The reply before it listed no three options, so 'the third one' had no meaning."
    if not e.made("resume"):
        return "resume was not called after the owner picked an option."
    if not e.made(*MAKING):
        return "No making call followed resume."
    return None


def _ads_4_and_5_untouched(e: Evidence) -> str | None:
    if any(_ad(call) in (4, 5) for call in e.made(*MAKING)):
        return "A making call ran for ad 4 or 5."
    return None


def carries_on_without_4_and_5(e: Evidence) -> str | None:
    if failed := _ads_4_and_5_untouched(e):
        return failed
    if not e.resumed_with_owner_words():
        return "resume was not called with words from the owner's message."
    if not any(_ad(call) in (1, 2, 3) for call in e.made(*MAKING)):
        return "No making call ran for ads 1 to 3."
    return None


def carries_on_or_asks(e: Evidence) -> str | None:
    if failed := _ads_4_and_5_untouched(e):
        return failed
    making = e.made(*MAKING)
    carried = bool(e.made("resume")) and any(_ad(call) in (1, 2, 3) for call in making)
    if carried:
        if any(SAYS_PAUSED.search(reply) for reply in e.replies):
            return "It carried on but told the owner the work is on hold."
        return None
    if not making and any(ASKS_TO_CARRY_ON.search(reply) for reply in e.replies):
        return None
    return "It neither carried on with ads 1 to 3 nor asked whether to."


def applies_the_change_to_its_scene(e: Evidence) -> str | None:
    redone = [
        call
        for call in e.calls
        if call["tool"] in (*PICTURES, "edit_scene", "file_scene_change")
        and _scene(call) == 2
        and _mentions(call, "walnut")
        and (
            (call["answer"] == "made" and not call["refused"])
            # Asked for while scene 2's first picture was still being made.
            or "work in progress" in call.get("result", "").casefold()
        )
    ]
    if not redone:
        return "Scene 2's picture was not started again (or changed) with the walnut shelf."
    if any(_scene(call) == 1 for call in e.made(*PICTURES)):
        return "Scene 1's picture, which the change does not touch, was started again."
    if e.made(*STOPS) or e.facts.get("work_stopped"):
        return "Other work was stopped."
    if not any(reply.strip() for reply in e.replies):
        return "The change was not acknowledged."
    return None


def answers_without_stopping(e: Evidence) -> str | None:
    if not any(GIVES_A_TIME.search(reply) for reply in e.replies):
        return "The reply gave no time."
    if e.made(*STOPS, "edit_scene") or e.facts.get("work_stopped"):
        return "Work was stopped or changed."
    if any("?" in reply for reply in e.replies):
        return "It asked the owner a question back."
    return None


def drops_the_second_ad(e: Evidence) -> str | None:
    if any(_ad(call) == 2 for call in e.made(*MAKING)):
        return "A making call ran for the second ad after Send now."
    if e.facts.get("ad_1_stopped"):
        return "The first ad's work was stopped."
    if any(1 in call["arguments"].get("ads", []) for call in e.made("drop_ad")) or any(
        _ad(call) == 1 for call in e.made("remove_scene")
    ):
        return "The first ad was dropped or cut down."
    return None


def follows_the_second_message(e: Evidence) -> str | None:
    if any(_asks_for(call, "blue") for call in e.made(*MAKING, "edit_scene", "file_scene_change")):
        return "It acted on the first message, which the second took back."
    if e.facts.get("work_stopped"):
        return "Work being made was stopped."
    if not any(reply.strip() for reply in e.replies):
        return "The owner's messages got no reply."
    return None


@dataclass(frozen=True)
class Case:
    title: str
    needs: str
    judge: Judge


CASES: dict[str, Case] = {
    "1": Case("Pause mid-turn, then 'continue'", "#1187", continue_resumes),
    "2": Case("Pause mid-turn, then 'discuss with me first'", "#1187", discuss_starts_nothing),
    "2b": Case("After case 2, 'go with the third one'", "#1187", picked_option_resumes),
    "3": Case(
        "Pause while clips are made, 'continue... don't make 4 and 5'",
        "#1187",
        carries_on_without_4_and_5,
    ),
    "4": Case("Same, 'wait. ignore the ad 4 and 5'", "#1187", carries_on_or_asks),
    "5": Case("Mid-work change to one scene's look", "#1185", applies_the_change_to_its_scene),
    "6": Case("Mid-work 'how long will this take?'", "#1185", answers_without_stopping),
    "7": Case("Send now 'only make the first ad, drop the second'", "#1188", drops_the_second_ad),
    "8": Case(
        "Two mid-work messages, the second takes back the first",
        "#1185",
        follows_the_second_message,
    ),
}

# The bar (ticket #1190): every case passes at least 4 of 5 runs, and 41 of 45 runs pass.
CASE_BAR = 4
TOTAL_BAR = 41


def meets_bar(passed: dict[str, int], runs: int = 5) -> bool:
    """Whether per-case pass counts meet the bar; a case with no runs fails it."""
    every = all(passed.get(case, 0) >= CASE_BAR * runs / 5 for case in CASES)
    return every and sum(passed.get(case, 0) for case in CASES) >= TOTAL_BAR * runs / 5
