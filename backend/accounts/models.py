import secrets
from datetime import datetime, timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

# How long an invite link works, once (spec #1211 behaviour 8).
INVITE_LIFETIME = timedelta(days=14)


def new_token() -> str:
    return secrets.token_urlsafe(32)


class Invite(models.Model):
    """A link staff make for one email: opened once within 14 days, it makes that person's
    account, or sets a new password on the account they already have."""

    email = models.EmailField(help_text="Lower-cased: the account's sign-in name.")
    token = models.CharField(max_length=64, unique=True, default=new_token, editable=False)
    staff = models.BooleanField(
        default=False, help_text="Whether an account made from it is staff (the invite command)."
    )
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    made_at = models.DateTimeField(default=timezone.now)
    used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return self.email

    def is_open(self, now: datetime | None = None) -> bool:
        """Not used yet and younger than INVITE_LIFETIME."""
        at = now or timezone.now()
        return self.used_at is None and at < self.made_at + INVITE_LIFETIME


class SignUpLinkQuerySet(models.QuerySet["SignUpLink"]):
    def live(self) -> SignUpLinkQuerySet:
        """Links that can still be signed up through: the shared link not replaced, and
        one-person links not used up and younger than INVITE_LIFETIME."""
        young = models.Q(made_at__gt=timezone.now() - INVITE_LIFETIME)
        return self.filter(turned_off_at=None).filter(models.Q(one_use=False) | young)


class SignUpLink(models.Model):
    """A link anyone who opens it makes their own account through. The one shared link
    (spec #1491) works any number of times, until staff make a new one, which turns this
    one off; no expiry. A one-person link (ticket #1518) works for INVITE_LIFETIME and is
    turned off once an account is made through it."""

    token = models.CharField(max_length=64, unique=True, default=new_token, editable=False)
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    made_at = models.DateTimeField(default=timezone.now)
    turned_off_at = models.DateTimeField(null=True, blank=True)
    one_use = models.BooleanField(
        default=False, help_text="A one-person link: used up by the account made through it."
    )

    objects = SignUpLinkQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["turned_off_at"],
                condition=models.Q(turned_off_at__isnull=True, one_use=False),
                name="one_live_sign_up_link",
                nulls_distinct=False,
            )
        ]

    def __str__(self) -> str:
        kind = "one-person link" if self.one_use else "sign-up link"
        return f"{kind} from {self.made_at:%Y-%m-%d}"


class SignUp(models.Model):
    """Who made an account through which sign-up link, and when."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sign_up"
    )
    link = models.ForeignKey(SignUpLink, on_delete=models.PROTECT, related_name="sign_ups")
    at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"{self.user} via {self.link}"


# How long a confirm link works.
CONFIRM_LIFETIME = timedelta(days=3)


class PendingSignUp(models.Model):
    """Someone who signed up through the shared link but hasn't clicked the link we emailed
    yet (ticket #1493). No account exists until they do: then this becomes the account, and
    every other pending sign-up for the same email is dropped."""

    email = models.EmailField(max_length=150, help_text="Lower-cased: the account's sign-in name.")
    password = models.CharField(max_length=128, help_text="Hashed, as on an account.")
    link = models.ForeignKey(SignUpLink, on_delete=models.CASCADE, related_name="pending")
    made_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["email"])]

    def __str__(self) -> str:
        return f"{self.email} (not confirmed)"


class AdAllowance(models.Model):
    """How many free ads an account has in total, in any chat (ticket #1988): staff change it
    1 at a time on People. An account with no row has ad_limit.NEW_ACCOUNT_FREE_ADS."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ad_allowance"
    )
    free_ads = models.PositiveIntegerField()

    def __str__(self) -> str:
        return f"{self.user}: {self.free_ads} free ads"


class ShopPrice(models.Model):
    """A price of its own for one account, set by staff on People in place of the Offer page's.
    An account with no row gets OfferSettings.price. Read it through
    accounts.founding_offer.own_price()."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shop_price"
    )
    price = models.PositiveIntegerField(help_text="US dollars.")
    set_at = models.DateTimeField(auto_now=True)
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    def __str__(self) -> str:
        return f"{self.user}: ${self.price}"


class MoneyStopMail(models.Model):
    """That staff were emailed when the account reached its money ceiling (spec #1535): one
    email per ceiling, so another goes only once staff add ads and the new one is reached."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="money_stop_mail"
    )
    # The account's free ads (AdAllowance.free_ads) when the email went: its ceiling then.
    for_free_ads = models.PositiveIntegerField()
    sent_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.user}: emailed at {self.for_free_ads} free ads"


class MoreAdsAsk(models.Model):
    """A shop's tap on "Ask for more ads" (spec #1535). It is open until staff add ads to the
    account; an account has at most one open ask."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="more_ads_asks"
    )
    session = models.ForeignKey(
        "chat.Session",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="The chat it was asked from.",
    )
    asked_at = models.DateTimeField(default=timezone.now)
    answered_at = models.DateTimeField(
        null=True, blank=True, help_text="When staff added ads to the account, closing it."
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(answered_at__isnull=True),
                name="one_open_more_ads_ask",
            )
        ]

    def __str__(self) -> str:
        return f"{self.user} asked {self.asked_at:%Y-%m-%d %H:%M}"


# The founding offer's starting texts (spec #1544). Staff change them on the Offer page;
# these are only what a fresh box starts with. Placeholders are filled by
# accounts.founding_offer.fill.
# The box Julian approved on Dec 13 2026 (#1544 shape: headline, then rows). Each row after
# the headline is a bold lead and a quieter detail, split by "|".
_FIXES_ROW = (
    "Fixes to your ads are free | You can fix the ads you created as many times as you want."
)
BEFORE_LINES = "\n".join(
    [
        "First {spots} shops:",
        "Unlimited free video ads now | Free until the day we launch, in a few weeks.",
        "{price} once. No renewal. | We charge your card {price} once, on the day we launch, for"
        " one month of unlimited videos. You pay again only if you buy another month in the app.",
        _FIXES_ROW,
        "Money back for 14 days | We email you on the day we launch and charge your card. Not"
        " happy? Email us within 14 days and you get your {price} back.",
    ]
)
AFTER_LINES = "\n".join(
    [
        "First {spots} shops:",
        "{price} once. No renewal. | You pay {price} once today for one month of unlimited"
        " videos. You pay again only if you buy another month in the app.",
        _FIXES_ROW,
        "Money back for 14 days | Not happy? Email us within 14 days and you get your {price}"
        " back.",
    ]
)
BEFORE_SMALL_PRINT = (
    "Your card is charged {price} once, on the day AdForge launches, and never again unless"
    " you buy another month. By adding your card you agree to the {terms}."
)
AFTER_SMALL_PRINT = (
    "This is one payment of {price}. It does not renew. By paying you agree to the {terms}."
)
# Julian's own note at the top of the box (Dec 25 2026, ADR 0063): its first line is drawn bold.
_FOUNDER_NOTE = (
    "Hi, I'm Julian. I build AdForge by myself.\n"
    "I need 10 paying shops to get into a startup program. Will you be one? {ask} and I work for"
    " you: I fix what is wrong in your ads, and I build what your shop asks for. If {{price}} is a"
    " problem for you, email me at hello@adforge.media and I will give you a discount."
)
BEFORE_FOUNDER_NOTE = _FOUNDER_NOTE.format(ask="Add your card")
AFTER_FOUNDER_NOTE = _FOUNDER_NOTE.format(ask="Pay {price}")
RECEIPT_BODY = (
    "We charged your card {price} today for one month of AdForge, until {month_end}. This is a"
    " one-time payment and does not renew. Questions? Email hello@adforge.media."
)
FAILED_BODY = (
    "We tried to charge your card {price} for one month of AdForge and it didn't go"
    " through. You can pay here: {link}"
)


class OfferSettings(models.Model):
    """The founding offer (spec #1544): its numbers and every word a shop sees of it, one
    row, edited by staff on the Offer page and live on save. Read it through
    accounts.founding_offer.current()."""

    # A silent limit only staff see: shops read "unlimited" (ticket #2110).
    ads_a_month = models.PositiveIntegerField(default=30)
    price = models.PositiveIntegerField(default=20, help_text="US dollars.")
    spots = models.PositiveIntegerField(default=20)
    before_founder_note = models.TextField(
        blank=True,
        default=BEFORE_FOUNDER_NOTE,
        db_default=BEFORE_FOUNDER_NOTE,
        help_text="Julian's note above the headline; its first line is bold.",
    )
    before_lines = models.TextField(
        default=BEFORE_LINES, help_text='The headline, then one row a line: "lead | detail".'
    )
    before_note = models.CharField(
        max_length=500, blank=True, default="", help_text="Quiet line under the rows."
    )
    before_button = models.CharField(max_length=200, default="Add your card")
    before_button_note = models.CharField(
        max_length=200,
        blank=True,
        default="$0 today. {price} once on launch day. No renewal.",
    )
    before_small_print = models.CharField(max_length=500, default=BEFORE_SMALL_PRINT)
    after_founder_note = models.TextField(
        blank=True,
        default=AFTER_FOUNDER_NOTE,
        db_default=AFTER_FOUNDER_NOTE,
        help_text="Julian's note above the headline; its first line is bold.",
    )
    after_lines = models.TextField(
        default=AFTER_LINES, help_text='The headline, then one row a line: "lead | detail".'
    )
    after_note = models.CharField(
        max_length=500, blank=True, default="", help_text="Quiet line under the rows."
    )
    after_button = models.CharField(max_length=200, default="Pay {price}")
    after_button_note = models.CharField(
        max_length=200, blank=True, default="One payment. No renewal."
    )
    after_small_print = models.CharField(max_length=500, default=AFTER_SMALL_PRINT)
    saved_line = models.CharField(
        max_length=500,
        default="Your card is saved. You have unlimited video ads, free until launch day.",
    )
    failed_line = models.CharField(
        max_length=500,
        default="We couldn't charge your card. Pay {price} for one month of AdForge.",
    )
    failed_button = models.CharField(max_length=200, default="Pay {price}")
    receipt_subject = models.CharField(max_length=200, default="Your AdForge receipt")
    receipt_body = models.TextField(default=RECEIPT_BODY)
    failed_subject = models.CharField(max_length=200, default="We couldn't charge your card")
    failed_body = models.TextField(default=FAILED_BODY)
    preview_mark = models.BooleanField(
        default=False,
        db_default=False,
        help_text='Whoever may not download an ad watches its copy with "AdForge preview" '
        "across it (founding_offer.sees_preview).",
    )
    launched_at = models.DateTimeField(
        null=True, blank=True, help_text="Set by the first press of Charge the cards."
    )
    saved_at = models.DateTimeField(auto_now=True)
    numbers_changed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When ads a month, price or spots last changed: the Terms show them.",
    )

    class Meta:
        verbose_name = "offer settings"
        verbose_name_plural = "offer settings"

    def __str__(self) -> str:
        return f"Founding offer: {self.ads_a_month} ads a month for ${self.price}"


class FounderVideo(models.Model):
    """One upload of Julian's video, shown beside his note in the offer's box (ticket #2116).
    The one shops see is `founder_video.saved()`. Rows are kept after their video is replaced
    or removed: the looks at it name the row (activity/founder_video.py)."""

    token = models.CharField(
        max_length=64, unique=True, default=new_token, help_text="Names it in its public address."
    )
    upload = models.CharField(
        max_length=300, blank=True, help_text="The file as sent, until the copy is made."
    )
    file = models.CharField(
        max_length=300, blank=True, help_text="The copy every phone and browser plays."
    )
    still = models.CharField(max_length=300, blank=True, help_text="Its first frame, a JPEG.")
    seconds = models.FloatField(null=True, blank=True)
    uploaded_at = models.DateTimeField(default=timezone.now)
    ready_at = models.DateTimeField(null=True, blank=True, help_text="When shops first got it.")
    problem = models.CharField(
        max_length=300, blank=True, help_text="Why no copy was made, as staff are told it."
    )
    removed_at = models.DateTimeField(
        null=True, blank=True, help_text="When it was replaced or removed; its files are gone."
    )

    def __str__(self) -> str:
        return f"Founder video {self.pk}, {self.uploaded_at:%Y-%m-%d %H:%M}"


class TermsVersion(models.Model):
    """One saved text of the Terms (spec #1544). A save with a changed text makes a new
    version; a version is never edited or deleted, so what a shop agreed to stays."""

    number = models.PositiveIntegerField(unique=True)
    text = models.TextField()
    saved_at = models.DateTimeField(default=timezone.now)
    saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    def __str__(self) -> str:
        return f"Terms version {self.number} ({self.saved_at:%Y-%m-%d})"


class CardPage(models.Model):
    """A Stripe card page opened for an account, or for an email from the pay link (spec
    #1544, ticket #1989): what the shop agreed to when it
    tapped the button, kept until Stripe says the page finished and it becomes a Card."""

    CARD = "card"
    PAY = "pay"

    stripe_id = models.CharField(max_length=255, unique=True, help_text="Checkout session id.")
    kind = models.CharField(
        max_length=8,
        choices=[(CARD, "Saves a card"), (PAY, "Takes a payment")],
        default=CARD,
        help_text="A card page saves a card; a pay page (after launch, or after a failed "
        "charge) takes the payment at once.",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="card_pages",
        help_text="Empty while the page is for an email with no account yet (the pay link).",
    )
    email = models.EmailField(
        max_length=150, blank=True, help_text="Lower-cased: whose page it is, account or not."
    )
    done_token = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
        help_text="Opened from the pay link: Stripe sends the browser back to /pay with it.",
    )
    viewer = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_default="",
        help_text="Opened signed out, from the pay link or a sent ad's page: the browser's viewer "
        "id (activity Row.viewer), which says whose look at the box the card followed.",
    )
    session = models.ForeignKey(
        "chat.Session",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="The chat the button was tapped in, and that Stripe sends the shop back to.",
    )
    stripe_customer_id = models.CharField(max_length=255)
    terms_version = models.ForeignKey(TermsVersion, on_delete=models.PROTECT, related_name="+")
    price = models.PositiveIntegerField(help_text="US dollars agreed when the button was tapped.")
    ads_a_month = models.PositiveIntegerField()
    opened_at = models.DateTimeField(default=timezone.now)
    recorded_at = models.DateTimeField(
        null=True, blank=True, help_text="When the finished page was kept as a card."
    )

    class Meta:
        indexes = [models.Index(fields=["email"])]

    def __str__(self) -> str:
        return f"Card page {self.stripe_id} for {self.user or self.email}"

    @property
    def takes_payment(self) -> bool:
        """A pay page: it takes the payment at once instead of saving a card."""
        return self.kind == self.PAY


class Card(models.Model):
    """A shop's card on file for the founding offer (spec #1544), and what became of it:
    paid, failed or removed. An account has at most one card that is not removed. A card
    kept from the pay link for an email with no account waits for it (ticket #1989): one
    such card per email, and it joins the account made with that email. No card
    number reaches the app: Stripe keeps the card, this keeps its ids, brand and last 4."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="cards",
        help_text="Empty while the card waits for an account made with its email.",
    )
    email = models.EmailField(
        max_length=150, blank=True, help_text="Lower-cased: whose card it is, account or not."
    )
    joined_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When a card that waited for an account joined it: its months start then.",
    )
    page = models.OneToOneField(
        CardPage,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="card",
        help_text="The Stripe page it was saved on.",
    )
    stripe_customer_id = models.CharField(max_length=255)
    payment_method_id = models.CharField(max_length=255, blank=True)
    brand = models.CharField(max_length=40, blank=True)
    last4 = models.CharField(max_length=4, blank=True)
    saved_at = models.DateTimeField(default=timezone.now)
    terms_version = models.ForeignKey(TermsVersion, on_delete=models.PROTECT, related_name="cards")
    price = models.PositiveIntegerField(help_text="US dollars the shop agreed to.")
    ads_a_month = models.PositiveIntegerField(help_text="Ads a month the shop agreed to.")
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    paid_at = models.DateTimeField(
        null=True, blank=True, help_text="When it was charged: the paid month starts then."
    )
    payment_id = models.CharField(max_length=255, blank=True, help_text="Stripe's payment id.")
    failed_at = models.DateTimeField(null=True, blank=True)
    failed_reason = models.TextField(blank=True, help_text="Stripe's reason, as it gave it.")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(removed_at__isnull=True),
                name="one_card_on_file",
            ),
            models.UniqueConstraint(
                fields=["email"],
                condition=models.Q(removed_at__isnull=True, user__isnull=True),
                name="one_waiting_card",
            ),
        ]
        indexes = [models.Index(fields=["email"])]

    def __str__(self) -> str:
        return f"{self.user or self.email}: {self.brand} {self.last4}"
