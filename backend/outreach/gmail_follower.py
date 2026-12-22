"""Following the connected Gmail accounts (`manage.py follow_gmail`, a service of its own in
the compose files): each on a connection that stays open, on which Gmail says at once when an
email arrives, and which looks for itself every 30 seconds in case it didn't."""

import logging
import time
from threading import Thread

from django.db import close_old_connections

from . import gmail, mailboxes, sorting, tasks
from .models import Mailbox

logger = logging.getLogger(__name__)

CHECK_SECONDS = 30.0
# How often to see which accounts are connected: a new one is read within this long.
_LOOK_SECONDS = 3.0
_FIRST_WAIT = 5.0
_LONGEST_WAIT = 300.0
# After a refused sign-in. An account connected again doesn't wait for it.
_REFUSED_WAIT = 600.0


def follow_all() -> None:
    """Follow every connected account, for ever. An account connected again with another
    password is followed anew."""
    followers: dict[tuple[int, str], Thread] = {}
    while True:
        try:
            close_old_connections()
            connected = list(
                mailboxes.connected_gmail().values_list("pk", "app_password_encrypted")
            )
        except Exception:
            # The database is restarting, or its tables are still being made.
            logger.exception("Couldn't see which Gmail accounts are connected")
        else:
            followers = {one: thread for one, thread in followers.items() if thread.is_alive()}
            for one in connected:
                if one not in followers:
                    followers[one] = Thread(target=follow, args=one, daemon=True)
                    followers[one].start()
        time.sleep(_LOOK_SECONDS)


def follow(mailbox_id: int, saved: str) -> None:
    """Follow one account until it is removed or connected again. `saved` is its password as
    it is stored, encrypted: it changes when the account is connected again."""
    failures = 0
    while True:
        try:
            close_old_connections()
            mailbox = _still_connected(mailbox_id, saved)
            if mailbox is None:
                return
            with gmail.Inbox(mailbox.address, mailbox.app_password()) as inbox:
                while mailbox is not None:
                    gmail.take_in_new(mailbox, inbox)
                    if sorting.waiting().filter(thread__mailbox=mailbox).exists():
                        tasks.sort_and_answer_waiting()
                    failures = 0
                    inbox.wait_for_mail(CHECK_SECONDS)
                    close_old_connections()
                    mailbox = _still_connected(mailbox_id, saved)
                return
        except gmail.GmailRefused as error:
            logger.warning("Gmail refused mailbox %s: %s", mailbox_id, error)
            _say(mailbox_id, saved, str(error))
            wait = _REFUSED_WAIT
        except Exception as error:
            if not isinstance(error, gmail.GmailError):
                logger.exception("Following mailbox %s stopped", mailbox_id)
            failures += 1
            # Gmail closes a long-open connection now and then: only a second failure is news.
            if failures > 1:
                _say(mailbox_id, saved, f"{gmail.NOT_ANSWERING} AdForge keeps trying.")
            wait = min(_FIRST_WAIT * 2 ** (failures - 1), _LONGEST_WAIT)
        time.sleep(wait)


def _still_connected(mailbox_id: int, saved: str) -> Mailbox | None:
    return Mailbox.objects.filter(pk=mailbox_id, app_password_encrypted=saved).first()


def _say(mailbox_id: int, saved: str, problem: str) -> None:
    """Show on Connections why this account isn't read."""
    try:
        Mailbox.objects.filter(pk=mailbox_id, app_password_encrypted=saved).update(
            problem=problem[:300]
        )
    except Exception:
        logger.exception("Couldn't save what is wrong with mailbox %s", mailbox_id)
