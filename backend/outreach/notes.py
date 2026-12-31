"""Julian's notes about a shop (ticket #2055, ADR 0060): what he told AdForge to change in its
email, or to know about it. A note stays with the shop. For the email it was typed for it wins
over his rules; for a later one it is background."""

from dataclasses import dataclass

from .models import Draft, OutreachMessage, ShopNote
from .shop_records import ShopRecords


@dataclass(frozen=True)
class Notes:
    """A shop's notes as one draft has them, each list oldest first."""

    older: list[ShopNote]
    for_this_email: list[ShopNote]


def of_draft(draft: Draft, records: ShopRecords | None = None) -> Notes:
    """The notes of every thread with the draft's shop. One is for this email when Julian wrote
    none since, in the draft's thread or in the one the note was typed on. What an email he asked
    for is to do, and all he typed after it, stays for it whatever he writes meanwhile."""
    records = records or ShopRecords([draft.thread])
    # When he last wrote in each thread: the emails come oldest first.
    wrote = {
        email.thread_id: email.at
        for email in records.emails(draft.thread)
        if email.sender == OutreachMessage.Sender.JULIAN
    }
    notes = Notes([], [])
    for note in records.notes(draft.thread):
        emails = [wrote.get(draft.thread_id), wrote.get(note.thread_id)]
        spent = any(at is not None and note.at <= at for at in emails)
        if draft.kind == Draft.Kind.ASKED_FOR and note.at >= draft.made_at:
            spent = False
        (notes.older if spent else notes.for_this_email).append(note)
    return notes
