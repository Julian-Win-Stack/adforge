"""What a person did in the app, recorded from the day spec #1766 shipped: their visits, and
one row for each thing they did at one time. Written only through `activity.recording`."""

from django.conf import settings
from django.db import models
from django.utils import timezone


class Visit(models.Model):
    """One unbroken stretch of the app's page on the person's screen (tab visible). Hiding
    the tab, closing it or locking the phone ends it; coming back starts a new one. No IP
    address is kept."""

    class Device(models.TextChoices):
        PHONE = "phone"
        TABLET = "tablet"
        COMPUTER = "computer"

    class EndedHow(models.TextChoices):
        HIDDEN = "hidden", "The tab was hidden or the window minimised"
        CLOSED = "closed", "The page was closed, reloaded or moved on"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    page = models.CharField(
        max_length=64, help_text="The random id the browser made once for this page load."
    )
    started_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(
        default=timezone.now, help_text="The last time the page said it was on screen."
    )
    ended_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the page said it was hidden. Blank while open; a visit with no call "
        "for 90 s is read as ended at its last_seen_at.",
    )
    replay = models.URLField(
        max_length=500,
        blank=True,
        help_text="The PostHog address of this visit's screen replay, on visits before the app "
        "kept its own recordings (ScreenPart).",
    )
    device = models.CharField(max_length=10, choices=Device.choices)
    browser = models.CharField(max_length=10)
    width = models.PositiveIntegerField(null=True, blank=True, help_text="Screen width in CSS px.")
    height = models.PositiveIntegerField(
        null=True, blank=True, help_text="The window's height in CSS px. Blank before spec #2138."
    )
    active_seconds = models.FloatField(
        default=0,
        db_default=0,
        help_text="How long the person was doing something in it, as the page counted.",
    )
    ended_how = models.CharField(
        max_length=10,
        choices=EndedHow.choices,
        blank=True,
        default="",
        db_default="",
        help_text="Why the page said it was no longer on screen. Blank while open, when no call "
        "came for 90 s, and on visits before spec #2138.",
    )
    by_staff = models.BooleanField(
        default=False,
        db_default=False,
        help_text="From a browser or an internet address staff use, so probably no shop. Counted "
        "all the same.",
    )
    viewer = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_default="",
        help_text="The random id this browser has on shared links' pages (Row.viewer), so a "
        "watcher is known by the account that uses the app in the same browser. Blank before "
        "it was kept or when the browser sent none.",
    )

    class Meta:
        constraints = [
            # One open visit per page load. Nulls count as equal, so the page's ping can
            # start or extend its visit in one insert (activity/recording.py).
            models.UniqueConstraint(
                fields=["user", "page", "ended_at"],
                nulls_distinct=False,
                name="one_open_visit_per_page",
            )
        ]
        indexes = [models.Index(fields=["user", "started_at"])]

    def __str__(self) -> str:
        return f"{self.user_id} {self.started_at:%Y-%m-%d %H:%M:%S}"


class ScreenPart(models.Model):
    """A few seconds of the screen recording of one page load of the app, as the page sent
    it (activity/screens.py): what was on the shop's screen, with every text box masked. Its
    parts in order of `number` are the whole recording, from opening the app to leaving it."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    page = models.CharField(max_length=64, help_text="The page load it recorded (Visit.page).")
    number = models.PositiveIntegerField(help_text="Its place in the recording, from 0.")
    at = models.DateTimeField(default=timezone.now, db_index=True)
    data = models.BinaryField(help_text="rrweb's events, as gzipped JSON.")
    size = models.PositiveIntegerField(help_text="Bytes of `data`.")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "page", "number"], name="one_screen_part_per_number"
            )
        ]

    def __str__(self) -> str:
        return f"{self.user_id} {self.page} {self.number}"


class Row(models.Model):
    """One thing that happened at one time: a click, a play, a sign-in, a shared link
    opened. `details` holds what the kind needs (a control's name, how far a video played)."""

    class Kind(models.TextChoices):
        SIGNED_IN = "signed_in"
        SIGNED_OUT = "signed_out"
        CHAT_SHOWN = "chat_shown"
        CLICK = "click"
        TYPING = "typing"
        FAILED_CALL = "failed_call"
        PLAY = "play"
        DOWNLOAD = "download"
        OFFER_SEEN = "offer_seen"
        SHARED_OPENED = "shared_opened"
        SHARED_PLAY = "shared_play"
        SHARED_DOWNLOAD = "shared_download"
        LINK_OPENED = "link_opened"
        # Stuck alerts (spec #1830): one of our videos failed to load in the shop's browser,
        # and the out-of-ads stop box came on the shop's screen.
        VIDEO_FAILED = "video_failed"
        OUT_OF_ADS_SHOWN = "out_of_ads_shown"
        # Watch emails (spec #1971): a press of a shared video's round play button (it
        # "never started" when its page load has no play), and a shared video that failed to
        # load.
        SHARED_PRESSED = "shared_pressed"
        SHARED_FAILED = "shared_failed"
        # The question under a shared video came on the viewer's screen before they answered, or,
        # with `step` in its details, a step in its feedback box (activity/box_steps.py).
        SHARED_ASKED = "shared_asked"
        # On an ad staff sent to a shop with no card (ticket #2085): a press of Download, which
        # asks for the card, and the card page opened from there.
        SHARED_LOCKED = "shared_locked"
        SHARED_CARD = "shared_card"
        # The offer's box on that ad's page came on screen, and what Julian's video in it did
        # (activity/founder_video.py). Everywhere else that is `offer_seen`.
        SHARED_OFFER = "shared_offer"
        # Everything else a shop does (spec #2138), as activity/reported.py keeps it.
        DOWNLOAD_STOPPED = "download_stopped"
        MENU_OPENED = "menu_opened"
        PICKED = "picked"
        KEY = "key"
        FILES_PICKED = "files_picked"
        COPIED = "copied"
        SCROLL = "scroll"
        SEEN = "seen"
        PAGE_LOADED = "page_loaded"
        PAGE_SHOWN = "page_shown"
        APP_ERROR = "app_error"
        SLOW_CALL = "slow_call"
        OFFLINE = "offline"
        # The server's own: a sign-in that failed for an account that exists, a password reset
        # asked for, and a password set.
        SIGN_IN_FAILED = "sign_in_failed"
        RESET_ASKED = "reset_asked"
        PASSWORD_SET = "password_set"
        # How long a shared video's page was on screen, and a press there that is no download.
        SHARED_STAY = "shared_stay"
        SHARED_CLICK = "shared_click"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        help_text="Blank for someone with no account: a shared link's viewer, a sign-up "
        "link opened.",
    )
    session = models.ForeignKey(
        "chat.Session",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The chat it happened in. Null when none was open.",
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    at = models.DateTimeField(db_index=True)
    page = models.CharField(max_length=64, blank=True, help_text="The page load it came from.")
    play = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        unique=True,
        help_text="The own random id the page gave this row, so it is stored once however often it "
        "is sent, and a row that grows (a play) is updated. Named after plays, the first to have "
        "one. Blank on the server's own rows and on most rows before spec #2138.",
    )
    details = models.JSONField(default=dict, blank=True)
    shared_video = models.ForeignKey(
        "chat.SharedVideo", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    sign_up_link = models.ForeignKey(
        "accounts.SignUpLink", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    invite = models.ForeignKey(
        "accounts.Invite", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    shop_link = models.ForeignKey(
        "outreach.ShopLink",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The shop's own link that was opened.",
    )
    viewer = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="On the row of a shared link, a shop's own link or a page before sign-in: the "
        "random id the viewer's "
        "browser keeps for every shared link of this site, so one person is told apart from "
        "another. Blank before spec #1971 or when the browser sent none.",
    )
    hidden_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When staff pressed This was me on this shared link's row (spec #1971): it "
        "counts nowhere and is never emailed. Kept, never deleted.",
    )
    hidden_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        indexes = [models.Index(fields=["user", "at"])]

    def __str__(self) -> str:
        return f"{self.kind} {self.at:%Y-%m-%d %H:%M:%S}"


class StaffAddress(models.Model):
    """An internet address a signed-in staff account used (spec #1971): an IPv4 address as
    is, an IPv6 one as its /64 network. A shared link's views from it are not recorded while
    it was seen within 30 days (activity/staff_looks.py)."""

    network = models.CharField(max_length=64, unique=True)
    last_seen_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return self.network


class StaffViewer(models.Model):
    """A shared link viewer id that is staff's own (spec #1971): seen from a staff address,
    or named by This was me. Its rows count nowhere, and later ones are not recorded."""

    viewer = models.CharField(max_length=64, unique=True)
    at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return self.viewer


class OwnAccount(models.Model):
    """An account staff marked as their own on Activity's Chats: a test account that is not
    staff. That tab lists its chats apart from the shops', and In the app the account
    (staff_looks.own_accounts)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"{self.user_id}"


class Touch(models.Model):
    """When a person last clicked, scrolled, tapped or typed in the app, one row each: read
    only by a deploy, which waits until nobody has for 5 minutes (activity/touches.py). Staff
    are in it too, so it never counts as activity. Kept a day."""

    class Kind(models.TextChoices):
        STAFF = "staff", "staff"
        SHOP = "shop", "a shop"
        VISITOR = "visitor", "a visitor on a public page"

    who = models.CharField(
        max_length=80,
        unique=True,
        help_text='"user:<id>", or "page:<random id of the page load>" for no account.',
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    at = models.DateTimeField(db_index=True)

    def __str__(self) -> str:
        return f"{self.who} {self.at:%Y-%m-%d %H:%M:%S}"


class Mailed(models.Model):
    """An email staff got about an account, so it goes once (activity/staff_mail.py). The
    unique constraint stops a second worker or a retry from sending it again. `kind` names
    the email ("signed_up", "first_ad", "visit_here", or any other a caller picks); `key`
    tells apart the ones that may go again (visit_here: when the visit began). A row with no
    account marks the first run, which mails nothing for what was already true."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    kind = models.CharField(max_length=40)
    key = models.CharField(max_length=80, blank=True)
    at = models.DateTimeField(default=timezone.now)
    sent = models.BooleanField(
        default=True,
        help_text="False when it was only marked, on the first run or with alerts off.",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "kind", "key"], nulls_distinct=False, name="mailed_once"
            )
        ]

    def __str__(self) -> str:
        return f"{self.user_id} {self.kind} {self.key}"


class PostAnswer(models.Model):
    """A shop owner's answer to "Would you post this ad?", asked under each of their first
    three finished ads once they have watched it (the Post question, ticket #1774). Only
    staff read it: it is no chat message and the Producer never sees it. One per account and
    ad, so an ad is asked about once, also after a new version of it is made."""

    class Answer(models.TextChoices):
        YES = "yes"
        NOT_YET = "not_yet", "Not yet"
        CLOSED = "closed", "Closed without answering"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    job = models.ForeignKey("jobs.Job", on_delete=models.CASCADE, related_name="+")
    session = models.ForeignKey("chat.Session", on_delete=models.CASCADE, related_name="+")
    answer = models.CharField(max_length=10, choices=Answer.choices)
    why = models.TextField(blank=True, help_text="What the owner wrote under their pick.")
    answered_at = models.DateTimeField(
        default=timezone.now, help_text="When the answer was first given."
    )
    why_sent_at = models.DateTimeField(
        null=True, blank=True, help_text="When the owner pressed Send. Blank until then."
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "job"], name="one_post_answer_per_ad")
        ]

    def __str__(self) -> str:
        return f"{self.user_id} ad {self.job_id}: {self.answer}"


class SharedAnswer(models.Model):
    """What one viewer of a shared video answered to "Is it good enough to post?" (ticket
    #2015), asked on links made from a staff account's session. One per link and viewer; a
    different pick later replaces the answer. Words sent with no pick (ticket #2072) are an
    answer of their own, always with `text`. Only staff read it."""

    class Answer(models.TextChoices):
        YES = "yes", "Yes, I'd post it"
        PRODUCT_WRONG = "product_wrong", "Not yet, the product looks wrong"
        NOT_MY_STYLE = "not_my_style", "Not yet, it's not my style"
        NO_VIDEO_ADS = "no_video_ads", "I don't need video ads"
        OWN_WORDS = "own_words", "In their own words"

    shared_video = models.ForeignKey(
        "chat.SharedVideo", on_delete=models.CASCADE, related_name="answers"
    )
    viewer = models.CharField(
        max_length=64, help_text="The random id the viewer's browser keeps (see Row.viewer)."
    )
    answer = models.CharField(max_length=20, choices=Answer.choices)
    answered_at = models.DateTimeField(
        default=timezone.now, help_text="When this answer was given, or changed to."
    )
    text = models.TextField(blank=True, help_text="What the viewer last sent under an answer.")
    text_sent_at = models.DateTimeField(
        null=True, blank=True, help_text="When they pressed Send under this answer."
    )
    mailed_answer = models.CharField(
        max_length=20, blank=True, help_text="The answer staff were last emailed."
    )
    mailed_text = models.TextField(blank=True, help_text="The text staff were last emailed.")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shared_video", "viewer"], name="one_answer_per_shared_viewer"
            )
        ]

    def __str__(self) -> str:
        return f"{self.shared_video_id}: {self.answer}"


class FixPointerEnd(models.Model):
    """The pointer at Mark a fix (ticket #1807) ended for one of a shop owner's first batch of
    ads: they pressed Mark a fix on it, or the pointer's X. The ad never shows it again, on any
    device. One per account and ad."""

    class How(models.TextChoices):
        MARKED_FIX = "marked_fix", "Pressed Mark a fix"
        CLOSED = "closed", "Closed with the X"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    job = models.ForeignKey("jobs.Job", on_delete=models.CASCADE, related_name="+")
    session = models.ForeignKey("chat.Session", on_delete=models.CASCADE, related_name="+")
    how = models.CharField(max_length=10, choices=How.choices)
    ended_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "job"], name="one_fix_pointer_end_per_ad")
        ]

    def __str__(self) -> str:
        return f"{self.user_id} ad {self.job_id}: {self.how}"
