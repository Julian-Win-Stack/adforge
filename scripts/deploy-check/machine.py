"""One machine's address and key, and requests to it that are each recorded."""

import http.client
import json
import ssl
import time
import urllib.request
from collections.abc import Callable, Collection, Iterable
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from record import Record, why_failed

# Well past the 90 s the door holds a request during a deploy, so a slow answer is timed.
GIVE_UP_SECONDS = 120
HERE = ("127.0.0.1", "localhost")


class Refused(Exception):
    """The robot can't start; the message says why."""


class Answer(NamedTuple):
    status: int
    headers: http.client.HTTPMessage
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


def address_of(given: str) -> str:
    """The machine's address from what was typed: its name, its page or its /api."""
    parts = urlsplit(given if "://" in given else f"https://{given}")
    if not parts.hostname or parts.scheme not in ("http", "https"):
        raise Refused(f"{given!r} is no machine's address.")
    if parts.scheme == "http" and parts.hostname not in HERE:
        raise Refused("The machine key only goes over https: give an https address.")
    return f"{parts.scheme}://{parts.netloc}"


def key_of(given: str) -> str:
    """The key as it goes in a header. A bad one is refused here, unshown: Python's own error
    for it prints it."""
    key = given.strip()
    if not key or not key.isascii() or not key.isprintable():
        raise Refused("ADFORGE_MACHINE_KEY is missing, or holds characters no key has.")
    return key


def proxy_for(address: str) -> str:
    """The proxy this computer uses to reach the machine, or blank for none."""
    if urllib.request.proxy_bypass(urlsplit(address).hostname or ""):
        return ""
    return urllib.request.getproxies().get("https", "")


class Machine:
    def __init__(self, address: str, key: str, record: Record | None = None) -> None:
        self.address = address
        self.key = key
        self.record = record

    def send(
        self,
        part: str,
        method: str,
        path: str,
        *,
        json_body: object = None,
        body: Iterable[bytes] | None = None,
        headers: dict[str, str] | None = None,
        signed: bool = True,
        expected: Collection[int] = (200,),
        may_be_slow: bool = False,
        wrong: Callable[[Answer], str] | None = None,
    ) -> Answer | None:
        """One request on a connection of its own, recorded. `wrong` says what is wrong with an
        answer whose status was expected, or blank. Gives the answer only when nothing failed."""
        sent = dict(headers or {})
        if signed:
            sent["Authorization"] = f"Bearer {self.key}"
        if json_body is not None:
            body = [json.dumps(json_body).encode()]
            sent |= {"Content-Type": "application/json", "Content-Length": str(len(body[0]))}
        began, answer, error = time.monotonic(), None, ""
        connection = self._connection()
        try:
            connection.request(method, path, body, sent)
            got = connection.getresponse()
            # An answer cut off before its end raises IncompleteRead.
            answer = Answer(got.status, got.headers, got.read())
        except (OSError, http.client.HTTPException) as failed:
            error = f"no answer ({type(failed).__name__}: {failed})"
        finally:
            connection.close()
        seconds = time.monotonic() - began
        status = answer.status if answer else None
        why = why_failed(status, seconds, error, expected=expected, may_be_slow=may_be_slow)
        if answer and answer.status in expected and wrong:
            try:
                why = wrong(answer) or why
            except (ValueError, LookupError, TypeError) as failed:
                why = f"gave an answer that can't be read ({type(failed).__name__}: {failed})"
        if self.record:
            self.record.request(part, method, path, status, seconds, why, may_be_slow=may_be_slow)
        return None if why else answer

    def _connection(self) -> http.client.HTTPConnection:
        """A new connection, through the proxy this computer is set to use, if any."""
        parts = urlsplit(self.address)
        host, port = parts.hostname or "", parts.port
        if parts.scheme == "http":
            return http.client.HTTPConnection(host, port or 80, timeout=GIVE_UP_SECONDS)
        secure = ssl.create_default_context()
        proxy = proxy_for(self.address)
        if not proxy:
            return http.client.HTTPSConnection(
                host, port or 443, timeout=GIVE_UP_SECONDS, context=secure
            )
        through = urlsplit(proxy)
        connection = http.client.HTTPSConnection(
            through.hostname or "", through.port, timeout=GIVE_UP_SECONDS, context=secure
        )
        connection.set_tunnel(host, port or 443)
        return connection
