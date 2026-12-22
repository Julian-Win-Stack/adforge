"""The story step (story prototype rounds 2 and 3, Julian Dec 21 2026): four writers that
never see the shop's pictures write 3 ideas each from text, at the same time; four judges
test each writer's three pass or fail; the best idea of each writer is kept, and the four go
back to the Producer, which puts three on the card and then casts the pictures. Round 3 starts
the step by itself in the background once the page is read."""

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any

from django.conf import settings
from django.db import connection
from django.utils import timezone
from pydantic import BaseModel, Field

from chat.models import Message
from gateway import gateway
from gateway.types import Handoff
from jobs import page
from jobs.models import Job, Product
from jobs.picture_rules import ONE_SHOOT_FACT, PEOPLE_BEFORE_IDEAS, UNSEEN_STATE_FACT
from jobs.threads import closing_its_connection

from . import playbooks
from .loop import Refused, Tool
from .models import StoryRun, ToolCall

logger = logging.getLogger(__name__)

WRITER_PURPOSE = "write_stories"
JUDGE_PURPOSE = "judge_stories"
IDEAS_WRITTEN = 3
WRITERS = 4
# Round 3 (Julian, Dec 21 2026): one more line for each writer, to spread the four.
WRITER_STARTS = tuple(
    "You are one of four writers working apart. " + start + " If that gives nothing true for "
    "this product, start from another moment."
    for start in (
        "Start from the buyer on their own, on an ordinary day.",
        "Start from the buyer with other people around.",
        "Start from a moment where something is missing, late or going wrong.",
        "Start from a moment of getting ready, showing up somewhere or giving something.",
    )
)

# Round 4 (Julian, Dec 21 2026): stories a stranger can follow on one watch.
EASY_TO_FOLLOW = (
    "A stranger watches this once in a feed, with the sound off. Write so they follow it.\n"
    "- Within the first three seconds the viewer knows who this is, what they want and what is "
    "in the way.\n"
    "- One main character, and the ad stays with them. The first face is whose story it is. "
    "The ad never switches to another person's view.\n"
    "- One question per ad, such as 'will he find her?'.\n"
    "- The first shot shows the main character in a clear action that shows what they want "
    "(searching, waiting, trying again), or their face, with the obstacle in the same frame "
    "when it can be. It is not the product and not a scene with nobody in it. The product "
    "comes in once the viewer cares about the problem.\n"
    "- The important thing is shown twice: in the picture and in a line on screen.\n"
    "- Every line on screen has an owner: a message is on the main character's phone, in "
    "their hand, beside their face.\n"
    "- Words on a phone, a card, a note or a sign are never part of the picture, because the "
    "models that film the ad leave them blank or garbled. Write them as lines on screen.\n"
    "- When the product changes something, show the before and the after in the same "
    "framing, with only the product different.\n"
    "- Carry each important point with a face, a big action or a line on screen. Small "
    "objects, crowds in the background and handwritten notes do not come out reliably.\n"
    "- The viewer knows only what the ad shows or says. They know nothing about the buyer's "
    "world."
)

WRITER_INSTRUCTIONS = (
    "You write ideas for a short vertical video ad for one product of a small shop: about 15 "
    "seconds, at most 30, usually three to five shots before the end card, which the app adds. "
    "You work only from the facts you are given. You have not seen the shop's pictures and do "
    "not need them: another step chooses pictures after your ideas are judged.\n\n"
    f"Write {IDEAS_WRITTEN} ideas that differ in the buyer's moment, the belief or the change. "
    "Most will be thrown out by a judge. After its setup an idea can surprise the viewer, but "
    "the setup can't be a puzzle.\n\n"
    "Start every idea from the buyer's moment. What is this person doing ten seconds before "
    "they reach for the product, and what do they want, or what is bothering them? Write it "
    "the way they would tell a friend. The moment starts before the product appears: the "
    "product is not in its first sentence. It has a time and a place, and it ends with a "
    "choice or a change. A person posing with the product, wanting nothing, is not a moment. "
    "Think of several moments for this product and keep the most specific ones: the first "
    "that comes is usually the obvious one. Where the reviews give buyers' own words, use "
    "them.\n\n"
    "Questions that find the story: What does this product do that the most ordinary one of "
    "its kind does not? What does a buyer usually have to give up to get that? Where does "
    "this person face that choice? What would the first shot be?\n\n"
    f"{EASY_TO_FOLLOW}\n\n"
    "For each idea write: the moment; the belief the ad changes (from, to); the change the "
    "viewer sees; the sentence 'When ___, ___ happens, because of the product', where the "
    "'because' is something the product does that a viewer can see; the beats, each in four "
    "parts (what the camera sees, what it means, the line on screen and whose it is, and what "
    "must be seen), with the beat that shows the product closely marked; everything the viewer "
    "must work out for themselves; the first frame in one line.\n\n"
    "Every claim comes from the facts. What the facts do not say, the ad does not say.\n\n"
    f"Two facts about the models that film the ad. {UNSEEN_STATE_FACT} {PEOPLE_BEFORE_IDEAS}\n\n"
    "When the shop owner asked for something about the ad, their words decide."
)

JUDGE_INSTRUCTIONS = (
    "You judge ideas for a short video ad. You see the facts and the ideas, nothing else. Be "
    "hard on them: when nearly every idea passes, the tests were too easy. An idea passes a "
    "test only when you can say why in one line. Each test is pass or fail.\n\n"
    "- Moment: does it start before the product appears, with a time and a place, a person "
    "who wants something or is bothered by something, and a choice or a change at the end? "
    "The product in the first sentence, or a person posing with it, fails.\n"
    "- Swap: replace the product with the most ordinary product of the same kind. Does the "
    "story still work? Then it fails. Compare the stories, not the products.\n"
    "- Change: describe the first shot and the last shot. What is different? Only the place "
    "or the angle fails.\n"
    "- First frame: say shot 1 in one line. It shows the main character's face or a clear "
    "action that shows what they want, and gives a stranger a reason to stop. The product "
    "alone, a scene with nobody in it, or something to read fails.\n"
    "- Sentence: in 'When ___, ___ happens, because of the product', the 'because' must name "
    "something the product does that a viewer can see. Something felt but not seen fails.\n"
    "- Proof: does every claim come from the facts? A claim the facts do not give fails.\n"
    "- Follow: read only what the camera sees and the lines of shots 1 and 2. Would a "
    "stranger know who it is about, what they want and what is in the way? If not, fail.\n"
    "- Works out: list everything the viewer must work out for themselves in shots 1 and 2 "
    "that is neither shown nor written. More than one fails.\n\n"
    "Then rank the ideas that pass every test: the easiest to follow on one watch comes first. "
    "Between two as easy to follow, the stronger first second with the product as the clear "
    "cause comes first. For each failed idea, say in one line what is missing in its "
    "buyer's moment, since a rewrite starts there and not at the sentence."
)

# Round 5 (Julian, Dec 22 2026): the Producer decides the card's mix.
FOUR_KEPT = (
    "Four stories are kept, best first. What goes on the card depends on the product and on "
    "what the owner asked.\n"
    "- When how the product looks is what sells it: one product-shot idea that you write "
    "yourself, and two of these stories.\n"
    "- When what the product does is what sells it: three of these stories.\n"
    "- When the owner asked for product shots: three product-shot ideas that you write "
    "yourself, and none of these stories.\n"
    "A product-shot idea has no story and no story_number. Write it from the real pictures: "
    "close shots of the product, the camera moving in on what makes it worth buying, each shot "
    "starting from a real picture and each with its own look. The story playbook's lines about "
    "the first shot and the change are for stories, not for it.\n"
    "Of the stories, put on the card the ones that sell different reasons to buy. Leave out "
    "first a story that needs a side, a part or a state of the product that no picture shows, "
    "then one that is the same idea as another.\n"
    "Recommend a story, unless the owner asked for product shots."
)

CASTING_NOTE = (
    "These three stories are settled: do not rewrite them around the pictures. Now give each "
    "shot its picture. For each beat ask: must the viewer trust what they see of the product "
    "here (its pattern, a detail, the logo, the inside, the close look at the product)? Then "
    "the shot starts from a real picture, which shows the shop's exact product. Every other "
    "beat (the person, the room, the moment) is a drawn shot. As a rule of thumb, real "
    "pictures carry the proof and detail shots, usually one or two an ad, and the shop's own "
    f"pictures of its model are rarely the story's shots. {UNSEEN_STATE_FACT} A shot the "
    "picture model draws new often changes the product's details, and the change shows most "
    "when the product is large in the frame, so in drawn shots the product can be smaller in "
    "the frame or on screen briefly. On each shot, starts_from_photo names the real picture "
    f"the shot starts from, or none. {ONE_SHOOT_FACT}"
)

# Round 4 (Julian, Dec 21 2026): told after the casting note and again at the go.
SHOOTING_NOTE = (
    "Keeping the story readable when it is filmed. Each shot carries a short must-be-seen "
    "list. Put it in that shot's picture request, with those things large and in the "
    "foreground: the video model drops small things at the back first. A crowd or a place the "
    "story needs goes into the starting picture, never only into the filming request, and "
    "when it comes back in a later shot, start that shot from the same picture so it does not "
    "change. Words on a phone, a card, a note or a sign are not drawn: they go on as on-screen "
    "words, each beside the person whose words they are. Look at every starting picture and "
    "every clip for its list, and make it again when something on the list is missing."
)
SHOOTING_NOTE_SHORT = (
    "Keep the story readable when it is filmed: each shot's must-be-seen list goes into its "
    "picture request, large and in the foreground; words on a phone, card, note or sign go on "
    "as on-screen words beside their owner, never drawn; look for the list in every starting "
    "picture and clip, and make it again when something is missing."
)


def _with_playbook(instructions: str) -> str:
    return f"{instructions}\n\n{playbooks.read('story')}"


class _StoryFacts(Handoff):
    facts: str
    writer: int


class _JudgedIdeas(Handoff):
    facts: str
    ideas: str


class Beat(BaseModel):
    camera_sees: str = Field(
        description="Only what a camera sees in this shot: who, where, doing what. No thoughts "
        "and no intentions."
    )
    means: str = Field(description="What the viewer should understand from this shot.")
    line: str = Field(description="The line on screen in this shot and whose it is, or none.")
    must_be_seen: list[str] = Field(
        description="The few things this shot needs in view for the story to work, such as the "
        "queue, the black coats, his phone. Large and in the foreground. Empty when the shot "
        "needs none."
    )
    close_on_product: bool = Field(description="Whether this beat shows the product closely.")


class WrittenIdea(BaseModel):
    title: str = Field(description="A short title, a few words.")
    moment: str = Field(description="The buyer's moment, ten seconds before the product.")
    belief_from: str = Field(description="What the buyer believes before the ad.")
    belief_to: str = Field(description="What they believe after it.")
    change: str = Field(description="The change the viewer sees, first shot to last.")
    sentence: str = Field(description="'When ___, ___ happens, because of the product.'")
    beats: list[Beat] = Field(description="The beats in order.")
    works_out: list[str] = Field(
        description="Everything the viewer must work out for themselves that is neither shown "
        "nor written, such as 'they are meeting up'. One line each. Empty when there is nothing."
    )
    first_frame: str = Field(description="The first frame, in one line.")


class WrittenIdeas(BaseModel):
    ideas: list[WrittenIdea]


class Test(BaseModel):
    passed: bool
    why: str = Field(description="One line saying why.")


class Verdict(BaseModel):
    idea: int = Field(description="The idea's number, from 1, in the order given.")
    moment: Test
    swap: Test
    change: Test
    first_frame: Test
    sentence: Test
    proof: Test
    follow: Test
    works_out: Test
    missing_in_moment: str = Field(
        description="For a failed idea, what is missing in its buyer's moment, in one line. "
        "Empty for an idea that passed every test."
    )


class Verdicts(BaseModel):
    verdicts: list[Verdict]
    ranking: list[int] = Field(
        description="The numbers of the ideas that passed every test, strongest first."
    )


_TESTS = (
    "moment",
    "swap",
    "change",
    "first_frame",
    "sentence",
    "proof",
    "follow",
    "works_out",
)


def _fails(verdict: dict[str, Any] | None) -> int:
    if not verdict:
        return len(_TESTS)
    return sum(not verdict[test]["passed"] for test in _TESTS)


def facts_text(page_words: dict[str, Any], owner_asked: str) -> str:
    """Everything the writers and the judges know about the product: the page's words only.
    Round 5 (Julian, Dec 22 2026): no written look and no note of the pictures, so the step
    starts as soon as the page's words are in."""
    facts = page_words.get("selling_facts") or {}
    parts = [
        "The product page, in its own words:",
        page.for_model(page_words.get("text") or "") or "(no text)",
        "Stock: " + "; ".join(facts.get("stock") or ["not on the page"]),
        "Rating: " + (facts.get("rating") or "not on the page"),
    ]
    if page_words.get("reviews"):
        parts += ["Reviews (buyers' own words):", *page_words["reviews"]]
    parts.append(
        "What the shop owner asked for about the ad: "
        + (owner_asked.strip() or "nothing; they only sent the link.")
    )
    return "\n".join(parts)


def saved_page_words(product: Product) -> dict[str, Any]:
    return {
        "text": product.page_text,
        "reviews": list(product.page_reviews or []),
        "selling_facts": dict(product.selling_facts or {}),
    }


def _ideas_json(ideas: list[dict[str, Any]]) -> str:
    return json.dumps(
        [{"number": n, **idea} for n, idea in enumerate(ideas, 1)], ensure_ascii=False
    )


def _now() -> str:
    return timezone.now().isoformat()


def _one_writer(job: Job, facts: str, number: int) -> dict[str, Any]:
    """One writer's three ideas and its judge's verdicts, with their times."""
    done: dict[str, Any] = {"writer": number, "start": WRITER_STARTS[number - 1]}
    done["write_started"] = _now()
    written = gateway.call_model(
        job=job,
        purpose=WRITER_PURPOSE,
        instructions=_with_playbook(f"{WRITER_INSTRUCTIONS}\n\n{WRITER_STARTS[number - 1]}"),
        handoff=_StoryFacts(facts=facts, writer=number),
        output=WrittenIdeas,
        pay_once=True,
    )
    done["write_finished"] = _now()
    ideas = [idea.model_dump() for idea in written.ideas]
    done["ideas"] = ideas
    done["judge_started"] = _now()
    judged = gateway.call_model(
        job=job,
        purpose=JUDGE_PURPOSE,
        instructions=_with_playbook(JUDGE_INSTRUCTIONS),
        handoff=_JudgedIdeas(facts=facts, ideas=_ideas_json(ideas)),
        output=Verdicts,
        pay_once=True,
    )
    done["judge_finished"] = _now()
    done["verdicts"] = [v.model_dump() for v in judged.verdicts]
    done["ranking"] = judged.ranking
    return done


def _best_of(writer: dict[str, Any]) -> dict[str, Any] | None:
    """A writer's best idea: one that passed every test, by its judge's rank, else the one
    that failed the fewest tests."""
    verdicts = {v["idea"]: v for v in writer["verdicts"]}
    ranks = {number: place for place, number in enumerate(writer["ranking"])}
    numbered = list(enumerate(writer["ideas"], 1))
    if not numbered:
        return None
    number, idea = min(
        numbered,
        key=lambda item: (_fails(verdicts.get(item[0])), ranks.get(item[0], len(ranks)), item[0]),
    )
    return {"writer": writer["writer"], "idea": idea, "verdict": verdicts.get(number)}


def kept_stories(writers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The best of each writer, ideas that passed every test first, then the fewest fails."""
    best = [kept for writer in writers if (kept := _best_of(writer))]
    return sorted(best, key=lambda kept: (_fails(kept["verdict"]), kept["writer"]))


def owner_words(job: Job) -> str:
    """The shop owner's first message without its links: what they asked for about the ad."""
    if job.session_id is None:
        return ""
    first = (
        Message.objects.filter(session_id=job.session_id, role=Message.Role.USER)
        .order_by("created_at", "id")
        .values_list("text", flat=True)
        .first()
    )
    return re.sub(r"https?://\S+", "", first or "").strip()


def _in_threads(work: list[Any]) -> list[Any]:
    """Run the calls at the same time, each with its own database connection."""
    if connection.in_atomic_block:
        return [call() for call in work]
    with ThreadPoolExecutor(max_workers=len(work)) as pool:
        running = [pool.submit(copy_context().run, closing_its_connection, call) for call in work]
        return [each.result() for each in running]


def run_story(run: StoryRun) -> None:
    """Write and judge the stories for `run`, and save them on it."""
    job = Job.objects.select_related("product").get(pk=run.job_id)
    before = run.result or {}
    result: dict[str, Any] = {
        key: before[key] for key in ("page_words_at", "page_words") if key in before
    }
    result["started"] = _now()
    try:
        words = result.get("page_words") or saved_page_words(Product.objects.get(pk=job.product_id))
        facts = facts_text(words, run.owner_asked)
        result["facts"] = facts
        writers = _in_threads(
            [lambda n=n: _one_writer(job, facts, n) for n in range(1, WRITERS + 1)]
        )
        result |= {"writers": writers, "kept": kept_stories(writers), "finished": _now()}
    except Exception as error:
        logger.exception("Job %s: the story step stopped", job.pk)
        run.error = str(error) or type(error).__name__
    run.result = result
    run.finished_at = timezone.now()
    run.save(update_fields=["result", "error", "finished_at"])


def _run_alone(run: StoryRun) -> None:
    """Run in the background, charged to no tool call: the read_page call that started it
    finishes meanwhile, and a call saved against it would lock against that finish."""
    with gateway.charged_to(None):
        run_story(run)


_background = ThreadPoolExecutor(max_workers=8, thread_name_prefix="story-step")


def start_in_background(job: Job, page_words: dict[str, Any] | None = None) -> None:
    """Start the story step for `job` once, without waiting for it. Round 5: read_page calls
    it with the page's filtered words as soon as they are in, before the page is saved, and
    again once the read ends (then it is already running). Not with faked models, unless a
    test asks for it: a chat test's page read would leave a thread behind."""
    if gateway.faked() and not getattr(settings, "STORY_STEP_WHEN_FAKED", False):
        return
    try:
        first: dict[str, Any] = {"page_words_at": _now()}
        if page_words is not None:
            first["page_words"] = page_words
        run, created = StoryRun.objects.get_or_create(
            job=job, owner_asked=owner_words(job), defaults={"result": first}
        )
        if created:
            _background.submit(copy_context().run, closing_its_connection, _run_alone, run)
    except Exception:
        logger.exception("Job %s: the story step couldn't start in the background", job.pk)


def start_from_filtered(job: Job, filtered: Any) -> None:
    """read_page's on_filtered moment: start the story step from the page's filtered words."""
    if getattr(filtered, "unreadable_reason", None) or not getattr(filtered, "text", ""):
        return
    start_in_background(
        job,
        {
            "text": filtered.text,
            "reviews": list(filtered.reviews),
            "selling_facts": dict(filtered.selling_facts),
        },
    )


STALE_SECONDS = 900


def _finished(job: Job, owner_asked: str) -> StoryRun:
    """The run for this ask, finished: waited for when it is running, run here when it never
    started or its worker stopped."""
    run, created = StoryRun.objects.get_or_create(job=job, owner_asked=owner_asked)
    if created:
        run_story(run)
        return run
    while run.finished_at is None:
        if (timezone.now() - run.started_at).total_seconds() > STALE_SECONDS:
            run_story(run)
            break
        time.sleep(2)
        run.refresh_from_db()
    return run


def latest_kept(job: Job) -> list[dict[str, Any]]:
    """The stories of the ad's newest finished run, best first."""
    run = (
        StoryRun.objects.filter(job=job, finished_at__isnull=False)
        .exclude(result=None)
        .order_by("-finished_at")
        .first()
    )
    return list((run.result or {}).get("kept") or []) if run else []


def _judge_line(verdict: dict[str, Any] | None) -> str:
    if not verdict:
        return "The judge gave no verdict on this story."
    failed = [test for test in _TESTS if not verdict[test]["passed"]]
    swap = verdict["swap"]["why"]
    if not failed:
        return f"Passed all eight tests. Swap: {swap}"
    lines = "; ".join(f"{test.replace('_', ' ')}: {verdict[test]['why']}" for test in failed)
    return f"Failed {len(failed)} of eight tests ({lines}). Swap: {swap}"


def _beat(number: int, beat: dict[str, Any]) -> str:
    if "camera_sees" not in beat:  # A round 3 run: one line a beat.
        text = f"{number}. {beat.get('line', '')}"
    else:
        seen = ", ".join(beat.get("must_be_seen") or []) or "none"
        text = (
            f"{number}. Camera sees: {beat['camera_sees']} Means: {beat['means']} "
            f"Line on screen: {beat['line']} Must be seen: {seen}."
        )
    return text + (" (the close look at the product)" if beat.get("close_on_product") else "")


def beats_text(idea: dict[str, Any]) -> str:
    return "\n".join(_beat(n, beat) for n, beat in enumerate(idea["beats"], 1))


def _story(number: int, kept: dict[str, Any]) -> str:
    idea = kept["idea"]
    beats = "\n".join(f"  {line}" for line in beats_text(idea).splitlines())
    return (
        f"Story {number}: “{idea['title']}”\n"
        f"Moment: {idea['moment']}\n"
        f"Belief: from “{idea['belief_from']}” to “{idea['belief_to']}”\n"
        f"Change: {idea['change']}\n"
        f"Sentence: {idea['sentence']}\n"
        f"Beats:\n{beats}\n"
        f"The viewer must work out: {'; '.join(idea.get('works_out') or []) or 'nothing'}\n"
        f"First frame: {idea['first_frame']}\n"
        f"Judge: {_judge_line(kept['verdict'])}"
    )


def card_boxes(kept: dict[str, Any]) -> dict[str, str]:
    """An idea's story boxes on the card, copied by code from a kept story."""
    idea = kept["idea"]
    return {
        "buyer_moment": idea["moment"],
        "belief": f"From: {idea['belief_from']} To: {idea['belief_to']}",
        "change": idea["change"],
        "sentence": idea["sentence"],
        "first_frame": idea["first_frame"],
        "swap": _judge_line(kept["verdict"]),
        "story": beats_text(idea),
    }


class WriteStories(Tool):
    """Hand over this ad's stories before the Ideas card. The story step starts by itself
    once the page is read: writers that never see the pictures write stories from the page's
    facts, judges test them, and the best four come back. Call it once the page is read,
    before show_plan_card."""

    name = "write_stories"

    owner_asked: str = Field(
        description="What the shop owner asked for about the ad, in their own words. Empty "
        "when they only sent the link."
    )

    def run(self, call: ToolCall) -> str:
        from .plan_card import page_read

        job = call.session.jobs.first()
        if job is None or not page_read(job):
            raise Refused("the product page hasn't been read yet, and the stories start from it.")
        asked = owner_words(job)
        if not asked and self.owner_asked.strip():
            # The owner asked for something the background run did not have.
            asked = self.owner_asked.strip()
        run = _finished(job, asked)
        kept = list((run.result or {}).get("kept") or [])
        if not kept:
            return (
                f"The story step wrote no stories ({run.error or 'no answer'}). Write the three "
                "ideas yourself from the page."
            )
        parts = [
            "The story step's stories, written from text alone, without the pictures, and kept "
            "by judges:",
            *(_story(n, story) for n, story in enumerate(kept, 1)),
        ]
        parts.append(f"{FOUR_KEPT}\n{CASTING_NOTE}\n{SHOOTING_NOTE}\n{PEOPLE_BEFORE_IDEAS}")
        return "\n\n".join(parts)
