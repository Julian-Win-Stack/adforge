"""After Claude refuses a chat's replayed thinking once (a deploy changed the Producer's
instructions or tools), the chat leaves out the thinking written before that point and
keeps sending the thinking written after it."""

from collections.abc import Callable, Iterator
from copy import deepcopy
from typing import Any
from unittest.mock import MagicMock

import anthropic
import pytest
from rest_framework.test import APIClient

from agents import loop, producer_summary
from agents.models import ProducerSummary
from agents.producer import PRODUCER
from chat import session_copy
from chat.models import Session
from gateway.models import ModelCall
from jobs import notices

from .conftest import recorded
from .test_anthropic_provider import answer, status_error
from .test_producer_summary import _BLOCK, _REFUSED_THINKING, _summary_reply

pytestmark = pytest.mark.django_db(transaction=True)


def thinking(name: str) -> dict[str, Any]:
    return {"type": "thinking", "thinking": name, "signature": f"signed-{name}"}


def calls(name: str) -> Any:
    """A reply that thinks `name` and asks for one tool."""
    return answer(
        "",
        thinking(name),
        {
            "type": "tool_use",
            "id": f"use_{name}",
            "name": "read_earlier_call",
            "input": {"call_id": "not-a-real-call"},
        },
        stop_reason="tool_use",
    )


def refused() -> anthropic.APIStatusError:
    return status_error(400, anthropic.BadRequestError, _REFUSED_THINKING)


@pytest.fixture
def sent(anthropic_client: MagicMock) -> Iterator[list[list[dict[str, Any]]]]:
    """The messages of every Producer request, as sent."""
    requests: list[list[dict[str, Any]]] = []

    # Keep the fake's refusal of a request that does not end with a user message.
    refuse_prefill = anthropic_client.messages.stream.side_effect

    def record(**kwargs: Any) -> Any:
        requests.append(deepcopy(kwargs["messages"]))
        return refuse_prefill(**kwargs)

    anthropic_client.messages.stream.side_effect = record
    yield requests


@pytest.fixture
def replies(anthropic_client: MagicMock) -> Callable[..., None]:
    stream = anthropic_client.messages.stream.return_value.__enter__.return_value

    def script(*each: Any) -> None:
        stream.get_final_message.side_effect = list(each)

    return script


def thoughts(messages: list[dict[str, Any]]) -> list[str]:
    return [
        block["thinking"]
        for message in messages
        for block in message["content"]
        if block["type"] == "thinking"
    ]


def plain(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`messages` without cache marks, which move to the end on every request."""
    return [
        {
            **message,
            "content": [
                {key: value for key, value in block.items() if key != "cache_control"}
                for block in message["content"]
            ],
        }
        for message in messages
    ]


def grows_at_the_end(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> bool:
    before, after = plain(before), plain(after)
    if not before:
        return True
    # The last message of `before` may have more blocks added at its end in `after`.
    *whole, last = before
    head = after[: len(whole)]
    following = after[len(whole)] if len(after) > len(whole) else None
    return (
        head == whole
        and following is not None
        and following["role"] == last["role"]
        and following["content"][: len(last["content"])] == last["content"]
    )


def test_a_refused_thinking_block_is_left_out_from_then_on(
    api: APIClient,
    session_id: str,
    say: Callable[..., None],
    sent: list[list[dict[str, Any]]],
    replies: Callable[..., None],
) -> None:
    replies(calls("before"), answer("Read it."))
    say("Look at the page.")
    assert thoughts(sent[-1]) == ["before"]
    before_deploy = len(sent)

    # A deploy changed the tools: Claude refuses the thinking it wrote before.
    replies(refused(), calls("after"), answer("Done."))
    say("Make it red.")

    refused_request, retried, next_turn = sent[before_deploy:]
    assert thoughts(refused_request) == ["before"]
    assert thoughts(retried) == []
    # The next turn is one request: no thinking from before the mark, the retried reply's kept.
    assert thoughts(next_turn) == ["after"]
    assert len(recorded(api, session_id, kind=notices.REASONING_DROPPED.name)) == 1

    # Three more turns: each sends every thinking block after the mark, and only adds at the end.
    mark = len(sent)
    replies(calls("one"), calls("two"), calls("three"), answer("All done."))
    say("Add the price.")
    later = sent[mark:]
    assert [thoughts(each) for each in later] == [
        ["after"],
        ["after", "one"],
        ["after", "one", "two"],
        ["after", "one", "two", "three"],
    ]
    for previous, current in zip([next_turn, *later], later, strict=False):
        assert grows_at_the_end(previous, current)
    assert len(recorded(api, session_id, kind=notices.REASONING_DROPPED.name)) == 1

    # A second deploy moves the mark forward; the turn after it is again one request.
    second = len(sent)
    replies(refused(), calls("newest"), answer("Ready."))
    say("Shorter, please.")
    refused_again, retried_again, after_second = sent[second:]
    assert thoughts(refused_again) == ["after", "one", "two", "three"]
    assert thoughts(retried_again) == []
    assert thoughts(after_second) == ["newest"]
    assert len(recorded(api, session_id, kind=notices.REASONING_DROPPED.name)) == 2


def test_a_chat_with_no_refusal_sends_every_thinking_block(
    session_id: str,
    say: Callable[..., None],
    sent: list[list[dict[str, Any]]],
    replies: Callable[..., None],
) -> None:
    replies(calls("first"), answer("Read it."))
    say("Look at the page.")
    replies(calls("second"), answer("Done."))
    say("Make it red.")

    assert thoughts(sent[-1]) == ["first", "second"]
    assert Session.objects.get(pk=session_id).producer_thinking_left_through == 0


def test_a_summary_leaves_out_the_thinking_before_the_mark(
    session_id: str,
    say: Callable[..., None],
    sent: list[list[dict[str, Any]]],
    replies: Callable[..., None],
    anthropic_client: MagicMock,
) -> None:
    replies(calls("before"), answer("Read it."))
    say("Look at the page.")
    replies(refused(), calls("after"), answer("Done."))
    say("Make it red.")
    create = anthropic_client.beta.messages.create
    create.side_effect = [_summary_reply(_BLOCK)]
    session = Session.objects.get(pk=session_id)
    last = session.model_calls.filter(purpose="produce", outcome=ModelCall.Outcome.SUCCEEDED).last()
    assert last is not None

    attempt = ProducerSummary.objects.create(
        session=session,
        after_turn=last,
        reason=ProducerSummary.Reason.AFTER_DELIVERY,
        input_tokens_before=0,
    )
    history, _, _, _ = loop._conversation(PRODUCER, session)

    assert producer_summary.make_summary(attempt, history, 1, lambda _: True)

    [summary_request] = create.call_args_list
    assert thoughts(summary_request.kwargs["messages"]) == ["after"]


def test_a_copied_chat_keeps_leaving_out_the_refused_thinking(
    api: APIClient,
    session_id: str,
    say: Callable[..., None],
    sent: list[list[dict[str, Any]]],
    replies: Callable[..., None],
) -> None:
    replies(calls("before"), answer("Read it."))
    say("Look at the page.")
    replies(refused(), calls("after"), answer("Done."))
    say("Make it red.")

    copy = session_copy.copy(Session.objects.get(pk=session_id))
    mark = len(sent)
    replies(answer("Copied."))
    posted = api.post(f"/api/sessions/{copy.pk}/messages/", {"text": "Go on."}, format="json")
    assert posted.status_code == 201, posted.json()

    assert [thoughts(each) for each in sent[mark:]] == [["after"]]
    # Only the original's notice, copied with the chat.
    assert len(recorded(api, str(copy.pk), kind=notices.REASONING_DROPPED.name)) == 1
