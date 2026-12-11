"""The first Ideas card's words, saved for the page while the Producer writes them (spec
#1567). Claude streams the show_plan_card call's input (`ToolSpec.streams_input`); each turn
in the chat's ideas wait gets a `CardWords` that turns the input so far into the owner's view
(`plan_card.writing_card`) and saves it on the Session, about once a second and once when the
input ends. The words go when the card is saved, and when the Producer stops without one. A
failure only loses the words: the turn and the card are never harmed."""

import logging
import threading
from time import monotonic
from typing import Any
from uuid import UUID

from django.conf import settings

from chat.models import Message, Session
from gateway.types import ToolInputSoFar
from jobs import notices
from jobs.models import PlanCard

logger = logging.getLogger(__name__)

SAVE_EVERY_SECONDS = 1.0
# The Ideas card tool (plan_card.ShowPlanCard), named here as plan_card needs the agent loop.
CARD_TOOL = "show_plan_card"


class CardWords:
    """Saves one turn's Ideas card words as they arrive, until `stop`."""

    def __init__(self, session_id: UUID) -> None:
        self._session_id = session_id
        self._saved_at: float | None = None
        self._stopped = False
        self._failed = False
        # The model call runs on its own thread, which may outlive a cut turn: a save never
        # lands after `stop`.
        self._lock = threading.Lock()

    def __call__(self, so_far: ToolInputSoFar) -> None:
        if so_far.tool != CARD_TOOL:
            return
        now = monotonic()
        if (
            not so_far.ended
            and self._saved_at is not None
            and now - self._saved_at < SAVE_EVERY_SECONDS
        ):
            return
        # Set before saving: while saves fail, the stream isn't slowed by one try a fragment.
        self._saved_at = now
        try:
            from .plan_card import writing_card

            card = writing_card(so_far.arguments, ended=so_far.ended)
            with self._lock:
                if self._stopped:
                    return
                _save(self._session_id, card)
        except Exception as error:
            self._not_saved(error)

    def stop(self) -> None:
        """Save nothing more: the turn is over."""
        with self._lock:
            self._stopped = True

    def _not_saved(self, error: Exception) -> None:
        if self._failed:
            return
        self._failed = True
        logger.warning("Couldn't save the Ideas card's words", exc_info=error)
        try:
            notices.record(
                Session.objects.get(pk=self._session_id),
                notices.CARD_WORDS_NOT_SAVED,
                f"The Ideas card's words couldn't be saved for the page as they were written: "
                f"{error!r}. The page waits for the whole card.",
                Message.Level.PROBLEM,
            )
        except Exception:
            logger.warning("Couldn't record that the card's words weren't saved", exc_info=True)


def _save(session_id: UUID, card: dict[str, Any]) -> None:
    Session.objects.filter(pk=session_id).update(ideas_card_words=card)


def for_turn(session: Session) -> CardWords | None:
    """A saver for this Producer turn's card words, while the chat has never had a card."""
    if not settings.LIVE_CARD_WORDS or PlanCard.objects.filter(session=session).exists():
        return None
    return CardWords(session.pk)


def clear(session_id: UUID) -> None:
    """Remove the saved words, if any. A failure is logged and left: the endpoint shows them
    only during the ideas wait."""
    try:
        Session.objects.filter(pk=session_id, ideas_card_words__isnull=False).update(
            ideas_card_words=None
        )
    except Exception:
        logger.warning("Couldn't clear the Ideas card's words", exc_info=True)
