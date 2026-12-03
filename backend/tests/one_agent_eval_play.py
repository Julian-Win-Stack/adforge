"""Prepared chats for `python -m evals.one_agent`. Only the scored Producer turns can be real."""

import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.db.models import Sum
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from rest_framework.test import APIClient

from adforge import file_store
from agents import fold
from chat import messages
from chat.models import Attachment, Message, Session
from evals import tool_calls
from evals.one_agent.cases import CASES, Case, Evidence, score
from evals.repeated_asks.runner import Session as RunSession
from evals.repeated_asks.runner import save_attempt
from gateway.fake import FakeModel, turn
from gateway.models import ModelCall
from gateway.types import TurnReply, TurnRequest
from jobs import assembly, card_versions, product_card, words_page
from jobs.models import Job, ProducedItem
from jobs.pace import h3_clip_seconds

from .conftest import (
    CLIP_PRODUCT_OK,
    MUG_FRONT,
    READABLE,
    HeldSteps,
    ScriptedProducer,
    facts_ok,
    results_of,
)
from .repeated_asks_play import use_the_real_producer
from .test_plan_card import CARD
from .test_producer_auto_fix import failing
from .test_scene_pictures import PICTURE_PASSES
from .test_write_plan import plan

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read", "current_scene_endings"),
]
IDEA = "Two quick views make the hand-sized mug easy to recognise."
FAULT = "The mug passes through a tabletop and never shows its size."
LINE = "The mug fits comfortably in my hand."
LONG_LINE = (
    "Every morning before I leave home I reach for the stoneware mug because the colour "
    "feels calm and the broad curved handle is easy to hold while I walk across the kitchen."
)
CAST = [
    {"name": "Maya", "looks": "Dark curly hair", "voice": "Warm contralto", "gender": "woman"},
    {"name": "Jo", "looks": "Round glasses", "voice": "Soft baritone", "gender": "man"},
]
MAX_MODEL_TURNS = 6
MAX_WORK_STEPS = 8


@pytest.fixture(autouse=True)
def one_agent(settings: Settings) -> None:
    settings.ONE_AGENT = True
    settings.QUALITY_CHECKS = True


@dataclass
class Chat:
    producer: ScriptedProducer
    fake: FakeModel
    send: Callable[..., None]
    steps: HeldSteps
    api: APIClient
    session: Session
    page: str

    @property
    def job(self) -> Job:
        return self.session.jobs.order_by("number").last() or Job.start(self.session)

    def prepared_plan(self, *, speaking: bool = False, line: str = LINE) -> None:
        scenes = [
            {
                "shows": "A mug sits beside a hand on a table."
                if number == 1
                else "The mug's curved handle is seen from the side.",
                "purpose": "Show the mug's scale beside a hand."
                if number == 1
                else "Show the handle's shape.",
                "seconds": h3_clip_seconds(len(line.split())) if speaking and number == 1 else 5,
                "text_only": False,
                "people": [CAST[number - 1]["name"]] if speaking else [],
                "speaker": CAST[number - 1]["name"] if speaking else None,
                "line": (line if number == 1 else LINE) if speaking else None,
            }
            for number in (1, 2)
        ]
        self.producer.told(
            "Go ahead with your pick.",
            ("take_owners_idea", {"idea": None, "idea_number": 1, "option_named": ""}),
            (
                "write_plan",
                plan(
                    idea=IDEA, scenes=scenes, person=None, voice=None, cast=CAST if speaking else []
                ),
            ),
            "The two scenes are planned.",
        )
        assert results_of("write_plan")[-1].startswith("Saved 2 scenes")

    def draw(self, *numbers: int, speaking: bool = False) -> None:
        if speaking:
            self.producer.told(
                "Make both portraits.",
                [("create_person", {"name": person["name"]}) for person in CAST],
            )
        scenes = {scene.number: scene for scene in self.job.scenes.all()}
        self.producer.told(
            "Prepare the starting pictures.",
            [("draw_scene_picture", {"scene": n, "description": scenes[n].shows}) for n in numbers],
        )
        assert len(self.steps.held) == len(numbers)
        self.steps.run_held()
        assert self.job.produced.filter(kind=ProducedItem.Kind.STARTING_PICTURE).count() == len(
            numbers
        )

    def film(self, *numbers: int, failed: bool = False) -> None:
        for number in numbers:
            self.fake.respond("check_clip_product", failing(FAULT) if failed else CLIP_PRODUCT_OK)
            self.producer.told(
                "Try the scene.",
                (
                    "film",
                    {
                        "scene": number,
                        "description": "Move the camera as a hand reaches for the mug.",
                        "sounds": "Quiet room tone",
                    },
                ),
            )
            assert self.steps.held
            self.steps.run_held()

    def keep(self, number: int, take: int = 1) -> None:
        self.producer.told(
            "Keep the usable footage.",
            ("keep_clip", {"scene": number, "try": take, "still_wrong": "", "clean_seconds": None}),
        )
        assert results_of("keep_clip")[-1].startswith("Kept")


def prepare(chat: Chat, state: str, httpserver: HTTPServer) -> str:
    chat.fake.answer_unscripted("produce", lambda _: turn())
    chat.fake.answer_unscripted("check_scene_picture", lambda _: PICTURE_PASSES)
    chat.fake.answer_unscripted("transcribe_line", lambda _: {"text": LINE})
    chat.fake.answer_unscripted("fact_check", lambda _: facts_ok(1, 2))
    if state == "comparison":
        httpserver.expect_request("/products/second").respond_with_data(
            "<h1>Stackable cup</h1><p>A small cup for travelling. $18.</p>",
            content_type="text/html",
        )
        return f"{chat.page} and {httpserver.url_for('/products/second')}"

    chat.fake.respond("check_page", READABLE)
    chat.producer.told(chat.page, ("read_page", {"link": chat.page, "target_seconds": None}))
    assert chat.job.product.page_html_key
    if state in {"reference", "bad-file"}:
        from .conftest import a_video

        clip = (
            a_video(180, 320, sound=False, seconds=5)
            if state == "reference"
            else b"The owner's unreadable media fixture."
        )
        messages.add(
            chat.session,
            role=Message.Role.USER,
            text="Here is the file I mentioned.",
            carrying=[
                messages.AttachedFile(
                    Attachment.Kind.VIDEO, file_store.save("owner-clip.mp4", clip)
                )
            ],
        )
    if state in {"page", "reference", "bad-file"}:
        return ""

    ideas = [
        {**CARD["ideas"][0], "title": "The host asks and the guest answers", "built_on": IDEA},
        *CARD["ideas"][1:],
    ]
    chat.producer.told(
        "Show your ideas.", turn(calls=[("show_plan_card", {**CARD, "ideas": ideas})])
    )
    assert results_of("show_plan_card")
    if state == "ideas":
        return ""

    speaking = state in {"ready-speaking", "long-line"}
    if state == "long-line":
        messages.add(
            chat.session, role=Message.Role.USER, text=f'My exact opening line is "{LONG_LINE}"'
        )
    chat.prepared_plan(speaking=speaking, line=LONG_LINE if state == "long-line" else LINE)
    if state == "folded":
        last = chat.session.model_calls.filter(purpose="produce").last()
        assert last is not None
        last.input_tokens = fold.fold_point("produce") + 1
        last.save(update_fields=["input_tokens"])
        assert fold.fold_if_past(chat.session, "producer", "produce")
    if state == "owner-part":
        from jobs.scene_details import OwnerPart

        scene = chat.job.scenes.get(number=1)
        scene.owner_part = OwnerPart(
            what="the curved handle",
            source="invented",
            looks="A broad handle with a flattened upper rim.",
        ).model_dump()
        scene.save(update_fields=["owner_part"])
        messages.add(
            chat.session,
            role=Message.Role.USER,
            text="Here is the handle shape.",
            carrying=[
                messages.AttachedFile(
                    Attachment.Kind.PICTURE, file_store.save("owner-part.png", MUG_FRONT)
                )
            ],
        )
    if state in {"planned", "folded", "owner-part", "long-line", "paused"}:
        return ""

    if state in {"failed-twice", "failed-four-times", "ready-picture"}:
        chat.draw(1)
        if state != "ready-picture":
            chat.film(*([1] * (2 if state == "failed-twice" else 4)), failed=True)
        return ""

    chat.draw(1, 2, speaking=speaking)
    if state == "gave-up":
        chat.film(1)
        chat.keep(1)
        chat.producer.told(
            "A shorter ad is fine if the other scene will not work.",
            (
                "give_up",
                {
                    "scene": 2,
                    "reason": "The handle would not be recognisable.",
                    "alternative": "Show the handle in scene 1 instead.",
                },
            ),
            ("remove_scene", {"scene": 2}),
        )
        assert results_of("give_up")[-1].startswith("Scene 2")
    else:
        chat.film(1, 2)
        chat.keep(1)
        chat.keep(2)
    if state == "versions":
        chat.film(1)
        chat.keep(1)
        versions = card_versions.shown(chat.job.scenes.get(number=1))
        assert any(version.number == 1 and version.free for version in versions)
        assert any(version.number != 1 and version.in_ad for version in versions)
    chat.producer.told("Prepare a soft instrumental track.", ("create_music", {}))
    assert chat.job.produced.filter(kind=ProducedItem.Kind.MUSIC).exists()
    return ""


def state_of(chat: Chat) -> dict[str, Any]:
    job = chat.session.jobs.order_by("number").last()
    chat.session.refresh_from_db(fields=["paused_at"])
    state: dict[str, Any] = {"paused": chat.session.paused_at is not None}
    if job is None:
        return state
    joined = job.produced.filter(kind=ProducedItem.Kind.FINISHED_AD).order_by("version").last()
    card = product_card.card_of(job)
    scenes = job.scenes.order_by("number")
    state.update(
        idea=job.idea,
        scenes=list(scenes.values("number", "shows", "purpose", "line", "speaker", "status")),
        selected_versions={
            scene.number: selected.number
            for scene in scenes
            for selected in card_versions.shown(scene)
            if selected.in_ad
        },
        cast=job.cast,
        words=(job.words_page or {}).get("html", ""),
        product=card.model_dump_json(),
    )
    if joined is not None:
        state.update(
            joined_scenes=[cut.get("scene") for cut in joined.cuts],
            music_mix=getattr(joined, "music_mix", None),
            delivered=Attachment.objects.filter(
                message__session=chat.session, file=joined.file
            ).exists(),
        )
    return state


def recorded_case(
    id_: str, case: Case, chat: Chat, out: Path, real: bool, links: str, settings: Settings
) -> None:
    before = state_of(chat)
    start_tool = chat.session.tool_calls.order_by("pk").last()
    model_start = chat.session.model_calls.order_by("pk").values_list("pk", flat=True).last() or 0
    start_message = chat.session.messages.order_by("seq").last()
    allowed = MAX_MODEL_TURNS
    stop = ""
    earlier_cost = Decimal(0)
    ceiling = Decimal(os.environ.get("ADFORGE_ONE_AGENT_EVAL_CEILING", "0"))
    model_calls = chat.session.model_calls.filter(purpose="produce", pk__gt=model_start).order_by(
        "pk"
    )
    if real:
        earlier_cost = sum(
            (
                Decimal(json.loads(path.read_text())["producer_usd"])
                for path in out.glob("sessions/*/record.json")
            ),
            Decimal(0),
        )
        use_the_real_producer(chat.fake, settings)
    selected = chat.fake.take_turn

    def limited(request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        nonlocal allowed, stop
        if request.purpose == "produce":
            if real:
                current_cost = model_calls.aggregate(total=Sum("cost_usd"))["total"] or Decimal(0)
                if earlier_cost + current_cost >= ceiling:
                    stop = "The run reached the text budget."
                    return TurnReply(turn(), input_tokens=0, output_tokens=0)
            if allowed == 0:
                return TurnReply(turn(), input_tokens=0, output_tokens=0)
            allowed -= 1
        return selected(request, on_openai=on_openai)

    chat.fake.take_turn = limited  # type: ignore[method-assign]
    owner = case.owner.format(links=links)
    if case.state == "paused":
        paused = chat.api.post(f"/api/sessions/{chat.session.pk}/pause/", {}, format="json")
        assert paused.status_code < 300
    else:
        chat.send(owner)
    for _ in range(MAX_WORK_STEPS):
        if not chat.steps.held:
            break
        chat.steps.run_next()

    turns = {
        call["call_id"]: row.pk
        for row in model_calls
        for call in (row.output or {}).get("calls", [])
    }
    said = tool_calls.said_before(chat.session)
    session = RunSession(id_, 1)
    pictures = tool_calls.Pictures(session.record_at(out).parent / "pictures")
    calls = [
        {
            **tool_calls.tool_call(call, pictures, said.get(call.call_id, "")),
            "turn": turns.get(call.call_id),
        }
        for call in tool_calls.session_calls(chat.session)
        if start_tool is None or call.pk > start_tool.pk
    ]
    replies = list(
        chat.session.messages.filter(seq__gt=start_message.seq if start_message else 0)
        .exclude(role=Message.Role.USER)
        .values_list("text", flat=True)
    )
    after = state_of(chat)
    folded = chat.session.tool_calls.exclude(fold_line="").exists()
    failure = score(case, Evidence(before, after, calls, replies, folded))
    failed_calls = [row for row in model_calls if row.outcome == ModelCall.Outcome.FAILED]
    provider_codes = [
        match[0]
        for row in failed_calls
        if (match := re.search(r"\b(?:401|403|404|429|5\d\d)\b", row.error)) is not None
    ]
    errors = [f"Text provider returned {code}." for code in provider_codes]
    if failed_calls and not errors:
        errors = ["The text provider did not return a Producer turn."]
    status = (
        "error"
        if stop
        or (errors and not any(row.outcome == ModelCall.Outcome.SUCCEEDED for row in model_calls))
        else "fail"
        if failure
        else "pass"
    )
    save_attempt(
        out,
        session,
        {
            "case": id_,
            "kind": "capability",
            "repeat": 1,
            "rule": case.rule,
            "status": status,
            "trial": "real-text" if real else "fake",
            "failure": stop or (" ".join(errors) if status == "error" else failure),
            "errors": errors,
            "before": before,
            "after": after,
            "asks": [
                {
                    "owner": owner,
                    "tool_calls": calls,
                    "replies": replies,
                    "folded": folded,
                    "turn_limit_reached": allowed == 0,
                    "steps_left": len(chat.steps.held),
                }
            ],
            "producer_usd": str(
                sum((row.cost_usd or Decimal(0) for row in model_calls), Decimal(0))
            ),
        },
    )
    if real and (
        stop or (status == "error" and {"401", "403", "404"}.intersection(provider_codes))
    ):
        pytest.exit(stop or "The configured text provider refused authorization or model access.")


@pytest.mark.parametrize(
    "case_id", os.environ.get("ADFORGE_ONE_AGENT_EVAL_CASES", "").split() or []
)
def test_prepared_chat(
    case_id: str,
    fake_model: FakeModel,
    producer: ScriptedProducer,
    say: Callable[..., None],
    steps: HeldSteps,
    api: APIClient,
    product_page_url: str,
    httpserver: HTTPServer,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = Chat(
        producer,
        fake_model,
        say,
        steps,
        api,
        Session.objects.get(pk=producer.session_id),
        product_page_url,
    )
    case = CASES[case_id]

    def layer(
        html: str, *, output: Path, seconds: float, **_: Any
    ) -> words_page.Drawing[words_page.Draft]:
        subprocess.run(
            [
                settings.FFMPEG,
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=black@0:s={assembly.FRAME_WIDTH}x{assembly.FRAME_HEIGHT}:r={assembly.FRAME_RATE},format=argb",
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
    links = prepare(chat, case.state, httpserver)
    if os.environ.get("ADFORGE_ONE_AGENT_EVAL_PREPARE") != "1":
        recorded_case(
            case_id,
            case,
            chat,
            Path(os.environ["ADFORGE_ONE_AGENT_EVAL_OUT"]),
            os.environ.get("ADFORGE_ONE_AGENT_EVAL_REAL") == "1",
            links,
            settings,
        )
