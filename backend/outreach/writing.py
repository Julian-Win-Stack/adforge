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

# The words the other boxes start with, approved by Julian on Dec 22 2026 (ticket #2020).
VIDEO_READY = """\
Rules
- Start with their name if they signed with one.
- Answer anything they asked, in one line.
- Give the video link.
- Say how little it took: only the product link was pasted, the AI did the rest, about \
2 minutes of my time.
- Tell them they can do the same for any of their products, the first one is free, \
with their link.
- Short. No "I hope this finds you well".
- Never name the tools the videos are made with.

Example
Hi Tom,

Here's your video: [video link]

All I did was paste your product link. The AI picked the idea, filmed it and added the music. \
It took about 2 minutes of my time.

You can do the same for any of your products. Your first one is free: [their link]

Julian"""

UNCLEAR_REPLY = """\
Rules
- Answer their question first, plainly.
- If they ask the price: the first ad is free, then $20 a month for unlimited use.
- Never name the tools the videos are made with or say how they are made.
- End with their link: [their link]"""

STARTING = {
    WritingRules.Kind.AUTOMATIC_REPLY: AUTOMATIC_REPLY,
    WritingRules.Kind.VIDEO_READY: VIDEO_READY,
    WritingRules.Kind.UNCLEAR_REPLY: UNCLEAR_REPLY,
}

_THEIR_LINK = re.compile(re.escape("[their link]"), re.IGNORECASE)
_PRODUCT = re.compile(re.escape("[product]"), re.IGNORECASE)


def filled(text: str, *, their_link: str, product: str) -> str:
    """The words with the shop's own link and product put in."""
    # As functions, so that nothing in a product's name is read as a pattern.
    return _THEIR_LINK.sub(lambda _: their_link, _PRODUCT.sub(lambda _: product, text))


def names_product(text: str) -> bool:
    return bool(_PRODUCT.search(text))


def writing_rules(kind: WritingRules.Kind) -> WritingRules:
    """The box for this kind of email. A box starts with all four (migrations 0001 and 0007);
    a database emptied since gets the starting text back on first read."""
    rules, _ = WritingRules.objects.get_or_create(
        kind=kind, defaults={"text": STARTING.get(kind, "")}
    )
    return rules
