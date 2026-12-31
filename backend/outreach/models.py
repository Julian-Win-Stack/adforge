"""What the outreach work (spec #2012) keeps: the mailboxes Julian writes to shops from, each
email conversation with a shop, the shop's own link, the emails waiting for him to press
Send, his rules for writing them, the ads AdForge makes for shops by itself, and the switches of
what it does by itself."""

import logging
from base64 import urlsafe_b64encode

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q, QuerySet
from django.db.models.functions import Lower, Now
from django.utils import timezone
from django.utils.crypto import salted_hmac

from accounts.models import new_token

logger = logging.getLogger(__name__)


def _password_lock() -> Fernet:
    """What app passwords are encrypted with: a key made from the server's secret."""
    key = salted_hmac("outreach.Mailbox", "app password", algorithm="sha256").digest()
    return Fernet(urlsafe_b64encode(key))


class Mailbox(models.Model):
    """Where outreach emails go out from and come back to: Instantly (one row, whatever
    number of inboxes it sends from) or one Gmail account."""

    class Kind(models.TextChoices):
        INSTANTLY = "instantly", "Instantly"
        GMAIL = "gmail", "Gmail"

    kind = models.CharField(max_length=10, choices=Kind.choices)
    address = models.EmailField(blank=True, help_text="The Gmail address. Blank for Instantly.")
    # Written with set_app_password and read with app_password() only, so that a serializer,
    # a log line or repr that takes every field still never holds the password itself.
    app_password_encrypted = models.TextField(blank=True, editable=False)
    last_checked_at = models.DateTimeField(
        null=True, blank=True, help_text="When it was last looked at for new replies."
    )
    read_up_to = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text="The newest email taken in, by when Instantly got it. A check goes on from "
        "here. Blank: none yet.",
    )
    # Gmail only: every email has a number, counted up. A check goes on from next_uid, which
    # holds for as long as Gmail keeps the same numbering (uid_validity).
    uid_validity = models.BigIntegerField(null=True, blank=True, editable=False)
    next_uid = models.BigIntegerField(null=True, blank=True, editable=False)
    # Gmail only: until then a shop's no can sit in a thread not taken in yet.
    all_searched_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text="When all of its mail had been searched for outreach threads. Blank: not yet.",
    )
    # Gmail only (gmail.py, "Replies outside their thread").
    replies_searched_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text="When its mail was last searched for shops' replies in Gmail threads of their "
        "own. Blank: never.",
    )
    sender_name = models.CharField(
        max_length=200, blank=True, help_text="The name his emails from this Gmail account carry."
    )
    problem = models.CharField(
        max_length=300, blank=True, help_text="Why a Gmail account isn't read. Blank: it is."
    )

    class Meta:
        verbose_name_plural = "mailboxes"
        constraints = [
            # Also keeps Instantly to one row: its address is always blank.
            models.UniqueConstraint("kind", Lower("address"), name="one_mailbox_per_address"),
            models.CheckConstraint(
                condition=Q(kind="instantly", address="") | (Q(kind="gmail") & ~Q(address="")),
                name="only_gmail_mailbox_has_address",
            ),
        ]

    def __str__(self) -> str:
        return self.address or self.get_kind_display()

    def set_app_password(self, password: str) -> None:
        """Keep the Gmail app password, encrypted; blank forgets it. The caller saves."""
        self.app_password_encrypted = (
            _password_lock().encrypt(password.encode()).decode() if password else ""
        )

    def app_password(self) -> str:
        """The Gmail app password, for signing in to Gmail and nothing else. Blank when there
        is none, or when the server's secret changed since it was saved: connect again."""
        if not self.app_password_encrypted:
            return ""
        try:
            return _password_lock().decrypt(self.app_password_encrypted.encode()).decode()
        except InvalidToken:
            logger.warning(
                "The app password of mailbox %s can't be read: connect it again", self.pk
            )
            return ""


class OutreachThread(models.Model):
    """One email conversation with one shop, in Instantly or Gmail."""

    class Pile(models.TextChoices):
        NOT_SORTED = "not_sorted", "Not sorted"
        YES = "yes", "Clear yes"
        NO = "no", "No"
        MACHINE = "machine", "Machine reply"
        OTHER = "other", "Anything else"

    # Kept while it has threads: they hold which shops must never be written to again.
    mailbox = models.ForeignKey(Mailbox, on_delete=models.PROTECT, related_name="threads")
    external_id = models.CharField(
        max_length=255, help_text="The thread's own id in Instantly or Gmail."
    )
    inbox = models.EmailField(
        blank=True,
        help_text="The address Julian's emails in it go out from: one of Instantly's inboxes, "
        "or the Gmail address.",
    )
    shop_email = models.EmailField(db_index=True)
    shop_name = models.CharField(max_length=200, blank=True)
    website = models.CharField(
        max_length=255, blank=True, help_text="The shop's domain. Blank when not known."
    )
    product_name = models.CharField(
        max_length=300, blank=True, help_text="The rough product name in Julian's first email."
    )
    open_url = models.URLField(
        max_length=1000,
        blank=True,
        help_text="Where Open thread goes: Instantly, or the Gmail thread with "
        "the shop's newest email.",
    )
    subject = models.CharField(
        max_length=998, blank=True, help_text="A reply goes out under the same subject."
    )
    pile = models.CharField(max_length=10, choices=Pile.choices, default=Pile.NOT_SORTED)
    never_write = models.BooleanField(
        default=False, help_text="The shop said no: nothing is sent to it or drafted for it."
    )
    auto_replied_at = models.DateTimeField(
        null=True, blank=True, help_text="When the automatic reply went. Blank: it never did."
    )
    time_zone = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_default="",
        help_text="The shop's time zone (shop_time.py). Blank: not looked up yet, or not known.",
    )
    time_zone_tries = models.PositiveSmallIntegerField(
        default=0,
        db_default=0,
        editable=False,
        help_text="How many times in a row its store didn't answer when asked. 0: it did, or "
        "the time zone is settled without it.",
    )
    time_zone_looked_at = models.DateTimeField(
        null=True, blank=True, editable=False, help_text="When its time zone was looked up."
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["mailbox", "external_id"], name="one_outreach_thread_per_external_id"
            )
        ]

    def __str__(self) -> str:
        return self.shop_name or self.shop_email


class SideThread(models.Model):
    """Another Gmail thread of the same conversation: a helpdesk's answer doesn't say which email
    it answers, so Gmail puts it in a thread of its own. Its emails are kept in the shop's
    OutreachThread, and an answer to one of them goes out in this one."""

    mailbox = models.ForeignKey(Mailbox, on_delete=models.PROTECT, related_name="side_threads")
    external_id = models.CharField(max_length=255, help_text="The thread's own id in Gmail.")
    thread = models.ForeignKey(
        OutreachThread, on_delete=models.CASCADE, related_name="side_threads"
    )
    subject = models.CharField(
        max_length=998, blank=True, help_text="An answer in it goes out under this subject."
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["mailbox", "external_id"], name="one_side_thread_per_external_id"
            )
        ]

    def __str__(self) -> str:
        return f"{self.thread}, {self.subject}"


class OutreachMessage(models.Model):
    """One email of an outreach thread."""

    class Sender(models.TextChoices):
        SHOP = "shop", "The shop"
        JULIAN = "julian", "Julian"

    thread = models.ForeignKey(OutreachThread, on_delete=models.CASCADE, related_name="messages")
    external_id = models.CharField(
        max_length=998, help_text="The email's own id in Instantly, or its Message-ID."
    )
    side_thread = models.ForeignKey(
        SideThread,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="messages",
        help_text="The other Gmail thread it sits in. Blank: the thread's own.",
    )
    sender = models.CharField(max_length=10, choices=Sender.choices)
    text = models.TextField(blank=True)
    at = models.DateTimeField()
    pile = models.CharField(
        max_length=10,
        choices=OutreachThread.Pile.choices,
        blank=True,
        help_text="What the shop's email was sorted into. Blank on Julian's own.",
    )
    interest = models.FloatField(
        null=True,
        blank=True,
        help_text="Instantly's own interest label (ai_interest_value): -1 is not interested.",
    )
    answer_due_since = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        editable=False,
        help_text="When the sorter found this clear yes. Blank once the automatic reply to it "
        "went or was turned down (automatic_reply.py).",
    )
    ad_due_since = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        editable=False,
        help_text="When the sorter found that the shop wants its video. Blank once AdForge "
        "started its ad, or turned that down (automatic_ads.py).",
    )
    ad_search_since = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text="When the shop's product was first searched for, for its automatic ad.",
    )
    answer_to = models.EmailField(
        blank=True,
        help_text="Gmail only: where an answer to the shop's email goes. Blank when nobody "
        "reads one there.",
    )
    letter = models.CharField(
        max_length=1, blank=True, help_text="The letter the shop answered a follow-up with."
    )
    letter_says = models.CharField(
        max_length=300, blank=True, help_text="The words of that answer in the follow-up."
    )
    links_checked_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text="Julian's only: when it was looked through for another shop's link "
        "(wrong_links.py).",
    )

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            # The same email read twice (pushed to us, then found by a check) is kept once.
            models.UniqueConstraint(
                fields=["thread", "external_id"], name="one_outreach_message_per_external_id"
            ),
            # So looking for emails still to sort never finds one of Julian's.
            models.CheckConstraint(
                condition=Q(sender="julian", pile="") | (Q(sender="shop") & ~Q(pile="")),
                name="only_shop_message_has_pile",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_sender_display()}, {self.at:%Y-%m-%d %H:%M}"


class EmailToRetry(models.Model):
    """An email a check couldn't take in, or only in part, put aside so that it holds up none
    behind it. It is tried again every 10 minutes and leaves once it is kept."""

    mailbox = models.ForeignKey(Mailbox, on_delete=models.CASCADE, related_name="to_retry")
    external_id = models.CharField(max_length=998, help_text="The email's own id there.")
    since = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name_plural = "emails to retry"
        constraints = [
            models.UniqueConstraint(fields=["mailbox", "external_id"], name="one_retry_per_email")
        ]

    def __str__(self) -> str:
        return self.external_id


class ShopLink(models.Model):
    """The shop's own link (`/start/<token>`): it opens a page with the shop's product filled
    in, and signs whoever holds it into the one account it made. It never expires; staff can
    switch it off."""

    class Search(models.TextChoices):
        LOOKING = "looking", "Looking"
        FOUND = "found", "Found"
        NOT_FOUND = "not_found", "Not found"

    token = models.CharField(max_length=64, unique=True, default=new_token, editable=False)
    # One link per thread: a switched-off link is switched back on, never replaced, so a shop
    # doesn't end up with two accounts.
    thread = models.OneToOneField(
        OutreachThread, on_delete=models.SET_NULL, null=True, blank=True, related_name="shop_link"
    )
    shop_name = models.CharField(max_length=200)
    email = models.EmailField(help_text="Where the shop's ads are saved under.")
    other_email = models.EmailField(
        blank=True, help_text="The other spelling, kept when the shop fixed a mistyped email."
    )
    email_typed = models.BooleanField(
        default=False,
        help_text="The shop typed another email than the one the link was sent to, so nobody has "
        "shown it is theirs.",
    )
    product_page = models.URLField(max_length=2000, blank=True)
    product_name = models.CharField(max_length=300, blank=True)
    product_photo = models.URLField(max_length=2000, blank=True)
    product_search = models.CharField(max_length=10, choices=Search.choices, default=Search.LOOKING)
    made_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(
        null=True,
        blank=True,
        default=timezone.now,
        help_text="When the shop got it. Blank: only a draft holds it, and that is not sent yet.",
    )
    opened_at = models.DateTimeField(
        null=True, blank=True, help_text="When the shop first opened it."
    )
    started_at = models.DateTimeField(
        null=True, blank=True, help_text="When the shop first pressed Make my ad."
    )
    account = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shop_link",
        help_text="The account this link made, the only one it signs anyone into.",
    )
    switched_off_at = models.DateTimeField(
        null=True, blank=True, help_text="When staff switched it off. Blank while it works."
    )
    # Staff lock it after it was emailed to another shop (link_lock.py, ADR 0067).
    locked_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Since when it asks for the shop's email before it opens. Blank: it doesn't.",
    )
    lock_from = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When it was first emailed to another shop. A browser that opened it before "
        "then still gets in while it is locked.",
    )

    def __str__(self) -> str:
        return self.shop_name

    @property
    def reached(self) -> bool:
        """Whether the shop has it, and not only a draft."""
        return bool(self.sent_at or self.opened_at)

    @property
    def taken_over(self) -> bool:
        """The account is a typed email's, and that email's owner has since set a password: only
        an invite or a reset link mailed there can. It is theirs now, not the link's."""
        return self.email_typed and self.account is not None and self.account.has_usable_password()


class WrongLink(models.Model):
    """One shop's link found in Julian's email to another (wrong_links.py): the shop's own link,
    or a video of its chat. It is a line on To send until he dismisses it."""

    message = models.ForeignKey(
        OutreachMessage, on_delete=models.CASCADE, related_name="wrong_links"
    )
    # One of the two.
    shop_link = models.ForeignKey(
        ShopLink, on_delete=models.CASCADE, null=True, blank=True, related_name="wrong_links"
    )
    shared_video = models.ForeignKey(
        "chat.SharedVideo", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    shop = models.CharField(max_length=254, help_text="The shop the link belongs to.")
    found_at = models.DateTimeField(default=timezone.now)
    dismissed_at = models.DateTimeField(
        null=True, blank=True, help_text="When staff took its line off To send."
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["message", "shop_link"], name="one_wrong_shop_link_per_email"
            ),
            models.UniqueConstraint(
                fields=["message", "shared_video"], name="one_wrong_video_per_email"
            ),
            models.CheckConstraint(
                condition=Q(shop_link=None, shared_video__isnull=False)
                | Q(shop_link__isnull=False, shared_video=None),
                name="wrong_link_is_one_kind",
            ),
        ]

    def __str__(self) -> str:
        return f"The link of {self.shop}, sent to {self.message.thread}"


class ShopChat(models.Model):
    """What staff decided about one chat they made for a shop. Which shop a chat is for is
    otherwise worked out each time (chats.py), so most chats have no row here."""

    class LeftOut(models.TextChoices):
        NOT_PICKED = "not_picked", "Another chat was picked"
        SKIPPED = "skipped", "Its email was skipped"

    session = models.OneToOneField(
        "chat.Session", on_delete=models.CASCADE, related_name="shop_chat"
    )
    thread = models.ForeignKey(
        OutreachThread,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        help_text="The shop staff picked by hand. Blank: worked out from the chat.",
    )
    left_out = models.CharField(
        max_length=10,
        choices=LeftOut.choices,
        blank=True,
        help_text="Why the chat's ads are left out of the shop's email, until Ready to send is "
        "taken off and put back. Blank: they are not.",
    )

    def __str__(self) -> str:
        return str(self.session)


class Draft(models.Model):
    """An email to a shop that waits on To send until Julian presses Send (drafts.py). A video
    owed and a product page not found have no text: they ask him to make the shop's video."""

    class Kind(models.TextChoices):
        VIDEO_READY = "video_ready", "Video ready"
        UNCLEAR_REPLY = "unclear_reply", "Answer to an unclear reply"
        FOLLOW_UP = "follow_up", "Follow-up"
        ASKED_FOR = "asked_for", "An email you asked for"
        VIDEO_OWED = "video_owed", "Video owed"
        NO_PAGE = "no_page", "No product page found"

    # The kinds that are no email.
    WORDLESS = (Kind.VIDEO_OWED, Kind.NO_PAGE)

    class State(models.TextChoices):
        WAITING = "waiting", "Waiting"
        SENT = "sent", "Sent"
        SKIPPED = "skipped", "Skipped"
        # A video email in Julian's own words whose chat isn't ready now. It waits again once
        # the same chat is (drafts.py:_start_video).
        PUT_AWAY = "put_away", "Put away"

    thread = models.ForeignKey(OutreachThread, on_delete=models.CASCADE, related_name="drafts")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    text = models.TextField(blank=True)
    state = models.CharField(max_length=10, choices=State.choices, default=State.WAITING)
    made_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True, blank=True)
    automatic = models.BooleanField(
        default=False,
        db_default=False,
        help_text="AdForge sent it by itself (automatic_follow_up.py), with no press of Send.",
    )
    sessions = models.ManyToManyField(
        "chat.Session",
        blank=True,
        related_name="shop_drafts",
        help_text="Video ready only: the chats whose finished ads are in it.",
    )
    videos = models.JSONField(
        default=list,
        blank=True,
        help_text="Video ready only: each ad's video in it, as {file, link}, in the email's "
        "order. The link is blank until the email is written.",
    )
    picked = models.BooleanField(
        default=False, help_text="Julian picked its chats, from more than one ready."
    )
    write_due_since = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Since when it waits to be written, or written again. Blank: it is written.",
    )
    changes_text = models.BooleanField(
        default=False,
        editable=False,
        help_text="It is written again for a new note: from the text as it stands, not afresh.",
    )
    written_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When its words were last written, by AdForge or by Julian.",
    )
    written_late = models.BooleanField(
        default=False,
        help_text="The shop had waited too long for it when it was written, so it says sorry.",
    )
    last_message = models.ForeignKey(
        OutreachMessage,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The thread's newest email when it was written, or skipped.",
    )
    edited_at = models.DateTimeField(
        null=True, blank=True, help_text="When Julian last changed the text. Blank: he didn't."
    )
    problem = models.CharField(
        max_length=300, blank=True, help_text="Why the written text can't be sent as it is."
    )
    send_began_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When Send was pressed. Kept while nobody knows if the email went.",
    )
    send_problem = models.CharField(
        max_length=300, blank=True, help_text="Why the last Send failed, or may have."
    )
    sends = models.JSONField(
        default=list,
        blank=True,
        help_text="What each Send that went, or may have, sent, as {text, at}. The text above "
        "can be changed after one.",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["thread", "kind"],
                condition=Q(state="waiting"),
                name="one_waiting_draft_per_thread_and_kind",
            )
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()}, {self.get_state_display().lower()}"


class ShopNote(models.Model):
    """What Julian told AdForge about one shop, typed on a row of To send or on the Shops page.
    It stays for the shop's later emails too (notes.py)."""

    thread = models.ForeignKey(OutreachThread, on_delete=models.CASCADE, related_name="notes")
    text = models.TextField()
    at = models.DateTimeField(default=timezone.now)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return self.text[:80]


class WritingRules(models.Model):
    """One box of "How I write to shops". The automatic reply's box is sent word for word;
    the others hold rules and examples for the model that writes the drafts. Read it through
    outreach.writing.writing_rules()."""

    class Kind(models.TextChoices):
        AUTOMATIC_REPLY = "automatic_reply", 'Automatic reply to a "yes"'
        VIDEO_READY = "video_ready", "Email with the video link"
        FOLLOW_UP = "follow_up", "Follow-up after 3 days of silence"
        UNCLEAR_REPLY = "unclear_reply", "Answer to an unclear reply"
        ASKED_FOR = "asked_for", "An email you ask for"

    kind = models.CharField(max_length=20, choices=Kind.choices, unique=True)
    text = models.TextField(blank=True)
    saved_at = models.DateTimeField(auto_now=True)
    changed_at = models.DateTimeField(
        default=timezone.now, help_text="When Julian last saved other words than there were."
    )

    class Meta:
        verbose_name_plural = "writing rules"

    def __str__(self) -> str:
        return self.get_kind_display()

    def clean(self) -> None:
        """The automatic reply goes out word for word, so it must carry the shop's link."""
        if self.kind == self.Kind.AUTOMATIC_REPLY and "[their link]" not in self.text.lower():
            raise ValidationError({"text": "The link is missing: put [their link] in the text."})


class AutomaticAd(models.Model):
    """The one ad AdForge started by itself for a shop (automatic_ads.py). The row stays for
    good, also when its chat is deleted: a shop never gets a second one."""

    thread = models.ForeignKey(OutreachThread, on_delete=models.PROTECT, related_name="+")
    shop_email = models.EmailField(help_text="Whose ad it is, in small letters.")
    session = models.OneToOneField(
        "chat.Session", on_delete=models.SET_NULL, null=True, related_name="automatic_ad"
    )
    started_at = models.DateTimeField(default=timezone.now)
    cards_answered = models.PositiveSmallIntegerField(default=0)
    questions_answered = models.PositiveSmallIntegerField(default=0)
    taken_over_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When staff wrote or pressed something in its chat. AdForge answers nothing "
        "there from then on.",
    )
    cost_paused_at = models.DateTimeField(
        null=True, blank=True, help_text="When AdForge paused its chat for what it cost."
    )
    needs = models.CharField(
        max_length=300, blank=True, help_text="Why it needs a person. Blank: it doesn't."
    )
    finished_at = models.DateTimeField(
        null=True, blank=True, help_text="When its ad was finished, or its chat was gone."
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("shop_email"), name="one_automatic_ad_per_shop")
        ]

    def __str__(self) -> str:
        return self.shop_email

    @classmethod
    def under_way(cls) -> QuerySet[AutomaticAd]:
        """The ads that are not finished, but the ones whose chat staff gave a status: how it
        stands is theirs to say from then on."""
        return cls.objects.filter(
            finished_at=None, session__isnull=False, session__deleted_at=None
        ).exclude(session__staff_note__statuses__isnull=False)


class LoweredInbox(models.Model):
    """An Instantly inbox whose campaigns got a lower daily limit for one day (inbox_limits.py).
    Kept from before Instantly is asked until the old limit is back."""

    inbox = models.EmailField(unique=True)
    day = models.DateField(help_text="The day it is lowered for, Pacific.")
    usual = models.PositiveIntegerField(
        null=True, help_text="The limit to put back. Blank: it had none."
    )
    limit = models.PositiveIntegerField(
        null=True, help_text="The limit Instantly has, as far as we know."
    )
    asked_for = models.PositiveIntegerField(
        null=True, help_text="The limit asked for, until Instantly says it took it."
    )

    def __str__(self) -> str:
        return f"{self.inbox}: {self.limit}, usually {self.usual}"


class OutreachSettings(models.Model):
    """The switches of what AdForge does by itself, and Julian's number of hours for a late
    email. One row, read through current(); no deploy changes it."""

    automatic_reply_on_since = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the automatic reply was turned on. Blank: it is off. A reply that came "
        "before this time is never answered by itself.",
    )
    automatic_ads_on_since = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When making the ad by itself was turned on. Blank: it is off. A shop whose "
        "reply came before this time gets no ad by itself.",
    )
    automatic_ads_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who turned it on: the ads' chats are theirs.",
    )
    # On from the day it was built (Julian, Dec 30 2026), unlike the two above.
    automatic_follow_ups_on_since = models.DateTimeField(
        null=True,
        blank=True,
        default=timezone.now,
        db_default=Now(),
        help_text="When the automatic follow-up was turned on. Blank: it is off. A shop whose "
        "video was emailed before this time gets none by itself.",
    )
    late_after_hours = models.PositiveSmallIntegerField(
        default=24,
        validators=[MinValueValidator(1), MaxValueValidator(720)],
        help_text="An email to a shop that has waited more hours than this says sorry.",
    )
    links_checked_from = models.DateTimeField(
        default=timezone.now,
        db_default=Now(),
        editable=False,
        help_text="Julian's emails from before then are not looked through for another shop's "
        "link: when that began.",
    )

    class Meta:
        verbose_name_plural = "outreach settings"

    def __str__(self) -> str:
        return "Outreach settings"

    @classmethod
    def current(cls) -> OutreachSettings:
        return cls.objects.get_or_create(pk=1)[0]
