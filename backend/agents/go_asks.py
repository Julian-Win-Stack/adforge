"""Sentences in the Producer's reply that ask the shop owner for a go (#1181)."""

import re

# A verb the owner would act on, at most three words, then "go" or "go-ahead" as a word of
# its own: "say go", "give me the go", "give me the go-ahead". Not "goodbye" or "go-to".
_GO_ASK = re.compile(
    r"\b(?:say|reply|type|send|give|tell|answer)\b(?:\s+[\w’']+){0,3}?\s+go(?:-ahead)?(?![\w-])",
    re.IGNORECASE,
)
# A sentence with its ending punctuation, or the rest of a line that has none.
_SENTENCE = re.compile(r"[^.!?\n]+[.!?]*")


def asks_for_a_go(sentence: str) -> bool:
    """Whether `sentence` asks the owner to say, reply, type, send or give a go."""
    return bool(_GO_ASK.search(re.sub(r"[*_\"“”]", "", sentence)))


def without_go_asks(text: str) -> tuple[str, list[str]]:
    """`text` without each sentence that asks for a go or a line it leaves empty, and the
    sentences removed."""
    removed: list[str] = []
    lines: list[str] = []
    for line in text.split("\n"):
        asks = [s for s in _SENTENCE.findall(line) if s.strip() and asks_for_a_go(s)]
        if not asks:
            lines.append(line)
            continue
        for sentence in asks:
            line = line.replace(sentence, "", 1)
            removed.append(sentence.strip())
        if line.strip():
            lines.append(line.rstrip())
    kept = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return kept, removed
