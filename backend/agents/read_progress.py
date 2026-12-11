"""What a product page read has found so far, saved in Postgres the moment each fact is known
(spec #1567), so the chat's ideas wait can show it (chat/ideas_wait.py).

Saving never fails or slows the read: each write is one statement, a failed one is skipped,
and the first failure of a read is recorded with READ_PROGRESS_NOT_SAVED."""

import json
import logging
import threading
from typing import Any

from django.db import connection, transaction

from chat.models import Message, Session
from jobs import notices, page, page_text, photos
from jobs.work import Picked

from .models import ReadProgress, ToolCall

logger = logging.getLogger(__name__)

# The facts, by name, as ReadProgress.facts keeps them.
PAGE_DONE = "page_done"
NAME = "name"
TEXT_DONE = "text_done"
RATING = "rating"
REVIEWS = "reviews"
ON_PAGE = "on_page"
PICKED = "picked"
COLOURS = "colours"
OPTIONS = "options"
KEPT = "kept"
PHOTOS_DONE = "photos_done"


class Progress:
    """The facts of one page read, by its tool call, written from any thread."""

    def __init__(self, call: ToolCall) -> None:
        self._call_id = call.pk
        self._session_id = call.session_id
        # One notice a read: its threads share this.
        self._told = False
        self._told_lock = threading.Lock()
        # A read run again, as after a worker restart, starts from nothing found, so no step
        # shows a fact of the read before.
        try:
            _save(self._call_id, {}, replace=True)
        except Exception as error:
            self._failed(error)

    def note(self, **facts: Any) -> None:
        """Add `facts` to the read's, keeping the others."""
        try:
            _save(self._call_id, facts)
        except Exception as error:
            self._failed(error)

    def page_usable(self, product_page: page.ProductPage) -> None:
        self.note(**{PAGE_DONE: True, NAME: product_page.name})

    def filtered(self, filtered: page_text.FilteredPage) -> None:
        self.note(
            **{
                TEXT_DONE: True,
                RATING: filtered.selling_facts.get("rating", ""),
                REVIEWS: len(filtered.reviews),
            }
        )

    def marked(self, marks: dict[str, Any]) -> None:
        self.note(**{ON_PAGE: len(photos.numbered(marks))})

    def picked(self, picked: Picked) -> None:
        self.note(
            **{
                PICKED: None if picked.urls is None else len(picked.urls),
                COLOURS: list(picked.colours),
                OPTIONS: list(picked.options),
            }
        )

    def kept(self, count: int) -> None:
        self.note(**{KEPT: count})

    def photos_done(self) -> None:
        self.note(**{PHOTOS_DONE: True})

    def _failed(self, error: Exception) -> None:
        with self._told_lock:
            if self._told:
                return
            self._told = True
        try:
            notices.record(
                Session.objects.get(pk=self._session_id),
                notices.READ_PROGRESS_NOT_SAVED,
                f"Saving what the page read has found so far failed ({error}), so the ideas "
                "wait may show fewer steps; the read itself carried on.",
                Message.Level.PROBLEM,
            )
        except Exception:
            logger.exception("Read progress of call %s: the notice wasn't recorded", self._call_id)


def _save(call_id: int, facts: dict[str, Any], *, replace: bool = False) -> None:
    table = ReadProgress._meta.db_table
    kept = "EXCLUDED.facts" if replace else f"{table}.facts || EXCLUDED.facts"
    # One statement, so writes from the read's threads never undo each other.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} (call_id, facts, updated_at) VALUES (%s, %s::jsonb, now()) "
            f"ON CONFLICT (call_id) DO UPDATE SET facts = {kept}, "
            "updated_at = now()",
            [call_id, json.dumps(facts)],
        )


def facts_of(call: ToolCall) -> dict[str, Any]:
    """The facts saved for `call`'s read so far."""
    found = ReadProgress.objects.filter(call=call).values_list("facts", flat=True).first()
    return dict(found or {})
