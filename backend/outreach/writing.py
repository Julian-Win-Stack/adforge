"""Julian's words and rules for emails to shops ("How I write to shops", spec #2012)."""

import re

from django.utils import timezone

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
- Tell them they can do the same for any of their products and that making their first ad is \
free, with their link.
- Then say, on a line of its own: to download it, they add a card, and nothing is charged for at \
least 14 days.
- Short. No "I hope this finds you well".
- Never name the tools the videos are made with.

Example
Hi Tom,

Here's your video: [video link]

All I did was paste your product link. The AI picked the idea, filmed it and added the music. \
It took about 2 minutes of my time.

You can do the same for any of your products. Making your first ad is free: [their link]

To download it, you add a card. Nothing is charged for at least 14 days.

Julian"""

UNCLEAR_REPLY = """\
Rules
- Answer their question first, plainly.
- If they ask the price: you can make your first ad for free. After that it is $20 for one \
month of unlimited videos, charged once. It doesn't renew: they pay again only if they buy \
another month in the app.
- If they ask about downloading a video: downloading needs a card on file. Nothing is charged \
for at least 14 days, and I email them before any charge. Then it is $20 once, for one month of \
unlimited videos, and it doesn't renew.
- Never name the tools the videos are made with or say how they are made.
- End with their link: [their link]"""

# Lines Julian approved for the boxes above (spec #2052).
ASKED_FOR = """\
Rules
- Short. No "I hope this finds you well".
- If they ask the price: you can make your first ad for free. After that it is $20 for one \
month of unlimited videos, charged once. It doesn't renew: they pay again only if they buy \
another month in the app.
- If they ask about downloading a video: downloading needs a card on file. Nothing is charged \
for at least 14 days, and I email them before any charge. Then it is $20 once, for one month of \
unlimited videos, and it doesn't renew.
- Never name the tools the videos are made with or say how they are made."""

# The answers are Julian's own words from the spec, with the one he was offered added.
FOLLOW_UP = """\
Rules
- Ask which answer is closest, with a letter for each, so that one letter is enough to answer.
- Offer "Haven't had time to look yet" only when the facts say they have not watched.
- Always offer "They're good, I just haven't posted yet".
- Letter the answers A, B, C and so on, with no letter left out.
- Say "it" and "the ad" when they got one video.
- Plain text, short, no links.
- Never name the tools the videos are made with or say how they are made.

Example
Hi,

A quick one about the video ads I sent you. Which is closest?

A: Haven't had time to look yet
B: I watched them, but the ads weren't good enough
C: The ads were fine, I just don't need more video ads
D: I'd use the app, but $20 for one month of unlimited usage is too much
E: They're good, I just haven't posted yet

One letter is all I need. Thank you!
Julian"""

# The follow-up AdForge sends by itself, in Julian's words of Dec 30 2026, word for word.
_LETTERS = "ABCDE"


def automatic_follow_up(*, watched: bool, several: bool, price: int) -> str:
    if several:
        ads, them, were = "ads", "them", "were"
        good = "They're good, I just haven't posted them yet"
    else:
        ads, them, were = "ad", "it", "was"
        good = "It's good, I just haven't posted it yet"
    answers = [
        f"Haven't watched {them} yet",
        f"Watched {them}, the {ads} {were}n't good enough",
        f"The {ads} {were} fine, I just don't need video ads",
        f"${price} is too much (tell me and I'll give you a discount)",
        good,
    ][1 if watched else 0 :]
    lettered = "\n".join(
        f"{letter}: {answer}" for letter, answer in zip(_LETTERS, answers, strict=False)
    )
    return (
        f"Hi,\n\nIt's Julian, I made the video {ads} I sent you. Was something off with {them}?"
        "\n\nPlease just reply with a letter. You can be "
        "harsh, I'm building this alone and I truly want to understand you."
        f"\n\n{lettered}\n\nJulian"
    )


STARTING = {
    WritingRules.Kind.AUTOMATIC_REPLY: AUTOMATIC_REPLY,
    WritingRules.Kind.VIDEO_READY: VIDEO_READY,
    WritingRules.Kind.FOLLOW_UP: FOLLOW_UP,
    WritingRules.Kind.UNCLEAR_REPLY: UNCLEAR_REPLY,
    WritingRules.Kind.ASKED_FOR: ASKED_FOR,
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
    """The box for this kind of email. Each starts with its words (migrations 0001, 0007, 0009,
    0015 to 0017, 0023); a database emptied since gets the starting text back on first read."""
    rules, _ = WritingRules.objects.get_or_create(
        kind=kind, defaults={"text": STARTING.get(kind, "")}
    )
    return rules


def save_box(kind: WritingRules.Kind, text: str) -> bool:
    """Save the box's words, and say if they are others than before. Refused (ValidationError)
    when the automatic reply lost the shop's link."""
    rules = writing_rules(kind)
    text = text.replace("\r\n", "\n").strip()
    if text == rules.text:
        return False
    rules.text, rules.changed_at = text, timezone.now()
    rules.clean()
    rules.save()
    return True
