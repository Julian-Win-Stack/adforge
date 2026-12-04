"""Sentences in the Producer's reply that ask the shop owner for a go (#1181)."""

import re

# Only the shapes of a go ask: "say go", "reply go", "type go", "send go", "give me the go",
# "give us the go-ahead". Not "on the go", "give it a go", "the go-to gift" or "go with black".
_GO_ASK = re.compile(
    r"\b(?:say|reply|type|send)\s+(?:with\s+)?go(?![\w-])"
    r"|\bgive\s+(?:me|us)\s+(?:the|your)\s+go(?:-ahead)?(?![\w-])",
    re.IGNORECASE,
)
# A sentence ends at . ! or ? followed by a space or the line's end, so "$24.99" stays whole.
_SENTENCE = re.compile(r"\S.*?(?:[.!?]+(?=\s|$)|$)")


def asks_for_a_go(sentence: str) -> bool:
    """Whether `sentence` asks the owner to say, reply, type, send or give a go."""
    return bool(_GO_ASK.search(re.sub(r"[*_\"“”]", "", sentence)))


def without_go_asks(text: str) -> tuple[str, list[str]]:
    """`text` without each sentence that asks for a go or a line it leaves empty, and the
    sentences removed."""
    removed: list[str] = []
    lines: list[str] = []
    for line in text.split("\n"):
        asks = [sentence for sentence in _SENTENCE.findall(line) if asks_for_a_go(sentence)]
        if not asks:
            lines.append(line)
            continue
        for sentence in asks:
            line = line.replace(sentence, "", 1)
            removed.append(sentence.strip())
        if line.strip():
            lines.append(re.sub(r"  +", " ", line).rstrip())
    kept = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return kept, removed
