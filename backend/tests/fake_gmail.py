"""A Gmail account on this machine: enough of its IMAP (with Gmail's own search words) and SMTP
for outreach/gmail.py. It keeps every command it was given and every email it was asked to
open, so that a test can say what was never asked for."""

import re
import socketserver
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from email.utils import parseaddr

ADDRESS = "jo.sender@gmail.example"
PASSWORD = "abcdefghijklmnop"


@dataclass
class Mail:
    uid: int
    thread: int
    raw: bytes
    labels: str
    at: datetime

    def says(self, phrase: str) -> bool:
        """Gmail finds whole words only: "video ad" is not in "3 video ads"."""
        return not phrase or bool(
            re.search(rf"\b{phrase}\b", " ".join(self.raw.decode().split()).lower())
        )

    def is_from(self, sender: str) -> bool:
        address = parseaddr(message_from_bytes(self.raw)["From"])[1]
        return address == sender or re.split("[@.]", address)[-len(sender.split(".")) :] == (
            sender.split(".")
        )


@dataclass
class FakeGmail:
    mails: list[Mail] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    opened: list[int] = field(default_factory=list)
    refusal: str = ""
    smtp_answer: str = "250 2.0.0 OK"
    hides_all_mail: bool = False
    # Emails Gmail won't hand over.
    stuck: set[int] = field(default_factory=set)
    numbering: int = 7
    # Called when someone starts to wait for mail (IDLE): what arrives meanwhile.
    while_waiting: Callable[[], object] | None = None
    imap_url: str = ""
    smtp_url: str = ""

    def put(
        self,
        thread: int,
        sender: str,
        to: str,
        text: str,
        *,
        headers: str = "",
        labels: str | None = None,
        subject: str = "Blue lamp",
        kind: str = "text/plain",
    ) -> Mail:
        uid = len(self.mails) + 1
        raw = (
            f"From: {sender}\nTo: {to}\nSubject: {subject}\nMessage-ID: <{uid}@mail.example>\n"
            f"{headers}Content-Type: {kind}; charset=utf-8\n\n{text}"
        ).replace("\n", "\r\n")
        mine = parseaddr(sender)[1] == ADDRESS
        shown = labels if labels is not None else (r'"\\Sent"' if mine else r'"\\Inbox"')
        at = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=60 - uid)
        self.mails.append(Mail(uid, thread, raw.encode(), shown, at))
        return self.mails[-1]

    def sent(self, raw: bytes) -> None:
        """What Gmail does with an email it sends: into Sent, in the thread it answers."""
        answers = message_from_bytes(raw)["In-Reply-To"]
        thread = next((m.thread for m in self.mails if answers.encode() in m.raw), 999)
        at = datetime.now(UTC).replace(microsecond=0)
        self.mails.append(Mail(len(self.mails) + 1, thread, raw, r'"\\Sent"', at))


class _Imap(socketserver.StreamRequestHandler):
    server: _Server

    def say(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self) -> None:
        self.say("* OK ready")
        while line := self.rfile.readline().decode().rstrip("\r\n"):
            tag, _, asked = line.partition(" ")
            gmail = self.server.gmail
            gmail.commands.append(asked)
            name, _, rest = asked.partition(" ")
            if name == "UID":
                name, _, rest = rest.partition(" ")
            answer = getattr(self, name.lower())(gmail, rest) or "OK done"
            self.say(f"{tag} {answer}")

    def capability(self, gmail: FakeGmail, rest: str) -> None:
        self.say("* CAPABILITY IMAP4rev1 IDLE X-GM-EXT-1")

    def login(self, gmail: FakeGmail, rest: str) -> str | None:
        if gmail.refusal:
            return f"NO {gmail.refusal}"
        if rest.replace('"', "") != f"{ADDRESS} {PASSWORD}":
            return "NO [AUTHENTICATIONFAILED] Invalid credentials (Failure)"
        return None

    def list(self, gmail: FakeGmail, rest: str) -> None:
        self.say(r'* LIST (\HasNoChildren) "/" "INBOX"')
        if not gmail.hides_all_mail:
            self.say(r'* LIST (\All \HasNoChildren) "/" "[Gmail]/Alle Nachrichten"')

    def examine(self, gmail: FakeGmail, rest: str) -> str:
        assert rest == '"[Gmail]/Alle Nachrichten"'
        self.say(f"* {len(gmail.mails)} EXISTS")
        self.say(f"* OK [UIDVALIDITY {gmail.numbering}] UIDs valid.")
        self.say(f"* OK [UIDNEXT {len(gmail.mails) + 1}] Predicted next UID.")
        return "OK [READ-ONLY] selected"

    def search(self, gmail: FakeGmail, rest: str) -> None:
        kind, _, words = rest.partition(" ")
        if kind == "X-GM-THRID":
            found = [m for m in gmail.mails if m.thread == int(words)]
        elif shops := re.fullmatch(r'"\{((?:from:\S+ ?)+)\} after:(\d+)"', words):
            found = [
                m
                for m in gmail.mails
                if any(m.is_from(one.removeprefix("from:")) for one in shops[1].split())
                and m.at.timestamp() > int(shops[2])
            ]
        else:
            asked = re.fullmatch(r'"in:sent(?: \{(.+)\})?(?: after:(\d+))?"', words)
            assert asked, words
            # Every email says nothing.
            phrases = re.findall(r'\\"(.+?)\\"', asked[1]) if asked[1] else [""]
            since = int(asked[2] or 0)
            found = [
                m
                for m in gmail.mails
                if "Sent" in m.labels
                and any(m.says(phrase) for phrase in phrases)
                and m.at.timestamp() > since
            ]
        self.say(f"* SEARCH {' '.join(str(m.uid) for m in found)}")

    def fetch(self, gmail: FakeGmail, rest: str) -> str | None:
        uids, _, wanted = rest.partition(" ")
        numbers: set[int] = set()
        for part in uids.split(","):
            first, _, last = part.partition(":")
            numbers |= set(range(int(first), int(last or first) + 1))
        for mail in [m for m in gmail.mails if m.uid in numbers]:
            if wanted == "(X-GM-THRID)":
                self.say(f"* {mail.uid} FETCH (X-GM-THRID {mail.thread} UID {mail.uid})")
                continue
            if mail.uid in gmail.stuck:
                return "NO [SERVERBUG] Some messages could not be FETCHed (Failure)"
            if "HEADER.FIELDS" in wanted:
                answers = message_from_bytes(mail.raw)["In-Reply-To"]
                line = f"In-Reply-To: {answers}\r\n\r\n" if answers else "\r\n"
                section = "BODY[HEADER.FIELDS (IN-REPLY-TO)]"
                self.say(f"* {mail.uid} FETCH (UID {mail.uid} {section} {{{len(line)}}}")
                self.wfile.write(line.encode() + b")\r\n")
                continue
            gmail.opened.append(mail.uid)
            at = mail.at.strftime("%d-%b-%Y %H:%M:%S +0000")
            self.wfile.write(
                f"* {mail.uid} FETCH (X-GM-MSGID {mail.uid} X-GM-LABELS ({mail.labels}) "
                f'UID {mail.uid} INTERNALDATE "{at}" BODY[]<0> {{{len(mail.raw)}}}\r\n'.encode()
                + mail.raw
                + b")\r\n"
            )
        return None

    def idle(self, gmail: FakeGmail, rest: str) -> None:
        self.say("+ idling")
        if gmail.while_waiting:
            gmail.while_waiting()
            self.say(f"* {len(gmail.mails)} EXISTS")
        assert self.rfile.readline().strip() == b"DONE"


class _Smtp(socketserver.StreamRequestHandler):
    server: _Server

    def say(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self) -> None:
        gmail = self.server.gmail
        self.say("220 ready")
        while line := self.rfile.readline().decode().rstrip("\r\n"):
            name = line.partition(" ")[0].upper()
            if name == "EHLO":
                self.say("250-here")
                self.say("250 AUTH PLAIN")
            elif name == "AUTH":
                refused = "535 5.7.8 Username and Password not accepted"
                self.say(refused if gmail.refusal else "235 Accepted")
            elif name == "DATA":
                self.say("354 go on")
                lines = []
                while (part := self.rfile.readline()) != b".\r\n":
                    lines.append(part[1:] if part.startswith(b"..") else part)
                if not gmail.smtp_answer:
                    return
                if gmail.smtp_answer.startswith("250"):
                    gmail.sent(b"".join(lines))
                self.say(gmail.smtp_answer)
            else:
                self.say("250 OK")


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, handler: type[socketserver.BaseRequestHandler], gmail: FakeGmail) -> None:
        self.gmail = gmail
        super().__init__(("127.0.0.1", 0), handler)
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()


def start(gmail: FakeGmail) -> Callable[[], None]:
    """Run it, with its two addresses set on it. Call what comes back to stop it."""
    servers = [_Server(_Imap, gmail), _Server(_Smtp, gmail)]
    gmail.imap_url, gmail.smtp_url = (
        f"{kind}://127.0.0.1:{server.server_address[1]}"
        for kind, server in zip(("imap", "smtp"), servers, strict=True)
    )

    def stop() -> None:
        for server in servers:
            server.shutdown()
            server.server_close()

    return stop
