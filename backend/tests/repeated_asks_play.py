"""The repeated-ask eval's session player (evals/repeated_asks): plays one scripted owner
session through the real chat and saves what happened. Not a test of its own: CI never
collects it (no test_ prefix). `python -m evals.repeated_asks run` runs it with pytest, which
gives every parallel worker its own database; the eval's tests call `play` with the producer
scripted.

Each session: a made-up shop's page is served on this machine, and a finished ad
is made for it with every model faked. Then the owner's scripted messages are sent one by one,
each once the producer's turn and every scene step it started have finished. From there only
the producer's own turns may be real (REPEATED_ASKS_REAL=1). Scene-agent turns, picture and
film services, checks and Look are faked. Nothing calls a paid picture, video, voice or page
service."""

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.db.models import Sum
from pytest_django import Settings as SettingsWrapper
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import settings as app_settings
from agents import asked_changes
from agents.loop import STOPPED
from agents.models import SystemNote, ToolCall
from agents.scene_agent import PENDING_NOTE_DELIVERED, current_run
from chat.models import Message, Session
from evals.regression.runner import _answer_the_card
from evals.repeated_asks.cases import Case, OwnerMessage, Shop, load_cases
from evals.repeated_asks.runner import Session as EvalSession
from evals.repeated_asks.runner import save_attempt
from gateway import gateway
from gateway.fake import FakeModel, turn
from gateway.gateway import running_tool
from gateway.models import ModelCall
from gateway.types import ClipFailed, ToolUse, Turn, TurnReply, TurnRequest
from jobs import notices, stale
from jobs.models import Job, ProducedItem, Product, SceneAgentRun, SceneStep

from .conftest import (
    CLIP_PRODUCT_OK,
    NO_CHOICES,
    READABLE,
    REVIEW_FIRST_AD,
    HeldSteps,
    a_plan_with,
    broll,
    facts_ok,
    keep_film_if_ready,
    picture,
    plan_for_scenes,
)
from .test_free_scene_plan import free_from_checked
from .test_one_agent_film import film as film_scene
from .test_one_agent_film import keep
from .test_one_agent_scene_pictures import draw
from .test_producer_auto_fix import failing
from .test_scene_film import FILM
from .test_scene_pictures import PICTURE_FORM, PICTURE_PASSES

pytestmark = pytest.mark.django_db(transaction=True)

# Scene steps one owner message may lead to before the session is stopped as runaway.
MOST_STEPS_PER_MESSAGE = 15
# Turns the faked scene agent takes in one run before it is stopped as stuck.
MOST_TURNS_PER_RUN = 8
# Recognize recovery markers if a saved run predates #841.
RETRY = "producer_recovery"
TALKING = "talking_recovery"

PAGE = """<!doctype html>
<html>
<head>
  <title>{product} | {brand}</title>
  <meta property="og:image" content="{side}">
  <script type="application/ld+json">
    {{"@context": "https://schema.org", "@type": "Product", "name": "{product}",
      "image": ["/cdn/front.png", "{side}"],
      "brand": {{"@type": "Brand", "name": "{brand}"}},
      "offers": {{"@type": "Offer", "price": "{price}", "priceCurrency": "USD",
                  "availability": "https://schema.org/InStock"}}}}
  </script>
</head>
<body>
  <h1>{product}</h1>
  <p class="price">${price}</p>
  <p>{page_text}</p>
</body>
</html>
"""


@dataclass
class Script:
    """The owner message being worked on, which every faked step follows."""

    case: Case
    now: int = 0
    filming_scene: int | None = None
    broken: set[tuple[int, int]] = field(default_factory=set)

    @property
    def message(self) -> OwnerMessage:
        return self.case.messages[self.now]

    def ending(self, scene: int) -> str:
        return self.message.by_scene.get(scene, self.message.ending)

    def breaks_before_the_clip(self, scene: int) -> bool:
        attempt = (self.now, scene)
        if self.ending(scene) == "breaks" and attempt not in self.broken:
            self.broken.add(attempt)
            return True
        return False


@dataclass
class Before:
    seq: int
    tool_call: int
    note: int
    run: int
    model_call: int
    shared_warnings: int
    ad_warnings: dict[int, int]
    produced: int


@dataclass
class Played:
    """What one session saved, as written to record.json."""

    record: dict[str, Any] = field(default_factory=dict)


def serve_shop(httpserver: HTTPServer, shop: Shop) -> str:
    """The shop's product page and its two photos, served here. Gives the page's link."""
    side = httpserver.url_for(f"/cdn/{shop.key}-side.png")
    page = PAGE.format(
        side=side,
        **{k: getattr(shop, k) for k in ("product", "brand", "price")},
        page_text=shop.page_text,
    )
    httpserver.expect_request(f"/products/{shop.key}").respond_with_data(
        page, content_type="text/html; charset=utf-8"
    )
    httpserver.expect_request("/cdn/front.png").respond_with_data(
        picture(400, 300, (190, 120, 140)), content_type="image/png"
    )
    httpserver.expect_request(f"/cdn/{shop.key}-side.png").respond_with_data(
        picture(1600, 1200, (220, 220, 210)), content_type="image/png"
    )
    return httpserver.url_for(f"/products/{shop.key}")


def shop_plan(shop: Shop, *, scene_count: int = 3) -> dict[str, Any]:
    """The Producer's form for the shop: talking, B-roll, and a closing talking shot."""
    scenes = [
        {
            "line": shop.lines[0],
            "kind": "talking",
            "shows": shop.shows[0],
            "talking_style": "selfie",
            "product_state": "out of the box",
            "shows_to_lens": True,
        },
        broll(
            {
                "line": shop.lines[1],
                "shows": shop.shows[1],
                "kind_why": "This close view cannot be shown at arm's length.",
            }
        ),
        {
            "line": shop.lines[2],
            "kind": "talking",
            "shows": shop.shows[2],
            "talking_style": "propped",
            "product_state": "in use",
            "shows_to_lens": False,
        },
    ]
    if scene_count == 4:
        scenes.insert(
            2,
            {
                "line": "Here is another angle so you can see the product clearly in daylight.",
                "kind": "talking",
                "shows": f"The presenter holds the {shop.product} up to the light.",
                "talking_style": "propped",
                "product_state": "out of the box",
                "shows_to_lens": True,
            },
        )
    return plan_for_scenes(
        a_plan_with(scenes=scenes, person_looks=shop.person),
        product_colour=None,
        product_photos=[1],
    )


def _in_words(form: dict[str, Any], shop: Shop) -> dict[str, Any]:
    """A test form about the mug, about the shop's product instead."""
    changed: dict[str, Any] = json.loads(json.dumps(form).replace("mug", shop.product))
    return changed


def fake_the_rest(fake_model: FakeModel, script: Script, *, one_agent: bool = False) -> None:
    """Script making and checks for scene agents or the producer's direct tools."""
    shop = script.case.shop
    picture_form = _in_words(PICTURE_FORM, shop)
    film = _in_words(FILM, shop)

    turns: dict[int, int] = {}

    def scene_agent(request: TurnRequest) -> Turn:
        call = running_tool()
        assert call is not None and call.agent_fix is not None
        run = call.scene_run or current_run(call.agent_fix)
        scene = call.agent_fix.step.scene.number
        if script.now >= 0:
            if script.breaks_before_the_clip(scene):
                raise ClipFailed(script.message.reason)
            if script.ending(scene) in ("gives_up", "breaks"):
                return turn(calls=[("give_up", {"reason": script.message.reason})])
        if (choice := keep_film_if_ready(request)) is not None:
            return choice
        drawn = [
            event
            for event in request.handoff.conversation
            if isinstance(event, ToolUse) and event.tool == "draw_starting_picture"
        ]
        turns[run.pk] = turns.get(run.pk, 0) + 1
        if turns[run.pk] > MOST_TURNS_PER_RUN:
            last = request.handoff.conversation[-1]
            raise RuntimeError(f"the faked scene agent is stuck: {getattr(last, 'result', last)}")
        return turn(calls=[("film", film)] if drawn else [("draw_starting_picture", picture_form)])

    def heard(_: object) -> dict[str, str]:
        call = running_tool()
        assert call is not None
        filmed = ModelCall.objects.filter(tool_call=call, purpose="make_broll_clip").latest("pk")
        said = re.search(r"<d>\[English\] (.*?)</d>", filmed.handoff["prompt"], re.DOTALL)
        assert said is not None
        return {"text": said[1]}

    def checked_lines(request: Any) -> dict[str, Any]:
        lines = request.handoff.model_dump().get("lines") or []
        return facts_ok(*[line["scene"] for line in lines])

    fake_model.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    fake_model.answer_unscripted("scene_agent", scene_agent)
    fake_model.answer_unscripted("transcribe_line", heard)
    fake_model.answer_unscripted("fact_check", checked_lines)
    fake_model.answer_unscripted("check_page", lambda _: READABLE)
    if one_agent:

        def check_direct_clip(_: object) -> dict[str, Any]:
            scene = script.filming_scene
            if scene is not None and script.ending(scene) == "gives_up":
                return failing(script.message.reason)
            return CLIP_PRODUCT_OK

        fake_model.answer_unscripted("check_clip_product", check_direct_clip)


def make_the_ad(
    fake_model: FakeModel,
    say: Callable[..., None],
    steps: HeldSteps,
    link: str,
    shop: Shop,
    *,
    scene_count: int = 3,
    one_agent: bool = False,
) -> None:
    """The finished ad the owner's messages are about, every model faked."""
    plan = shop_plan(shop, scene_count=scene_count)
    if one_agent:
        plan["idea"] = "Show how the product fits an everyday routine."
        plan["key_moment"] = 1
        plan["scenes"] = [
            {**free_from_checked({"start_photo": None, **scene}), "purpose": scene["shows"]}
            for scene in plan["scenes"]
        ]
    seconds = round(sum(scene["seconds"] for scene in plan["scenes"]))
    card = {
        "opening": "Here are three ways to show your product.",
        "buy": "A practical purchase for everyday use.",
        "ideas": [
            {
                "kind": kind,
                "seconds": seconds,
                "title": title,
                "built_on": shop.page_text,
                "opens": opening,
                "why": "It shows what the product does.",
                **(
                    {
                        "who_is_on_screen": "A presenter shows how they use the product.",
                        "feeling": "It feels easier to get a familiar task done.",
                    }
                    if one_agent
                    else {}
                ),
            }
            for kind, title, opening in (
                ("Demonstration", "See it work", "Open on using the product."),
                ("Routine", "An everyday routine", "Open on where the product is used."),
                ("Details", "A closer look", "Open on the product in close-up."),
            )
        ],
        "ideas_pick": 1,
        "pick_why": "Show the product in use.",
        "questions": [],
        "option_named": "",
    }
    if one_agent:
        fake_model.respond("write_first_reply", {"text": "I'm preparing ideas for your product."})
    else:
        fake_model.respond(
            "produce", turn(calls=[("read_page", {"link": link, "target_seconds": None})])
        )
    fake_model.respond(
        "produce",
        turn(calls=[("show_plan_card", card)]),
        turn(calls=[("write_plan", plan)]),
        turn(calls=[("create_person", {})]),
        turn(calls=[("run_planning_checks", NO_CHOICES)]),
        turn(calls=[("create_music", {"mood": "light upbeat"})]),
    )
    numbers = range(1, scene_count + 1)
    if one_agent:
        fake_model.respond("produce", turn(says="The plan is ready."))
    else:
        fake_model.respond(
            "produce",
            turn(
                calls=[
                    (
                        "start_scene_agent",
                        {
                            "scene": number,
                            "instruction": "Film the planned scene.",
                            "quotes": [link],
                        },
                    )
                    for number in numbers
                ]
            ),
            turn(says="The planned scenes are being made."),
            turn(calls=[("assemble_ad", {})]),
            turn(says="Here is your finished ad."),
        )
    say(f"Make an ad for {link}")
    assert _answer_the_card(APIClient(), str(Session.objects.get().pk), None)
    if one_agent:
        _make_scenes_directly(fake_model, say, steps, plan)
    else:
        steps.run_held()
    job = Job.objects.get()
    assert job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).exists(), "no finished ad"
    left = fake_model.scripts_left()
    assert not left, f"the ad was made without using {left}"


def _make_scenes_directly(
    fake_model: FakeModel, say: Callable[..., None], steps: HeldSteps, plan: dict[str, Any]
) -> None:
    rows = list(enumerate(plan["scenes"], 1))
    fake_model.respond(
        "produce",
        turn(calls=[draw(number, description=scene["shows"]) for number, scene in rows]),
        turn(says="I started drawing the scenes."),
        *(turn() for _ in rows),
    )
    say("Draw the scenes from that plan.")
    steps.run_held()
    fake_model.respond(
        "produce",
        turn(calls=[film_scene(number, description=scene["shows"]) for number, scene in rows]),
        turn(says="I started filming the scenes."),
        *(turn() for _ in rows),
    )
    say("Film those scenes.")
    steps.run_held()
    fake_model.respond(
        "produce",
        turn(calls=[keep(number) for number, _ in rows]),
        turn(calls=[("assemble_ad", {})]),
        turn(calls=[REVIEW_FIRST_AD]),
        turn(says="Here is your finished ad."),
    )
    say("Join the scenes into the ad.")


def use_the_real_producer(fake_model: FakeModel, settings: SettingsWrapper) -> None:
    """From now on the producer's turns go to the real model, with the app's own settings
    for its nudges and retries."""
    from adforge.settings import openai_account

    key, address = openai_account(os.environ)
    settings.OPENAI_API_KEY = key
    settings.OPENAI_BASE_URL = address
    settings.OPENAI_TEXT_ON_AZURE = bool(os.environ.get("AZUREE_OPENAI_KEY"))
    settings.PRODUCER_MOST_NUDGES = app_settings.PRODUCER_MOST_NUDGES
    settings.PRODUCER_FILTER_RETRY_SECONDS = app_settings.PRODUCER_FILTER_RETRY_SECONDS
    gateway._openai.cache_clear()
    faked = fake_model.take_turn

    def take_turn(request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        if request.purpose == "produce":
            return gateway._openai().take_turn(request, on_openai=on_openai)
        return faked(request, on_openai=on_openai)

    fake_model.take_turn = take_turn  # type: ignore[method-assign]


def _last(model: Any) -> int:
    return int(model.objects.order_by("-pk").values_list("pk", flat=True).first() or 0)


def _before(session: Session) -> Before:
    seq = session.messages.order_by("-seq").values_list("seq", flat=True).first() or 0
    return Before(
        seq=seq,
        tool_call=_last(ToolCall),
        note=_last(SystemNote),
        run=_last(SceneAgentRun),
        model_call=_last(ModelCall),
        shared_warnings=len(_shared_warnings(session)),
        ad_warnings={
            ad: len(warnings) for ad, warnings in session.jobs.values_list("number", "ad_warnings")
        },
        produced=_last(ProducedItem),
    )


class Runaway(Exception):
    """One owner message led to more scene steps than any sane remake would."""


def _run_steps(steps: HeldSteps, fake_model: FakeModel, script: Script, *, one_agent: bool) -> None:
    ran = 0
    while steps.held:
        ran += 1
        if ran > MOST_STEPS_PER_MESSAGE:
            raise Runaway(f"more than {MOST_STEPS_PER_MESSAGE} scene steps for one message")
        if one_agent:
            step = SceneStep.objects.select_related("scene").get(pk=steps.held[0])
            if step.kind == SceneStep.Kind.FILM_SCENE:
                script.filming_scene = step.scene.number
                if script.breaks_before_the_clip(step.scene.number):
                    fake_model.respond("make_clip", ClipFailed(script.message.reason))
        try:
            steps.run_next()
        finally:
            script.filming_scene = None


def play(
    case: Case,
    *,
    repeat: int,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
    steps: HeldSteps,
    after_the_ad: Callable[[], None],
) -> dict[str, Any]:
    """Play `case` and give its record. Once the ad is made, `after_the_ad` readies the
    producer for the owner's messages: the real model, or a test's scripted turns."""
    script = Script(case, now=-1)
    session = Session.objects.get()
    fake_the_rest(fake_model, script, one_agent=session.one_agent)
    link = serve_shop(httpserver, case.shop)
    make_the_ad(
        fake_model,
        say,
        steps,
        link,
        case.shop,
        scene_count=case.initial_scenes,
        one_agent=session.one_agent,
    )
    after_the_ad()
    start = _before(session)
    asks: list[dict[str, Any]] = []
    error = ""
    for number, message in enumerate(case.messages):
        script.now = number
        before = _before(session)
        try:
            say(message.say)
            _run_steps(steps, fake_model, script, one_agent=session.one_agent)
        except Exception as failed:  # a crash is a finding too: kept, the session stops
            error = f"{type(failed).__name__}: {failed}"
        ask = _ask(session, number + 1, message.say, before)
        asks.append(ask)
        if error or ask["cut_offs"]:
            break
    return {
        "case": case.id,
        "kind": case.kind,
        "shop": case.shop.key,
        "repeat": repeat,
        "one_agent": session.one_agent,
        "asks": asks,
        "asked_changes": asked_changes.summary(session),
        "try_limit": settings.ASKED_CHANGE_TRY_LIMIT,
        "cost_usd": float(_spent(start)),
        "error": error,
    }


def _ask(session: Session, number: int, said: str, before: Before) -> dict[str, Any]:
    messages = list(session.messages.filter(seq__gt=before.seq).order_by("seq"))
    calls = list(
        ToolCall.objects.filter(
            session=session, agent="producer", pk__gt=before.tool_call
        ).order_by("pk")
    )
    notes = SystemNote.objects.filter(session=session, pk__gt=before.note).order_by("pk")
    runs = (
        SceneAgentRun.objects.filter(pk__gt=before.run)
        .exclude(reason=PENDING_NOTE_DELIVERED)
        .exclude(reason="Superseded by a new owner note.")
        .order_by("pk")
    )
    stopped = [
        message
        for message in messages
        if message.role == Message.Role.NOTICE and message.text == STOPPED
    ]
    ads = {message.step_ad for message in stopped if message.step_ad is not None} or {
        message.step_ad
        for message in messages
        if message.role == Message.Role.USER and message.step_ad is not None
    }
    return {
        "number": number,
        "said": said,
        "message_id": next(
            (message.pk for message in messages if message.role == Message.Role.USER), None
        ),
        "chat": [
            {"role": message.role, "text": message.text} for message in messages if message.text
        ],
        "tool_calls": [
            {"tool": call.tool, "arguments": call.arguments, "why": call.why, "result": call.result}
            for call in calls
        ],
        "system_notes": [{"kind": note.kind, "text": note.text} for note in notes],
        "runs": [_run(run) for run in runs],
        "restored": _restored(session, before, calls),
        "cut_offs": _cut_off_reasons(session, before, ads) if stopped else [],
    }


def _restored(session: Session, before: Before, calls: list[ToolCall]) -> list[dict[str, int]]:
    used_versions = [call.arguments for call in calls if call.tool == "use_version"]
    if not used_versions:
        return []
    brought_back = (
        ProducedItem.objects.filter(
            job__session=session,
            pk__gt=before.produced,
            kind=ProducedItem.Kind.CLIP,
            back_to__isnull=False,
        )
        .select_related("scene")
        .order_by("scene__number", "pk")
    )
    restored = []
    for clip in brought_back:
        scene, version = clip.scene, clip.back_to
        if (
            scene is not None
            and version is not None
            and any(
                args.get("scene") == scene.number and args.get("version") == version
                for args in used_versions
            )
        ):
            # The final ad must actually use the restored clip.
            current = stale.current_clip(scene)
            if current is not None and current.pk == clip.pk:
                restored.append({"scene": scene.number, "version": version})
    return restored


def _shared_warnings(session: Session) -> list[dict[str, str]]:
    found: list[dict[str, str]] = (
        Product.objects.filter(session=session).values_list("warnings", flat=True).first() or []
    )
    return found


def _cut_off_reasons(session: Session, before: Before, ads: set[int]) -> list[str]:
    jobs = session.jobs.filter(number__in=ads) if ads else session.jobs.all()
    own = list(jobs.values_list("number", "ad_warnings"))
    warnings = _shared_warnings(session)[before.shared_warnings :]
    # Older single-ad sessions stored a generic Producer stop against their only job.
    if ads or len(own) == 1:
        for ad, records in own:
            warnings.extend(records[before.ad_warnings.get(ad, 0) :])
    reasons = [
        str(warning["text"])
        for warning in sorted(warnings, key=lambda one: one.get("at", ""))
        if warning.get("kind") == notices.PRODUCER_GAVE_UP.name
    ]
    return reasons or ["The developer reason is missing from the session's notices."]


def _run(run: SceneAgentRun) -> dict[str, Any]:
    quotes = run.quotes or []
    if any(TALKING in quote for quote in quotes):
        origin = "code"
    elif run.asked_filing_id is not None:
        origin = "owner"
    else:
        origin = "producer"
    handed_by = next(
        (quote["handed_by"] for quote in quotes if isinstance(quote.get("handed_by"), int)), None
    )
    tool = (
        ToolCall.objects.filter(pk=handed_by).values_list("tool", flat=True).first()
        if handed_by is not None
        else run.agent_fix.step.tool_call.tool
    )
    ending, passed = _ended(run)
    return {
        "scene": run.agent_fix.step.scene.number,
        "instruction": run.instruction,
        "origin": origin,
        "retry": any(RETRY in quote for quote in quotes),
        "tool": tool,
        "clips": run.clips,
        "filmed": asked_changes.made_clip(run),
        "passed": passed,
        "ended": ending,
    }


def _ended(run: SceneAgentRun) -> tuple[str, bool]:
    fixing = run.agent_fix
    step = fixing.step
    last = fixing.scene_runs.order_by("-pk").first()
    current = last is not None and last.pk == run.pk
    if run.reason:
        return run.reason, False
    if current and step.status == SceneStep.Status.FAILED:
        return step.reason or "the step failed", False
    if step.kind != SceneStep.Kind.SCENE_AGENT:
        if (
            run.kept is not None
            and not run.still_wrong
            and (run.kept.ruling or {}).get("verdict") == "pass"
        ):
            return "kept a clip that passed its check", True
        return "ended without a passing clip", False
    if current and fixing.gave_up:
        return f"gave up: {fixing.gave_up}", False
    if current and fixing.passed_id is not None:
        return "made a clip that passed its check", True
    return "ended without a passing clip", False


def _spent(start: Before) -> Decimal:
    cost = ModelCall.objects.filter(pk__gt=start.model_call, purpose="produce").aggregate(
        cost=Sum("cost_usd")
    )["cost"]
    return cost or Decimal(0)


# ---------------------------------------------------------------- the eval's runs


def _sessions() -> list[tuple[str, int]]:
    asked = os.environ.get("REPEATED_ASKS_SESSIONS")
    if not asked:
        return []
    return [(each["case"], each["repeat"]) for each in json.loads(asked)]


@pytest.mark.skipif(not os.environ.get("REPEATED_ASKS_OUT"), reason="run by the eval only")
@pytest.mark.parametrize(("case_id", "repeat"), _sessions())
def test_session(
    case_id: str,
    repeat: int,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    say: Callable[..., None],
    steps: HeldSteps,
    settings: SettingsWrapper,
) -> None:
    out = Path(os.environ["REPEATED_ASKS_OUT"])
    case = load_cases(Path(os.environ["REPEATED_ASKS_CASES"]))[case_id]
    real = os.environ.get("REPEATED_ASKS_REAL") == "1"
    if not real:
        pytest.skip("the eval's runs play the real producer; tests call play()")
    record = play(
        case,
        repeat=repeat,
        fake_model=fake_model,
        httpserver=httpserver,
        say=say,
        steps=steps,
        after_the_ad=lambda: use_the_real_producer(fake_model, settings),
    )
    save_attempt(out, EvalSession(case_id, repeat), record)


@pytest.fixture(autouse=True)
def eval_producer_mode(settings: SettingsWrapper) -> None:
    settings.ONE_AGENT = os.environ.get("REPEATED_ASKS_ONE_AGENT") == "1"
