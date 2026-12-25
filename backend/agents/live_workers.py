"""Which Celery workers are alive, so one that starts beside another leaves its work alone.

Each worker's main process holds one Postgres lock, shared with the other workers, on a
connection of its own. Postgres lets go of it when that process ends, however it ends, and not
before: a worker told to stop still holds it while it finishes its tasks. Nothing is kept under
a worker's name, so a container that starts again after a crash finds nothing of its own.
"""

import logging
import threading
import time

from django.db import connection
from django.db.backends.base.base import BaseDatabaseWrapper

logger = logging.getLogger(__name__)

# A two-key advisory lock (key, 0). Its first key is used nowhere else: see jobs/job_locks.py
# and gateway/service_limits.py for the others.
ALIVE_LOCK = 2066
# How often the lock's connection is checked, and how long between tries to open it again.
_CHECK_SECONDS = 1
# Longer than a live worker whose connection dropped takes to hold its lock again. A starting
# worker waits this long before it asks who is alive, so it never takes that worker for dead.
TAKE_BACK_SECONDS = 4
# How long a starting worker waits for its lock before it gives up on knowing who is alive.
_WAIT_SECONDS = 60

_said = threading.Event()
# The Postgres process on the other end of this worker's own lock connection.
_own_connection: int | None = None


def say_this_worker_is_alive() -> bool:
    """Count as alive from now until this process ends. False when Postgres didn't take it in
    time; it is still tried until it does. Call it once, from the worker's main process."""
    threading.Thread(target=_stay_alive, name="worker-alive", daemon=True).start()
    return _said.wait(_WAIT_SECONDS)


def another_is_alive() -> bool:
    """Whether a worker other than this one runs now, one finishing its last tasks included."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted"
            " AND objsubid = 2 AND classid = %s::oid AND pid IS DISTINCT FROM %s AND database ="
            " (SELECT oid FROM pg_database WHERE datname = current_database()))",
            [ALIVE_LOCK, _own_connection],
        )
        return bool(cursor.fetchone()[0])


def _stay_alive() -> None:
    """Hold the lock for as long as the process runs, taking it again at once if it drops."""
    while True:
        held = False
        # Not this thread's usual connection, which other code may close.
        own = connection.copy()
        try:
            _hold_the_lock(own)
            held = True
            _said.set()
            while True:
                time.sleep(_CHECK_SECONDS)
                with own.cursor() as cursor:
                    cursor.execute("SELECT 1")
        except Exception:
            logger.warning("Lost the lock that says this worker is alive", exc_info=True)
        finally:
            own.close()
        if not held:
            time.sleep(_CHECK_SECONDS)


def _hold_the_lock(own: BaseDatabaseWrapper) -> None:
    global _own_connection
    with own.cursor() as cursor:
        # A machine or network that dies without a goodbye is noticed in about 10 s, not hours.
        cursor.execute("SET tcp_keepalives_idle = 4")
        cursor.execute("SET tcp_keepalives_interval = 2")
        cursor.execute("SET tcp_keepalives_count = 3")
        cursor.execute("SELECT pg_backend_pid()")
        _own_connection = cursor.fetchone()[0]
        cursor.execute("SELECT pg_advisory_lock_shared(%s, 0)", [ALIVE_LOCK])
