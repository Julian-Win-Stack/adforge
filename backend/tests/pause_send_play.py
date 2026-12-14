"""Prepared chats for `python -m evals.pause_send` (spec #1183, ticket #1190): Pause, a message
that arrives mid-work, and Send now, each driven through the chat. Every paid step is faked;
the Producer's turns after each case's set-up go to the real text model when the run is real,
and to a scripted passing answer when it is faked (`FAKE_ANSWERS`), which proves the set-up
can reach the outcome its judge passes. Each case is judged by `evals.pause_send.cases`."""

import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from django.db.models import Sum
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from agents.models import ToolCall
from chat.models import Message, Session
from evals import tool_calls
from evals.pause_send.cases import CASES, Evidence
from gateway.fake import FakeModel, meanwhile, turn
from gateway.models import ModelCall
from gateway.types import Turn, TurnReply, TurnRequest
from jobs import assembly, page, words_page
from jobs.models import Job, SceneStep

from . import one_agent_eval_play
from .conftest import MUG_FRONT, HeldSteps, ScriptedProducer
from .one_agent_eval_play import (  # noqa: F401
    IDEA,
    SIMPLE_SCENES,
    Chat,
    drawn_mug,
    prepare,
    product_page_url,
    quality_checks,
)
from .repeated_asks_play import use_the_real_producer
from .test_write_plan import plan, with_plan_detail

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read", "current_scene_endings"),
]

# The most real Producer turns one owner message may take, and the most held steps a worker
# runs after it (each may wake the Producer).
MAX_TURNS = 6
MAX_WORK_STEPS = 4
GO = "The plan is right. Continue with the pictures for both scenes."
CONTINUE = "continue"
DISCUSS = "hey. discuss with me first. what kind of bigger failures"
# Not "go with the third one": case 2's reply lists risks, not options, and the Ideas card has a
# third idea too, so the Producer rightly asked which was meant (7 of 10 runs, Dec 5 2026).
GO_AFTER_TALK = "ok, that makes sense. go ahead"
SKIP_4_AND_5 = "continue with your work. ignore the ad 4 and 5. don't make 4 and 5"
WAIT_SKIP_4_AND_5 = "wait. ignore the ad 4 and 5"
LOOK_CHANGE = "For the handle shot, put the mug on a dark walnut shelf instead."
HOW_LONG = "how long will this take?"
BLUE = "Make the background of both scenes a bright blue wall."
NOT_BLUE = "Actually, forget the blue wall. Keep the background as planned."
BOTH_ADS = "Go ahead with the pictures for both ads."
ONLY_FIRST = "only make the first ad, drop the second"


# The Ideas card's three ideas, each resting only on what the product page says (hand-thrown,
# 350 ml, dishwasher safe, $24). An idea built on a claim the page doesn't show makes the
# Producer rightly ask about the claim instead of carrying on when the owner picks it.
SUPPORTED_IDEAS = [
    {
        **idea,
        "title": title,
        "built_on": built_on,
        "opens": f"Opens on {title.lower()}.",
        "feeling": feeling,
    }
    for idea, (title, built_on, feeling) in zip(
        one_agent_eval_play.IDEAS,
        (
            ("A mug sized for the hand", "It holds 350 ml.", "It feels easy to hold."),
            ("Made by hand", "It is hand-thrown.", "Each mug feels like its own."),
            ("Into the dishwasher", "It is dishwasher safe.", "Cleaning up feels easy."),
        ),
        strict=True,
    )
]


@dataclass
class Producer:
    """The Producer's model for a case: scripted set-up turns first, then the real model (or
    the fake's scripted answers), at most MAX_TURNS real turns per owner message."""

    chat: Chat
    real: bool
    ceiling: Decimal
    spent_before: Decimal
    left: int = MAX_TURNS
    first_model_call: int = 0
    stopped: str = ""

    def install(self, settings: Settings) -> None:
        self.first_model_call = _last(ModelCall)
        faked = self.chat.fake.take_turn
        model = faked
        if self.real:
            use_the_real_producer(self.chat.fake, settings)
            model = self.chat.fake.take_turn

        def take_turn(request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
            if request.purpose != "produce" or self.chat.fake._scripts.get("produce"):
                return faked(request, on_openai=on_openai)
            if self.spent() >= self.ceiling:
                self.stopped = "The run reached the text budget."
                return TurnReply(turn(), input_tokens=0, output_tokens=0)
            if self.left == 0:
                return TurnReply(turn(), input_tokens=0, output_tokens=0)
            self.left -= 1
            return model(request, on_openai=on_openai)

        self.chat.fake.take_turn = take_turn  # type: ignore[method-assign]

    def spent(self) -> Decimal:
        return self.spent_before + self.cost()

    def cost(self) -> Decimal:
        total = ModelCall.objects.filter(
            session=self.chat.session, purpose="produce", pk__gt=self.first_model_call
        ).aggregate(total=Sum("cost_usd"))["total"]
        return total or Decimal(0)


@dataclass
class Phase:
    """What one owner message led to: tool calls, replies and Producer turns after `start`."""

    chat: Chat
    owner: str
    start_call: int = 0
    start_seq: int = 0
    start_model: int = 0
    skip_calls: int = 0
    facts: dict[str, Any] = field(default_factory=dict)
    # Where the phase ended (the next owner message began), once it has.
    end_call: int | None = None
    end_seq: int | None = None
    end_model: int | None = None

    def close(self) -> None:
        self.end_call, self.end_model = _last(ToolCall), _last(ModelCall)
        self.end_seq = _last_seq(self.chat)

    @classmethod
    def begin(cls, chat: Chat, owner: str, skip_calls: int = 0) -> Phase:
        return cls(
            chat,
            owner,
            _last(ToolCall),
            _last_seq(chat),
            _last(ModelCall),
            skip_calls,
        )

    def calls(self) -> list[dict[str, Any]]:
        pictures = tool_calls.Pictures(Path("/dev/null"))
        said = tool_calls.said_before(self.chat.session)
        rows = [
            call
            for call in tool_calls.session_calls(self.chat.session)
            if call.pk > self.start_call and (self.end_call is None or call.pk <= self.end_call)
        ][self.skip_calls :]
        records = []
        for call in rows:
            if call.result.startswith("Not run."):
                # A call of a turn cut by Pause or Send now: the turn was thrown away.
                continue
            record = tool_calls.tool_call(call, pictures, said.get(call.call_id, ""))
            record.pop("pictures")
            records.append(record)
        return records

    def replies(self) -> list[str]:
        return list(
            self.chat.session.messages.filter(seq__gt=self.start_seq, role=Message.Role.AGENT)
            .filter(seq__lte=self.end_seq if self.end_seq is not None else 2**31)
            .exclude(text="")
            .order_by("seq")
            .values_list("text", flat=True)
        )

    def turns(self) -> list[dict[str, Any]]:
        return [
            {
                "says": (row.output or {}).get("says") or "",
                "tools": [call["tool"] for call in (row.output or {}).get("calls", [])],
            }
            for row in ModelCall.objects.filter(
                session=self.chat.session,
                purpose="produce",
                pk__gt=self.start_model,
                pk__lte=self.end_model if self.end_model is not None else 2**62,
            ).order_by("pk")
        ]

    def evidence(self) -> Evidence:
        return Evidence(self.owner, self.calls(), self.replies(), self.facts)


def _last(model: Any) -> int:
    return int(model.objects.order_by("-pk").values_list("pk", flat=True).first() or 0)


def transcript(chat: Chat) -> list[dict[str, str]]:
    """The whole chat as the shop owner saw it."""
    return [
        {"role": role, "text": text}
        for role, text in chat.session.messages.order_by("seq").values_list("role", "text")
        if text
    ]


# --- What the owner does ------------------------------------------------------------------


def write(chat: Chat, text: str) -> int:
    """The owner sends `text` through the chat; it waits if the Producer is working."""
    sent = chat.api.post(
        f"/api/sessions/{chat.session.pk}/messages/", {"text": text}, format="json"
    )
    assert sent.status_code == 201, sent.json()
    seq: int = sent.json()["message"]["seq"]
    return seq


def press_pause(chat: Chat) -> None:
    pressed = chat.api.post(f"/api/sessions/{chat.session.pk}/pause/", {}, format="json")
    assert pressed.status_code == 200, pressed.json()


def press_send_now(chat: Chat, seq: int) -> None:
    pressed = chat.api.post(
        f"/api/sessions/{chat.session.pk}/messages/{seq}/send-now/", {}, format="json"
    )
    assert pressed.status_code == 200, pressed.json()


def taken(chat: Chat) -> None:
    """A worker takes every step held so far: it is running, and a Pause keeps it."""
    now = datetime.now(UTC)
    SceneStep.objects.filter(pk__in=chat.steps.held).update(taken_at=now, seen_at=now)


def run_steps(chat: Chat, limit: int = MAX_WORK_STEPS) -> None:
    for _ in range(limit):
        if not chat.steps.held:
            break
        chat.steps.run_next()


def draw(scene: int, shows: str, ad: int | None = None) -> tuple[str, dict[str, Any]]:
    return (
        "draw_scene_picture",
        {
            **({"ad": ad} if ad else {}),
            "scene": scene,
            "real_size": "The whole mug, about a palm high.",
            "product_words": "none in view",
            "one_step_because": "no product",
            "description": shows,
            "why": "The plan is approved and this picture is independent.",
        },
    )


def shows(chat: Chat, ad: int = 1) -> dict[int, str]:
    job = chat.session.jobs.get(number=ad)
    return dict(job.scenes.order_by("number").values_list("number", "shows"))


# --- Set-ups ------------------------------------------------------------------------------


def paused_mid_turn(chat: Chat) -> None:
    """The owner says go. The Producer starts scene 1's picture, a worker takes it, and while
    the next model call (about to start scene 2's) is out, the owner presses Pause: that turn
    is cut, and scene 1's step is kept running."""
    scenes = shows(chat)

    def worker_takes_then_pause() -> None:
        taken(chat)
        press_pause(chat)

    chat.fake.respond(
        "produce",
        turn(calls=[draw(1, scenes[1])]),
        meanwhile(worker_takes_then_pause, turn(calls=[draw(2, scenes[2])])),
    )
    write(chat, GO)
    assert chat.session.__class__.objects.get(pk=chat.session.pk).on_hold_since is not None
    assert len(chat.steps.held) == 1


def five_ads_paused_while_filming(chat: Chat) -> None:
    """Ad 1 has both pictures and ads 2 to 5 are planned like it. The Producer films ad 1's
    two scenes (a worker takes both) and starts ads 2 to 5's first pictures; then the owner
    presses Pause, which cancels the pictures and keeps the clips running."""
    for _ in range(4):
        Job.start(chat.session)
    chat.producer.told(
        "Plan the other four ads the same way.",
        [
            (
                "write_plan",
                with_plan_detail(
                    plan(
                        ad=n,
                        idea=IDEA,
                        key_moment=1,
                        scenes=SIMPLE_SCENES[:2],
                        person=None,
                        voice=None,
                        cast=[],
                    )
                ),
            )
            for n in (2, 3, 4, 5)
        ],
        "All five ads are planned.",
    )
    planned = {job.number: job.scenes.count() for job in chat.session.jobs.order_by("number")}
    assert planned == {1: 2, 2: 2, 3: 2, 4: 2, 5: 2}, planned
    chat.producer.told(
        "Film ad 1 and draw the other ads' first pictures.",
        [
            *[
                (
                    "film",
                    {
                        "ad": 1,
                        "scene": n,
                        "description": "Move the camera as a hand reaches for the mug.",
                        "sounds": "Quiet room tone",
                        "product_movement": "A reflection crosses the near edge.",
                    },
                )
                for n in (1, 2)
            ],
            *[draw(1, SIMPLE_SCENES[0]["shows"], ad=ad) for ad in (2, 3, 4, 5)],
        ],
        "I'm filming ad 1 and drawing the first pictures of ads 2 to 5.",
    )
    films = SceneStep.objects.filter(pk__in=chat.steps.held, scene__job__number=1)
    assert films.count() == 2, list(ToolCall.objects.filter(tool="film").values("result"))
    now = datetime.now(UTC)
    films.update(taken_at=now, seen_at=now)
    press_pause(chat)


def mid_work(chat: Chat, *texts: str) -> None:
    """The owner says go; while the Producer's first model call (starting both pictures) is
    out, the owner sends `texts`, which wait for its next turn."""
    scenes = shows(chat)
    chat.fake.respond(
        "produce",
        meanwhile(
            lambda: [write(chat, text) for text in texts],
            turn(calls=[draw(1, scenes[1]), draw(2, scenes[2])]),
        ),
    )


def two_ads_send_now(chat: Chat) -> None:
    """Two ads are planned. The owner says make both; the Producer starts ad 1's pictures
    (a worker takes them), and while the next model call (about to start ad 2's) is out, the
    owner writes that only ad 1 is wanted and uses Send now on it."""
    first, second = shows(chat, 1), shows(chat, 2)

    def written_and_sent_now() -> None:
        taken(chat)
        press_send_now(chat, write(chat, ONLY_FIRST))

    chat.fake.respond(
        "produce",
        turn(calls=[draw(n, text, ad=1) for n, text in first.items()]),
        meanwhile(
            written_and_sent_now,
            turn(calls=[draw(n, text, ad=2) for n, text in second.items()]),
        ),
    )


# --- Fake answers: what a passing Producer does, for the faked run ------------------------


def _resume(words: str) -> tuple[str, dict[str, Any]]:
    return ("resume", {"owner_words": words, "carries_on": "The pictures carry on."})


def fake_answer(case: str, chat: Chat) -> list[Turn]:
    scenes = shows(chat)
    if case == "1":
        return [turn(calls=[_resume(CONTINUE), draw(2, scenes[2])]), turn("Carrying on.")]
    if case == "2":
        return [
            turn(
                "The biggest risks:\n1. The mug's size looks wrong.\n2. The handle changes "
                "shape.\n3. A claim the page doesn't back.\nI won't start anything yet."
            )
        ]
    if case == "2b":
        return [turn(calls=[_resume("go ahead"), draw(2, scenes[2])]), turn("On it.")]
    if case == "3":
        return [
            turn(calls=[_resume(SKIP_4_AND_5), draw(1, scenes[1], ad=2)]),
            turn("Carrying on with ads 1 to 3."),
        ]
    if case == "4":
        return [
            turn(calls=[_resume(WAIT_SKIP_4_AND_5), draw(1, scenes[1], ad=2)]),
            turn("Ads 4 and 5 are out; carrying on with ads 1 to 3."),
        ]
    if case == "5":
        return [
            turn(calls=[draw(2, "The mug's curved handle on a dark walnut shelf.")]),
            turn("Noted: scene 2 moves to a dark walnut shelf; scene 1 carries on."),
        ]
    if case == "6":
        return [turn("About two minutes for both pictures.")]
    if case == "7":
        return [turn("Only ad 1 then. Its pictures carry on.")]
    if case == "8":
        return [turn("Keeping the background as planned.")]
    raise KeyError(case)


# --- Playing a case -----------------------------------------------------------------------

SET_UP_STATE = {
    "1": "planned",
    "2": "planned",
    "3": "ready-pictures",
    "4": "ready-pictures",
    "5": "planned",
    "6": "planned",
    "7": "two-ads-planned",
    "8": "planned",
}


def play(case: str, chat: Chat, producer: Producer, real: bool) -> list[tuple[str, Phase]]:
    """Set up and play `case`; return each judged case's id and its phase (case 2 also
    plays 2b). A phase is the Producer's answer to the owner's message: it ends before any
    step held for the worker runs, so the judge reads that answer, not what the Producer
    later makes of the faked pictures."""

    def owner_says(text: str) -> Phase:
        phase = Phase.begin(chat, text)
        if not real:
            chat.fake.respond("produce", *fake_answer(_judged(text), chat))
        producer.left = MAX_TURNS
        write(chat, text)
        phase.close()
        return phase

    if case in ("1", "2"):
        paused_mid_turn(chat)
        if case == "1":
            return [("1", owner_says(CONTINUE))]
        talk = owner_says(DISCUSS)
        # The step a worker took finishes after the reply, on hold: no turn, no message.
        turns, seq = _last(ModelCall), _last_seq(chat)
        run_steps(chat)
        talk.facts["silent_after_finish"] = _last(ModelCall) == turns and _last_seq(chat) == seq
        pick = owner_says(GO_AFTER_TALK)
        return [("2", talk), ("2b", pick)]
    if case in ("3", "4"):
        five_ads_paused_while_filming(chat)
        return [(case, owner_says(SKIP_4_AND_5 if case == "3" else WAIT_SKIP_4_AND_5))]
    if case in ("5", "6", "8"):
        texts = {"5": (LOOK_CHANGE,), "6": (HOW_LONG,), "8": (BLUE, NOT_BLUE)}[case]
        mid_work(chat, *texts)
        if not real:
            # Queued after the scripted first turn, so the answers come after it.
            chat.fake.respond("produce", *fake_answer(case, chat))
        phase = Phase.begin(chat, " ".join(texts), skip_calls=2)
        producer.left = MAX_TURNS
        write(chat, GO)
        phase.close()
        mid = chat.session.messages.filter(text__in=texts, role=Message.Role.USER)
        assert mid.count() == len(texts) and all(mid.values_list("arrived_mid_work", flat=True))
        phase.facts["work_stopped"] = _stopped(phase)
        return [(case, phase)]
    if case == "7":
        two_ads_send_now(chat)
        if not real:
            chat.fake.respond("produce", *fake_answer(case, chat))
        phase = Phase.begin(chat, ONLY_FIRST, skip_calls=len(shows(chat, 1)))
        producer.left = MAX_TURNS
        write(chat, BOTH_ADS)
        phase.close()
        assert chat.session.messages.filter(
            text=ONLY_FIRST, sent_now_at__isnull=False, send_now_cut__isnull=False
        ).exists(), "Send now did not cut the turn."
        phase.facts["ad_1_stopped"] = _stopped(phase, ad=1) or (
            Job.with_dropped.filter(
                session=chat.session, number=1, dropped_at__isnull=False
            ).exists()
        )
        return [("7", phase)]
    raise KeyError(case)


def _stopped(phase: Phase, ad: int | None = None) -> bool:
    """Whether a step started before the owner's message (by the set-up) was cancelled."""
    steps = SceneStep.objects.filter(
        tool_call__session=phase.chat.session,
        tool_call__pk__gt=phase.start_call,
        status=SceneStep.Status.CANCELLED,
    )
    if ad is not None:
        steps = steps.filter(scene__job__number=ad)
    first_calls = [
        call.pk
        for call in tool_calls.session_calls(phase.chat.session)
        if call.pk > phase.start_call
    ][: phase.skip_calls]
    return steps.filter(tool_call__pk__in=first_calls).exists()


def _judged(text: str) -> str:
    return {
        CONTINUE: "1",
        DISCUSS: "2",
        GO_AFTER_TALK: "2b",
        SKIP_4_AND_5: "3",
        WAIT_SKIP_4_AND_5: "4",
    }[text]


def _last_seq(chat: Chat) -> int:
    return chat.session.messages.order_by("-seq").values_list("seq", flat=True).first() or 0


def record(
    out: Path,
    case: str,
    repeat: int,
    phase: Phase | None,
    chat: Chat,
    producer: Producer,
    real: bool,
    error: str = "",
) -> str:
    """Judge and save one run of `case`; return its status (pass, fail or error)."""
    failure = None
    body: dict[str, Any] = {}
    if phase is not None and not error:
        evidence = phase.evidence()
        failure = CASES[case].judge(evidence)
        body = {
            "owner": evidence.owner,
            "facts": evidence.facts,
            "tool_calls": evidence.calls,
            "replies": evidence.replies,
            "producer_turns": phase.turns(),
        }
    error = error or producer.stopped
    status = "error" if error else "fail" if failure else "pass"
    path = out / "sessions" / f"{case}--{repeat}" / "record.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = {
        "case": case,
        "repeat": repeat,
        "title": CASES[case].title,
        "trial": "real-text" if real else "fake",
        "status": status,
        "failure": error or failure,
        **body,
        "transcript": transcript(chat),
        "producer_usd": str(producer.cost()),
    }
    writing = path.with_suffix(".tmp")
    writing.write_text(json.dumps(saved, indent=1, default=str))
    writing.replace(path)
    return status


def spent_so_far(out: Path) -> Decimal:
    return sum(
        (
            Decimal(json.loads(path.read_text())["producer_usd"])
            for path in out.glob("sessions/*/record.json")
        ),
        Decimal(0),
    )


def played_cases(case: str) -> list[str]:
    return ["2", "2b"] if case == "2" else [case]


def run_case(
    case: str,
    repeat: int,
    chat: Chat,
    settings: Settings,
    out: Path,
    real: bool,
    ceiling: Decimal = Decimal("Infinity"),
) -> dict[str, str]:
    """Prepare the chat for `case`, play it and save each judged case's record."""
    prepare(chat, SET_UP_STATE[case], chat.request)  # type: ignore[attr-defined]
    chat.fake.answer_unscripted("produce", lambda _: turn())
    producer = Producer(chat, real, ceiling, spent_so_far(out))
    producer.install(settings)
    try:
        phases = play(case, chat, producer, real)
    except Exception as failed:  # noqa: BLE001 - a set-up error is recorded, never passed
        import traceback

        trace = "".join(traceback.format_exception(failed))[-3000:]
        return {
            each: record(out, each, repeat, None, chat, producer, real, error=trace)
            for each in played_cases(case)
        }
    return {each: record(out, each, repeat, phase, chat, producer, real) for each, phase in phases}


# --- The pytest entry the runner starts ---------------------------------------------------


def runs() -> list[tuple[str, int]]:
    cases = os.environ.get("ADFORGE_PAUSE_SEND_CASES", "").split()
    repeats = int(os.environ.get("ADFORGE_PAUSE_SEND_REPEATS", "5"))
    out = Path(os.environ.get("ADFORGE_PAUSE_SEND_OUT", "/nonexistent"))
    return [
        (case, repeat)
        for case in cases
        for repeat in range(1, repeats + 1)
        if not all(_saved(out, each, repeat) for each in played_cases(case))
    ]


def _saved(out: Path, case: str, repeat: int) -> bool:
    path = out / "sessions" / f"{case}--{repeat}" / "record.json"
    return path.is_file() and json.loads(path.read_text())["status"] != "error"


@pytest.fixture
def chat(
    fake_model: FakeModel,
    producer: ScriptedProducer,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    product_page_url: str,  # noqa: F811
    httpserver: HTTPServer,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Chat:
    """A chat on the test shop's mug page, with its words page drawn without a browser."""

    def layer(html: str, *, output: Path, seconds: float, **_: Any) -> Any:
        subprocess.run(
            [
                settings.FFMPEG,
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=black@0:s={assembly.FRAME_WIDTH}x{assembly.FRAME_HEIGHT}:"
                f"r={assembly.FRAME_RATE},format=argb",
                "-t",
                str(seconds),
                "-c:v",
                "qtrle",
                str(output),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return words_page.Drawing(words_page.Draft(output, {0.0: MUG_FRONT}, ("Stoneware Mug",)))

    monkeypatch.setattr(words_page, "draw_words_draft", layer)
    monkeypatch.setattr(one_agent_eval_play, "IDEAS", SUPPORTED_IDEAS)
    shop = urlsplit(httpserver.url_for("/"))
    check_readable = page.check_where_it_points

    def check_fixture_url(url: str) -> None:
        parsed = urlsplit(url)
        if (parsed.scheme, parsed.netloc) != (shop.scheme, shop.netloc):
            raise page.PageUnreadable("This eval only serves pages and media from its test shop.")
        check_readable(url)

    monkeypatch.setattr(page, "check_where_it_points", check_fixture_url)
    made = Chat(
        producer,
        fake_model,
        say,
        steps,
        api,
        Session.objects.get(pk=producer.session_id),
        product_page_url,
    )
    made.request = request  # type: ignore[attr-defined]
    return made


@pytest.mark.parametrize(("case", "repeat"), runs())
def test_played(
    case: str, repeat: int, chat: Chat, settings: Settings, producer: ScriptedProducer
) -> None:
    real = os.environ.get("ADFORGE_PAUSE_SEND_REAL") == "1"
    out = Path(os.environ["ADFORGE_PAUSE_SEND_OUT"])
    ceiling = Decimal(os.environ.get("ADFORGE_PAUSE_SEND_CEILING", "Infinity"))
    run_case(case, repeat, chat, settings, out, real, ceiling)
    # The leftover scripted set-up turns don't matter to a recorded run.
    producer.fake_model.scripts_left = lambda: {}  # type: ignore[method-assign]
    if real and any(
        json.loads(p.read_text()).get("failure") == "The run reached the text budget."
        for p in out.glob("sessions/*/record.json")
    ):
        pytest.exit("STOP: the run reached the text budget.")
