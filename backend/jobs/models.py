import hashlib
import json
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING, Any, TypedDict

from django.db import models, transaction
from django.db.models import Max, Q, Sum
from django.utils import timezone

if TYPE_CHECKING:
    from django_stubs_ext import WithAnnotations

    from chat.models import Session


class _AdPhotoFields(TypedDict):
    shows_product_colour: bool


type PhotoInAd = WithAnnotations[ProductPhoto, _AdPhotoFields]


class Product(models.Model):
    """The one product a session is about, shared by all ads made from its page."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.OneToOneField(
        "chat.Session",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="product",
        help_text="Blank for products of ads started before sessions existed.",
    )
    product_url = models.URLField(max_length=2000)
    page_text = models.TextField(
        blank=True,
        help_text="The product page's words in page order with distractions and buyers' words "
        "removed, followed by prices and declared product data. Model calls read this.",
    )
    page_reviews = models.JSONField(
        default=list,
        blank=True,
        help_text="Buyers' reviews and shoppers' questions and answers from the product page.",
    )
    joined_pages = models.JSONField(
        default=list,
        db_default=[],
        blank=True,
        help_text="Second product pages joined to this product, shown with it as one product: "
        "each page's link, name, words and the library numbers of its kept photos "
        "(jobs.joined_pages).",
    )
    selling_facts = models.JSONField(
        default=dict,
        blank=True,
        help_text="Stock and rating from the shop record or the page's declared data.",
    )
    shop_logo = models.CharField(
        max_length=500,
        blank=True,
        help_text="File-store key of the shop logo found on the product page.",
    )
    brand_colours = models.JSONField(
        default=list,
        blank=True,
        help_text="Up to three hex colours from the shop's page or logo.",
    )
    page_branding_queued_at = models.DateTimeField(null=True, blank=True, db_index=True)
    page_branding_retried = models.BooleanField(default=False)
    photo_worry = models.TextField(
        blank=True,
        help_text="Why the page's photos are doubtful, handed to the planner to ask with its "
        "other questions.",
    )
    page_text_full = models.TextField(
        blank=True,
        help_text="Every word a visitor sees on the page, then its declared product data, "
        "other products' text included. Kept for debugging; no model call reads it.",
    )
    page_final_url = models.URLField(
        max_length=2000,
        blank=True,
        help_text="The address the kept page answered from, after any redirects. Blank until "
        "the page is kept.",
    )
    page_canonical_url = models.URLField(
        max_length=2000,
        blank=True,
        help_text="The address the kept page names as its own (canonical link or og:url), or "
        "blank when it names none.",
    )
    page_html_key = models.CharField(
        max_length=500,
        blank=True,
        help_text="Key in the file store of the page's original HTML, exactly as served. "
        "Blank until the page has been found to show its product and its photos are kept.",
    )
    firecrawl = models.JSONField(
        default=dict,
        blank=True,
        help_text="Firecrawl's answers for the link read, kept so reading it again reuses "
        'them: {"url": link, "files": {"page", "marked", "product", "screenshot": key in the '
        'file store}, "picker_images": [[label, key], ...]}, each added as it arrives. Empty '
        "until Firecrawl has answered.",
    )
    product_options = models.JSONField(
        default=list,
        blank=True,
        help_text="The product options the page sells under this one listing (two stones, "
        "four colours, three sizes), in the page's own names, as the photo picker named them "
        "(#780). Two or more put the product-option question on the plan card.",
    )
    colours = models.JSONField(
        default=list,
        blank=True,
        help_text="The product's colour list (#273 point 2): the colours the shop sells it in, "
        "as the photo picker named them, each one lowercase word. Every colour a call names "
        "(a picture's, the ad's, a page video's) is one of them, or none. Empty when the "
        "picker gave none: then each call names colours in its own words.",
    )
    side_photos = models.JSONField(
        null=True,
        blank=True,
        help_text="The side picker's one answer for the product (jobs.side_photos), kept so it is "
        'asked once: {"answer": {"sides": ..., "boxes": ..., "left_out": ...}}, or '
        '{"failed": why} when it failed or was refused. Null until a scene picture first '
        "needs it.",
    )
    real_size = models.CharField(
        max_length=300,
        blank=True,
        help_text="How big that product really is, from the plan, told to every scene agent "
        "and to the check of a changed scene.",
    )
    real_size_estimated = models.BooleanField(
        default=False,
        help_text="Whether the plan estimated the real size from the photos, the page not "
        "giving it.",
    )
    product_behaviour = models.TextField(
        blank=True,
        help_text="How the product behaves, one short paragraph the planner writes from the "
        "page text and the video moments, for the clip judge and the fixing agent. Blank "
        "before the plan, and for an ad planned before it was asked for.",
    )
    brand = models.CharField(
        max_length=200,
        blank=True,
        help_text="The product's brand as the page names it, from the plan (spec #401). Blank "
        "for an ad planned before it was given.",
    )
    product_name = models.CharField(
        max_length=200,
        blank=True,
        help_text="The product's name as the ad says it, from the plan. At least one line says it.",
    )
    warnings = models.JSONField(
        default=list,
        blank=True,
        help_text="Notices about the product or session, shared by every ad of the product.",
    )
    product_card_status = models.CharField(
        max_length=7,
        blank=True,
        db_default="",
        help_text="The Product card is pending, ready or failed. Blank before the page is kept.",
    )
    product_card_screenshot = models.CharField(
        max_length=500,
        blank=True,
        db_default="",
        help_text="The accepted page's screenshot for the Product card, blank when none was kept.",
    )
    product_card_attempts = models.JSONField(
        default=list,
        db_default=[],
        blank=True,
        help_text="Checked sources already sent for a Product card, even if the worker stopped.",
    )
    product_card_corrected_lines = models.JSONField(
        default=list,
        db_default=[],
        blank=True,
        help_text="Product card lines the owner corrected, kept when the page fills other lines.",
    )
    product_look = models.TextField(
        blank=True,
        default="",
        db_default="",
        help_text="The look line: what the product really looks like, written once from the "
        "shop's real photos (jobs.product_look). Code adds it to every drawing of the product.",
    )
    product_look_status = models.CharField(
        max_length=10,
        blank=True,
        default="",
        db_default="",
        help_text="The look line's state: pending, ready or failed; blank before it is started.",
    )
    longest_side_mm = models.FloatField(
        null=True,
        blank=True,
        help_text="The main part's longest side in millimetres, empty when no size was read "
        "(jobs.product_look).",
    )
    longest_side_from = models.CharField(
        max_length=10,
        blank=True,
        default="",
        db_default="",
        help_text="Where the longest side came from: listing for a stated measurement, photos "
        "for a measurement from the product worn or held, beside for a rough measurement against "
        "a person or thing beside the product, owner for a size the owner gave, or blank for a "
        "size from the page or no size.",
    )
    longest_side_range_mm = models.JSONField(
        default=list,
        db_default=[],
        blank=True,
        help_text="Smallest and largest dimension in millimetres from buyer-picked sizes in "
        "the listing, or an empty list. This range is not the product's size.",
    )
    longest_side_guess_mm = models.FloatField(
        null=True,
        blank=True,
        help_text="A text-only guess for the Ideas card. Pictures never use it for size.",
    )
    longest_side_status = models.CharField(
        max_length=7,
        blank=True,
        default="",
        db_default="",
        help_text="Pending or done for the size read. Blank before it starts and on older looks.",
    )
    longest_side_photos = models.JSONField(
        default=list,
        db_default=[],
        blank=True,
        help_text="When the longest side was read from the shop's photos: what each measured "
        "photo gave (its scale, the product's pixels and millimetres) or why it gave nothing.",
    )
    product_guides = models.JSONField(
        default=dict,
        db_default={},
        blank=True,
        help_text="A tiny product's enlarged guides, one list per set of real photos they were "
        "cut from (jobs.product_guides).",
    )
    product_look_parts = models.JSONField(
        default=dict,
        db_default={},
        blank=True,
        help_text="The look line's parts as written (jobs.product_look.LookParts); the look line "
        "is always these joined by code. Empty before it is written.",
    )
    legacy_job_inputs = models.JSONField(
        default=dict,
        blank=True,
        editable=False,
        help_text="Original page data and media numbering for rollback of old variants.",
    )

    def __str__(self) -> str:
        return self.product_url


class InTheChat(models.Manager["Job"]):
    """The chat's ads: a dropped ad (the shop owner said not to make it) is kept with what was
    made and paid for it, out of every list of the chat's ads."""

    def get_queryset(self) -> models.QuerySet[Job]:
        return super().get_queryset().filter(dropped_at__isnull=True)


class Job(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued"
        READING_PAGE = "reading_page"
        PAGE_READ = "page_read"
        PLANNED = "planned"
        # The plan passed its checks, so nothing will need rewriting once rendering starts.
        READY_TO_RENDER = "ready_to_render"

    class LengthChoice(models.TextChoices):
        SHORTEN = "shorten"
        KEEP_LONGER = "keep_longer"

    class PersonGender(models.TextChoices):
        """What the person presents as, in the portrait and the voice alike: the same values
        as the plan's person_gender."""

        MAN = "man"
        WOMAN = "woman"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        "chat.Session",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="jobs",
        help_text="The session this job was asked for in. Blank only for jobs started "
        "before sessions existed; #15 has the agent make every job inside a session.",
    )
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="jobs")
    number = models.PositiveSmallIntegerField(
        default=1, help_text="The ad's number in its session, starting at 1."
    )
    variant_of = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="variants",
        help_text="The job in the same session this one varies, so the two can be compared. "
        "Variants are siblings, not versions.",
    )
    target_seconds = models.PositiveSmallIntegerField(null=True, blank=True)
    planned_video_scene_count = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="The plan's filmed-scene target, excluding text-only scenes. Null for older ads.",
    )
    idea = models.TextField(blank=True, help_text="The ad's idea in one sentence, from its plan.")
    key_moment = models.ForeignKey(
        "Scene",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        editable=False,
        help_text="The scene where the ad's feeling lands, from its plan.",
    )
    key_moment_face = models.CharField(
        max_length=100, blank=True, help_text="The cast member whose face is in view then."
    )
    key_moment_action = models.TextField(
        blank=True,
        default="",
        help_text="What happens on screen at the key moment, and who does it.",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.QUEUED,
        help_text="A label for how far the job has got. Nothing reads it to decide what "
        "happens next: each tool decides that from what the job has.",
    )
    product_colour = models.CharField(
        max_length=100,
        blank=True,
        help_text="The colour the ad shows the product in, picked by the producer from the "
        "product's colour list.",
    )
    product_option = models.TextField(
        blank=True,
        help_text="The pack, size or other option the ad's plan sells. Blank for a legacy plan.",
    )
    product_photos = models.JSONField(
        default=list,
        blank=True,
        help_text="The library numbers of every photo of the one exact product the ad sells "
        "(one version, one size), from the plan. Every scene agent is told them, and a "
        "starting picture is drawn only with one of them picked. Empty for a job planned "
        "before it was asked.",
    )
    colour_photo_positions = models.JSONField(
        default=list,
        blank=True,
        help_text="Positions of the shared product photos picked to show this ad's colour.",
    )
    person_gender = models.CharField(
        max_length=10,
        choices=PersonGender.choices,
        blank=True,
        help_text="What the person presents as, from the plan. Code puts it into both the "
        "portrait's prompt and the voice's description, so the two can't disagree. Blank "
        "for a job planned before it was asked, whose person is made from the words alone.",
    )
    person_looks = models.TextField(
        blank=True, help_text="The producer's description of the person the portrait shows."
    )
    person_voice = models.TextField(
        blank=True, help_text="The producer's description of the person's voice."
    )
    cast = models.JSONField(null=True, blank=True)
    music_mood = models.TextField(
        blank=True, help_text="The mood of the ad's instrumental music, from its plan."
    )
    music_mix = models.JSONField(
        null=True,
        blank=True,
        help_text="Chosen music levels (jobs.music_mix.MusicMix). Blank uses the starting levels.",
    )
    look = models.TextField(
        blank=True,
        default="",
        db_default="",
        help_text="The ad's light, colour and camera feel in the Producer's own words.",
    )
    end_card_line = models.TextField(
        blank=True,
        help_text="The end card's line in the page's own words, from the plan (spec #401).",
    )
    end_card_price = models.CharField(
        max_length=100,
        blank=True,
        help_text="The end card's price as the page gives it, from the plan (spec #401); "
        "blank for none.",
    )
    end_card = models.JSONField(
        default=dict,
        blank=True,
        help_text="The end card's parts (jobs.card_parts.CardParts, spec #783): each part's "
        "content, whether it is shown, its size and its place in the order, and the accent "
        "colour. Empty until something sets it: the card is then made from the product's name, "
        "the end card line and price and the product link's website (jobs.work.end_card_parts).",
    )
    words_page = models.JSONField(
        null=True, blank=True, help_text="The ad's saved words page and drawing (jobs.ad_words)."
    )
    end_card_photo = models.CharField(
        max_length=100,
        blank=True,
        default="",
        db_default="",
        help_text="The words-page name of the picture the Producer chose for the end card, such "
        "as picture-3.jpg; blank when the app picks. A photo in end_card_changes wins over it.",
    )
    end_card_changes = models.JSONField(
        null=True,
        blank=True,
        help_text="The changes to the app's end card on this ad, by part "
        "(jobs.end_card_example.PARTS); a blank value hides the part. Null until a change is "
        "saved (agents.end_card_tool.ChangeEndCard).",
    )
    length_choice = models.CharField(
        max_length=20,
        choices=LengthChoice.choices,
        blank=True,
        help_text="What the user chose when the script didn't fit the target length.",
    )
    length_kept_script = models.JSONField(
        default=dict,
        blank=True,
        help_text="The target and scene lines kept longer after automatic shortenings; "
        "a changed script must fit its target again.",
    )
    chosen_plan = models.JSONField(
        null=True,
        blank=True,
        help_text="The ad's chosen Idea, any words of the owner's own idea, and their "
        "answers, including the picked product option (agents/plan_card.py).",
    )
    picked_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the ad first got an accepted idea: the Ideas card answer that picked "
        "it, or the Producer's take of the owner's own idea. Blank for drafts and for ads "
        "picked before it was kept. The wait box counts its clock from it (chat/ads_wait.py).",
    )
    counted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the ad used one of its owner's ads under the free ad limit "
        "(accounts/ad_limit.py). Kept when the ad is dropped; blank on copies, on ads of "
        "accounts that are not limited and on ads made while the limit was off.",
    )
    month_ad = models.BooleanField(
        default=False,
        db_default=False,
        help_text="Whether the ad was counted against its owner's month of the founding offer "
        "(accounts/ad_limit.py) rather than their free or added ads.",
    )
    made_up_person = models.BooleanField(
        default=False,
        db_default=False,
        help_text="Whether the owner of a legacy silent-scene ad asked to replace its photographed "
        "model with a made-up person.",
    )
    ad_warnings = models.JSONField(
        default=list,
        blank=True,
        help_text="Every notice posted while making this ad, each {level, text, at}, so an "
        "ad made with a fallback can be found after the chat has scrolled away.",
    )
    dropped_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the shop owner said not to make this ad. Blank while it is in the chat. "
        "A dropped ad keeps everything made for it and its number, out of every list of the "
        "chat's ads.",
    )
    dropped_words = models.TextField(
        blank=True, help_text="The shop owner's own words that dropped the ad."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    # The first manager is the default, which `session.jobs` and `product.jobs` use too: only
    # the ads in the chat. Foreign keys reach a dropped ad through the base manager.
    objects = InTheChat()
    with_dropped = models.Manager()  # noqa: DJ012 (a manager, read as a field)

    class Meta:
        ordering = ["-created_at"]
        base_manager_name = "with_dropped"
        constraints = [
            models.UniqueConstraint(fields=["product", "number"], name="one_ad_per_product_number"),
        ]

    def __str__(self) -> str:
        return f"{self.product.product_url} ({self.status})"

    @classmethod
    def start(
        cls, session: Session, *, product_url: str = "", target_seconds: int | None = None
    ) -> Job:
        """Number a new ad under the session's one product. Only the first ad sets its URL."""
        with transaction.atomic():
            product, _ = Product.objects.select_for_update().get_or_create(
                session=session, defaults={"product_url": product_url}
            )
            # A dropped ad's number is never given to another ad.
            last = (
                cls.with_dropped.filter(product=product).aggregate(last=Max("number"))["last"] or 0
            )
            # A chat-wide notice may have created the Product before the first ad.
            if last == 0 and product_url and not product.product_url:
                product.product_url = product_url
                product.save(update_fields=["product_url"])
            return cls.objects.create(
                session=session,
                product=product,
                number=last + 1,
                target_seconds=target_seconds,
                status=cls.Status.PAGE_READ if product.page_html_key else cls.Status.QUEUED,
            )


class PageVideoDownloadBudget(models.Model):
    """The sum of Apify download charge caps reserved for one accepted product page."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="+")
    page_key = models.CharField(max_length=64)
    reserved_cents = models.PositiveSmallIntegerField(default=0, db_default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("product", "page_key"), name="one_video_budget_per_page"
            )
        ]

    def __str__(self) -> str:
        return f"Video budget for product {self.product_id} ({self.reserved_cents} cents)"


class PageVideoWatch(models.Model):
    """The background watch queued with the accepted product page."""

    class Status(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        FINISHED = "finished"
        FAILED = "failed"

    product = models.OneToOneField(
        Product, on_delete=models.CASCADE, related_name="page_video_watch"
    )
    # The ad that began the watch owns its model receipts even when another ad uses them.
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="page_video_watches")
    page_url = models.TextField()
    page_key = models.CharField(max_length=500)
    players = models.JSONField(default=list)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.QUEUED)
    seen_at = models.DateTimeField(default=timezone.now)
    evidence = models.OneToOneField(
        "agents.SystemNote", on_delete=models.SET_NULL, null=True, related_name="+"
    )

    def __str__(self) -> str:
        return f"Page video watch for product {self.product_id}: {self.status}"


class PageCustomerPhotoRun(models.Model):
    """The review photos queued with a product's accepted page."""

    class Status(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        DONE = "done"
        FAILED = "failed"

    product = models.OneToOneField(
        Product, on_delete=models.CASCADE, related_name="page_customer_photo_run"
    )
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="page_customer_photo_runs")
    page_key = models.CharField(max_length=500)
    product_name = models.TextField()
    urls = models.JSONField(default=list)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.QUEUED)
    seen_at = models.DateTimeField(default=timezone.now)
    taken_at = models.DateTimeField(null=True)

    def __str__(self) -> str:
        return f"Customer photo run for product {self.product_id}: {self.status}"


class ReferenceAdBreakdown(models.Model):
    """A measured and labelled owner video, kept for the Producer in its session."""

    session = models.ForeignKey(
        "chat.Session", on_delete=models.CASCADE, related_name="reference_ad_breakdowns"
    )
    file = models.CharField(max_length=500, help_text="File-store key of the owner video.")
    created_at = models.DateTimeField(auto_now_add=True)
    duration = models.FloatField(help_text="Measured length, in seconds.")
    shots = models.JSONField(help_text="Measured times and spoken words, with each shot's labels.")
    hook = models.TextField()
    pace = models.TextField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["session", "file"], name="one_breakdown_per_owner_file")
        ]

    def __str__(self) -> str:
        return f"Reference ad breakdown for session {self.session_id}"


class ProductPhoto(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="photos")
    position = models.PositiveSmallIntegerField()
    from_customer = models.BooleanField(
        default=False, help_text="A photo from a customer section of the product's page."
    )
    source_url = models.URLField(
        max_length=2000,
        blank=True,
        help_text="Where the page had it. Blank if the user uploaded it.",
    )
    file = models.CharField(max_length=500, help_text="Key in the file store.")
    pixel_note = models.TextField(
        blank=True, default="", help_text="Pixel dimensions and sharpness of the stored photo."
    )
    has_face = models.BooleanField(
        default=False,
        help_text=(
            "Shows a stranger's face you could recognise. Yes too when noting it failed: "
            "such a photo is only used when no other shows what's needed."
        ),
    )
    from_video = models.ForeignKey(
        "ProductVideo",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="pictures",
        help_text="The product video it was cut from, if it is a video picture.",
    )
    at_second = models.FloatField(
        null=True, blank=True, help_text="A video picture's second in its video."
    )
    note = models.TextField(
        blank=True,
        help_text="A video picture's one line: what it shows that no other photo shows.",
    )
    # The photo picker's fixed fields for a page photo it kept (jobs.photos.PickedPicture),
    # blank for a photo it never labelled: the shop owner's, a video picture, a declared one.
    kind = models.CharField(
        max_length=20,
        blank=True,
        help_text="What the picture is: side, state, content, in-use, result, line-up, chart, "
        "how-to.",
    )
    side = models.CharField(
        max_length=10, blank=True, help_text="Which side of the product it shows, or none."
    )
    alone = models.CharField(
        max_length=3,
        blank=True,
        help_text="yes when it shows the product alone on a plain background, else no.",
    )
    person = models.CharField(max_length=10, blank=True, default="")
    states_measurement = models.BooleanField(default=False, db_default=False)
    # Text, not a capped field: a model's answer has no length limit, and a value too long
    # for its column would stop the page read at this photo on every try.
    colour = models.TextField(
        blank=True, help_text="The product's colour in it, one word (two joined by a hyphen)."
    )
    target = models.TextField(
        blank=True,
        help_text="In a line-up, where this product stands among the others; else blank.",
    )
    option = models.TextField(
        blank=True,
        default="",
        help_text="The product option it shows, as the page names it (Job.product_options); "
        "blank when it shows no single one, so it is usable for every option.",
    )
    label = models.TextField(
        blank=True,
        help_text="One sentence saying what it shows, for prompts and the planner to read.",
    )
    printed_text = models.CharField(max_length=25, blank=True, default="")
    copy_links = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Every link the picker put in this photo's copy group, in pick order: the other "
            "copies are never kept, on this read or a later one."
        ),
    )
    seen_small = models.BooleanField(
        default=False,
        help_text=(
            "The picker saw it only small or not at all, so it is labelled again from its own "
            "file; its picker fields stand only when that fails."
        ),
    )

    class Meta:
        ordering = ["product", "position"]
        constraints = [
            models.UniqueConstraint(fields=["product", "position"], name="one_photo_per_position")
        ]

    def __str__(self) -> str:
        return self.source_url


class ProductVideo(models.Model):
    """A video picked from the product's gallery or a customer section of its page.
    Kept as a file with a few frames or, when no file can be had, as its link with a first
    frame if one is available. A file is watched once (jobs.watcher) for its moments, look
    frames, colour and transcript."""

    class Kind(models.TextChoices):
        VIDEO = "video", "Video"  # A video the page plays itself.
        IFRAME = "iframe", "Embedded player"  # Such as YouTube's or Vimeo's.

    class Place(models.TextChoices):
        GALLERY = "gallery", "Product gallery"
        CUSTOMER = "customer", "Customer section"

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="videos")
    place = models.CharField(
        max_length=10,
        choices=Place.choices,
        default=Place.GALLERY,
        help_text="Where the video sits on the page. Owner videos default to gallery.",
    )
    position = models.PositiveSmallIntegerField()
    source_url = models.CharField(
        max_length=2000,
        blank=True,
        help_text="The player's video link on the page, which may not be a web link (blob:).",
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    file = models.CharField(
        max_length=500, blank=True, help_text="Key in the file store; blank if no file was had."
    )
    first_frame = models.CharField(
        max_length=500,
        blank=True,
        help_text=(
            "Key of its opening picture: the file's, else the page's poster or the player's "
            "thumbnail; blank if none was had."
        ),
    )
    frames = models.JSONField(
        default=list,
        blank=True,
        help_text="Keys of frames spread over the file, first to last; none without a file.",
    )
    duration = models.FloatField(null=True, blank=True, help_text="Seconds; none without a file.")
    transcript = models.TextField(
        blank=True,
        help_text=(
            "Words transcribed by ElevenLabs. Blank when no words are available. Older "
            'watches may have "music only" for a video with no speech.'
        ),
    )
    watched = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "What the watcher saw in the file, as jobs.library.VideoWatch: its numbered "
            "moments, look frames, colour and transcript. None when it wasn't watched."
        ),
    )
    thrown_out = models.TextField(
        blank=True,
        help_text=(
            "Why the video was left out of the ad: it doesn't show this product, or it is "
            "too long to watch; blank when it was kept or not watched yet."
        ),
    )

    class Meta:
        ordering = ["product", "position"]
        constraints = [
            models.UniqueConstraint(fields=["product", "position"], name="one_video_per_position")
        ]

    def __str__(self) -> str:
        return self.source_url


class LibraryItem(models.Model):
    """One picture or look frame the app knows about for a job (jobs.library.LibraryEntry),
    with its library number, which never changes for the job. Its fixed fields are plain
    text here: jobs.library's schema checks them strictly on the way in and leniently on
    the way out, so a value set can change there without a migration."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="library")
    number = models.PositiveIntegerField(
        help_text="1, 2, 3... in the order items entered the job's library. Never changes."
    )
    file = models.CharField(max_length=500, help_text="Key of the picture in the file store.")
    kind = models.CharField(max_length=20, help_text="jobs.library.Kind.")
    side = models.CharField(max_length=20, help_text="jobs.library.Side.")
    alone = models.CharField(
        max_length=3, help_text="yes: the product alone on a plain background; else no."
    )
    person = models.CharField(max_length=10, blank=True, default="")
    states_measurement = models.BooleanField(default=False, db_default=False)
    colour = models.TextField(
        help_text="The product's colour, one word (two joined by a hyphen), as the picker's."
    )
    target = models.TextField(
        blank=True,
        help_text="For a line-up, the product's position in it, as long as the picker wrote it.",
    )
    option = models.TextField(
        blank=True,
        default="",
        help_text="The product option it shows, as the page names it (Job.product_options); "
        "blank when it shows no single one, so it is usable for every option.",
    )
    label = models.TextField(
        help_text="One free sentence for prompts and the planner. Code never parses it."
    )
    printed_text = models.CharField(max_length=25, blank=True, default="")
    pixel_note = models.TextField(
        blank=True, default="", help_text="Pixel dimensions and sharpness, when measured."
    )
    source = models.JSONField(
        help_text='Where it came from, as jobs.library.Source: {"came_from": ..., ...}.'
    )
    words = models.JSONField(
        null=True, blank=True, help_text="Overlay and product evidence from the video still check."
    )
    cut_out = models.JSONField(
        null=True,
        blank=True,
        help_text="For a photo whose product-only version is made when it is first sent "
        "(jobs.product_only): the helper ask's answer, kept so it is asked once, "
        '{"covered": bool, "covered_part": str, "helpers": [library numbers]}. Null until it '
        "is first sent.",
    )
    on_screen = models.CharField(
        max_length=3,
        blank=True,
        default="",
        help_text="The on-screen check's answer (jobs.on_screen_check): yes, no, or blank when "
        "not checked yet.",
    )
    on_screen_note = models.TextField(
        blank=True, default="", help_text="The on-screen check's one-sentence reason."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["product", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["product", "number"], name="one_library_item_per_number"
            )
        ]

    def __str__(self) -> str:
        return f"Library item {self.number}: {self.label}"


# What the plan says about a B-roll scene: its kind, who is in it, how the product is
# used, the result it ends on, what it needs that the main photo can't show and its owner
# part. Blank for a talking scene.
BROLL_FIELDS = ["broll_kind", "person_shown", "usage", "result", "needs", "owner_part"]
# What the planner named for a B-roll scene's action (#223): dropped with the action it was
# for, whenever what the scene shows changes. Kept out of BROLL_FIELDS: a step snapshots them
# too, but only a clip is made for them (jobs.stale), never a starting picture.
PLANNED_FOR_THE_ACTION = ["scene_pictures", "piece"]
# Spec #401's fields of a scene, as the planner gives them.
QUALITY_FIELDS = ["talking_style", "product_state", "shows_to_lens", "packaging_photo"]
# What a scene step keeps of its scene that only its clip is made from (spec #247 point 9:
# a new reference list makes the clip stale, never the starting picture or the audio).
# A new place (ticket #256) too: the drawn picture of its place is sent only to the clip.
CLIP_ONLY_INPUTS = [*PLANNED_FOR_THE_ACTION, "excluded", "place"]

# Each B-roll field as a scene step keeps its copy: a step's own `result` is what the
# producer is told when it finishes.
STEP_BROLL_FIELDS = {
    "broll_kind": "broll_kind",
    "person_shown": "person_shown",
    "usage": "usage",
    "result": "broll_result",
    "needs": "needs",
    "owner_part": "owner_part",
}


class InThePlan(models.Manager["Scene"]):
    """The scenes the plan holds: a scene the producer removed (spec #247 point 5) is kept
    with what was made and paid for it, out of every list of the ad's scenes."""

    def get_queryset(self) -> models.QuerySet[Scene]:
        return super().get_queryset().filter(removed_at__isnull=True)


PLAN_CHOICES = (
    "on_screen",
    "starts_from",
    "sound",
    "seconds",
    "start_photo",
    "saved_person_in_shot",
    "kind",
    "silent",
)
PICTURE_PLAN_CHOICES = ("on_screen", "starts_from", "start_photo", "saved_person_in_shot")
PRODUCT_FRAME_CHOICES = ("product_setting", "distance")
# In a film step's said_boxes, on a take ticked as a fix step: the two boxes as they were before
# the tick changed them (agents/fix_steps.py).
BEFORE_FIX_STEP = "before_fix_step"


def distance_only_said(ends_on_end_picture: str | None, person_in_shot: bool | None) -> bool:
    """Whether a shot's distance only tells the app how far the camera is, and its picture is not
    drawn from it: a clothes ad's shot of a person. Only a clothes ad's shot says whether it ends
    on an end picture (jobs/plan_checks.py:without_unasked_end_picture)."""
    return bool(ends_on_end_picture) and bool(person_in_shot)


# A scene's fields that are not its plan: where it stands, its progress and its checks. A
# step's plan print leaves them out, so its own work never reads as a change of plan.
NOT_THE_SCENES_PLAN = {
    "id",
    "job",
    "number",
    "status",
    "removed_at",
    "cut_window",
    "clean_seconds",
    "key_moment_seconds",
    "owner_part_picture",
    "owner_part_drawn",
    "owner_part_approved_at",
    "owner_part_approved_by",
    "fact_checked",
    "fact_check_input",
    "fact_problems",
    # This choice is metadata until it is used to draw a new picture. Older paused
    # steps have a fingerprint calculated before the column existed.
    "photo_this_way",
    "last_shot_edit_at",
    "plan_photo_this_way",
    "owner_asked_for",
    # Older paused steps have a fingerprint calculated before this column existed too.
    "ends_on_end_picture",
}


class Scene(models.Model):
    class Kind(models.TextChoices):
        TALKING = "talking"
        BROLL = "broll", "B-roll"
        # A product-shots ad's scene: no presenter and no spoken line (Silent scene).
        SILENT = "silent"
        TEXT = "text", "Text only"

    class Status(models.TextChoices):
        PLANNED = "planned"
        # Its clip is made, or the plan supplies an only-text stretch.
        FINISHED = "finished"

    class BrollKind(models.TextChoices):
        DOES_A_JOB = "does a job"
        SHOWS_THE_PROBLEM = "shows the problem"
        SHOWCASE = "showcase"

    class PersonShown(models.TextChoices):
        NO_FACE = "no face"
        HAS_FACE = "has face"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="scenes")
    number = models.PositiveSmallIntegerField(help_text="1, 2, 3... in the order they play.")
    line = models.TextField(help_text="What the person says in this scene.")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.TALKING)
    on_screen = models.CharField(
        max_length=10, blank=True, help_text="What the plan shows. Blank for a legacy scene."
    )
    starts_from = models.CharField(
        max_length=10,
        blank=True,
        help_text="Whether the plan starts from a shop photo or a drawn picture.",
    )
    sound = models.CharField(
        max_length=10, blank=True, help_text="Speaking, voice-over, or music, from the plan."
    )
    seconds = models.FloatField(null=True, blank=True, help_text="The scene's planned length.")
    cut_window = models.JSONField(
        null=True,
        blank=True,
        help_text="The exact clip row and the part selected for the ad: {clip, start, end}.",
    )
    clean_seconds = models.JSONField(
        null=True,
        blank=True,
        help_text="The exact clip row and its clean stretch: {clip, start, end}.",
    )
    key_moment_seconds = models.JSONField(
        null=True,
        blank=True,
        help_text="The exact clip row and the marked moment: {clip, start, end}, or {required}.",
    )
    start_photo = models.PositiveIntegerField(
        null=True, blank=True, help_text="Library number of the planned starting shop photo."
    )
    saved_person_in_shot = models.BooleanField(
        null=True,
        blank=True,
        help_text="Whether the ad's saved person appears. Null for a legacy scene.",
    )
    people = models.JSONField(null=True, blank=True)
    speaker = models.CharField(max_length=100, blank=True)
    kind_why = models.TextField(
        blank=True,
        help_text="Why the planner chose this scene kind; required for new B-roll scenes.",
    )
    shows = models.TextField(
        blank=True,
        help_text="Who is in the shot and what happens, in plain words. Blank for a legacy "
        "scene where the person talks to camera.",
    )
    purpose = models.TextField(
        blank=True, help_text="What this scene must show for the ad's idea to work."
    )
    product_setting = models.TextField(blank=True, help_text="Place and light for a product shot.")
    distance = models.CharField(
        max_length=6,
        blank=True,
        help_text="How much of the product fills the frame: wide, close or detail.",
    )
    ends_on_end_picture = models.CharField(
        max_length=3,
        blank=True,
        default="",
        db_default="",
        help_text='For a clothes ad\'s shot: "yes" or "no", whether its clip is made to land on an '
        "end picture. Blank when not said: any other ad's shot, or one planned before the box.",
    )
    photo_showing_shot = models.CharField(
        max_length=8,
        blank=True,
        default="",
        db_default="",
        help_text="For a product-only shot: the library number of the shop photo that already "
        'shows it, "none" when none does, or blank when not asked.',
    )
    photo_this_way = models.CharField(
        max_length=8,
        blank=True,
        default="",
        db_default="",
        help_text="Library number of an original photo showing the product as used in this shot, "
        '"none" when no photo does, or blank when not asked.',
    )
    last_shot_edit_at = models.DateTimeField(
        null=True, blank=True, help_text="When edit_scene last changed this shot's plan."
    )
    # Null is a legacy scene whose photo_this_way is still its plan. A blank snapshot
    # preserves a plan that named no photo when a draw saves its chosen source.
    plan_photo_this_way = models.CharField(  # noqa: DJ001
        max_length=8,
        null=True,
        blank=True,
        help_text="Original plan choice when photo_this_way holds a draw's source.",
    )
    draw_reason = models.TextField(
        blank=True,
        default="",
        db_default="",
        help_text="Why a product-only shot a shop photo shows is drawn anyway.",
    )
    owner_asked_for = models.TextField(
        blank=True,
        default="",
        db_default="",
        help_text="The owner's quoted request to draw the shot even if its photo does not show it.",
    )
    owner_shot_quote = models.TextField(
        blank=True, help_text="Verified owner request for this shot."
    )
    owner_shot_permissions = models.PositiveSmallIntegerField(default=0, db_default=0)
    owner_video = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="The chat number of the owner's video this scene plays a stretch of, as it "
        "was filmed (an owner footage shot); null for a drawn or filmed scene.",
    )
    reused_product_view = models.BooleanField(default=False, db_default=False)
    product_motion = models.CharField(max_length=9, blank=True, default="")
    silent = models.JSONField(
        null=True,
        blank=True,
        help_text="A silent scene's plan beyond what it shows and its overlay: the library "
        "number of the product photo it starts on, its camera move and its length in seconds, "
        'such as {"photo": 2, "move": "push in", "seconds": 4.0}. Null for any other scene.',
    )
    overlay = models.TextField(
        blank=True,
        help_text="A few words drawn along the top of the picture while the scene plays, "
        "such as the price. Blank for none. Fact checked with the scene's line when planned "
        "or rewritten; not when the producer edits it.",
    )
    part = models.CharField(
        max_length=30,
        blank=True,
        help_text='The part of the script the scene plays: "hook" first, "call to action" '
        "last, and between them the parts of the job's script format, in their order. Blank "
        "for a scene planned before it was given.",
    )
    second_state = models.BooleanField(
        default=False,
        help_text="For a B-roll scene, whether it shows the second of two end states one claim "
        "needs, such as the second way a bag is carried, the first being the B-roll scene just "
        "before it.",
    )
    # Spec #401's scene fields, from the plan; their rules come with their own tickets.
    talking_style = models.CharField(
        max_length=30,
        blank=True,
        help_text="How this talking scene is filmed (jobs.scene_details.TalkingStyle). "
        "Blank for B-roll, and for a scene planned before it was given.",
    )
    product_state = models.CharField(
        max_length=30,
        blank=True,
        help_text="For a talking scene, where the product is (jobs.scene_details.ProductState). "
        "Blank for B-roll, and for a scene planned before it was given.",
    )
    # Unused since #437 dropped the written proof. Kept so a scene snapshot saved before then,
    # which still holds it, can be put back; drop it in a later migration.
    proof = models.TextField(
        blank=True, help_text="What the viewer sees in this scene that proves its line."
    )
    shows_to_lens = models.BooleanField(
        default=False,
        help_text="Whether the scene's action only shows the product to the lens.",
    )
    packaging_photo = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='For "in its box" or "beside its box", the library number of the photo that '
        "shows the packaging. Null otherwise.",
    )
    broll_kind = models.CharField(
        max_length=20,
        choices=BrollKind.choices,
        blank=True,
        help_text='A B-roll scene\'s kind: "does a job" (the product does something you can '
        'see), "shows the problem" (the problem it fixes, before it is used) or "showcase" '
        "(the product at its best). Blank for a talking scene, and for a B-roll scene planned "
        "before it was given.",
    )
    person_shown = models.CharField(
        max_length=20,
        choices=PersonShown.choices,
        blank=True,
        help_text="Whether a B-roll scene shows the presenter's face. Blank for a talking "
        "scene, and for a B-roll scene planned before it was given.",
    )
    usage = models.TextField(
        blank=True,
        help_text='How the product is used in a B-roll scene, from the page\'s "how to use". '
        "Blank when it isn't used, and for a talking scene.",
    )
    result = models.TextField(
        blank=True,
        help_text='What you can see at the end of a "does a job" scene, which it ends on. '
        "Blank otherwise.",
    )
    needs = models.JSONField(
        default=list,
        blank=True,
        help_text="What a B-roll scene needs that the main photo can't show, each with the "
        'numbers of the photos that show it, such as [{"what": "the gel", "photos": [3, 5]}]. '
        "Empty when the main photo is enough.",
    )
    scene_pictures = models.JSONField(
        default=list,
        blank=True,
        help_text="The B-roll scene's scene pictures the planner named, in its order, each by "
        'library number with what it is for (jobs.library.For), such as [{"number": 4, '
        '"for": "in-use"}]. Empty for a talking scene and for one planned before them.',
    )
    piece = models.JSONField(
        null=True,
        blank=True,
        help_text="The video piece the planner named for the B-roll scene: the page video's "
        'position and the moment\'s number in it, such as {"video": 1, "moment": 2}. Null '
        "when none.",
    )
    excluded = models.JSONField(
        default=list,
        blank=True,
        help_text="The library numbers never sent for this scene, whatever tier would take "
        "them, as the producer's set_references named them (spec #247 point 5), such as "
        "[3, 7]. A version of an item is excluded with it. Empty for none.",
    )
    place = models.ForeignKey(
        "ProducedItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The scene's own place: the newest picture of it the producer's set_place or "
        "the fixing agent's place_edit made for this scene only, the presenter in it or the "
        "room alone (jobs.work.own_place). Blank for the ad's place.",
    )
    owner_part = models.JSONField(
        null=True,
        blank=True,
        help_text="A part of the product the B-roll scene shows that no photo shows (Owner "
        "part, CONTEXT.md): what it is, whether its looks come from the shop owner's words or "
        'were invented, and one sentence of how it looks, such as {"what": "the lid", '
        '"source": "owner\'s words", "looks": "..."}. Blank when none.',
    )
    owner_part_picture = models.ForeignKey(
        "LibraryItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The owner part's own picture, the job's library item of the part (an "
        "OwnerPart item, one per part, drawn again in place by a correction). Blank until "
        "it is drawn.",
    )
    owner_part_drawn = models.JSONField(
        null=True,
        blank=True,
        help_text="What the owner part's picture was last drawn from for this scene: the part, "
        "its photos as [file, use, words] and when the picture was shown, such as "
        '{"part": {...}, "photos": [], "shown_at": "..."}. The picture is the part\'s as it '
        "stands while the part and its photos are the same. Blank until it is drawn.",
    )
    owner_part_approved_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the shop owner said yes to the owner part's picture. Blank until "
        "then. The yes holds while the part and its photos are the same as the picture was "
        "drawn from; a correction clears it.",
    )
    owner_part_approved_by = models.ForeignKey(
        "chat.Message",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The shop owner's message whose yes the producer kept for the owner part's "
        "picture (spec #247 point 12). Blank until then, and whenever the yes is.",
    )
    fact_checked = models.BooleanField(
        default=False,
        help_text="The line, and what the scene shows, passed the fact check, or the user "
        "kept them.",
    )
    fact_check_input = models.CharField(
        max_length=64,
        blank=True,
        help_text="Hash of the scene content reviewed by the planning fact check.",
    )
    fact_problems = models.JSONField(
        default=list,
        blank=True,
        help_text="Findings reported by the fact check, oldest first.",
    )
    owner_words = models.JSONField(
        default=list,
        blank=True,
        help_text="Checked exact lines supplied by the owner, kept across automatic rewrites.",
    )
    shortened_from = models.JSONField(
        default=list,
        blank=True,
        help_text="The lines this line was shortened from, oldest first, because their audio "
        "was too long for a B-roll clip. A starting picture made for one of them still suits "
        "it. Emptied when the line changes any other way.",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PLANNED)
    removed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the producer removed the scene from the plan. Blank while it is in "
        "it. A removed scene keeps its steps and what they made, and its last number.",
    )

    # The first manager is the default, which `job.scenes` uses too: only the plan's scenes.
    objects = InThePlan()
    with_removed = models.Manager()  # noqa: DJ012 (a manager, read as a field)

    class Meta:
        ordering = ["job", "number"]
        base_manager_name = "with_removed"
        constraints = [
            models.UniqueConstraint(
                fields=["job", "number"],
                condition=models.Q(removed_at__isnull=True),
                name="one_scene_per_number",
            )
        ]

    def __str__(self) -> str:
        return f"Scene {self.number}: {self.line}"

    @property
    def planned_product_photo(self) -> str:
        if self.plan_photo_this_way is not None:
            return self.plan_photo_this_way
        return self.photo_this_way

    def plan_again(self) -> bool:
        """Plan the scene again if it is finished, as when it gets a new starting picture: its
        clip shows the old one, so the ad isn't assembled until a clip is made from the new
        one (#133). Saved at once. Gives whether it was finished."""
        planned = Scene.objects.filter(pk=self.pk, status=self.Status.FINISHED).update(
            status=self.Status.PLANNED
        )
        if planned:
            self.status = self.Status.PLANNED
        return bool(planned)

    def photos_in_use(self) -> models.QuerySet[ReferencePhoto]:
        """The shop owner's photos the scene uses now, which go with its later steps: those no
        going back set aside."""
        return self.reference_photos.filter(set_aside_at__isnull=True)

    def change_line(
        self,
        line: str,
        shows: str | None = None,
        *,
        broll: dict[str, Any] | None = None,
        kind: str | None = None,
    ) -> None:
        """Give the scene a new line, what it shows if `shows` isn't None, and its B-roll
        labels if `broll` isn't None, unsaved. A changed scene needs a new clip. An explicit
        B-roll kind allows an empty action. Omitting `shows` on a line-only edit keeps the
        details of an existing B-roll scene. A legacy edit giving an empty action without
        setting the kind clears B-roll details."""
        if kind is not None and kind != self.kind:
            self.kind = kind
            self.status = self.Status.PLANNED
        if line != self.line:
            self.line = line
            self.shortened_from = []
            self.status = self.Status.PLANNED
        if shows is not None and shows != self.shows:
            self.shows = shows
            self.status = self.Status.PLANNED
            self.scene_pictures = []
            self.piece = None
        for field, value in (broll or {}).items():
            if value != getattr(self, field):
                setattr(self, field, value)
                self.status = self.Status.PLANNED
        keeps_broll = self.kind == self.Kind.BROLL and (kind is not None or shows is None)
        if not self.shows and not keeps_broll:
            self.broll_kind = self.person_shown = self.usage = self.result = ""
            self.needs = []
            self.owner_part = None

    def portrait_shown(self) -> ProducedItem | None:
        """The presenter's portrait as it stands, when the scene shows the presenter: talking
        to camera, or a B-roll scene with their face in it. None otherwise, or before the
        person is made. A new portrait makes what shows them stale (spec #247 point 9)."""
        shows_saved_person = (
            self.saved_person_in_shot
            if self.saved_person_in_shot is not None
            else (
                not (self.shows or self.kind == self.Kind.BROLL)
                or self.person_shown == self.PersonShown.HAS_FACE
            )
        )
        if not shows_saved_person:
            return None
        if self.people is not None:
            return None
        from .cast import portrait
        from .plan_form import EARLIER_PRESENTER

        return portrait(self.job, EARLIER_PRESENTER)

    def drawn_frame_choices(self) -> tuple[str, ...]:
        """Which of PRODUCT_FRAME_CHOICES the scene's picture is drawn from now."""
        if distance_only_said(self.ends_on_end_picture, self.saved_person_in_shot):
            return tuple(field for field in PRODUCT_FRAME_CHOICES if field != "distance")
        return PRODUCT_FRAME_CHOICES

    def keeps_footage_at_any_distance(
        self, ends_on_end_picture: str | None, person_in_shot: bool | None
    ) -> bool:
        """Whether the scene, planned with these two answers, can say another distance and keep
        its footage. One with a distance from before the box had its picture drawn from it."""
        return distance_only_said(ends_on_end_picture, person_in_shot) and (
            not self.distance or bool(self.ends_on_end_picture)
        )

    def said_boxes(self) -> dict[str, str]:
        """The two boxes of a clothes ad's shot, or nothing when it has not said them."""
        if not self.ends_on_end_picture:
            return {}
        return {"distance": self.distance, "ends_on_end_picture": self.ends_on_end_picture}

    def plan_choices(self) -> dict[str, Any]:
        """The checked form's inputs, separate from the old style's filming fields."""
        choices = {field: getattr(self, field) for field in PLAN_CHOICES} if self.on_screen else {}
        choices.update(
            {
                field: value
                for field in self.drawn_frame_choices()
                if (value := getattr(self, field))
            }
        )
        if self.people is not None:
            from .cast import portrait_keys

            choices.update(
                people=self.people, speaker=self.speaker, cast_portraits=portrait_keys(self)
            )
        return choices

    def plan_print(self) -> str:
        """A fingerprint of the scene's plan and its ad's chosen plan: every field of the
        scene but those in NOT_THE_SCENES_PLAN, and of the plan's per-scene boxes only its
        own. Equal prints mean nothing planned changed. A field left out of that list counts
        as plan, so a new field can only keep a result that finished on hold unshown, never
        show one wrongly."""
        planned = {
            field.name: field.value_from_object(self)
            for field in Scene._meta.concrete_fields
            if field.name not in NOT_THE_SCENES_PLAN
        }
        if "distance" not in self.drawn_frame_choices():
            planned["distance"] = ""
        from agents.models import PLAN_DETAIL

        chosen = Job.with_dropped.filter(pk=self.job_id).values_list("chosen_plan", flat=True)
        plan = chosen.first() or {}
        detail = plan.get(PLAN_DETAIL)
        if isinstance(detail, dict) and isinstance(boxes := detail.get("scenes"), list):
            # Scene edits move each scene's boxes with it, so only this scene's own count.
            own = boxes[self.number - 1] if 0 < self.number <= len(boxes) else None
            plan = plan | {PLAN_DETAIL: {**detail, "scenes": own}}
        both = {"scene": planned, "chosen_plan": plan}
        return hashlib.sha256(json.dumps(both, sort_keys=True, default=str).encode()).hexdigest()

    def current_picture(self) -> ProducedItem | None:
        """The starting picture the scene's clip is made from: the newest version made for what
        the scene shows as it stands, or brought back (#143). A new line keeps its picture
        (spec #247 point 9: a new line makes its audio, transcript and clip stale), and so does
        a new reference list, which only a clip is sent. Scene-agent B-roll pictures instead
        track the line, action, place and selected photos recorded when they were drawn."""
        from . import scene_pictures

        if self.produced.filter(
            kind=ProducedItem.Kind.STARTING_PICTURE, step__kind__in=scene_pictures.DRAWING_STEPS
        ).exists():
            return scene_pictures.current(self)
        return (
            self.produced.filter(
                kind=ProducedItem.Kind.STARTING_PICTURE,
                step__kind=SceneStep.Kind.STARTING_PICTURE,
                step__status=SceneStep.Status.FINISHED,
                **SceneStep.picture_made_for(self, through="step__"),
            )
            .order_by("version")
            .last()
        )


class ReferencePhoto(models.Model):
    """A photo the shop owner attached to a note, kept on a scene that uses it (Reference
    photo, CONTEXT.md): the one thing to take from it, and a clean picture of only that thing,
    drawn from it once and sent in its place. It stays with the scene for every later step, its
    starting pictures and its clips alike, until going back sets it aside: then the scene uses
    the photos the version gone back to was made with (fix redesign, decision 8)."""

    class Use(models.TextChoices):
        # The thing is in the starting picture, or should be from the start: drawn into it.
        PICTURE = "picture"
        # The thing only shows during the clip: its clean picture goes to the video model.
        CLIP = "clip"

    scene = models.ForeignKey(Scene, on_delete=models.CASCADE, related_name="reference_photos")
    file = models.CharField(max_length=500, help_text="The shop owner's photo, in the file store.")
    thing = models.CharField(
        max_length=200, help_text='The one thing taken from it, such as "black toilet".'
    )
    use = models.CharField(max_length=10, choices=Use.choices)
    drawn = models.CharField(
        max_length=500,
        blank=True,
        help_text="The clean picture of only the thing, drawn from the photo, in the file "
        "store. Blank until it is drawn.",
    )
    words = models.TextField(
        blank=True,
        help_text="For a photo of an owner part: what the shop owner said to change in it, "
        "with the photo or after, drawn into every picture of it. Blank for none.",
    )
    set_aside_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When going back to a version made without it set it aside. Blank while the "
        "scene uses it, and again once going back to a version made with it.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"Scene {self.scene.number}'s photo of {self.thing}"


# The earlier worker used this value. It remains readable on saved steps and their versions.
HISTORICAL_SCENE_WORK = "scene_agent"


class SceneStep(models.Model):
    """One piece of a scene's work, run in the background: its starting picture, and later
    its audio, transcript and clip. A scene tool starts it and returns at once; when it
    finishes or fails, the producer is told on its next turn."""

    class Kind(models.TextChoices):
        STARTING_PICTURE = "starting_picture"
        DRAW_SCENE_PICTURE = "draw_scene_picture"
        END_SCENE_PICTURE = "end_scene_picture"
        LINE_AUDIO = "line_audio"
        TRANSCRIPT = "transcript"
        CLIP = "clip"
        FILM_SCENE = "film_scene"

    class Way(models.IntegerChoices):
        """Historical filming mode; see ADR 0012's archived B-roll picture logic."""

        FROM_PICTURE = 1, "From a starting picture"
        FROM_EXAMPLES = 3, "From example pictures"

    class Status(models.TextChoices):
        RUNNING = "running"
        FINISHED = "finished"
        STOPPED = "stopped"
        FAILED = "failed"
        # Waiting for the worker when the shop owner pressed pause, so never worked on: free.
        # The pause note tells the producer of it, not its own result.
        CANCELLED = "cancelled"

    scene = models.ForeignKey(Scene, on_delete=models.CASCADE, related_name="steps")
    kind = models.CharField(max_length=30, choices=Kind.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    reason = models.TextField(blank=True, help_text="Why it failed or was stopped.")
    tool_call = models.ForeignKey(
        "agents.ToolCall",
        on_delete=models.CASCADE,
        related_name="scene_steps",
        help_text="The tool call that started it, which its model calls are charged to.",
    )
    line = models.TextField(help_text="The scene's line when the step started.")
    shows = models.TextField(
        blank=True,
        help_text="What the scene showed when the step started: blank for the person "
        "talking to camera.",
    )
    plan_choices = models.JSONField(
        default=dict, blank=True, help_text="The scene's plan-form choices when the step started."
    )
    said_boxes = models.JSONField(
        default=dict,
        blank=True,
        db_default={},
        help_text="For a clothes ad's shot, the distance and ends_on_end_picture it said when the "
        "step started. Never decides whether the step is out of date. Empty when not said.",
    )
    broll_kind = models.CharField(
        max_length=20,
        choices=Scene.BrollKind.choices,
        blank=True,
        help_text="The scene's B-roll kind when the step started.",
    )
    person_shown = models.CharField(
        max_length=20,
        choices=Scene.PersonShown.choices,
        blank=True,
        help_text="Whether the scene showed the presenter's face when the step started.",
    )
    usage = models.TextField(
        blank=True, help_text="How the scene used the product when the step started."
    )
    broll_result = models.TextField(
        blank=True, help_text="The result the scene ended on when the step started."
    )
    needs = models.JSONField(
        default=list,
        blank=True,
        help_text="What the scene needed that the main photo can't show when the step started.",
    )
    owner_part = models.JSONField(
        null=True,
        blank=True,
        help_text="The scene's owner part when the step started. Blank for none.",
    )
    scene_pictures = models.JSONField(
        default=list,
        blank=True,
        help_text="The scene's scene pictures when the step started, as the scene keeps them: "
        "a clip is made for its reference list, so a new list makes it stale.",
    )
    piece = models.JSONField(
        null=True,
        blank=True,
        help_text="The scene's video piece when the step started. Null for none.",
    )
    excluded = models.JSONField(
        default=list,
        blank=True,
        help_text="The library numbers the scene excluded when the step started: never sent "
        "for it.",
    )
    place = models.ForeignKey(
        "ProducedItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The scene's own place when the step started (Scene.place): a clip is sent "
        "the drawn picture of its place, so a new place makes it stale. Blank for the ad's.",
    )
    portrait = models.ForeignKey(
        "ProducedItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The presenter's portrait when the step started, for a scene showing them "
        "(Scene.portrait_shown): a new person makes its picture and clip stale. Blank for a "
        "scene that doesn't show them.",
    )
    note = models.TextField(
        blank=True, help_text="What the producer asked for, beyond the line. Blank for nothing."
    )
    owner_note = models.TextField(
        blank=True,
        help_text="For a clip step that hands its scene to the fixing agent for the shop "
        "owner's note (door 2): their note, word for word. Blank for every other step.",
    )
    fix_goal = models.TextField(
        blank=True,
        help_text="For a door 2 step: what must be different, as the producer's instruction "
        "says it. Blank otherwise.",
    )
    look_words = models.TextField(
        blank=True,
        help_text="For a door 2 step: what the producer's look at the scene's clip found, in "
        "its words (root cause and direction). Blank for none.",
    )
    photo = models.ForeignKey(
        ProductPhoto,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The product photo the starting picture was made from.",
    )
    photo_reason = models.TextField(blank=True, help_text="Why that photo suits the line.")
    prompt = models.TextField(blank=True, help_text="What the picture model was asked to make.")
    prompt_reason = models.TextField(blank=True, help_text="Why the prompt asks for that.")
    motion_prompt = models.TextField(
        blank=True,
        help_text="For a B-roll scene's starting picture, how the video model is asked to "
        "move it. Blank for a talking scene, whose clips all move the same way.",
    )
    way = models.PositiveSmallIntegerField(
        choices=Way.choices,
        null=True,
        blank=True,
        help_text="For a B-roll scene's starting picture, how its clip is made: 1, from a "
        "starting picture made from the main photo; 3, from example pictures, with no "
        "picture made. Blank for a talking scene, and for a B-roll scene planned before it "
        "had its B-roll labels.",
    )
    pictures_sent = models.JSONField(
        default=list,
        blank=True,
        help_text="For a B-roll scene's starting picture, the pictures sent, in order, each "
        'with its job, such as [{"image": 1, "photo": 3, "job": "the product, only how it looks"}, '
        '{"image": 2, "portrait": true, "job": "the presenter"}], the ad\'s before-picture last '
        'with "before_picture": true. Empty otherwise.',
    )
    reference_photos = models.ManyToManyField(
        ReferencePhoto,
        blank=True,
        related_name="+",
        help_text="For a B-roll scene's step, the shop owner's photos its scene used when it "
        "started, fixed then: a starting picture is drawn with those used in it, and a clip is "
        "made in reference mode with those that show only during it.",
    )
    made_from = models.ForeignKey(
        "ProducedItem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="What the step makes its item from, fixed when it starts: the voice that "
        "speaks a line's audio, or the audio a transcript is heard in or a clip speaks.",
    )
    picture = models.ForeignKey(
        "ProducedItem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="The starting picture a clip animates, fixed when it starts. Blank for a "
        "B-roll scene made way 3, which has none.",
    )
    picture_step = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="For a clip, the starting picture step it was made from, fixed when it "
        "starts: for a B-roll scene made way 3, it holds the example pictures and the prompt.",
    )
    result = models.TextField(
        blank=True,
        help_text="What the producer is told when the step finishes or fails. Blank while it runs.",
    )
    pictures = models.JSONField(
        default=list, blank=True, help_text="Pictures shown with the result, by label and file key."
    )
    started_at = models.DateTimeField(auto_now_add=True)
    seen_at = models.DateTimeField(
        default=timezone.now,
        help_text="The step's heartbeat: when it was started, then every "
        "STEP_HEARTBEAT_SECONDS while it works. A running step that hasn't been seen for "
        "STEP_DEAD_AFTER_SECONDS has died, and no longer keeps its session busy.",
    )
    taken_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When a worker started its work, from when its heartbeat beats. Blank while "
        "it waits for a worker.",
    )
    finished_at = models.DateTimeField(
        null=True, blank=True, help_text="When it finished or failed. Blank while it runs."
    )
    producer_read_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the producer was first given the result. Until then the producer "
        "doesn't stop, so no result is lost.",
    )
    given_as_scene = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="The scene's number when the producer was first given the result, so the "
        "result keeps that number in its conversation after a plan edit renumbers the scenes. "
        "Blank until given, and for results given before it was kept.",
    )
    pictures_hidden = models.BooleanField(default=False, db_default=False)
    plan_at_start = models.CharField(
        max_length=64,
        blank=True,
        db_default="",
        help_text="A fingerprint of the scene's plan and the ad's chosen plan when the step "
        "started (Scene.plan_print). Blank for a step started before it was kept: then code can't "
        "tell whether the plan changed since.",
    )

    class HeldResult(models.TextChoices):
        """What became of a result that finished while the work was on hold (#1189)."""

        WAITING = "waiting"
        CARRIED_ON = "carried_on"
        KEPT = "kept"

    held_result = models.CharField(
        max_length=10,
        choices=HeldResult.choices,
        blank=True,
        db_default="",
        help_text="For a step that finished while the work was on hold: waiting until the "
        "producer resumes the work, then carried on (shown as if never held) or kept unshown. "
        "Blank otherwise.",
    )

    class Meta:
        ordering = ["started_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["scene", "kind"],
                condition=models.Q(status="running"),
                name="one_running_step_per_scene_and_kind",
            )
        ]

    def __str__(self) -> str:
        return f"Scene {self.scene.number} {self.kind} ({self.status})"

    def cost_usd(self) -> Decimal:
        """What the step's work cost: its tool call's model calls and, for a clip step the
        fixing agent fixed, the agent's own, its turns and tries."""
        from gateway.models import ModelCall

        cost: Decimal | None = ModelCall.objects.filter(
            Q(tool_call=self.tool_call_id) | Q(tool_call__agent_fix__step=self)
        ).aggregate(cost=Sum("cost_usd"))["cost"]
        return cost or Decimal(0)

    @property
    def fixes_a_note(self) -> bool:
        """Whether the step hands its scene to the fixing agent for the shop owner's note
        (door 2): the producer's fix_scene."""
        return bool(self.owner_note)

    def shown_before(self, kind: str) -> ProducedItem | None:
        """The scene's newest item of `kind` made before the step started: what the shop owner
        saw last, so an item the step made, or brought back, is never it."""
        return (
            self.scene.produced.filter(kind=kind, created_at__lt=self.started_at)
            .order_by("-version")
            .first()
        )

    def scene_choices(self) -> dict[str, Any]:
        """The plan choices a restored scene gets back from this step."""
        said = {name: box for name, box in self.said_boxes.items() if name != BEFORE_FIX_STEP}
        return {**self.plan_choices, **said}

    @staticmethod
    def snapshot(scene: Scene) -> dict[str, Any]:
        """What a step started for `scene` as it stands keeps of it: its line, what it shows,
        its B-roll labels, its reference list (its scene pictures and piece), its own place and
        the portrait of the presenter it shows."""
        return {
            "line": scene.line,
            "shows": scene.shows,
            "plan_choices": scene.plan_choices(),
            "said_boxes": scene.said_boxes(),
            "portrait": scene.portrait_shown(),
            **{STEP_BROLL_FIELDS[field]: getattr(scene, field) for field in BROLL_FIELDS},
            **{field: getattr(scene, field) for field in CLIP_ONLY_INPUTS},
        }

    @staticmethod
    def picture_made_for(scene: Scene, through: str = "") -> dict[str, Any]:
        """`made_for` for a starting picture: what the scene shows and its B-roll labels,
        never its line or what only its clip is made from."""
        made_for = SceneStep.made_for(scene, through, picture=True)
        del made_for[f"{through}line"]
        return made_for

    @staticmethod
    def references_made_for(scene: Scene, through: str = "") -> dict[str, Any]:
        """`made_for` of only what a clip alone is made from (CLIP_ONLY_INPUTS): the filter
        for clips made through `through`, such as "step__", for the scene's references as
        they stand."""
        return {
            key: value
            for key, value in SceneStep.made_for(scene, through).items()
            if key.removeprefix(through).removesuffix("__isnull") in CLIP_ONLY_INPUTS
        }

    @staticmethod
    def made_for(scene: Scene, through: str = "", *, picture: bool = False) -> dict[str, Any]:
        """The filter for steps made for `scene` as it stands, or for what steps made
        `through` a relation to them, such as "step__": those whose snapshot is still up to
        date. With `picture`, for a starting picture: what only the clip is made from left
        out, so a new reference list leaves the picture as it is."""
        made_for = {
            f"{through}{field}": value
            for field, value in SceneStep.snapshot(scene).items()
            if field != "said_boxes" and not (picture and field in CLIP_ONLY_INPUTS)
        }
        drawn_from = scene.drawn_frame_choices()
        if "distance" not in drawn_from:
            # A step made before the shot said its boxes may have drawn from a distance: that one
            # is made for the scene only at the same distance.
            if picture:
                undrawn = Q(plan_choices__distance__isnull=True)
                same = Q(plan_choices__distance=scene.distance)
            else:
                choices = made_for.pop(f"{through}plan_choices")
                undrawn = Q(plan_choices=choices)
                same = Q(plan_choices={**choices, "distance": scene.distance})
            made_for[f"{through}id__in"] = SceneStep.objects.filter(undrawn | same).values("id")
        if picture and scene.on_screen:
            choices = made_for.pop(f"{through}plan_choices")
            made_for.update(
                {
                    f"{through}plan_choices__{field}": choices[field]
                    for field in PICTURE_PLAN_CHOICES
                }
            )
            for field in drawn_from:
                key = f"{through}plan_choices__{field}"
                if field in choices:
                    made_for[key] = choices[field]
                else:
                    made_for[f"{key}__isnull"] = True
        # No owner part or piece is SQL NULL, which an exact None doesn't match in a JSON
        # field.
        for field in ("owner_part", "piece"):
            if getattr(scene, field) is None and f"{through}{field}" in made_for:
                del made_for[f"{through}{field}"]
                made_for[f"{through}{field}__isnull"] = True
        return made_for


class ProducedItem(models.Model):
    """Something a model made for a job, such as the portrait or the voice. Each belongs to
    the job or to one scene, and a remake is a new version: nothing is overwritten."""

    class Kind(models.TextChoices):
        PORTRAIT = "portrait"
        VOICE = "voice"
        STARTING_PICTURE = "starting_picture"
        END_PICTURE = "end_picture"
        LINE_AUDIO = "line_audio"
        TRANSCRIPT = "transcript"
        CLIP = "clip"
        FINISHED_AD = "finished_ad"
        MUSIC = "music"
        # The place the ad's B-roll scenes happen in, before any starts: every B-roll
        # starting picture is drawn from it.
        BEFORE_PICTURE = "before_picture"
        # The ad's room alone, with nothing of any scene in it: for the scenes nobody is
        # seen in (spec #210 point 12; spec 2 item 53). Taken out of the person-in-room
        # picture (spec #401), or drawn from the before-picture when the ad has no presenter.
        ROOM_ALONE = "room_alone"
        # The presenter in the before-picture's room, relaxed, nothing else happening, drawn
        # in one go from the portrait and words: for the scenes the presenter is seen in
        # (spec #210 point 12, spec #401).
        PERSON_IN_ROOM = "person_in_room"
        # One scene's own room and its own person-in-room picture, made by the fixing
        # agent's place_edit for that scene only, sent in place of the ad's (#237).
        SCENE_ROOM = "scene_room"
        SCENE_PERSON_IN_ROOM = "scene_person_in_room"

    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name="produced")
    scene = models.ForeignKey(
        Scene,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="produced",
        help_text="Blank when it belongs to the whole job.",
    )
    step = models.ForeignKey(
        SceneStep,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="produced",
        help_text="The scene step that made it. Blank for what belongs to the whole job.",
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    version = models.PositiveSmallIntegerField(default=1)
    cast_name = models.CharField(max_length=100, blank=True)
    file = models.CharField(
        max_length=500,
        blank=True,
        help_text="Key in the file store: the picture, the line's audio, the clip, the "
        "finished ad, the music, or the voice's measuring sample. Blank for a voice not "
        "measured yet, and for a transcript.",
    )
    voice_id = models.CharField(max_length=200, blank=True)
    voice_deleted = models.BooleanField(
        default=False,
        help_text="The voice was deleted from the voice service's account to make room for "
        "another ad's (jobs/voices.py): what was said in it is kept, but it can't speak "
        "again, so a new voice is designed when the ad next needs one.",
    )
    words_per_second = models.FloatField(
        null=True, blank=True, help_text="The voice's measured speaking speed."
    )
    made_from = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="What it was made from: for a line's audio, the voice that spoke it; for a "
        "transcript, the audio it was heard in; for a clip, the audio it speaks; for a "
        "finished ad, the music under its voice; for a person-in-room picture, the "
        "before-picture or room whose words it was drawn from; for a room alone, the "
        "person-in-room picture it was taken out of, or the before-picture.",
    )
    picture = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="The starting picture a clip animates.",
    )
    person = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="For a picture of the presenter in a place (the ad's or a scene's own), the "
        "portrait they were drawn from: a new person is drawn there again.",
    )
    seconds = models.FloatField(
        null=True,
        blank=True,
        help_text="How long the audio, the clip, the finished ad or the music lasts.",
    )
    text = models.TextField(
        blank=True,
        help_text="The transcript, exactly as it was heard, what the music was asked to "
        "sound like, or what a picture of a place was asked to show.",
    )
    words = models.JSONField(
        default=list,
        blank=True,
        help_text="Each word heard, with when it starts and ends in seconds: "
        '[{"text", "start", "end"}, ...].',
    )
    cuts = models.JSONField(
        default=list,
        blank=True,
        help_text="For a finished ad, each scene in the order it plays: its clip, the part of "
        "the clip kept, and where that part plays in the ad, in seconds: "
        '[{"scene", "clip", "clip_start", "clip_end", "start", "end"}, ...].',
    )

    captions = models.JSONField(
        default=list,
        blank=True,
        help_text="For a finished ad, the words drawn along its bottom as they were spoken, "
        'a few at a time, and when each shows, in seconds: [{"text", "start", "end"}, ...].',
    )
    music_mix = models.JSONField(
        null=True,
        blank=True,
        help_text="For a finished ad, the music levels used in this version. Blank uses the "
        "starting levels.",
    )
    music_ending = models.JSONField(
        null=True,
        blank=True,
        help_text="For music, its song's own ending (jobs.music_ending.Ending): when the final "
        'hit starts and its last sound, in seconds of the track: {"hit", "last_sound"}, or '
        '{"missing": why} when it has no usable one. For a finished ad, how its music ended: '
        '{"hit", "seam", "ending_from", "on_beat"} on the ad clock when it ended on the '
        'song\'s own final hit, or {"faded": why}. Blank when never looked for.',
    )
    music_beat_cuts = models.JSONField(
        null=True,
        blank=True,
        help_text="Scene numbers whose cuts were fitted to audible beats in this finished ad. "
        "Null for ads rendered before the current music fitting.",
    )
    beats = models.JSONField(
        null=True,
        blank=True,
        help_text='For a clothes ad\'s music, its beats (jobs.ad_beats): {"times", '
        '"track_seconds"} in seconds from its first sound, "times" null when it has no steady '
        'beat, or {"failed": why} when they could not be looked for. Blank when never looked for.',
    )
    audio_mastering_attempted = models.BooleanField(
        default=False,
        db_default=False,
        help_text="This finished ad went through audio mastering, including any reported fallback.",
    )
    end_card = models.JSONField(
        null=True,
        blank=True,
        help_text="For a finished ad, the end card it ends on (jobs.assembly.EndCard): its "
        '"start" and "end" in seconds, its photo\'s "file" key (blank for none) and the '
        '"card" it drew from (jobs.card_parts.CardParts, spec #783). Older ads kept the name, '
        "line, price and website instead. Blank for an ad made before end cards (spec #401).",
    )
    ruling = models.JSONField(
        null=True,
        blank=True,
        help_text="For a B-roll clip, the clip judge's ruling (jobs.clip_judge.judged): its "
        "verdict, each check's, how many answers failed, each failed answer's problems and "
        "whole answer, the problems let go, every answer, and the pictures it was shown. "
        "Blank for a clip not judged.",
    )
    sent = models.JSONField(
        null=True,
        blank=True,
        help_text="For a B-roll clip, what the video API was sent for it (jobs.library."
        "SentList): the pictures in order, the pieces, what was left out, the recolours and "
        "the prompt. Blank for a clip made before cut-and-send, and for anything else.",
    )
    remake = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="For a B-roll clip the fixing agent filmed again because the clip judge "
        "failed its step's first clip: which try it is, from 1. Older remakes by code (the "
        "auto-fix, #155) are 1 or 2.",
    )
    motion_prompt = models.TextField(
        blank=True,
        db_default="",
        help_text="For a remade clip, the video prompt written for it from what the judge saw "
        "wrong.",
    )
    change = models.TextField(
        blank=True,
        db_default="",
        help_text="For a starting picture or clip, the change it was made for, in the shop "
        'owner\'s words, as its scene version\'s label ("black toilet"), or "back to v2" for '
        "one brought back by going back. Blank for the ad's first making.",
    )
    back_to = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="For a starting picture or clip brought back by going back, the scene "
        "version gone back to. Blank otherwise.",
    )
    preview_file = models.CharField(
        max_length=500,
        blank=True,
        default="",
        db_default="",
        help_text='For a finished ad, the file-store key of its copy with "AdForge preview" '
        "across the picture (jobs/preview_copy.py). Blank until it is made, and for any other "
        "item.",
    )
    made_on = models.JSONField(
        null=True,
        blank=True,
        help_text="For a finished ad, the machine and code that made it (spec #1974): "
        '{"machine", "branch", "commit"}, blank where a setting was unset. The row\'s '
        'created_at is when, unless "at" says so: a version shown again from an older one '
        "keeps that one's time. Blank for an ad made before it was kept.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["job", "kind", "version"]
        indexes = [
            # Asked for every video sent to a viewer who may not have a finished ad's clean file.
            models.Index(
                fields=["file"], condition=models.Q(kind="finished_ad"), name="finished_ad_file"
            )
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["job", "scene", "kind", "version"],
                name="one_item_per_version",
                nulls_distinct=False,
            )
        ]

    def __str__(self) -> str:
        return f"{self.kind} v{self.version}"

    @property
    def filmed_cuts(self) -> list[dict[str, Any]]:
        """The parts of this finished ad backed by clips from the file store."""
        return [cut for cut in self.cuts if cut["clip"] is not None]


def most_tries() -> int:
    """The most tries the fixing agent may film of one scene, as the agent keeps it."""
    # The agent works the jobs' models, so it is imported when it is used.
    from agents.scene_agent.lifecycle import MOST_TRIES

    return MOST_TRIES


class AgentFix(models.Model):
    """The fixing agent's work on one B-roll scene (door 1, door 2, try,
    give-up): the scene's clip step it fixes, what failed, and how it ended. Every try it
    films is one of its `tries`, each a version the shop owner can see and pick."""

    class Door(models.TextChoices):
        # The clip judge failed the scene's clip.
        JUDGE = "judge"
        # The shop owner's note about the scene, handed over by the producer's fix_scene.
        OWNER = "owner"

    step = models.OneToOneField(
        SceneStep,
        on_delete=models.CASCADE,
        related_name="agent_fix",
        help_text="The scene's clip step the agent fixes: for door 1, the step whose clip the "
        "judge failed; for door 2, the step made for the owner's fix.",
    )
    is_scene_agent = models.BooleanField(default=False)
    door = models.CharField(max_length=10, choices=Door.choices)
    note = models.TextField(blank=True, help_text="For door 2, the shop owner's note.")
    goal = models.TextField(
        blank=True,
        help_text="For door 2, one sentence in the owner's words saying what must be "
        "different. Blank for door 1.",
    )
    first_clip = models.ForeignKey(
        ProducedItem,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="Try 0: the clip the judge failed, or the one the owner noted.",
    )
    ruling = models.JSONField(
        null=True, blank=True, help_text="The clip judge's ruling on try 0, as handed over."
    )
    scene_before = models.JSONField(
        default=dict, help_text="The scene's row before try 1, put back on a give-up."
    )
    cap = models.PositiveSmallIntegerField(
        default=most_tries, help_text="The most tries it may film."
    )
    redraws = models.PositiveSmallIntegerField(
        default=0, help_text="Start pictures in a row that failed their check since the last try."
    )
    said = models.JSONField(
        default=list,
        blank=True,
        help_text="What the agent said with its turns, each with how many tools it had called "
        'before, and whether it called none: [{"at", "text", "no_call"}, ...].',
    )
    passed = models.ForeignKey(
        ProducedItem,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="The passing try's clip, the scene's clip now. Blank until one passes.",
    )
    gave_up = models.TextField(
        blank=True,
        help_text="The agent's reason, when it gave up; or, when the tries cap ended it, code's "
        "words saying so.",
    )
    ended_by_cap = models.BooleanField(
        default=False,
        help_text="Whether code ended it at the tries cap, with no try passed, rather than the "
        "agent giving up.",
    )
    picked = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="On a give-up, the try the agent picks as best, for the owner to see marked.",
    )
    said_to_camera = models.BooleanField(
        default=False,
        help_text="Whether a door 1 give-up had the scene said to camera, as one did before "
        "2026-10-23; one since keeps its last try.",
    )
    kept = models.ForeignKey(
        ProducedItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="On a give-up, the clip kept in the ad: for a fix's clip, the clip the scene "
        "had before, brought back; for a door 1 give-up since 2026-10-23, the last try.",
    )
    camera_before = models.JSONField(
        default=dict,
        blank=True,
        help_text="On a give-up said to camera, what saying it changed, to put back when the "
        "shop owner picks a try: the scene's shows, B-roll labels, shortened_from and "
        "second_state, and the next scene's second_state.",
    )
    look = models.TextField(
        blank=True,
        help_text="For door 2, what the producer's look at the noted clip found. Blank for none.",
    )
    paused_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the shop owner's pause parked it between tries (spec #247 point 14a): "
        "it ended as a give-up does and waits for the producer to carry it on. Blank while it "
        "isn't parked so.",
    )
    resumed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the producer last carried it on after the pause parked it. Blank if never.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"Scene {self.step.scene.number} fixed by the agent ({self.door})"

    @property
    def picked_clip(self) -> ProducedItem | None:
        """On a give-up, the clip of the try the agent picks as best."""
        if self.picked is None:
            return None
        chosen = self.tries.filter(number=self.picked).select_related("clip").first()
        return chosen.clip if chosen is not None else None


class SceneAgentRun(models.Model):
    """A scene conversation's instruction and independent picture/clip allowance."""

    SUPERSEDED = "Superseded by a new owner note."
    PENDING_DELIVERED = "Handed to the next scene step."

    agent_fix = models.ForeignKey(AgentFix, on_delete=models.CASCADE, related_name="scene_runs")
    asked_filing = models.ForeignKey(
        "agents.AskedChangeFiling",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="runs",
        help_text="The owner ask this window answers, via its asked change and scene.",
    )
    step_failed = models.BooleanField(
        db_default=False, help_text="Its scene step failed while this run was active."
    )
    number = models.PositiveIntegerField()
    instruction = models.TextField()
    quotes = models.JSONField(default=list, blank=True)
    scene_before = models.JSONField(default=dict)
    scene_edits = models.JSONField(
        default=dict,
        db_default={},
        blank=True,
        help_text="Before and after values of tentative scene edits.",
    )
    starting_pictures = models.PositiveSmallIntegerField(default=0)
    end_pictures = models.PositiveSmallIntegerField(default=0)
    starting_picture_limit = models.PositiveSmallIntegerField(
        default=6, help_text="Starting-picture tries this run may use."
    )
    end_picture_limit = models.PositiveSmallIntegerField(
        default=6, help_text="End-picture tries this run may use."
    )
    clips = models.PositiveSmallIntegerField(default=0)
    asked = models.BooleanField(default=False)
    reason = models.TextField(blank=True)
    kept = models.ForeignKey(
        ProducedItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The clip this run selected before any version was brought back.",
    )
    still_wrong = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["agent_fix", "number"], name="unique_scene_agent_run")
        ]

    def __str__(self) -> str:
        return f"Scene agent {self.agent_fix_id}, run {self.number}"


class AgentFixTry(models.Model):
    """One try of the fixing agent: the scene row as filmed, both prompts, the start picture
    and clip, and what the clip judge said."""

    agent_fix = models.ForeignKey(AgentFix, on_delete=models.CASCADE, related_name="tries")
    number = models.PositiveSmallIntegerField(help_text="1, 2, 3... in the order filmed.")
    tool_call = models.ForeignKey(
        "agents.ToolCall",
        on_delete=models.CASCADE,
        related_name="+",
        help_text="The agent's film_again call, which the try's work is charged to.",
    )
    step = models.ForeignKey(
        SceneStep,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The try's clip step. Blank for a try whose picture kept failing its check.",
    )
    picture = models.ForeignKey(
        ProducedItem, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    clip = models.OneToOneField(
        ProducedItem,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="agent_try",
        help_text="The try's clip. Blank for a try whose picture kept failing its check.",
    )
    scene_row = models.JSONField(
        default=dict,
        help_text="The scene as filmed: line, shows, result, broll_kind, person_shown.",
    )
    new_picture = models.BooleanField(default=False)
    picture_prompt = models.TextField(blank=True)
    video_prompt = models.TextField(blank=True, help_text="As sent, with code's opener.")
    why = models.TextField(
        blank=True,
        help_text="The agent's why, in plain words: tries filmed before root_cause and move.",
    )
    root_cause = models.TextField(
        blank=True,
        help_text="What the agent found caused the last fail, written on every try (spec #210 "
        "US 33): for the record only.",
    )
    move = models.TextField(
        blank=True,
        help_text="What the agent changed this try to fix that cause (spec #210 US 33): for the "
        "record only.",
    )
    would_ask_owner = models.TextField(blank=True, help_text="Nobody is asked: for the record.")
    picture_problems = models.JSONField(
        default=list, blank=True, help_text="What the picture check found in each failed picture."
    )
    # Retired verdicts stay readable and copyable; new tries leave this null (#693).
    fix_check = models.JSONField(
        null=True,
        blank=True,
        help_text='For door 2, whether the owner\'s change is made: {"verdict", "reason"}.',
    )
    sent = models.JSONField(
        null=True,
        blank=True,
        help_text="For a try filmed with references (#235): the sent list built for it before "
        "its clip was asked for, so a worker that stops sends the same; its clip keeps it too. "
        "Null for a try filmed from a start picture.",
    )
    passed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["agent_fix", "number"]
        constraints = [
            models.UniqueConstraint(fields=["agent_fix", "number"], name="one_try_per_number")
        ]

    def __str__(self) -> str:
        return f"Try {self.number}"


class PlanCard(models.Model):
    """The session's Ideas card, or a historical Plan card. It is open until answered or
    replaced by a newer card."""

    session = models.ForeignKey("chat.Session", on_delete=models.CASCADE, related_name="plan_cards")
    tool_call = models.OneToOneField(
        "agents.ToolCall",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The producer's show_plan_card call.",
    )
    card = models.JSONField(
        help_text="The card as the producer wrote it: its opening sentence and its questions, "
        "each with its choices and the producer's pick (agents/plan_card.py:Card)."
    )
    answer = models.JSONField(
        null=True,
        blank=True,
        help_text="The index of the choice the shop owner picked in each question, by the "
        "question's key. Null while the card is open.",
    )
    answered_at = models.DateTimeField(null=True, blank=True)
    replaced_at = models.DateTimeField(
        null=True, blank=True, help_text="When a newer card replaced it; it then takes no answer."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"Plan card {self.pk}"


class OwnerQuestion(models.Model):
    """A question the fixing agent asked the shop owner about a scene, its last resort when
    the ad's library holds nothing for what the fix needs (spec #210 point 23, as the round 7
    spec's section 4 changed it, Julian 2026-10-30). Asking never stops the fix: it keeps
    trying, and the ad never waits. The question is open until the owner answers it; only a
    photo or a video they answer with reaches the fix (jobs/owner_answers.py), and with no
    answer nothing else happens. A question asked before 2026-10-30 may want words."""

    class Wants(models.TextChoices):
        VIDEO = "video"
        PHOTO = "photo"
        WORDS = "words"

    scene = models.ForeignKey(Scene, on_delete=models.CASCADE, related_name="owner_questions")
    agent_fix = models.OneToOneField(
        AgentFix,
        on_delete=models.CASCADE,
        related_name="owner_question",
        help_text="The fix the question parked: one question per scene fix.",
    )
    tool_call = models.OneToOneField(
        "agents.ToolCall",
        on_delete=models.CASCADE,
        related_name="+",
        help_text="The agent's ask_owner call.",
    )
    question = models.TextField(help_text="The agent's question, in its own words.")
    wants = models.CharField(
        max_length=10, choices=Wants.choices, help_text="What the agent asked for."
    )
    asked_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(
        null=True, blank=True, help_text="When the owner answered; blank while it is open."
    )
    answer = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "The shop owner's answer as it was handed in: "
            '{"words": ..., "photos": [keys], "videos": [keys], "instruction": ...}, with '
            '"resumes" when its step runs again for it and "taken" once the fix was handed it. '
            "Blank until then."
        ),
    )

    def __str__(self) -> str:
        return f"Scene {self.scene.number}'s question for the shop owner"
