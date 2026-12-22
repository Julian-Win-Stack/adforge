"""The story step (round 2 prototype, Julian Dec 21 2026): a writer that never sees the
shop's pictures writes 8 ideas from text, a separate judge tests them pass or fail, and the
best three go back to the Producer, which then casts the pictures."""

import json

from pydantic import BaseModel, Field

from gateway import gateway
from gateway.types import Handoff
from jobs import page, product_look
from jobs.models import Job, Product
from jobs.picture_rules import ONE_SHOOT_FACT, PEOPLE_BEFORE_IDEAS, UNSEEN_STATE_FACT

from . import playbooks
from .loop import Refused, Tool
from .models import ToolCall

WRITER_PURPOSE = "write_stories"
JUDGE_PURPOSE = "judge_stories"
IDEAS_WRITTEN = 8
IDEAS_KEPT = 3

WRITER_INSTRUCTIONS = (
    "You write ideas for a short vertical video ad for one product of a small shop: about 15 "
    "seconds, at most 30, usually three to five shots before the end card, which the app adds. "
    "You work only from the facts you are given. You have not seen the shop's pictures and do "
    "not need them: another step chooses pictures after your ideas are judged.\n\n"
    f"Write {IDEAS_WRITTEN} ideas that differ in the buyer's moment, the belief or the change. "
    "Most will be thrown out by a judge, so do not play safe.\n\n"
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
    "For each idea write: the moment; the belief the ad changes (from, to); the change the "
    "viewer sees; the sentence 'When ___, ___ happens, because of the product', where the "
    "'because' is something the product does that a viewer can see; the beats, one line each, "
    "who does what, with the beat that shows the product closely marked; the first frame in "
    "one line.\n\n"
    "Every claim comes from the facts. What the facts do not say, the ad does not say.\n\n"
    f"Two facts about the models that film the ad. {UNSEEN_STATE_FACT} The facts list which "
    "sides, parts and states the pictures show: a story that needs another one cannot be "
    f"filmed right. {PEOPLE_BEFORE_IDEAS}\n\n"
    "When the facts carry a clue from the pictures, it may start a story. It is not a list of "
    "shots.\n\n"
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
    "- First frame: say shot 1 in one line. Why would a stranger stop scrolling? 'It shows "
    "the product' fails.\n"
    "- Sentence: in 'When ___, ___ happens, because of the product', the 'because' must name "
    "something the product does that a viewer can see. Something felt but not seen fails.\n"
    "- Proof: does every claim come from the facts? A claim the facts do not give fails.\n\n"
    "Then rank the ideas that pass every test: the strongest first second with the product as "
    "the clear cause comes first. For each failed idea, say in one line what is missing in its "
    "buyer's moment, since a rewrite starts there and not at the sentence."
)

REWRITE_ASK = (
    "A judge failed these ideas. Write each one again, starting from the buyer's moment, using "
    "the judge's lines. Write one new idea for each failed idea, in the same order."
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

NO_LOOK = (
    "The product's written look was not ready, so the writer went without it and had only "
    "the page and what you said the pictures show."
)


def _with_playbook(instructions: str) -> str:
    return f"{instructions}\n\n{playbooks.read('story')}"


class _StoryFacts(Handoff):
    facts: str


class _RewriteFacts(Handoff):
    facts: str
    ask: str
    failed_ideas: str


class _JudgedIdeas(Handoff):
    facts: str
    ideas: str


class Beat(BaseModel):
    line: str = Field(description="One beat: who does what.")
    close_on_product: bool = Field(description="Whether this beat shows the product closely.")


class WrittenIdea(BaseModel):
    title: str = Field(description="A short title, a few words.")
    moment: str = Field(description="The buyer's moment, ten seconds before the product.")
    belief_from: str = Field(description="What the buyer believes before the ad.")
    belief_to: str = Field(description="What they believe after it.")
    change: str = Field(description="The change the viewer sees, first shot to last.")
    sentence: str = Field(description="'When ___, ___ happens, because of the product.'")
    beats: list[Beat] = Field(description="The beats in order, one line each.")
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
    missing_in_moment: str = Field(
        description="For a failed idea, what is missing in its buyer's moment, in one line. "
        "Empty for an idea that passed every test."
    )


class Verdicts(BaseModel):
    verdicts: list[Verdict]
    ranking: list[int] = Field(
        description="The numbers of the ideas that passed every test, strongest first."
    )


_TESTS = ("moment", "swap", "change", "first_frame", "sentence", "proof")


def _fails(verdict: Verdict | None) -> int:
    if verdict is None:
        return len(_TESTS)
    return sum(not getattr(verdict, test).passed for test in _TESTS)


def facts_text(product: Product, look: str, photos_show: str, clue: str, owner_asked: str) -> str:
    """Everything the writer and the judge know about the product: words only, no picture
    and no description of a picture's people or places."""
    facts = product.selling_facts
    parts = [
        "The product page, in its own words:",
        page.for_model(product.page_text) or "(no text)",
        "Stock: " + "; ".join(facts.get("stock") or ["not on the page"]),
        "Rating: " + (facts.get("rating") or "not on the page"),
    ]
    if product.page_reviews:
        parts += ["Reviews (buyers' own words):", *product.page_reviews]
    if look:
        parts += ["What the product looks like, written from the shop's pictures:", look]
    parts += [
        "Which parts and states of the product the pictures show:",
        photos_show.strip() or "(not given)",
        "A clue from the pictures: " + (clue.strip() or "none."),
        "What the shop owner asked for about the ad: "
        + (owner_asked.strip() or "nothing; they only sent the link."),
    ]
    return "\n".join(parts)


def _ideas_json(ideas: list[WrittenIdea]) -> str:
    return json.dumps(
        [{"number": n, **idea.model_dump()} for n, idea in enumerate(ideas, 1)],
        ensure_ascii=False,
    )


def _judge(job: Job, facts: str, ideas: list[WrittenIdea]) -> dict[int, Verdict]:
    judged = gateway.call_model(
        job=job,
        purpose=JUDGE_PURPOSE,
        instructions=_with_playbook(JUDGE_INSTRUCTIONS),
        handoff=_JudgedIdeas(facts=facts, ideas=_ideas_json(ideas)),
        output=Verdicts,
        pay_once="tool",
    )
    by_number = {v.idea: v for v in judged.verdicts if 1 <= v.idea <= len(ideas)}
    ranks = {number: place for place, number in enumerate(judged.ranking)}
    # The judge's order for the ideas that passed every test; then the fewest failed tests.
    return dict(
        sorted(
            by_number.items(),
            key=lambda item: (
                _fails(item[1]),
                ranks.get(item[0], len(ranks)),
                item[0],
            ),
        )
    )


def _judge_line(verdict: Verdict | None) -> str:
    if verdict is None:
        return "The judge gave no verdict on this story."
    failed = [test for test in _TESTS if not getattr(verdict, test).passed]
    if not failed:
        return f"Passed all six tests. Swap: {verdict.swap.why}"
    lines = "; ".join(f"{test.replace('_', ' ')}: {getattr(verdict, test).why}" for test in failed)
    return f"Failed {len(failed)} of six tests ({lines}). Swap: {verdict.swap.why}"


def _story(number: int, idea: WrittenIdea, verdict: Verdict | None) -> str:
    beats = "\n".join(
        f"  {n}. {beat.line}"
        + (" (the close look at the product)" if beat.close_on_product else "")
        for n, beat in enumerate(idea.beats, 1)
    )
    return (
        f"Story {number}: “{idea.title}”\n"
        f"Moment: {idea.moment}\n"
        f"Belief: from “{idea.belief_from}” to “{idea.belief_to}”\n"
        f"Change: {idea.change}\n"
        f"Sentence: {idea.sentence}\n"
        f"Beats:\n{beats}\n"
        f"First frame: {idea.first_frame}\n"
        f"Judge: {_judge_line(verdict)}"
    )


def kept_stories(
    first: list[WrittenIdea],
    first_verdicts: dict[int, Verdict],
    second: list[WrittenIdea],
    second_verdicts: dict[int, Verdict],
) -> list[tuple[WrittenIdea, Verdict | None]]:
    """The best three: passing ideas by the judge's rank (the first round's, then the
    rewrites'), then the ones that failed the fewest tests."""
    pool: list[tuple[int, int, WrittenIdea, Verdict | None]] = []
    for round_number, ideas, verdicts in ((0, first, first_verdicts), (1, second, second_verdicts)):
        order = list(verdicts)
        for number, idea in enumerate(ideas, 1):
            verdict = verdicts.get(number)
            place = order.index(number) if number in order else len(order)
            pool.append((round_number, place, idea, verdict))
    rewritten = bool(second)
    chosen = sorted(
        (
            entry
            for entry in pool
            # A failed first-round idea that was rewritten gives way to its rewrite.
            if not (rewritten and entry[0] == 0 and _fails(entry[3]))
        ),
        key=lambda entry: (_fails(entry[3]) > 0, _fails(entry[3]), entry[0], entry[1]),
    )
    if len(chosen) < IDEAS_KEPT:
        rest = [e for e in pool if e not in chosen]
        chosen += sorted(rest, key=lambda e: (_fails(e[3]), e[0], e[1]))
    return [(idea, verdict) for _, _, idea, verdict in chosen[:IDEAS_KEPT]]


class WriteStories(Tool):
    """Have the story step write this ad's stories before the Ideas card. A writer that
    never sees the pictures writes eight stories from the page's facts and what you tell it
    here, a judge tests them, and the best three come back. Call it once the page is read,
    before show_plan_card."""

    name = "write_stories"

    photos_show: str = Field(
        description="Which parts and states of the product the pictures show, and which they "
        "do not: each side, the inside, open or closed, worn or not, in use or not. Only the "
        "product. Do not describe the pictures' people or places."
    )
    clue: str = Field(
        description="One odd or surprising thing you noticed in a picture that is about the "
        "product, in one line, such as its pattern matching something beside it. Empty when "
        "there is none. Not a list of the pictures."
    )
    owner_asked: str = Field(
        description="What the shop owner asked for about the ad, in their own words. Empty "
        "when they only sent the link."
    )

    def run(self, call: ToolCall) -> str:
        from .plan_card import page_read

        job = call.session.jobs.first()
        if job is None or not page_read(job):
            raise Refused("the product page hasn't been read yet, and the stories start from it.")
        try:
            look = product_look.ensure(job)
        except Exception:
            look = ""
        product = Product.objects.get(pk=job.product_id)
        facts = facts_text(product, look, self.photos_show, self.clue, self.owner_asked)
        written = gateway.call_model(
            job=job,
            purpose=WRITER_PURPOSE,
            instructions=_with_playbook(WRITER_INSTRUCTIONS),
            handoff=_StoryFacts(facts=facts),
            output=WrittenIdeas,
            pay_once="tool",
        ).ideas
        verdicts = _judge(job, facts, written)
        passed = [n for n, v in verdicts.items() if not _fails(v)]
        rewrites: list[WrittenIdea] = []
        rewrite_verdicts: dict[int, Verdict] = {}
        if len(passed) < IDEAS_KEPT:
            failed = [
                {
                    **idea.model_dump(),
                    "judge": _judge_line(verdicts.get(n)),
                    "missing": (verdicts[n].missing_in_moment if n in verdicts else ""),
                }
                for n, idea in enumerate(written, 1)
                if _fails(verdicts.get(n))
            ]
            if failed:
                rewrites = gateway.call_model(
                    job=job,
                    purpose=WRITER_PURPOSE,
                    instructions=_with_playbook(WRITER_INSTRUCTIONS),
                    handoff=_RewriteFacts(
                        facts=facts,
                        ask=REWRITE_ASK,
                        failed_ideas=json.dumps(failed, ensure_ascii=False),
                    ),
                    output=WrittenIdeas,
                    pay_once="tool",
                ).ideas
                if rewrites:
                    rewrite_verdicts = _judge(job, facts, rewrites)
        kept = kept_stories(written, verdicts, rewrites, rewrite_verdicts)
        if not kept:
            raise Refused("the story step wrote no stories. Call it again.")
        parts = [
            "The story step's three stories, written from text alone, without the pictures, "
            "and kept by a judge:",
            *(_story(n, idea, verdict) for n, idea, verdict in _numbered(kept)),
        ]
        if not look:
            parts.append(NO_LOOK)
        parts.append(f"{CASTING_NOTE}\n{PEOPLE_BEFORE_IDEAS}")
        return "\n\n".join(parts)


def _numbered(
    kept: list[tuple[WrittenIdea, Verdict | None]],
) -> list[tuple[int, WrittenIdea, Verdict | None]]:
    return [(n, idea, verdict) for n, (idea, verdict) in enumerate(kept, 1)]
