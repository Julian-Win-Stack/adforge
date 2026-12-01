"""Canonical script words shared by planning, evals and leading-word trimming."""

import difflib
import re
from collections.abc import Sequence


def leading_words(line: str, heard: Sequence[str]) -> int:
    """How many original words precede the line, allowing substitutions within it.

    Insertions or omissions within the line are not a leading false start. Normalized
    tokens keep their original word index so a written number's expansion cannot move
    the cut into a word.
    """
    tokens = [(token, at) for at, word in enumerate(heard) for token in tidy(word).split()]
    written = tidy(line).split()
    if not tokens or not written:
        return 0
    said = [token for token, _ in tokens]
    if len(said) > len(written) and said[-len(written) :] == written:
        return tokens[len(said) - len(written)][1]
    changes = difflib.SequenceMatcher(None, written, said, autojunk=False).get_opcodes()
    kind, _, _, _, past = changes[0]
    if kind != "insert" or past >= len(tokens):
        return 0
    rest = changes[1:]
    if not rest or rest[0][0] != "equal" or any(kind in {"insert", "delete"} for kind, *_ in rest):
        return 0
    return tokens[past][1]


_SMALL = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()


def _number_words(number: int) -> str:
    if number < 20:
        return _SMALL[number]
    if number < 100:
        tens, ones = divmod(number, 10)
        return _TENS[tens] + (f" {_SMALL[ones]}" if ones else "")
    for size, name in (
        (10**12, "trillion"),
        (10**9, "billion"),
        (10**6, "million"),
        (1000, "thousand"),
        (100, "hundred"),
    ):
        if number >= size:
            whole, rest = divmod(number, size)
            return f"{_number_words(whole)} {name}" + (f" {_number_words(rest)}" if rest else "")
    raise AssertionError("a nonnegative number always has words")


def tidy(text: str) -> str:
    """Canonical words, preserving names, quantities and claims."""

    def number(match: re.Match[str]) -> str:
        digits = match.group().replace(",", "")
        whole, dot, fraction = digits.partition(".")
        return _number_words(int(whole or "0")) + (
            " point " + " ".join(_SMALL[int(digit)] for digit in fraction) if dot else ""
        )

    # Only letter-to-letter hyphens are mere writing differences. Numeric operators,
    # fractions and ratios must survive so different quantities stay different.
    text = re.sub(r"(?<=[^\W\d_])[-–—](?=[^\W\d_])", " ", text)
    text = re.sub(r"(?<!\w)[−-](?=[$£€¥₹]?(?:\d|\.\d))", "minus ", text)
    for symbol, unit in (
        ("$", "dollars"),
        ("£", "pounds"),
        ("€", "euros"),
        ("¥", "yen"),
        ("₹", "rupees"),
    ):
        text = re.sub(re.escape(symbol) + r"(\d+(?:,\d{3})*(?:\.\d+)?)", rf"\1 {unit}", text)
    text = re.sub(r"\d+(?:,\d{3})*(?:\.\d+)?|\.\d+", number, text)
    text = text.replace("%", " percent ")
    return " ".join(re.findall(r"\w+|[^\w\s.,!?;\"'()\[\]{}…]", text.casefold()))


def end_card_words_problem(line: str, price: str, page_text: str) -> str | None:
    """Why an end card's line or price isn't the page's, or None: the line must be the
    page's own words, and a price given must be on the page."""
    page = tidy(page_text)
    line = line.strip()
    if not tidy(line):
        return "Give the end card one short line copied word for word from the page text."
    if not _has_words(page, tidy(line)):
        return (
            f"The end card line \"{line}\" isn't the page's own words: copy one short line "
            "word for word from the page text."
        )
    price = price.strip()
    if tidy(price) and not _price_on_page(price, page_text):
        return (
            f'The end card price "{price}" isn\'t on the page: write the price exactly as '
            "the page gives it, or leave it empty."
        )
    return None


_AMOUNT = r"\d+(?:,\d{3})*(?:\.\d+)?"


_CURRENCY_SIGNS = "$€£¥₹"


_PRICED = re.compile(
    rf"(?<![\d.,])(?:[{_CURRENCY_SIGNS}]\s*({_AMOUNT})|({_AMOUNT})\s*(?:[{_CURRENCY_SIGNS}]|[A-Z]{{3}}\b))"
)


_ANY_AMOUNT = re.compile(rf"(?<![\d.,]){_AMOUNT}(?![\d,]*\d)")


def _price_on_page(price: str, page_text: str) -> bool:
    """Whether `price` is on the page: its one amount is an amount of money the page gives,
    however the page writes its currency ("$24.00" and "24.00 USD" alike), or, for a price
    with no amount, its words are the page's."""
    amounts = _ANY_AMOUNT.findall(price)
    if not amounts:
        return _has_words(tidy(page_text), tidy(price))
    if len(amounts) > 1:
        return False
    priced = {_amount(before or after) for before, after in _PRICED.findall(page_text)}
    return _amount(amounts[0]) in priced


def _amount(written: str) -> float:
    return float(written.replace(",", ""))


def brand_missing(last_line: str, brand: str) -> str | None:
    """Why the last scene's line `last_line` doesn't say the ad's `brand`, or None: a blank
    brand, for a page whose text never writes one, is never checked (#423)."""
    if not brand.strip() or says_the_brand(last_line, brand):
        return None
    return f'The last scene\'s line must say the brand, "{brand.strip()}", in its casual ask.'


def brand_dropped(before: str, after: str, brand: str) -> str | None:
    """Why a change that made `after` the last scene's line, where it was `before`, dropped
    the ad's `brand` from it, or None. A plan whose last line didn't say it before the change
    is held only to what it kept, as a plan edit is (plan_rules.newly_broken)."""
    if brand_missing(before, brand) is not None:
        return None
    return brand_missing(after, brand)


def says_the_brand(line: str, brand: str) -> bool:
    """Whether `line` says `brand`, matched as jobs.script_words.tidy writes them."""
    return _has_words(tidy(line), tidy(brand))


def _has_words(text: str, words: str) -> bool:
    """Whether tidied `text` holds tidied `words` whole, never as part of a longer word."""
    return re.search(rf"(?<!\w){re.escape(words)}(?!\w)", text) is not None
