"""Read old saved runs whose model copied sentences from the page."""

import difflib
import re

from jobs.page_text import IMAGE, LINK

# How alike a copied sentence and a page sentence must be, from 0 to 1, to count as the
# same sentence with small changes, such as a fixed typo. The page's sentence is kept.
NEAR = 0.85
# How many page sentences, those sharing the most words with a copied one, are compared
# with it closely.
CANDIDATES = 25
# A run of text with no full stop, such as a list joined by spaces, is cut near this many
# characters, so a sentence copied from inside it can be matched.
LONGEST_SENTENCE = 300
# Bits shorter than this, normalised, aren't sentences: "Size:", "$34", "Add to cart".
SHORTEST_SENTENCE = 12


def markdown_to_text(markdown: str) -> str:
    """Markdown as plain text: images gone, links as their words, no headings, bullets,
    table rules, emphasis or escapes."""
    markdown = IMAGE.sub(" ", markdown)
    markdown = LINK.sub(r"\1", markdown)
    markdown = re.sub(r"<[^>]+>", " ", markdown)
    markdown = re.sub(r"^\s{0,3}#{1,6}\s*", "", markdown, flags=re.M)
    markdown = re.sub(r"^\s*[-*+]\s+|^\s*\d+\.\s+", "", markdown, flags=re.M)
    markdown = re.sub(r"^\s*\|?[\s:|-]+\|?\s*$", "", markdown, flags=re.M)
    markdown = markdown.replace("|", "\n")
    markdown = re.sub(r"[*_`~]{1,3}", "", markdown)
    markdown = re.sub(r"\\([^\w\s])", r"\1", markdown)
    return re.sub(r"\\\s*$", "", markdown, flags=re.M)


def norm(text: str) -> str:
    """Text as it is compared: lower case, curly quotes made straight, no punctuation, one
    space between words."""
    text = IMAGE.sub(" ", text)
    text = LINK.sub(r"\1", text)
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text.casefold())).strip()


def sentences(text: str) -> list[str]:
    """`text` split into sentences, at . ! ? and line breaks. A long run with no full stop
    is cut at a space near LONGEST_SENTENCE characters; bits too short to be a sentence go."""
    found = []
    for piece in re.split(r"(?<=[.!?])\s+|\n+", text):
        piece = piece.strip()
        while len(piece) > LONGEST_SENTENCE:
            cut = piece.rfind(" ", 0, LONGEST_SENTENCE)
            cut = cut if cut > LONGEST_SENTENCE // 2 else LONGEST_SENTENCE
            found.append(piece[:cut].strip())
            piece = piece[cut:].strip()
        found.append(piece)
    return [sentence for sentence in found if len(norm(sentence)) >= SHORTEST_SENTENCE]


def match_back(passages: list[str], page: str) -> list[str]:
    """The sentences of the copied `passages` that are on `page`, the page's plain text, in
    the order copied, each once. A sentence found on the page as it is is kept; one at least
    NEAR like a page sentence is kept as the page wrote it; anything else is dropped."""
    page_norm = norm(page)
    pool = sentences(page)
    pool_norm = [norm(sentence) for sentence in pool]
    pool_words = [set(sentence.split()) for sentence in pool_norm]
    kept: list[str] = []
    for passage in passages:
        for sentence in sentences(markdown_to_text(passage)):
            copied = norm(sentence)
            if copied in page_norm:
                found = sentence
            else:
                words = set(copied.split())
                likeliest = sorted(range(len(pool)), key=lambda i: -len(words & pool_words[i]))
                score, best = max(
                    (
                        (difflib.SequenceMatcher(None, copied, pool_norm[i]).ratio(), i)
                        for i in likeliest[:CANDIDATES]
                    ),
                    key=lambda compared: compared[0],
                    default=(0.0, -1),
                )
                if score < NEAR:
                    continue
                found = pool[best]
            if found not in kept:
                kept.append(found)
    return kept
