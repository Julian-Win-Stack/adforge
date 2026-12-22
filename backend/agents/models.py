from decimal import Decimal

from django.db import models
from django.db.models import Sum

# Marks a saved replan (a plan rewritten after the owner wrote). The value is kept for saved rows.
REPLAN_GO = "replan go"
PLAN_DETAIL = "plan_detail"
# Each scene's planned boxes, saved under PLAN_DETAIL "scenes" in plan order.
PLAN_SCENE_BOXES = ("hands", "words_on_screen", "carries")
AUTOMATIC_PAGE_CALL = "call_owner_product_link_"
COMPARE_PRODUCT_PAGES = "compare_product_pages"
# Code's own call for one shot of the Producer's draw_product_shots (agents.product_shots):
# its scene step is the Producer's, but the call is never in the Producer's conversation.
PRODUCT_SHOT_AGENT = "producer_shot"


def step_agents(agent: str) -> tuple[str, ...]:
    """The agents whose scene steps are `agent`'s: the Producer's include code's own calls for
    the shots of its draw_product_shots."""
    return (agent, PRODUCT_SHOT_AGENT) if agent == "producer" else (agent,)


class ToolCall(models.Model):
    """A checkpoint: one tool an agent called, what it was called with, and what it
    produced. It is written before the tool runs and marked finished after, so a restart
    knows which tools finished and runs any that didn't again."""

    session = models.ForeignKey("chat.Session", on_delete=models.CASCADE, related_name="tool_calls")
    job = models.ForeignKey(
        "jobs.Job",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="tool_calls",
        help_text="The job the tool worked on. Blank for a tool that works on no job.",
    )
    agent = models.CharField(max_length=50, help_text='Which agent called it, such as "producer".')
    agent_fix = models.ForeignKey(
        "jobs.AgentFix",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="tool_calls",
        help_text="For the fixing agent, the scene fix it called the tool for. Blank otherwise.",
    )
    scene_run = models.ForeignKey(
        "jobs.SceneAgentRun",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="charged_tools",
        help_text="The run this scene-agent tool or turn was charged to, if recorded.",
    )
    read_up_to = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Last chat message sequence seen when the agent chose this tool.",
    )
    tool = models.CharField(max_length=50)
    call_id = models.CharField(
        max_length=200, help_text="The model's id for the call, which pairs it with its result."
    )
    arguments = models.JSONField(
        help_text="The tool's own arguments, without the agent's `why` or note for later."
    )
    form_version = models.PositiveSmallIntegerField(
        default=0,
        db_default=0,
        help_text="The form the agent saw, for reading older arguments on restart.",
    )
    started_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the tool began to run. Blank for a call not started yet, which a cut "
        "turn's call left by a restart never is.",
    )
    turn_stamp = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="The session's cut stamp when the turn that asked for the call began. A "
        "call whose stamp is below the session's is from a cut turn and is not run. Blank for "
        "an agent the shop owner can't pause.",
    )
    why = models.TextField(
        blank=True,
        help_text="The one sentence the agent wrote with the call saying why it made it (spec "
        "#247 point 7). Blank for an agent whose tools ask for none.",
    )
    left_for_later = models.TextField(
        blank=True,
        default="",
        db_default="",
        help_text="What the Producer wrote in `not_asked`, shown to it again on later turns.",
    )
    result = models.TextField(
        blank=True, help_text="What the tool handed back to the agent. Blank until it finishes."
    )
    answer = models.CharField(
        max_length=10,
        blank=True,
        choices=[("made", "made"), ("cant", "can't"), ("question", "question")],
        help_text="Which of the three ways its result answers the agent (loop.ToolAnswer): the "
        "thing it made, can't with the reason, or one question. Blank until it finishes.",
    )
    fold_line = models.TextField(
        blank=True,
        help_text="The one line the call stands as in the agent's conversation once it is "
        "folded (spec #247 point 15): tool, scene, outcome, cost. Blank while it is given in "
        "full.",
    )
    legacy_fold_full = models.BooleanField(
        null=True,
        help_text="Whether an old folded call first appeared in full after the upgrade. "
        "Blank until gathered.",
    )
    legacy_fold_advice = models.TextField(
        blank=True,
        default="",
        db_default="",
        help_text="Original tip text included when an old folded call is first gathered.",
    )
    pictures = models.JSONField(
        default=list,
        blank=True,
        help_text="The pictures it handed back with its result, in the order the agent is "
        "shown them: each one's label, written by code, and its file-store key.",
    )
    pictures_hidden = models.BooleanField(default=False, db_default=False)
    reasoning_items = models.JSONField(
        default=list,
        blank=True,
        help_text="On a turn's first call only: the model's reasoning items from that turn "
        "(type, id, summary, encrypted_content), given back right before the call on later "
        "turns until the owner speaks again. Empty otherwise.",
    )
    tip_files = models.JSONField(default=list, blank=True)
    asked_about = models.CharField(
        max_length=50,
        blank=True,
        help_text='What its result has the agent ask the shop owner, such as "length" or '
        '"scene 2", so a tool can tell whether they have answered since. Blank for nothing.',
    )
    trace_id = models.CharField(
        max_length=32,
        blank=True,
        help_text="The Langfuse trace its latest run is in, so a scene step it started, run "
        "elsewhere, is traced inside it. Blank when tracing is off.",
    )
    observation_id = models.CharField(
        max_length=16, blank=True, help_text="Its latest run's own ID in that trace."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["session", "call_id"], name="one_checkpoint_per_call")
        ]

    def __str__(self) -> str:
        return f"{self.agent} called {self.tool}"

    @property
    def finished(self) -> bool:
        return self.finished_at is not None

    def cost_usd(self) -> Decimal:
        """What the tool's work cost: the sum of the model calls made for it."""
        cost: Decimal | None = self.model_calls.aggregate(cost=Sum("cost_usd"))["cost"]
        return cost or Decimal(0)


class SystemNote(models.Model):
    """What code tells the producer: the page the shop owner pasted in the page panel, which
    code keeps as the page, the shop owner's pause: the steps it cancelled and those it
    kept running (spec #247 point 14), a file sent with a scene's note that the producer
    went to end its turn without using (agents/note_photos.py), a version they put in the ad
    from a scene's card, the fixing agent's question for the shop owner, and a nudge to
    carry on, when it stopped with the ad unfinished or its turn was stopped by the safety
    filter (spec #272, agents/tasks.py). Short and written by code. The shop owner isn't
    shown them: the chat's own messages tell them."""

    class Kind(models.TextChoices):
        PAGE_PASTED = "page_pasted"
        PAGE_VIDEOS = "page_videos"
        PAUSED = "paused"
        NOTE_PHOTO = "note_photo"
        VERSION_USED = "version_used"
        # The producer stopped with the ad unfinished and nothing waiting (spec #272, 2a).
        NUDGE = "nudge"
        # Its turn was stopped by the safety filter, and is taken again (spec #272, 2b).
        FILTER_RETRY = "filter_retry"
        # The fixing agent asked the shop owner a question, and keeps trying (round 7 spec 4).
        AGENT_ASKED = "agent_asked"
        # A late owner note couldn't start after its scene finished safely.
        NOTE_WAITING = "note_waiting"
        # The message that ended the pause came with a question still open (round 7, item 4).
        STILL_OPEN = "still_open"
        PLANNER_TIMEOUT = "planner_timeout"
        # The line given after the owner's first message on hold: it decides (spec #1183).
        ON_HOLD = "on_hold"
        SUMMARY_RECOVERY = "summary_recovery"
        # The page's words, when the conversation as shown has none (#1390).
        PAGE_WORDS = "page_words"
        CUSTOMER_PHOTOS = "customer_photos"
        # A fact that changes with no tool call (date, page facts, on-screen list...), told
        # once and again when it changes (#1423, agents/changing_facts.py).
        CHANGING_FACT = "changing_fact"
        # Added when the Producer's conversation would end on its own side, such as the app's
        # "Ad N: I'll make…" lines after the owner taps their Ideas card picks: Claude refuses
        # a request that does not end with a user message (#1473, agents/loop.py).
        CARRY_ON = "carry_on"
        PICTURE_FIX = "picture_fix"

    session = models.ForeignKey(
        "chat.Session", on_delete=models.CASCADE, related_name="system_notes"
    )
    ad = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="The session's ad number for a scene card swap."
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    text = models.TextField()
    pictures = models.JSONField(default=list, db_default=[], blank=True)
    pictures_hidden = models.BooleanField(default=False, db_default=False)
    read_at = models.DateTimeField(
        null=True, blank=True, help_text="When the producer was given it. Blank until then."
    )
    # A default in the database too, so a worker still running code from before it can add a
    # note while the new code is being rolled out.
    assembled = models.BooleanField(
        default=False,
        db_default=False,
        help_text="For a version swapped in from a scene's card: code has assembled the ad "
        "again for it (or there was no ad to assemble), and the text says how it went.",
    )
    fact = models.JSONField(
        null=True,
        blank=True,
        help_text="Evidence this note has given the Producer, such as a changing fact's value "
        "or the library pictures on a customer photo sheet.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.kind}: {self.text}"


class RefusedPicture(models.Model):
    """A picture an agent's model refused to look at: its safety filter refused the agent's
    turn until the picture was left out (requirement 22). Every later turn of that agent in
    the session leaves it out too, so the filter isn't asked again, and says so."""

    session = models.ForeignKey(
        "chat.Session", on_delete=models.CASCADE, related_name="refused_pictures"
    )
    purpose = models.CharField(
        max_length=50, help_text='The agent\'s purpose, which picks its model, as "fix_scene".'
    )
    label = models.CharField(max_length=500, help_text="The label code gave the picture.")
    key = models.CharField(max_length=500, help_text="The picture's key in the file store.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.purpose}: {self.label}"


class PictureLeft(models.Model):
    """A picture that left one place in the Producer's conversation to keep its requests under
    the size the AI model takes, where pictures are sent inside the request (Bedrock,
    spec #1745). It leaves only that place: shown again later, the picture is shown there."""

    session = models.ForeignKey(
        "chat.Session", on_delete=models.CASCADE, related_name="pictures_left"
    )
    source = models.JSONField(
        help_text='The conversation item the picture left, as {"tool": 12} or {"step": 3}.'
    )
    label = models.CharField(max_length=500, help_text="The label code gave the picture.")
    key = models.CharField(max_length=500, help_text="The picture's key in the file store.")
    again = models.TextField(
        help_text="The free call that shows it again, as the Producer is told, fixed once."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.source}: {self.label}"


class PlannerQuestion(models.Model):
    """One pre-plan question round, with a durable clock starting when the owner sees it."""

    plan_call = models.OneToOneField(
        ToolCall, on_delete=models.CASCADE, related_name="planner_question"
    )
    items = models.JSONField(default=list)
    question = models.TextField()
    shown_message = models.ForeignKey(
        "chat.Message", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    deadline_at = models.DateTimeField(null=True, blank=True, db_index=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    timed_out_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"Planning question from {self.plan_call}"


class AskedChange(models.Model):
    """One outcome the shop owner requested during a session."""

    session = models.ForeignKey(
        "chat.Session", on_delete=models.CASCADE, related_name="asked_changes"
    )
    number = models.PositiveIntegerField()
    description = models.TextField()

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["session", "number"], name="unique_asked_change_number")
        ]

    def __str__(self) -> str:
        return f"Asked change #{self.number}: {self.description}"


class AskedChangeScene(models.Model):
    """A scene covered by an asked change, with its clip before the change."""

    change = models.ForeignKey(AskedChange, on_delete=models.CASCADE, related_name="coverage")
    scene = models.ForeignKey("jobs.Scene", on_delete=models.CASCADE, related_name="asked_changes")
    before_clip = models.ForeignKey(
        "jobs.ProducedItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["change", "scene"], name="unique_asked_change_scene")
        ]

    def __str__(self) -> str:
        return f"{self.change}, scene {self.scene.number}"


class AskedChangeFiling(models.Model):
    """One producer filing of an owner's ask, including one that opened no run."""

    coverage = models.ForeignKey(AskedChangeScene, on_delete=models.CASCADE, related_name="filings")
    owner_message = models.ForeignKey("chat.Message", on_delete=models.CASCADE, related_name="+")
    tool_call = models.ForeignKey(ToolCall, on_delete=models.CASCADE, related_name="+")
    instruction = models.TextField()
    refusal = models.TextField(blank=True, db_default="")
    before_clip = models.ForeignKey(
        "jobs.ProducedItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    scene_edits = models.JSONField(default=dict, blank=True, db_default={})
    product_looks_wrong = models.BooleanField(
        default=False,
        db_default=False,
        help_text="The filing's yes/no box: the owner says the product itself looks wrong in "
        "this scene (agents.look_check). Its scene's pictures wait for check_product_look.",
    )
    look_checked = models.ForeignKey(
        ToolCall,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The check_product_look call that answered about the look line for this "
        "filing. Blank until answered.",
    )
    end_change = models.JSONField(
        default=dict,
        blank=True,
        db_default={},
        help_text="The end change (PictureEdit as saved) of the end picture the look check "
        "replaced, made again from the new starting picture once it is kept; emptied then.",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["coverage", "tool_call"], name="unique_asked_change_filing"
            )
        ]

    def __str__(self) -> str:
        return f"{self.coverage}, owner message {self.owner_message.seq}"


class AskedChangeBrief(models.Model):
    """A scene whose try history was shown for this owner message."""

    scene = models.ForeignKey("jobs.Scene", on_delete=models.CASCADE, related_name="+")
    owner_message = models.ForeignKey("chat.Message", on_delete=models.CASCADE, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scene", "owner_message"], name="unique_asked_change_brief"
            )
        ]

    def __str__(self) -> str:
        return f"Try history for scene {self.scene.number}, owner message {self.owner_message.seq}"


class ProducerSummary(models.Model):
    """One attempt to replace the old part of a Producer conversation."""

    class Outcome(models.TextChoices):
        PENDING = "pending"
        SAVED = "saved"
        DISCARDED = "discarded"
        FAILED = "failed"
        NO_CUT = "no_cut"

    class Reason(models.TextChoices):
        AFTER_DELIVERY = "after_delivery"
        SAFETY_LINE = "safety_line"

    session = models.ForeignKey(
        "chat.Session", on_delete=models.CASCADE, related_name="producer_summaries"
    )
    after_turn = models.ForeignKey(
        "gateway.ModelCall", on_delete=models.PROTECT, null=True, related_name="summary_attempts"
    )
    model_call = models.OneToOneField(
        "gateway.ModelCall", on_delete=models.PROTECT, null=True, related_name="producer_summary"
    )
    reason = models.CharField(max_length=20, choices=Reason.choices)
    outcome = models.CharField(max_length=10, choices=Outcome.choices, default=Outcome.PENDING)
    worker_copy = models.UUIDField(null=True)
    input_tokens_before = models.PositiveIntegerField()
    cut_source = models.JSONField(default=dict, blank=True)
    end_source = models.JSONField(default=dict, blank=True)
    block = models.JSONField(null=True)
    # The rendered prefix at the original cut, with picture keys and the instructions
    # that were in use. It can be compacted again on the other GPT service.
    compaction_input = models.JSONField(null=True)
    alternate_model_call = models.OneToOneField(
        "gateway.ModelCall",
        on_delete=models.PROTECT,
        null=True,
        related_name="alternate_producer_summary",
    )
    recovery_note = models.OneToOneField(SystemNote, on_delete=models.RESTRICT, null=True)
    # Tip pages in the current recovery note and any older notes kept after the cut.
    tip_files = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    saved_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["after_turn", "reason"], name="one_producer_summary_attempt_per_trigger"
            ),
            models.UniqueConstraint(
                fields=["session", "reason"],
                condition=models.Q(after_turn__isnull=True),
                name="one_producer_summary_before_first_turn",
            ),
        ]

    def __str__(self) -> str:
        return f"Producer summary {self.pk}: {self.outcome}"


class ReadProgress(models.Model):
    """What a product page read has found so far, saved as each fact becomes known, so the
    page can show the shop owner the read moving while the first Ideas card is on its way
    (spec #1567, agents/read_progress.py). Never given to a model."""

    call = models.OneToOneField(
        ToolCall, on_delete=models.CASCADE, primary_key=True, related_name="read_progress"
    )
    facts = models.JSONField(
        default=dict,
        help_text="Each fact by name: the page's name, whether its check passed, the text "
        "filter's rating and review count, photos seen, picked and kept, and whether every "
        "kept photo is in the library.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Read progress of call {self.call_id}"


class StoryRun(models.Model):
    """The story step's run for an ad (story prototype round 3, Dec 21 2026): started in the
    background once the page is read, its writers' and judges' answers and times kept, and
    handed to the Producer by write_stories."""

    job = models.ForeignKey("jobs.Job", on_delete=models.CASCADE, related_name="story_runs")
    owner_asked = models.TextField(
        blank=True, help_text="The shop owner's words about the ad the run was given."
    )
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    result = models.JSONField(null=True, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["job", "owner_asked"], name="one_story_run_per_ask")
        ]

    def __str__(self) -> str:
        return f"Story run for job {self.job_id}"
