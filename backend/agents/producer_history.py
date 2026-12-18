"""Read older Producer checkpoints with current facts and guidance."""

import re

from .models import SystemNote

_AMOUNT = r"\$\d+(?:\.\d+)?"
_PRODUCTION = (
    r"(?:(?:the|this|your) (?:ad(?: version \d+)?|assembly|clip|change|refilm|voice change)\b"
    r"|scene \d+\b|(?:re)?filming(?: (?:the|this) (?:ad|clip|scene))?\b)"
)
_PRODUCTION_TOPIC = re.compile(_PRODUCTION, re.IGNORECASE)
_REPORTED_AMOUNT = rf"(?:{_AMOUNT}|nothing)(?: (?:in total|so far|for this try))?"
_EXPLICIT_COST = re.compile(
    rf"(?:{_PRODUCTION} (?:has |had )?cost(?:s)? |"
    rf"(?:the|your) (?:production |ad )?total (?:is|was|came to) ){_REPORTED_AMOUNT}\.?",
    re.IGNORECASE,
)
_FOLLOWUP_COST = re.compile(rf"(?:it|that) (?:has |had )?cost {_REPORTED_AMOUNT}\.?", re.IGNORECASE)
_RUNNING_TOTAL = re.compile(
    rf"(?:it|that) (?:has |had )?cost {_AMOUNT} (?:so far|in total)\.?", re.IGNORECASE
)
_COST_ASIDE = re.compile(rf"[;,] {_FOLLOWUP_COST.pattern}$", re.IGNORECASE)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])(\s+)")
_VERSION_ESTIMATE = re.compile(
    rf" Filming it again costs about {_AMOUNT} for one try; "
    r"pictures, checks and retries may add to it\."
)
_VOICE_ESTIMATE = re.compile(
    rf" The estimated clip cost is {_AMOUNT} for one try per scene; "
    r"pictures, checks and retries can add to it\. Do you agree to that cost\?"
)
_STEP_COST = re.compile(rf"(?<=\.) It cost {_AMOUNT}\.")
_FOLD_COST = re.compile(rf"(?<=\)); cost {_AMOUNT}\.$")
_TRY_COST = re.compile(rf"^(Try \d+:[^\n]*) · {_AMOUNT}$", re.MULTILINE)
_ASSEMBLY_COST = re.compile(
    rf" The changes since ad version \d+ cost {_AMOUNT}:"
    r" tell the shop owner in one line what changed and what it cost\."
)
_TOOL_COST = {
    "read_page": re.compile(rf"(?<=\.) Reading it cost {_AMOUNT}\.(?= The ad has)"),
    "plan_ad": re.compile(rf"(?<=\.) Planning it cost {_AMOUNT}\.(?=\n)"),
    "create_music": re.compile(rf"(?<=\.) Making it cost {_AMOUNT}\.$"),
    "assemble_ad": _ASSEMBLY_COST,
    "set_place": _STEP_COST,
    "read_ad": re.compile(rf"^Its finished work cost {_AMOUNT}\.\n?", re.MULTILINE),
}
_EARLIER_CALL = re.compile(r"Your (\w+) call answered:")
_OLD_OWNER_QUESTION_HANDOFF = re.compile(
    r"If they answer with a photo or a video, call pass_note for scene \d+ "
    r"with its instruction and checked owner quotes\."
)
_OLD_PAUSED_HANDOFF = re.compile(
    r"then waits for you to carry it on with pass_note for scene (\d+), "
    r"with your instruction and checked owner quotes"
)
_OLD_STEP_HANDOFF = re.compile(
    r"After the shop owner's message, call pass_note for scene (\d+) to carry it on, or leave it\."
)
_OLD_RESTART_HANDOFF = re.compile(r"Start it again with start_scene_agent for scene (\d+),")
_OLD_RECOVERY_INSTRUCTION = (
    " Give this scene one different idea through pass_note, owner_asked false; "
    "after its one extra run, finish with the clip or the automatic talking recovery."
)
CUSTOMER_VIDEO_WORDS_HEADING = "What people say in videos from customer sections:"
_SALE_FACT_SECTION = re.compile(
    r"(\nRating:\n[^\n]*)\nSale price ends:\n.*?"
    r"(?=\n(?:Shop logo:|Reviews \(buyers' words,|The page's videos are still being watched\."
    r"|Moments in the product videos:|What the shop says in its product videos:"
    rf"|{re.escape(CUSTOMER_VIDEO_WORDS_HEADING)}"
    r"|The product library is shown on sheets\.|No library pictures at or after number "
    r"|Library pictures that couldn't be loaded:|There are \d+ more library pictures\.)|\Z)",
    re.DOTALL,
)
_OLD_TRY_GUIDANCE = {
    "Tell the owner what was tried, how it went and what it cost.": (
        "Tell the owner what was tried and how it went."
    ),
    "Tell the owner what is still wrong, what this try did, and its cost.": (
        "Tell the owner what is still wrong and what this try did."
    ),
    "A free reset is unavailable for ": "Reset is unavailable for ",
}
_OLD_SYSTEM_NOTES: dict[str, dict[str, str]] = {
    SystemNote.Kind.PAUSED: {
        "Every tool that costs money answers paused until they write.": (
            "Tools that start new work answer paused until they write."
        ),
        "Cancelled before a worker took them, so nothing was made or paid for: ": (
            "Cancelled before a worker took them: "
        ),
        # Before the hold (spec #1183) the note promised the owner's next message ended the
        # pause; what is on hold now is said by the newer notes and refusals.
        " Tools that start new work answer paused until they write.": "",
        " After their message, call again the tools still needed.": "",
    },
    SystemNote.Kind.NOTE_PHOTO: {
        "hand each scene its note with pass_note.": (
            "name each photo's library item in draw_scene_picture picks for its scene."
        ),
        "hand any photo's scene its note with pass_note.": (
            "name each photo's library item in draw_scene_picture picks for its scene."
        ),
    },
    SystemNote.Kind.NOTE_WAITING: {
        "then pass it again with pass_note yourself.": (
            "then use file_scene_change to record the owner's change before drawing or filming."
        ),
    },
    SystemNote.Kind.VERSION_USED: {
        ": nothing was made, judged or paid for. It is done: don't swap it again.": (
            ". No new clip was made or judged. It is done. Don't swap it again."
        ),
        "what changed: it cost nothing.": "what changed.",
    },
}


def approval_question(text: str) -> str:
    """Restate old automatic approval questions without their estimates."""
    text = _VERSION_ESTIMATE.sub("", text)
    return _VOICE_ESTIMATE.sub(" Would you like me to go ahead?", text)


def agent_reply(text: str) -> str:
    """Omit reported production amounts from a previous reply given to the model."""
    text = approval_question(text).replace(
        "The voice change or the scenes being filmed changed since that quote. "
        "Here is the updated price. ",
        "The proposed voice change or the scenes being filmed have changed. ",
    )
    parts = _SENTENCE_BREAK.split(text)
    kept: list[str] = []
    about_production = False
    for index in range(0, len(parts), 2):
        sentence = parts[index]
        if (
            _EXPLICIT_COST.fullmatch(sentence)
            or _RUNNING_TOTAL.fullmatch(sentence)
            or (about_production and _FOLLOWUP_COST.fullmatch(sentence))
        ):
            continue
        about_production = _PRODUCTION_TOPIC.match(sentence) is not None
        if about_production:
            sentence = _COST_ASIDE.sub(".", sentence)
        if index and kept:
            kept.append(parts[index - 1])
        kept.append(sentence)
    remaining = "".join(kept)
    return remaining or ("I can tell you about the ad and what changed." if text else "")


def system_note(note: SystemNote) -> str:
    text = note.text
    if note.kind == SystemNote.Kind.AGENT_ASKED:
        return _OLD_OWNER_QUESTION_HANDOFF.sub(
            "If they answer with a photo or a video, use add_to_library to save the reference. "
            "If the owner requests a specific change, use file_scene_change before making it.",
            text.replace(", and keeps filming its tries meanwhile", ""),
        )
    for old, new in _OLD_SYSTEM_NOTES.get(note.kind, {}).items():
        text = text.replace(old, new)
    if note.kind == SystemNote.Kind.PAUSED:
        text = _OLD_PAUSED_HANDOFF.sub(
            r"then waits for the owner to resume before you continue work on scene \1", text
        )
    return text


def step_answer(text: str) -> str:
    text = _STEP_COST.sub("", _try_guidance(text)).replace(
        "Respect the owner’s pause and paid-change consent; otherwise continue",
        "Respect the owner’s pause and ask for agreement before changing the voice or "
        "refilming an old version. Otherwise continue",
    )
    text = text.replace(_OLD_RECOVERY_INSTRUCTION, "").replace(
        "new one with start_scene_agent.", "new one with the Producer's scene tools."
    )
    text = _OLD_STEP_HANDOFF.sub(
        r"When the owner resumes, continue with the current scene tools for scene \1, or leave it.",
        text,
    )
    return _OLD_RESTART_HANDOFF.sub(r"Use the current tools to make scene \1 again,", text)


def _try_guidance(text: str) -> str:
    for old, new in _OLD_TRY_GUIDANCE.items():
        text = text.replace(old, new)
    return text


def tool_answer(tool: str, text: str) -> str:
    """Keep old records intact while updating what the model gets from them."""
    if tool == "cost_so_far":
        return "Production amounts are recorded separately from the chat."
    if tool in ("remake_person", "use_version"):
        return (
            approval_question(text)
            .replace("Nothing changed or paid for.", "Nothing changed.")
            .replace("Here is the updated price. ", "")
            .replace("cost_quote", "approval")
        )
    if tool == "start_scene_agent":
        return text.replace("how it ended and what it cost.", "how it ended.")
    if tool == "pass_note":
        return _TRY_COST.sub(r"\1", _try_guidance(text))
    if tool == "read_earlier_call":
        header, separator, answer = text.partition("\n")
        if matched := _EARLIER_CALL.fullmatch(header):
            return header + separator + tool_answer(matched[1], answer)
    if tool in ("read_page", "see_page", "use_photos", "see"):
        # Old page views before branding put the sale facts straight before reviews or media.
        text = _SALE_FACT_SECTION.sub(r"\1", text)
    if pattern := _TOOL_COST.get(tool):
        return pattern.sub("", text)
    return text


def fold_line(tool: str, text: str) -> str:
    return tool_answer(tool, _FOLD_COST.sub(".", text))
