import uuid
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

from accounts.models import new_token

if TYPE_CHECKING:
    from django.contrib.auth.models import User


class Folder(models.Model):
    """A named place in the sidebar the user files sessions into, as one per test round. A
    folder may sit inside another. Removing it keeps its sessions and folders; they move up
    to the folder it sat in."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(
        max_length=100,
        help_text="Unique among its owner's folders in the same place, whatever the letters' case.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="folders",
        help_text="Whose sidebar it is in. Blank for folders made before accounts.",
    )
    # In the menu's order (StaffStatus.Meta.ordering), prefetched ones too.
    staff_statuses: models.ManyToManyField[StaffStatus, Any] = models.ManyToManyField(
        "StaffStatus",
        blank=True,
        related_name="+",
        help_text="Staff's statuses on the folder, set by hand; only staff see them.",
    )
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="children",
        help_text="The folder it sits in. Blank for the top of the sidebar.",
    )

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                "owner",
                "parent",
                name="folder_name_unique_per_place_any_case",
                nulls_distinct=False,
            )
        ]

    def __str__(self) -> str:
        return self.name


class Session(models.Model):
    """One conversation thread, named and returned to. It holds every message and every
    job made in it."""

    class NameSource(models.TextChoices):
        FIRST_WORDS = "words"
        PRODUCT = "product"
        IDEA = "idea"
        FIXED = "fixed"

    class OpenAIProducerRoute(models.TextChoices):
        AZURE_DOWN = "azure_down"
        AZURE_PICTURE = "azure_picture"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(
        max_length=200,
        blank=True,
        help_text="The name shown in the chat list.",
    )
    name_source = models.CharField(
        max_length=7,
        choices=NameSource.choices,
        default=NameSource.FIRST_WORDS,
        db_default=NameSource.FIRST_WORDS,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    folder = models.ForeignKey(
        Folder,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sessions",
        help_text="Where the user filed it in the sidebar. Blank for none.",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="sessions",
        help_text="The account that made it. Blank for sessions made before accounts: only "
        "staff see those.",
    )
    deleted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the session was hidden from the app. Clear it to restore the session.",
    )
    producer_model = models.CharField(
        max_length=100,
        blank=True,
        default="",
        db_default="",
        help_text="The model this chat's Producer started on. Blank until its first turn "
        "pins the model.",
    )
    gpt_producer_settings = models.JSONField(
        null=True,
        blank=True,
        help_text="The settings reported on the first GPT Producer response. Empty when it "
        "reported neither. Null until the first response.",
    )
    # Both are only changed while holding the session row's lock, as messages are added.
    producer_running = models.BooleanField(
        default=False, help_text="A producer should be working in this session."
    )
    producer_seen_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="The producer's heartbeat. A producer that is running but hasn't been seen "
        "for PRODUCER_DEAD_AFTER_SECONDS has died.",
    )
    producer_thinking_left_through = models.PositiveBigIntegerField(
        default=0,
        db_default=0,
        help_text="Claude refused this chat's replayed thinking (a deploy changed the "
        "Producer's instructions or tools): the thinking of tool calls with this id or a "
        "lower one is no longer sent. 0 when it never refused.",
    )
    claude_on_direct = models.BooleanField(
        default=False,
        db_default=False,
        help_text="Bedrock was too busy for one of this chat's Claude calls, so its calls go to "
        "the direct Anthropic API until its work is done (no scene step running, no page "
        "video being watched); then they try Bedrock again.",
    )
    claude_bedrock_door = models.CharField(
        max_length=20,
        blank=True,
        default="",
        db_default="",
        help_text="The Bedrock door this chat's Claude calls start at (settings "
        "CLAUDE_BEDROCK_DOORS) because the first one was too busy for one of them; blank = "
        "the first door. Kept until its work is done, like claude_on_direct.",
    )
    openai_producer_route = models.CharField(
        max_length=16,
        choices=OpenAIProducerRoute.choices,
        blank=True,
        default="",
        db_default="",
        help_text="Why a GPT Producer uses OpenAI's own API instead of Azure. An outage "
        "move clears when work is done. A shop's picture refusal keeps the route for the chat.",
    )
    ads_count_changed = models.BooleanField(
        default=False,
        db_default=False,
        help_text="Staff changed the owner's free ads since the Producer was last told how many "
        "ads this chat can start: the next turn tells it the count (ticket #1988).",
    )
    producer_read_up_to = models.PositiveIntegerField(
        default=0,
        db_default=0,
        help_text="The last message number included when the producer's conversation was built.",
    )
    # Written only by the producer copy that is working, never as one is sent: a copy waiting
    # in a full queue isn't working, so it mustn't look alive or dead by these.
    producer_copy = models.UUIDField(
        null=True,
        blank=True,
        help_text="Which copy of the producer is working in this session. A second copy of "
        "the task, sent while this one works, quits as it starts. Blank when none works.",
    )
    producer_beat_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="The working producer copy's own heartbeat. Once it is older than "
        "PRODUCER_DEAD_AFTER_SECONDS that copy has died, and another may take its place.",
    )
    producer_gathered_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the Producer last gathered its conversation for a turn, as it moved "
        "its read mark. Blank when it never has.",
    )
    producer_idle_since = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the Producer last stopped working and went idle. Earlier than "
        "producer_gathered_at while it works on.",
    )
    ideas_card_words = models.JSONField(
        null=True,
        blank=True,
        help_text="While the Producer writes the chat's first Ideas card, the words of it the "
        "owner may read so far, for the page (agents/card_words.py). Blank otherwise.",
    )
    paused_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the shop owner pressed pause (spec #247 point 14). While it is set, "
        "every scene tool answers paused and starts nothing; the shop owner's next message "
        "clears it. Blank when not paused.",
    )
    on_hold_since = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the shop owner pressed the Pause that put the work on hold (spec "
        "#1183): set by a Pause when not on hold, cleared only by the producer's resume "
        "call. The owner writing ends the pause but not the hold. Blank when not on hold.",
    )
    cut_stamp = models.PositiveIntegerField(
        default=0,
        help_text="Goes up each time the shop owner cuts the producer's turn, as Pause does. "
        "A turn started under a lower stamp is a cut turn: its reply and unstarted calls are "
        "thrown away (agents/cut.py).",
    )

    class CutBy(models.TextChoices):
        PAUSE = "pause"
        SEND_NOW = "send_now"

    cut_by = models.CharField(
        max_length=16,
        choices=CutBy.choices,
        default=CutBy.PAUSE,
        db_default=CutBy.PAUSE,
        help_text="What the shop owner used to raise the cut stamp last: Pause or Send now. "
        "The calls of a cut turn are answered not run because of it.",
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.name or f"Session {self.pk}"


class StepLine(models.Model):
    """What one running operation is doing, displayed in the waiting bubble."""

    job = models.ForeignKey("jobs.Job", on_delete=models.CASCADE, null=True)
    session = models.ForeignKey(Session, on_delete=models.CASCADE, null=True)
    action = models.TextField()
    started_at = models.DateTimeField(auto_now_add=True)
    active = models.BooleanField(default=True)
    # The named scene of Producer work, which has no scene-worker claim.
    scene = models.ForeignKey("jobs.Scene", on_delete=models.CASCADE, null=True)
    scene_step = models.ForeignKey("jobs.SceneStep", on_delete=models.CASCADE, null=True)
    page_video_watch = models.ForeignKey("jobs.PageVideoWatch", on_delete=models.CASCADE, null=True)
    # A worker restart can put the same scene step back in the queue. The old claim then
    # no longer owns a line, even if that worker never got to the cleanup.
    scene_taken_at = models.DateTimeField(null=True)
    # Producer work vanishes from the bubble when that copy loses the session.
    producer_copy = models.UUIDField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(job__isnull=False, session__isnull=True)
                | models.Q(job__isnull=True, session__isnull=False, scene_step__isnull=True),
                name="step_line_has_one_scope",
            )
        ]

    def __str__(self) -> str:
        return self.action


class PictureProgress(models.Model):
    """The time a visible picture started and, if it landed, the message that showed it."""

    tool_call = models.OneToOneField("agents.ToolCall", on_delete=models.CASCADE)
    scene_step = models.ForeignKey("jobs.SceneStep", on_delete=models.CASCADE, null=True)
    producer_copy = models.UUIDField(null=True)
    width = models.PositiveSmallIntegerField()
    height = models.PositiveSmallIntegerField()
    usual_seconds = models.FloatField()
    started_at = models.DateTimeField(default=timezone.now)
    stopped_at = models.DateTimeField(null=True)
    landing = models.OneToOneField("Message", on_delete=models.CASCADE, null=True)

    class Meta:
        indexes = [models.Index(fields=["stopped_at"], name="picture_progress_recent")]

    def __str__(self) -> str:
        return f"Picture from tool call {self.tool_call_id}"


class OtherProduct(models.Model):
    """Another product the shop owner asked about in a chat that is already about one: its
    page's link, or only its name while the page isn't known. The app opens a chat of its own
    for it (agents/own_chats.py), so the owner is never told to start one."""

    class State(models.TextChoices):
        # Its chat opens as the Producer's turn ends, unless the owner's words say otherwise.
        OPENS = "opens"
        # The app couldn't tell what the link leads to: it opens on the Producer's word only.
        UNSURE = "unsure"
        # Shown with the button that opens its chat.
        OFFERED = "offered"
        # The owner is asked for its page's own link.
        NEEDS_LINK = "needs_link"
        # The owner's words are about this chat's ad: joined, compared or only an example.
        STAYS = "stays"
        OPENED = "opened"

    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name="other_products")
    link = models.CharField(
        max_length=2000, blank=True, help_text="Its page. Blank while only its name is known."
    )
    name = models.CharField(max_length=300, blank=True, help_text="Blank when the page gave none.")
    photo = models.CharField(
        max_length=2000, blank=True, help_text="The link of its page's main photo, or blank."
    )
    state = models.CharField(max_length=12, choices=State.choices)
    message_seq = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="The number of the owner's message that asked about it, which its own chat "
        "starts with. Null when no message did, as for a full chat's own product.",
    )
    full_chat = models.BooleanField(
        default=False,
        db_default=False,
        help_text="This is the chat's own product: the chat is full, so it carries on in a new "
        "one (agents/loop.py CHAT_FULL).",
    )
    # Not a foreign key: a copied session keeps the way to the chat it had opened.
    opened_chat = models.UUIDField(
        null=True, blank=True, help_text="The chat opened for it. Null until one is."
    )
    app_opened = models.BooleanField(
        default=False,
        db_default=False,
        help_text="The app made `opened_chat` for it. False when that chat was there already.",
    )
    opened_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["session", "link"],
                condition=~Q(link=""),
                name="one_other_product_per_link",
            )
        ]
        indexes = [models.Index(fields=["opened_chat"], name="other_product_opened")]

    def __str__(self) -> str:
        return self.name or self.link


class Message(models.Model):
    """One turn in a session, from the user or the agent, or a notice the code posts when a
    step fell back or failed, or a scene's starting picture or clip started being made. The
    only way the user and the agent talk; a notice is for the user alone, and no model is
    ever given it.

    A message about a scene's starting picture or clip names its `step`: a notice when the
    step starts, the message showing what it made, or a notice when it ended with nothing.
    So the chat can tell a scene's picture or clip is being made, from the messages alone.

    A notice that the product page can't be read asks for the page panel, where the shop
    owner pastes the page's text and attaches its photos (`wants_pasted_page`), and one that a
    page was read after all says it is no longer needed. So the chat can tell whether to show
    the panel, from the messages alone."""

    class Role(models.TextChoices):
        USER = "user"
        AGENT = "agent"
        NOTICE = "notice"
        WITHDRAWN = "withdrawn"

    class Level(models.TextChoices):
        PROBLEM = "problem"  # In the chat, marked with a green bar: the ad waits on the owner.
        INFO = "info"  # Shown grey: normal, worth knowing.

    class StepKind(models.TextChoices):
        """The scene steps the chat follows: those whose result the shop owner sees."""

        STARTING_PICTURE = "starting_picture"
        CLIP = "clip"

    class StepState(models.TextChoices):
        STARTED = "started"
        MADE = "made"  # The message carries what it made.
        NOT_MADE = "not_made"  # It failed or stopped the run, with nothing made.

    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name="messages")
    seq = models.PositiveIntegerField(
        help_text="1, 2, 3... within the session, in the order they were said. What a poll "
        "asks for what has happened since."
    )
    role = models.CharField(max_length=10, choices=Role.choices)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="On an owner's message, the account that sent it: staff, or a script with the "
        "machine key, can write in a shop's chat. Null on every other message and on those from "
        "before it was kept, which read as the shop's. Told only to staff.",
    )
    level = models.CharField(
        max_length=10,
        choices=Level.choices,
        blank=True,
        help_text="How a notice is shown. Blank for the user's and the agent's messages.",
    )
    text = models.TextField(blank=True, help_text="Blank when the message only carries files.")
    first_reply = models.BooleanField(
        default=False,
        db_default=False,
        help_text="The Producer's early reply before its Ideas card.",
    )
    says_chat_pictures = models.BooleanField(
        default=True,
        db_default=True,
        help_text=(
            "Its files note names its pictures' chat picture numbers too. False for a message "
            "given to the Producer before it did (#1424): what was sent stays as sent."
        ),
    )
    step_ad = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="The number of the ad this work belongs to, if any."
    )
    change = models.PositiveIntegerField(
        default=0, db_default=0, help_text="Monotone number of the latest edit or removal."
    )
    taken_by_code = models.BooleanField(
        default=False,
        db_default=False,
        help_text="Its text or files were taken outside the Producer's conversation.",
    )
    removed_pictures = models.PositiveSmallIntegerField(default=0, db_default=0)
    removed_videos = models.PositiveSmallIntegerField(default=0, db_default=0)
    step_scene = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="The number of the scene whose step this message is about. Null when it "
        "is about no step.",
    )
    # A default in the database too, so a worker still running code from before these
    # fields can add a message while the new code is being rolled out.
    step_kind = models.CharField(max_length=20, choices=StepKind.choices, blank=True, db_default="")
    step_state = models.CharField(
        max_length=10, choices=StepState.choices, blank=True, db_default=""
    )
    # The note a scene's card is filled with, for the shop owner to send or change, as when
    # the check of a fix found the change missing (#131). A default in the database too, as
    # for the step's fields.
    suggested_note = models.TextField(
        blank=True,
        db_default="",
        help_text="A note suggested for scene `suggested_note_scene`. Blank for none.",
    )
    suggested_note_scene = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="The scene the suggested note is about."
    )
    tries_of = models.ForeignKey(
        "jobs.SceneStep",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tries_shown",
        help_text="The B-roll clip step whose every try the clip judge failed, for code's "
        "notice showing them to pick from (#180). Null for any other message.",
    )
    watch_clip = models.ForeignKey(
        "jobs.ProducedItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="watch_notices",
        help_text="The exact clip this notice asks the shop owner to watch. "
        "Null for older notices.",
    )
    owner_question = models.ForeignKey(
        "jobs.OwnerQuestion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shown_by",
        help_text="For code's notice that the fixing agent asked the shop owner a question "
        "(spec #210 point 23), the question, shown on its scene's card. Null for any other "
        "message.",
    )
    chosen_clip = models.ForeignKey(
        "jobs.ProducedItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chosen_by",
        help_text='For the shop owner\'s tap of "Use this one" under a try of a clip the judge '
        "failed every try of, the try they chose (#180): the marker, never typed. Null "
        "otherwise.",
    )
    # The page panel's message, sent when the product page couldn't be read: its text is the
    # page the shop owner pasted, and its photos the product's, kept by code as the page
    # before any model reads it. A default in the database too, as for the step's fields.
    pasted_page = models.BooleanField(
        default=False,
        db_default=False,
        help_text="The shop owner's message from the page panel, with the page text they "
        "pasted and its photos: the marker, never set by typing.",
    )
    pasted_page_result = models.TextField(
        blank=True,
        db_default="",
        help_text="What became of a pasted page, on the page panel's message and on code's "
        'notice answering it: "accepted" once kept as the page, else one line saying why it '
        "can't be used. Blank on any other message, and on a pasted page not yet looked at.",
    )
    wants_pasted_page = models.BooleanField(
        null=True,
        blank=True,
        help_text="True on code's notice that the product page can't be read, which asks for "
        "the page panel; false on its notice that a page was read after all, so the panel is "
        "no longer needed. Null for every other message.",
    )
    wants_more_photos = models.BooleanField(
        default=False,
        db_default=False,
        help_text="On code's notice that a pasted page was kept with too few photos: the page "
        "panel stays open for more photos until the shop owner answers. False otherwise.",
    )
    wants_more_ads = models.BooleanField(
        default=False,
        db_default=False,
        help_text="On code's notice that the free ad limit stopped an ad (spec #1535): the chat "
        "shows the stop box with its Ask for more ads button under it. False otherwise.",
    )
    other_product = models.ForeignKey(
        OtherProduct,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="messages",
        help_text="On a message about another product: the product, shown with its photo and "
        "name and the button that opens its chat, or the way to that chat once it is open.",
    )
    plan_card = models.ForeignKey(
        "jobs.PlanCard",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="On the producer's message showing a plan card: the card.",
    )
    answers_plan_card = models.ForeignKey(
        "jobs.PlanCard",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="On the shop owner's answer to a plan card: the card it answers.",
    )
    trace_id = models.CharField(
        max_length=32,
        blank=True,
        help_text="The Langfuse trace of the agent's work on the user's message, which each "
        "time it works on it adds to. Blank when not traced.",
    )
    producer_given_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the Producer was first given the message: it keeps its place in the "
        "Producer's conversation from then on. The Producer's own replies are given as they "
        "are written. Blank until it is given.",
    )
    arrived_mid_work = models.BooleanField(
        default=False,
        db_default=False,
        help_text="An owner message that arrived while a Producer turn was in flight, decided "
        "once as the Producer first gathers it: the Producer is told its last turn didn't "
        "see it.",
    )
    sent_now_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the shop owner used Send now on this waiting message (spec #1183): "
        "from then on it can't be edited or removed. Blank when it waited its turn.",
    )
    send_now_cut = models.JSONField(
        null=True,
        blank=True,
        help_text="When Send now cut a Producer turn: what that turn didn't run (`not_run`) "
        "and what was still being made (`making`), for the app's line given directly before "
        "this message. Blank when no turn was cut (agents/send_now.py).",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["session", "seq"]
        constraints = [
            models.UniqueConstraint(fields=["session", "seq"], name="one_message_per_seq"),
            models.UniqueConstraint(
                fields=["session"], condition=models.Q(first_reply=True), name="one_first_reply"
            ),
        ]

    def __str__(self) -> str:
        return f"#{self.seq} {self.role}: {self.text[:60]}"


class Passage(models.Model):
    """One stretch of the Producer's earlier words and the owner's reply to it."""

    MAX_TEXT_CHARACTERS = 2_000

    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="passages")
    position = models.PositiveSmallIntegerField()
    source = models.ForeignKey(Message, on_delete=models.SET_NULL, null=True, related_name="+")
    source_number = models.PositiveIntegerField()
    on_card = models.BooleanField()
    text = models.CharField(max_length=MAX_TEXT_CHARACTERS)
    comment = models.TextField()

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["message", "position"], name="one_passage_per_position")
        ]

    def __str__(self) -> str:
        return f"Reply to #{self.source_number}: {self.comment[:60]}"


class MarkedVideo(models.Model):
    """The exact video an owner marked, with how it was shown when they sent the fixes."""

    message = models.OneToOneField(Message, on_delete=models.CASCADE, related_name="marked_video")
    source_attachment = models.ForeignKey(
        "Attachment", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    source_video = models.ForeignKey(
        "jobs.ProducedItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    job = models.ForeignKey(
        "jobs.Job", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    video_file = models.CharField(max_length=500)
    label = models.CharField(max_length=200)
    finished_ad = models.BooleanField()
    ad = models.PositiveSmallIntegerField()
    scene = models.PositiveSmallIntegerField(null=True, blank=True)
    length = models.FloatField()
    newest = models.BooleanField()
    newest_label = models.CharField(max_length=200)
    # The marked message's text and pictures as first prepared for a Producer turn.
    producer_handoff = models.JSONField(null=True, blank=True)

    def __str__(self) -> str:
        return f"Marked video {self.label}"


class MarkedFix(models.Model):
    """One moment, boxes, and the owner's exact words from a fixes message."""

    video = models.ForeignKey(MarkedVideo, on_delete=models.CASCADE, related_name="fixes")
    number = models.PositiveSmallIntegerField()
    at = models.FloatField()
    words = models.TextField()
    boxes = models.JSONField(default=list, blank=True)
    scene = models.PositiveSmallIntegerField(null=True, blank=True)
    scene_ref = models.ForeignKey(
        "jobs.Scene", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    scene_seconds = models.FloatField(null=True, blank=True)
    clip_seconds = models.FloatField(null=True, blank=True)
    cut_start = models.FloatField(null=True, blank=True)
    cut_end = models.FloatField(null=True, blank=True)
    picture = models.CharField(max_length=500, blank=True)
    close_ups = models.JSONField(default=list, blank=True)
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    frames_failed = models.BooleanField(default=False, db_default=False)

    class Meta:
        ordering = ["video", "number"]
        constraints = [
            models.UniqueConstraint(fields=["video", "number"], name="one_marked_fix_per_number")
        ]

    def __str__(self) -> str:
        return f"Fix {self.number} at {self.at:g}s"


class Attachment(models.Model):
    """A file a message carries: a photo the user attached, or something the agent made,
    such as the portrait, the person's voice, a scene's starting picture or clip, or the
    finished ad."""

    class Kind(models.TextChoices):
        PICTURE = "picture"
        SOUND = "sound"
        VIDEO = "video"

    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="attachments")
    position = models.PositiveSmallIntegerField(help_text="1, 2, 3... in the order shown.")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    file = models.CharField(max_length=500, help_text="Key in the file store.")
    ad = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="The number of the ad this file belongs to, if any."
    )
    scene = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="The number of the scene this is the starting picture or clip of. Null for "
        "a file that belongs to no scene: the portrait, the voice, the finished ad, a photo.",
    )
    version = models.TextField(
        blank=True,
        db_default="",
        help_text="For a scene's starting picture or clip, the label of the scene version it "
        'is shown as, such as "v2 black toilet". Blank otherwise.',
    )
    clip = models.ForeignKey(
        "jobs.ProducedItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The clip this video shows, whose sent list the scene's card shows. Null "
        "for any other file, and for clips shown before the chat kept which one it was.",
    )
    note_scene = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="For a photo or video the owner sent with a scene's note on the scene cards, "
        "the number of that scene as it was then, as the note says it. Null for any other file, a "
        "photo or video sent in the chat box included.",
    )
    note_for = models.ForeignKey(
        "jobs.Scene",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The scene `note_scene` named when the file was sent, followed through later "
        "plan edits that move or remove it. Null for any other file.",
    )
    marked_fix = models.ForeignKey(
        MarkedFix, on_delete=models.SET_NULL, null=True, blank=True, related_name="photos"
    )
    settled_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="For a photo or video sent with a scene's note, when code needed nothing more "
        "of the producer: its scene received the photo or a video moment, the producer named "
        "it in a question or an explanation why it cannot be used, the watcher rejected it, "
        "or the owner was told it wasn't used. Null until then and for other files.",
    )

    class Meta:
        ordering = ["message", "position"]
        constraints = [
            models.UniqueConstraint(
                fields=["message", "position"], name="one_attachment_per_position"
            )
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.position}"


class SharedVideo(models.Model):
    """A link anyone can open, with no account, to watch and download one video the
    Producer made in a chat (spec #1330). It works until it is stopped or its chat is hidden;
    a stopped link never works again, and sharing the video again makes a new one."""

    attachment = models.ForeignKey(
        Attachment, on_delete=models.CASCADE, related_name="shared_links"
    )
    token = models.CharField(
        max_length=64,
        unique=True,
        default=new_token,
        editable=False,
        help_text="The random code in the link: the only thing that opens the video.",
    )
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    made_at = models.DateTimeField(default=timezone.now)
    stopped_at = models.DateTimeField(
        null=True, blank=True, help_text="When sharing was stopped. Null while the link works."
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["attachment"],
                condition=Q(stopped_at__isnull=True),
                name="one_working_link_per_video",
            )
        ]

    def __str__(self) -> str:
        return f"Shared link for {self.attachment}"


def sessions_visible_to(user: User) -> models.QuerySet[Session]:
    """The sessions `user` may see: their own, or every one for staff (spec #1211). Hidden
    sessions are left out."""
    visible = Session.objects.filter(deleted_at__isnull=True)
    return visible if user.is_staff else visible.filter(owner=user)


def folders_of(user: User) -> models.QuerySet[Folder]:
    """The folders in `user`'s sidebar: their own, and for staff also the folders made before
    accounts, which have no owner."""
    own = Q(owner=user) | Q(owner__isnull=True) if user.is_staff else Q(owner=user)
    return Folder.objects.filter(own)


# The longest name a staff status may have.
MOST_STATUS_CHARACTERS = 40


class StaffStatus(models.Model):
    """One status staff can put on a chat, as Fixing or Ready to send. Staff add, rename,
    recolour and remove them in the app; the app starts with four (migration 0056)."""

    class Tone(models.TextChoices):
        AMBER = "amber"
        GREEN = "green"
        BLUE = "blue"
        VIOLET = "violet"
        PINK = "pink"
        TEAL = "teal"
        GREY = "grey"

    name = models.CharField(max_length=MOST_STATUS_CHARACTERS)
    tone = models.CharField(max_length=6, choices=Tone.choices)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "pk"]

    def __str__(self) -> str:
        return self.name


class StaffNote(models.Model):
    """A staff account's private text on one session, for faults to fix later (#1749), and
    the statuses set on it by hand, any number of them. Shop owners and the Producer never
    see either: it is not a message, and only staff answers carry it. A blank text means no
    note."""

    session = models.OneToOneField(Session, on_delete=models.CASCADE, related_name="staff_note")
    text = models.TextField(blank=True)
    statuses = models.ManyToManyField(StaffStatus, blank=True, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    def __str__(self) -> str:
        return f"Staff note on {self.session}"

    def ordered_statuses(self) -> list[StaffStatus]:
        """The statuses in the menu's order (StaffStatus.Meta.ordering, prefetched ones too)."""
        return list(self.statuses.all())


class ChatDevNote(models.Model):
    """The one private note staff keep on a chat about its ads (spec #1974), whichever ad and
    version is on screen. Only staff answers carry it: it is never a message, so the shop owner
    and the Producer never see it. A blank text means no note; the row stays, so a link copied
    earlier still opens it. Staff can delete a note from the Dev notes list; then its link
    stops working."""

    session = models.OneToOneField(Session, on_delete=models.CASCADE, related_name="dev_note")
    text = models.TextField(blank=True)
    job = models.ForeignKey(
        "jobs.Job",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The ad on screen at the last typing.",
    )
    finished = models.ForeignKey(
        "jobs.ProducedItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="That ad's finished video on screen at the last typing. Blank before it had one.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    def __str__(self) -> str:
        return f"Dev note on {self.session}"


class DevNote(models.Model):
    """A dev note from before each chat had one (ChatDevNote): on one scene, or the whole ad,
    of one finished video, or of the ad before it had one. Migration 0068 carried their words
    over. The rows stay as they were, so that move can be undone and a link to an old note
    finds its chat; nothing writes them any more, and deleting a chat's note deletes them."""

    job = models.ForeignKey("jobs.Job", on_delete=models.CASCADE, related_name="dev_notes")
    finished = models.ForeignKey(
        "jobs.ProducedItem",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="dev_notes",
        help_text="The finished video watched when it was written. Blank for an ad with none.",
    )
    scene = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="The scene as numbered in that video's cuts (or on the ad's cards when it "
        "has no video). Blank for the whole ad.",
    )
    text = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["job", "finished", "scene"],
                nulls_distinct=False,
                name="one_dev_note_per_spot",
            )
        ]

    def __str__(self) -> str:
        return f"Dev note on {self.job}, scene {self.scene or 'all'}"
