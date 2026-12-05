"""The shop owner puts a scene's version in the ad from its card (clip version picker, Julian
2026-10-29 22:16). Code swaps it in, for nothing (jobs/card_versions.py), leaves the producer
one system note saying so, and wakes it to read it; before the producer reads the note, code
assembles the ad again with the swap once an ad has been shown, and the note says how that
went. The producer takes no step for the swap: it only tells the shop owner."""

from collections import defaultdict

from django.db import transaction

from chat.models import Session
from jobs import card_versions
from jobs.card_versions import CantUse
from jobs.models import Scene

from .loop import unread_swap_notes
from .models import SystemNote
from .producer import assembled_again


def use(session: Session, scene: int, number: int, *, ad: int = 1) -> Scene:
    """Put scene `scene`'s version `number` in the ad, as the shop owner tapped on its card,
    tell the producer and wake it. Refuses with CantUse, saying why, as card_versions.use
    does, and a scene the ad hasn't got."""
    from .tasks import wake_producer

    found = Scene.objects.filter(
        job__session=session, job__dropped_at__isnull=True, job__number=ad, number=scene
    ).first()
    if found is None:
        raise CantUse(f"This ad has no scene {scene}.")
    with transaction.atomic():
        gone = card_versions.use(found, number)
        target = (
            f"ad {ad}, scene {scene}"
            if session.jobs.exclude(number=ad).exists()
            else f"scene {scene}"
        )
        SystemNote.objects.create(
            session=session,
            ad=ad,
            kind=SystemNote.Kind.VERSION_USED,
            text=(
                f"The shop owner put {target}'s v{number} in the ad from the scene's card, "
                f"so it is the scene's clip now, as {gone.version.label}. No new clip was made "
                "or judged. It is done. Don't swap it again."
            ),
        )
        wake_producer(str(session.pk))
    return found


def assemble_after_swaps(session: Session) -> None:
    """Once an ad has been shown, assemble it again with the versions the shop owner swapped
    in from the cards since the producer last read, and add how it went to the newest note of
    them, for the producer to tell the shop owner. Nothing to do when no swap waits, or the ad
    was already assembled for them."""
    by_ad: dict[int, list[SystemNote]] = defaultdict(list)
    for note in unread_swap_notes(session).filter(assembled=False).order_by("created_at", "id"):
        # Old card swaps always belonged to ad 1.
        by_ad[note.ad or 1].append(note)
    for number, notes in by_ad.items():
        *earlier, newest = notes
        newest.text += assembled_again(session, session.jobs.filter(number=number).first())
        with transaction.atomic():
            if earlier:
                SystemNote.objects.filter(pk__in=[note.pk for note in earlier]).update(
                    assembled=True
                )
            newest.assembled = True
            newest.save(update_fields=["text", "assembled"])
