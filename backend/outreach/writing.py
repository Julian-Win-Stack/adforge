"""Julian's words and rules for emails to shops ("How I write to shops", spec #2012)."""

import re

from .models import WritingRules

# Julian approved these words on Dec 22 2026. Code fills in the two placeholders.
AUTOMATIC_REPLY = """\
Hi,

Thank you. I'll send your video here in this thread.

If you don't want to wait, you can make one yourself right now, free: [their link]

Your [product] is already filled in. One tap and it makes the ad for you.

Julian"""


_THEIR_LINK = re.compile(re.escape("[their link]"), re.IGNORECASE)
_PRODUCT = re.compile(re.escape("[product]"), re.IGNORECASE)


def filled(text: str, *, their_link: str, product: str) -> str:
    """The words with the shop's own link and product put in."""
    # As functions, so that nothing in a product's name is read as a pattern.
    return _THEIR_LINK.sub(lambda _: their_link, _PRODUCT.sub(lambda _: product, text))


def names_product(text: str) -> bool:
    return bool(_PRODUCT.search(text))


def writing_rules(kind: WritingRules.Kind) -> WritingRules:
    """The box for this kind of email. A box starts with all four (migration 0001); a database
    emptied since gets the starting text back on first read."""
    text = AUTOMATIC_REPLY if kind == WritingRules.Kind.AUTOMATIC_REPLY else ""
    rules, _ = WritingRules.objects.get_or_create(kind=kind, defaults={"text": text})
    return rules
