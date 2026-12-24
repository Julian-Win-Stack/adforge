"""Julian's notes about a shop (ticket #2055, ADR 0060): what he told AdForge to change in its
email, or to know about it. A note stays with the shop. For the email it was typed for it wins
over his rules; for a later one it is background."""

from dataclasses import dataclass

from django.db.models import Max

from . import silence
from .models import Draft, OutreachMessage, ShopNote


@dataclass(frozen=True)
class Notes:
    """A shop's notes as one draft has them, each list oldest first."""

    older: list[ShopNote]
    for_this_email: list[ShopNote]


def of_draft(draft: Draft) -> Notes:
    """The notes of every thread with the draft's shop. One is for this email when Julian wrote
    none since, in the draft's thread or in the one the note was typed on. What an email he asked
    for is to do, and all he typed after it, stays for it whatever he writes meanwhile."""
    shops = silence.same_shop(draft.thread)
    his = OutreachMessage.objects.filter(thread__in=shops, sender=OutreachMessage.Sender.JULIAN)
    wrote = dict(his.values_list("thread").annotate(Max("at")))
    notes = Notes([], [])
    for note in ShopNote.objects.filter(thread__in=shops):
        emails = [wrote.get(draft.thread_id), wrote.get(note.thread_id)]
        spent = any(at is not None and note.at <= at for at in emails)
        if draft.kind == Draft.Kind.ASKED_FOR and note.at >= draft.made_at:
            spent = False
        (notes.older if spent else notes.for_this_email).append(note)
    return notes
