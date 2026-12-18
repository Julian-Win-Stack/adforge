"""After delivery, Claude can replace the old part of a Producer chat with a summary."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import anthropic
import pytest
from anthropic.types.beta import BetaMessage
from celery.app.task import Task
from django.utils import timezone
from rest_framework.test import APIClient

from agents import playbooks, producer_summary, producer_tips, snapshot
from agents.loop import SHOWN_EARLIER, SYSTEM_NOTE
from agents.models import ProducerSummary, ToolCall
from chat import messages, session_copy
from chat.models import Attachment, Message, Session
from gateway import anthropic_adapter, catalog, gateway
from gateway.anthropic_adapter import AnthropicProvider
from gateway.fake import FakeModel, Outcome, meanwhile, turn
from gateway.models import ModelCall
from gateway.types import Said, StepFinished, Summary, ToolUse, Turn
from jobs import notices
from jobs.models import Job, ProducedItem, Scene, SceneStep
from jobs.picture_rules import BEFORE_IDEAS, MAIN_BEFORE_IDEAS, OLD_BEFORE_IDEAS

from .conftest import photo, recorded, without_fact_notes
from .test_anthropic_provider import answer, status_error
from .test_producer_see import _library_picture, _see

pytestmark = pytest.mark.django_db(transaction=True)


def test_a_finished_producer_run_schedules_the_idle_check(
    fake_model: FakeModel, say: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    checks: list[float] = []
    apply = Task.apply_async

    def capture(task: Task[Any, Any], *args: Any, **kwargs: Any) -> Any:
        if task.name == "agents.producer_summary.summarize_when_idle":
            checks.append(kwargs["countdown"])
            return None
        return apply(task, *args, **kwargs)

    monkeypatch.setattr(Task, "apply_async", capture)
    fake_model.INPUT_TOKENS = 300_000
    fake_model.respond("produce", turn(says="Your ad is ready."))
    say("Show me the result.")

    assert checks == [240]


def _summary_reply(block: dict[str, Any] | None = None) -> BetaMessage:
    return BetaMessage.model_validate(
        {
            "id": "msg_compacted",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [block] if block else [],
            "stop_reason": "compaction" if block else "max_tokens",
            "usage": {
                "input_tokens": 0,
                "output_tokens": 0,
                "iterations": [
                    {
                        "type": "compaction",
                        "input_tokens": 345,
                        "cache_read_input_tokens": 535_455,
                        "cache_creation_input_tokens": 0,
                        "output_tokens": 500,
                    }
                ],
            },
        }
    )


def _work(fake_model: FakeModel, *tools: tuple[str, dict[str, Any]]) -> None:
    for number, tool in enumerate(tools):
        fake_model.respond(
            "produce",
            replace(
                turn(calls=[tool]),
                reasoning_items=(
                    {"type": "thinking", "thinking": f"Step {number}", "signature": "signed"},
                ),
            ),
        )
    fake_model.respond("produce", turn(says="Your ad is ready."))


_READ = ("read_earlier_call", {"call_id": "not-a-real-call"})
_BLOCK = {
    "type": "compaction",
    "content": "The shop owner asked for a red ad.",
    "signature": "fake-signature",
    "encrypted_content": "opaque metadata",
}


@pytest.fixture
def advance(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    original_now = timezone.now
    elapsed = timedelta()

    def move(seconds: int) -> None:
        nonlocal elapsed
        elapsed += timedelta(seconds=seconds)
        monkeypatch.setattr(timezone, "now", lambda: original_now() + elapsed)

    return move


def _last_turn(session: Session) -> ModelCall:
    last = session.model_calls.filter(purpose="produce", outcome=ModelCall.Outcome.SUCCEEDED).last()
    assert last is not None
    return last


def _check(session: Session) -> None:
    producer_summary.summarize_when_idle(str(session.pk), _last_turn(session).pk)


def _send(api: APIClient, session: Session, words: str) -> None:
    response = api.post(f"/api/sessions/{session.pk}/messages/", {"text": words}, format="json")
    assert response.status_code == 201, response.json()


def _cost(session: Session) -> Decimal:
    return sum(
        (cost or Decimal(0) for cost in session.model_calls.values_list("cost_usd", flat=True)),
        Decimal(0),
    )


def test_a_summary_replaces_the_prefix_and_keeps_the_recent_turns(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
    api: APIClient,
) -> None:
    session = Session.objects.get(pk=session_id)
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("I want the ad to be red.")
    before = fake_model.turns_taken[-1]
    old_cost = _cost(session)
    create = anthropic_client.beta.messages.create
    create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)
    _check(session)
    create.assert_called_once()
    saved = ProducerSummary.objects.get(session=session)
    assert saved.block == _BLOCK
    assert saved.reason == ProducerSummary.Reason.AFTER_DELIVERY
    assert saved.input_tokens_before == 300_000
    assert saved.model_call is not None and saved.model_call.decision == "saved"
    assert saved.model_call.input_tokens == 535_800
    assert saved.model_call.fresh_input_tokens == 345
    assert saved.model_call.cache_read_input_tokens == 535_455
    assert saved.model_call.cost_usd == catalog.cost_usd(
        "claude-opus-5-5", 535_800, 500, cached_tokens=535_455
    )
    assert _cost(session) == old_cost + saved.model_call.cost_usd

    kwargs = create.call_args.kwargs
    users = [block for message in kwargs["messages"] for block in message["content"]]
    calls = {block["id"] for block in users if block["type"] == "tool_use"}
    results = {block["tool_use_id"] for block in users if block["type"] == "tool_result"}
    original_calls = [item for item in before.handoff.conversation if isinstance(item, ToolUse)]
    assert calls == results == {call.call_id for call in original_calls[:2]}
    assert kwargs["max_tokens"] == 32_000
    assert kwargs["system"] == [
        {"type": "text", "text": before.instructions, "cache_control": {"type": "ephemeral"}}
    ]
    assert [tool["name"] for tool in kwargs["tools"]] == [tool.name for tool in before.tools]
    assert kwargs["thinking"] == {"type": "adaptive"}
    assert kwargs["output_config"] == {"effort": "medium"}
    assert kwargs["compaction"] == {
        "type": "summarize",
        "instructions": producer_summary.SUMMARY_INSTRUCTIONS,
    }
    assert set(kwargs["betas"]) == {"thinking-binding-controls-2026-08-01", "compact-2026-09-04"}
    assert users[-1]["cache_control"] == {"type": "ephemeral"}

    fake_model.respond("produce", turn(says="I'll make that change."))
    say("Add the price at the end.")
    after = fake_model.turns_taken[-1]
    compacted = without_fact_notes(after.handoff.conversation)
    assert isinstance(compacted[0], Summary) and compacted[0].block == _BLOCK
    kept = [item for item in before.handoff.conversation if isinstance(item, ToolUse)][-2:]
    assert compacted[1 : 1 + len(kept)] == kept
    assert isinstance(compacted[-3], Said) and compacted[-3].text == "Your ad is ready."
    note = compacted[-2]
    assert isinstance(note, StepFinished) and not note.pictures
    assert producer_summary.RECOVERY_WITHOUT_PHOTOS in note.text
    assert isinstance(compacted[-1], Said) and compacted[-1].text == "Add the price at the end."
    assert _last_turn(session).handoff["conversation"][0]["kind"] == "summary"

    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.return_value = answer("Done.")
    AnthropicProvider().take_turn(after)
    sent = anthropic_client.messages.stream.call_args.kwargs
    assert sent["messages"][0] == {"role": "assistant", "content": [_BLOCK]}
    assert sent["messages"][1]["role"] == "assistant"
    assert sent["system"] == kwargs["system"] and sent["tools"] == kwargs["tools"]
    assert "compact-2026-09-04" in sent["extra_headers"]["anthropic-beta"]

    copied = session_copy.copy(session)
    copied_saved = ProducerSummary.objects.get(session=copied)
    assert copied_saved.pk != saved.pk and copied_saved.block == saved.block
    assert copied_saved.recovery_note_id != saved.recovery_note_id
    assert (
        copied_saved.cut_source != saved.cut_source and copied_saved.end_source != saved.end_source
    )
    fake_model.respond("produce", turn(says="I'll change the text in the copy."))
    _send(api, copied, "Use another size.")
    with_copy = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(with_copy[0], Summary) and with_copy[0].summary_id == copied_saved.pk
    assert with_copy[0].block == _BLOCK
    [copied_note] = [
        item for item in without_fact_notes(with_copy) if isinstance(item, StepFinished)
    ]
    assert copied_note.text == note.text

    _work(fake_model, _READ, _READ, _READ, _READ)
    say("Use a dark background.")
    new_turn = fake_model.turns_taken[-5]
    assert new_turn.handoff.conversation[: len(compacted)] == compacted
    advance(240)
    _check(session)
    assert create.call_count == 2
    assert create.call_args.kwargs["messages"][0] == {"role": "assistant", "content": [_BLOCK]}
    assert session.producer_summaries.filter(outcome="saved").count() == 2


@pytest.mark.parametrize("why", ["early", "small", "busy", "owner", "scene", "deleted"])
def test_idle_checks_leave_ineligible_conversations_alone(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
    why: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    fake_model.INPUT_TOKENS = 199_999 if why == "small" else 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("I want the ad to be red.")
    advance(239 if why == "early" else 240)
    if why == "owner":
        messages.add(session, role=Message.Role.USER, text="One more thing.")
    if why == "busy":
        Session.objects.filter(pk=session.pk).update(producer_running=True)
    if why == "deleted":
        Session.objects.filter(pk=session.pk).update(deleted_at=timezone.now())
    if why == "scene":
        job = Job.start(session)
        scene = job.scenes.create(number=1, line="Hello.")
        call = ToolCall.objects.filter(session=session).first()
        assert call is not None
        SceneStep.objects.create(scene=scene, tool_call=call, kind=SceneStep.Kind.STARTING_PICTURE)

    _check(session)

    anthropic_client.beta.messages.create.assert_not_called()
    assert not session.producer_summaries.exists()


@pytest.mark.parametrize("changed", ["owner", "failure"])
def test_a_discarded_or_failed_summary_never_replaces_the_conversation(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
    api: APIClient,
    changed: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("I want the ad to be red.")
    complete = fake_model.turns_taken[-1].handoff.conversation
    advance(240)
    create = anthropic_client.beta.messages.create

    def summarize(**kwargs: Any) -> BetaMessage:
        if changed == "owner":
            fake_model.respond("produce", turn(says="I can change the colour."))
            say("Make it blue instead.")
            return _summary_reply(_BLOCK)
        return _summary_reply()

    create.side_effect = summarize
    _check(session)
    result = session.producer_summaries.get()
    assert result.block is None
    assert result.outcome == ("discarded" if changed == "owner" else "failed")
    assert result.model_call is not None and result.model_call.cost_usd is not None
    assert result.model_call.cost_usd > 0
    assert result.model_call.decision == result.outcome
    assert result.model_call.cache_read_input_tokens == 535_455
    if changed == "failure":
        assert recorded(api, session_id, kind=notices.CLAUDE_SUMMARY_FAILED.name)
        _check(session)
        create.assert_called_once()
        fake_model.respond("produce", turn(says="I can change the colour."))
        say("Make it blue instead.")
    after = fake_model.turns_taken[-1].handoff.conversation
    assert after[: len(complete)] == complete
    assert all(not isinstance(item, Summary) for item in after)


def test_a_new_answer_can_show_a_picture_only_the_summary_replaced(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    picture = _library_picture(job, 1)
    see = _see("library_item", number=1)
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, see, _READ, see, _READ)
    say("Look at the product detail.")
    before = fake_model.turns_taken[-1].handoff.conversation
    first, repeat = [item for item in before if isinstance(item, ToolUse) and item.tool == "see"]
    assert first.pictures[0].key == picture
    assert not repeat.pictures and SHOWN_EARLIER in repeat.result
    anthropic_client.files.upload.return_value.id = "file_library_picture"
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)

    _work(fake_model, see)
    say("Look at the detail again.")

    after = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(after[0], Summary)
    kept_repeat, seen_again = [
        item for item in after if isinstance(item, ToolUse) and item.tool == "see"
    ]
    assert kept_repeat == repeat
    assert seen_again.pictures[0].key == picture


@pytest.mark.parametrize(
    "state",
    [
        "planning",
        "planning before first full page",
        "making",
        "making with retained page",
        "delivered",
        "delivered with recovered page",
    ],
)
def test_a_summary_restores_photos_and_only_tips_no_longer_in_view(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
    state: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    product = job.product
    product.page_html_key = "read-page.html"
    product.save(update_fields=["page_html_key"])
    product.photos.create(position=1, file=_library_picture(job, 1))
    if state.startswith("delivered"):
        job.scenes.create(number=1, kind=Scene.Kind.TEXT)
        ad = ProducedItem.objects.create(job=job, kind=ProducedItem.Kind.FINISHED_AD, file="ad.mp4")
        messages.add(
            session,
            role=Message.Role.AGENT,
            carrying=[messages.AttachedFile(Attachment.Kind.VIDEO, ad.file)],
        )
    elif not state.startswith("planning"):
        job.scenes.create(number=1, line="Here is the product.")

    see_page = ("see_page", {"from_library_number": 1})
    first_page_after_summary = state == "planning before first full page"
    page_retained = state == "making with retained page"
    fake_model.INPUT_TOKENS = 300_000
    _work(
        fake_model,
        _see("library", number=1) if page_retained or first_page_after_summary else see_page,
        _READ,
        see_page if page_retained else _READ,
        _READ,
    )
    say("Use this photo.", ("owner.png", photo(52)))
    before = fake_model.turns_taken[-1].handoff.conversation
    first = next(item for item in before if isinstance(item, ToolUse))
    [sheet] = first.pictures
    [owner] = Attachment.objects.filter(message__session=session, kind=Attachment.Kind.PICTURE)
    anthropic_client.files.upload.return_value.id = "file_sheet"
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)

    recover_page = state == "delivered with recovered page"
    steps = [("read_earlier_call", {"call_id": first.call_id})] if recover_page else []
    _work(fake_model, *steps, see_page)
    say("Check the page again.")
    given_first = fake_model.turns_taken[-2 - len(steps)].handoff.conversation
    first_after = without_fact_notes(given_first)
    next_turn = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(first_after[0], Summary) and first_after[0].block == _BLOCK
    kept = [item for item in before if isinstance(item, ToolUse)][-2:]
    assert first_after[1:3] == kept
    assert isinstance(first_after[3], Said) and first_after[3].text == "Your ad is ready."
    [note] = [item for item in first_after if isinstance(item, StepFinished)]
    assert first_after[4] == note
    assert note.text.startswith(SYSTEM_NOTE)
    assert producer_summary.RECOVERY_WITH_PHOTOS in note.text
    assert [(picture.label, picture.key) for picture in note.pictures] == [
        (sheet.label, sheet.key),
        ("Owner photo 1 (chat picture 1)", owner.file),
    ]
    assert next_turn[: len(given_first)] == given_first

    expected = {
        "checking",
        "edit",
        "people",
        "product-shot",
        "setting-the-scene",
        "sound",
        "talking-scene",
    }
    if state.startswith("delivered"):
        expected = set()
    elif page_retained:
        expected = {"checking", "edit", "sound"}
    elif state == "planning":
        expected = {*producer_tips.PAGE, "sound"}
        assert note.text.endswith(f"\n\n{BEFORE_IDEAS}")
        sources = {
            picture.key: {"type": "file", "file_id": picture.key} for picture in note.pictures
        }
        sent, _ = anthropic_adapter._messages([note], sources)
        blocks = sent[-1]["content"]
        assert blocks[-2]["type"] == "image"
        assert blocks[-1]["text"] == BEFORE_IDEAS
    elif first_page_after_summary:
        expected = {"sound"}
        assert BEFORE_IDEAS not in note.text
    assert {page for page in playbooks.names() if playbooks.read(page) in note.text} == expected

    repeated = next(
        item
        for item in next_turn[len(first_after) :]
        if isinstance(item, ToolUse) and item.tool == "see_page"
    )
    assert not repeated.pictures
    assert sheet.label in repeated.result and SHOWN_EARLIER in repeated.result
    renewed = {page for page in playbooks.names() if playbooks.read(page) in repeated.result}
    assert renewed == (
        set() if page_retained or recover_page else set(producer_tips.PAGE) - expected
    )
    if first_page_after_summary:
        assert repeated.result.endswith(f"\n\n{BEFORE_IDEAS}")
    if recover_page:
        recovered = next(
            item
            for item in next_turn[len(first_after) :]
            if isinstance(item, ToolUse) and item.tool == "read_earlier_call"
        )
        assert all(playbooks.read(page) in recovered.result for page in producer_tips.PAGE)

    if state == "making":
        # The next cut leaves the first recovery note in the recent turns.
        advance(240)
        _check(session)
        fake_model.respond("produce", turn(says="I'll finish the scene."))
        say("Carry on with the scene.")
        after_next_summary = fake_model.turns_taken[-1].handoff.conversation
        older_note, new_note = [
            item
            for item in without_fact_notes(after_next_summary)
            if isinstance(item, StepFinished)
        ]
        assert older_note == note
        assert all(playbooks.read(page) not in new_note.text for page in playbooks.names())


@pytest.mark.django_db(transaction=False)
@pytest.mark.parametrize(
    ("kept_closing", "restored"),
    [("", BEFORE_IDEAS), (OLD_BEFORE_IDEAS, ""), (MAIN_BEFORE_IDEAS, ""), (BEFORE_IDEAS, "")],
    ids=["cut away", "old product fact", "former combined closing", "current closing"],
)
def test_summary_keeps_the_ideas_closing_if_already_in_view(
    kept_closing: str, restored: str
) -> None:
    session = Session.objects.create()
    page = ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="read_page",
        call_id="read-page",
        arguments={},
        finished_at=timezone.now(),
        tip_files=list(producer_tips.PAGE),
        result=f"Read the page.\n\n{kept_closing or BEFORE_IDEAS}",
    )
    kept = (
        [ToolUse(tool=page.tool, call_id=page.call_id, arguments={}, result=page.result)]
        if kept_closing
        else []
    )

    _, _, closing = producer_tips.for_summary(session, kept)

    assert closing == restored


@pytest.mark.parametrize("latest_kept", [False, True])
def test_a_summary_only_restores_the_latest_sheet_for_each_library_start(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
    latest_kept: bool,
) -> None:
    session = Session.objects.get(pk=session_id)
    job = Job.start(session)
    _library_picture(job, 1)
    see_first = _see("library", number=1)
    see_second = _see("library", number=2)

    def working(*calls: tuple[str, dict[str, Any]]) -> Turn:
        return replace(
            turn(calls=calls),
            reasoning_items=({"type": "thinking", "thinking": "Next step", "signature": "signed"},),
        )

    newer_sheets = meanwhile(lambda: _library_picture(job, 2), working(see_first, see_second))
    middle = working(_READ)
    between: tuple[Outcome, ...] = (middle, newer_sheets) if latest_kept else (newer_sheets, middle)
    fake_model.INPUT_TOKENS = 300_000
    fake_model.respond(
        "produce",
        working(see_first),
        *between,
        working(_READ),
        turn(says="I've seen the new library."),
    )
    say("Look over the product photos.")
    before = fake_model.turns_taken[-1].handoff.conversation
    older, latest, independent = [
        picture for item in before if isinstance(item, ToolUse) for picture in item.pictures
    ]
    assert older.label != latest.label and older.key != latest.key
    anthropic_client.files.upload.return_value.id = "file_sheet"
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)

    fake_model.respond("produce", turn(says="I'll use those photos."))
    say("Use the product photos in the ad.")
    after = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(after[0], Summary)
    [note] = [item for item in without_fact_notes(after) if isinstance(item, StepFinished)]
    assert note.pictures == ([] if latest_kept else [latest, independent])
    assert [picture for item in after for picture in item.pictures] == [latest, independent]


@pytest.mark.parametrize(
    ("planning", "making", "scene_advice", "to_show", "expected"),
    [
        (True, False, (), False, {*producer_tips.PAGE, "sound"}),
        (
            False,
            True,
            ("people",),
            False,
            {"checking", "people", "product-shot", "setting-the-scene", "sound"},
        ),
        (False, False, ("talking-scene",), False, {"talking-scene"}),
        (False, False, (), True, {"edit", "sound"}),
        (False, False, (), False, set()),
    ],
)
def test_summary_tip_pages_follow_the_current_step(
    planning: bool,
    making: bool,
    scene_advice: tuple[playbooks.Playbook, ...],
    to_show: bool,
    expected: set[str],
) -> None:
    step = producer_tips.TipStep(planning, making, frozenset(scene_advice), to_show, False)
    assert set(producer_tips.pages_after_summary(step)) == expected


def test_the_first_turn_after_a_summary_does_not_raise_a_warm_cache_miss(
    api: APIClient,
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("Please finish the ad.")
    last = _last_turn(session)
    ModelCall.objects.filter(pk=last.pk).update(
        cache_read_input_tokens=250_000, cache_write_input_tokens=0
    )
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)
    saved = session.producer_summaries.get()
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.side_effect = [
        answer(
            "Done",
            usage={"input_tokens": 100, "output_tokens": 10, "cache_creation_input_tokens": 10_000},
        ),
        answer("Done", usage={"input_tokens": 100, "output_tokens": 10}),
    ]

    def take(words: str) -> None:
        gateway.take_turn(
            session=session,
            purpose="produce",
            instructions="Make the ad.",
            conversation=[Summary(summary_id=saved.pk, block=_BLOCK), Said(by="user", text=words)],
            tools=[],
        )

    with gateway.use_model(None):
        take("A change after the summary.")
        assert not recorded(api, session_id, kind=notices.CLAUDE_CACHE_MISS.name)
        take("One more change.")
    assert len(recorded(api, session_id, kind=notices.CLAUDE_CACHE_MISS.name)) == 1


_REFUSED_THINKING = (
    "messages.1.content.0: Invalid signature in thinking block: the system prompt, "
    "tools list and earlier messages differ from when it was written."
)


@pytest.mark.parametrize("refusal", [_REFUSED_THINKING, "messages: too many images."])
def test_a_summary_refused_over_its_thinking_is_asked_again_without_it(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
    api: APIClient,
    refusal: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, _READ, _READ, _READ, _READ)
    say("I want the ad to be red.")
    advance(240)
    create = anthropic_client.beta.messages.create
    create.side_effect = [
        status_error(400, anthropic.BadRequestError, refusal),
        _summary_reply(_BLOCK),
    ]

    _check(session)

    sent = [
        [block["type"] for message in call.kwargs["messages"] for block in message["content"]]
        for call in create.call_args_list
    ]
    assert "thinking" in sent[0]
    attempt = session.producer_summaries.get()
    if refusal != _REFUSED_THINKING:
        # Any other refusal fails as before, with no second request.
        assert len(sent) == 1
        assert attempt.outcome == ProducerSummary.Outcome.FAILED
        assert recorded(api, session_id, kind=notices.CLAUDE_SUMMARY_FAILED.name)
        assert not recorded(api, session_id, kind=notices.REASONING_DROPPED.name)
        return
    assert len(sent) == 2 and "thinking" not in sent[1]
    assert sent[1] == [kind for kind in sent[0] if kind != "thinking"]
    assert attempt.outcome == ProducerSummary.Outcome.SAVED and attempt.block == _BLOCK
    [(_, detail)] = recorded(api, session_id, kind=notices.REASONING_DROPPED.name)
    assert "summary" in detail
    assert not recorded(api, session_id, kind=notices.CLAUDE_SUMMARY_FAILED.name)

    fake_model.respond("produce", turn(says="I'll make that change."))
    say("Add the price at the end.")
    compacted = fake_model.turns_taken[-1].handoff.conversation
    assert isinstance(compacted[0], Summary) and compacted[0].block == _BLOCK


def test_the_recovery_note_gives_the_ads_state_once(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
) -> None:
    session = Session.objects.get(pk=session_id)
    first, second = Job.start(session), Job.start(session)
    first.idea = "A tired runner finds the bottle still cold after the race."
    first.save(update_fields=["idea"])
    second.idea = "A gift opened at breakfast."
    second.save(update_fields=["idea"])
    first.scenes.create(number=1, shows="the runner lifts the bottle", purpose="the hook")
    second.scenes.create(number=1, shows="hands untie the ribbon", purpose="the reveal")

    def noted(note: str) -> tuple[str, dict[str, Any]]:
        return ("read_earlier_call", {"call_id": "not-a-real-call", "not_asked": note})

    # A breakdown of the owner's video, in the summarized part, that no ad was planned from yet.
    ToolCall.objects.create(
        session=session,
        agent="producer",
        tool="break_down_reference_ad",
        call_id="breakdown-1",
        arguments={"video": 1},
        answer="made",
        result="Shot 1: a hand opens the box.",
        started_at=timezone.now(),
        finished_at=timezone.now(),
    )
    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, noted("Old note A."), noted("Old note B."), noted("Kept note C."), _READ)
    say("Use this photo.", ("owner.png", photo(52)))
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)

    fake_model.respond("produce", turn(calls=[_READ]))
    fake_model.respond("produce", turn(says="I'll carry on."))
    say("Carry on.")
    after, next_turn = (each.handoff.conversation for each in fake_model.turns_taken[-2:])
    [note] = [item for item in without_fact_notes(after) if isinstance(item, StepFinished)]
    text = note.text
    ads = text[text.index(snapshot.ADS_AFTER_SUMMARY) :]
    assert "Ad 1\n" in ads and f"IDEA: {first.idea}" in ads
    assert "Ad 2\n" in ads and f"IDEA: {second.idea}" in ads
    assert "1 (purpose: the hook): the runner lifts the bottle." in ads
    assert "1 (purpose: the reveal): hands untie the ribbon." in ads
    assert "NOW:" not in text
    notes = ads[ads.index("Notes you left for later steps") :]
    assert notes.index("Old note A.") < notes.index("Old note B.")
    assert "Kept note C." not in text
    assert "Chat picture 1: owner photo 1" in ads
    assert f"{snapshot.BREAKDOWN} 1." in ads and "a hand opens the box" in ads

    assert next_turn[: len(after)] == after
    later = next_turn[len(after) :]
    assert not any(snapshot.ADS_AFTER_SUMMARY in getattr(item, "text", "") for item in later)
    assert sum(snapshot.ADS_AFTER_SUMMARY in getattr(i, "text", "") for i in next_turn) == 1


@pytest.mark.parametrize("earlier_note", ["kept", "summarized"])
def test_a_note_for_later_is_given_once_across_two_summaries(
    session_id: str,
    fake_model: FakeModel,
    say: Callable[..., None],
    advance: Callable[[int], None],
    anthropic_client: MagicMock,
    earlier_note: str,
) -> None:
    session = Session.objects.get(pk=session_id)
    Job.start(session)

    def noted(note: str) -> tuple[str, dict[str, Any]]:
        return ("read_earlier_call", {"call_id": "not-a-real-call", "not_asked": note})

    fake_model.INPUT_TOKENS = 300_000
    _work(fake_model, noted("Old note A."), _READ, _READ, _READ)
    say("Make the ad.")
    anthropic_client.beta.messages.create.return_value = _summary_reply(_BLOCK)
    advance(240)
    _check(session)
    if earlier_note == "kept":
        fake_model.respond("produce", turn(says="I'll finish the scene."))
    else:
        _work(fake_model, noted("Later note E."), _READ, _READ, _READ)
    say("Carry on.")
    advance(240)
    _check(session)
    assert session.producer_summaries.filter(outcome="saved").count() == 2

    fake_model.respond("produce", turn(says="Done."))
    say("Show me.")
    conversation = fake_model.turns_taken[-1].handoff.conversation
    notes = [item for item in without_fact_notes(conversation) if isinstance(item, StepFinished)]
    assert len(notes) == (2 if earlier_note == "kept" else 1)
    said = [item.text for item in notes] + [
        str(item.arguments.get("not_asked", ""))
        for item in conversation
        if isinstance(item, ToolUse)
    ]
    assert sum(text.count("Old note A.") for text in said) == 1
    if earlier_note == "summarized":
        assert sum(text.count("Later note E.") for text in said) == 1
