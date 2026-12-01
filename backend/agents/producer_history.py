"""Read pre-#826 Producer checkpoints without repeating their production amounts."""

import re

_AMOUNT = r"\$\d+(?:\.\d+)?"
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


def approval_question(text: str) -> str:
    """Restate old automatic approval questions without their estimates."""
    text = _VERSION_ESTIMATE.sub("", text)
    return _VOICE_ESTIMATE.sub(" Would you like me to go ahead?", text)


def step_answer(text: str) -> str:
    return _STEP_COST.sub(
        "", text.replace("what this try did, and its cost.", "what this try did.")
    )


def tool_answer(tool: str, text: str) -> str:
    """Keep old records intact and omit their code-generated amounts in model history."""
    if tool == "cost_so_far":
        return "Production amounts are recorded separately from the chat."
    if tool in ("remake_person", "use_version"):
        return approval_question(text).replace("cost_quote", "approval")
    if tool == "pass_note":
        return _TRY_COST.sub(r"\1", text)
    if tool == "read_earlier_call":
        header, separator, answer = text.partition("\n")
        if matched := _EARLIER_CALL.fullmatch(header):
            return header + separator + tool_answer(matched[1], answer)
    if pattern := _TOOL_COST.get(tool):
        return pattern.sub("", text)
    return text


def fold_line(tool: str, text: str) -> str:
    return tool_answer(tool, _FOLD_COST.sub(".", text))
