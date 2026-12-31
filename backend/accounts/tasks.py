from celery import shared_task
from django.contrib.auth.models import User

from . import ad_limit


@shared_task
def mail_money_stop(user_id: int) -> None:
    """Emails staff that the account reached its money limit (accounts/ad_limit.py)."""
    owner = User.objects.filter(pk=user_id).first()
    if owner is not None:
        ad_limit.mail_staff(owner)


@shared_task
def mail_card_added(card_id: int) -> None:
    """Tells staff a shop added a card (accounts/founding_offer.py)."""
    from . import founding_offer
    from .models import Card

    card = Card.objects.select_related("user").filter(pk=card_id).first()
    if card is not None:
        founding_offer.mail_staff_card_added(card)


@shared_task
def mail_card_removed(user_id: int, stripe_took_it_off: bool) -> None:
    """Tells staff a shop removed its own card (accounts/founding_offer.py)."""
    from . import founding_offer

    user = User.objects.filter(pk=user_id).first()
    if user is not None:
        founding_offer.mail_staff_card_removed(user, stripe_took_it_off)


@shared_task
def mail_receipt(card_id: int) -> None:
    """Sends the shop its receipt for a charge (accounts/founding_offer.py)."""
    from . import founding_offer
    from .models import Card

    card = Card.objects.select_related("user").filter(pk=card_id).first()
    if card is not None:
        founding_offer.mail_receipt(card)


@shared_task
def charge_the_cards(run: str | None = None, card_ids: list[int] | None = None) -> None:
    """Charges every card on file once (staff pressed Charge the cards, starting `run`), or
    only the cards named (a card saved after launch) (accounts/founding_offer.py)."""
    from . import founding_offer

    founding_offer.charge_the_cards(run, card_ids)


@shared_task
def mail_failed_charge(card_id: int) -> None:
    """Tells the shop its charge failed (accounts/founding_offer.py)."""
    from . import founding_offer
    from .models import Card

    card = Card.objects.select_related("user", "page").filter(pk=card_id).first()
    if card is not None:
        founding_offer.mail_failed_charge(card)


@shared_task
def mail_make_your_account(card_id: int) -> None:
    """Tells a shop whose card waits for an account to make it (accounts/founding_offer.py)."""
    from . import founding_offer
    from .models import Card

    card = Card.objects.filter(pk=card_id).first()
    if card is not None:
        founding_offer.mail_make_your_account(card)


@shared_task
def make_founder_video(video_id: int) -> None:
    """Makes the copy shops play of an uploaded founder video (accounts/founder_video.py)."""
    from . import founder_video

    founder_video.make(video_id)
