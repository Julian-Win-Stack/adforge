"""Julian's words and rules for emails to shops ("How I write to shops", spec #2012)."""

from .models import WritingRules

# Julian approved these words on Dec 22 2026. Code fills in the two placeholders.
AUTOMATIC_REPLY = """\
Hi,

Thank you. I'll send your video here in this thread.

If you don't want to wait, you can make one yourself right now, free: [their link]

Your [product] is already filled in. One tap and it makes the ad for you.

Julian"""


def writing_rules(kind: WritingRules.Kind) -> WritingRules:
    """The box for this kind of email. A box starts with all four (migration 0001); a database
    emptied since gets the starting text back on first read."""
    text = AUTOMATIC_REPLY if kind == WritingRules.Kind.AUTOMATIC_REPLY else ""
    rules, _ = WritingRules.objects.get_or_create(kind=kind, defaults={"text": text})
    return rules
