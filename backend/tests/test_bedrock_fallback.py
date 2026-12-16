"""A chat whose Claude call Bedrock was too busy for moves to the direct API, and stays there
until its work is done (issue #1756). The route itself is in test_anthropic_provider.py."""

from collections.abc import Callable

import pytest
from django.contrib.auth.models import User

from agents.loop import back_to_bedrock_when_done
from agents.models import ToolCall
from chat.models import Session
from gateway import gateway
from gateway.fake import FakeModel, turn
from gateway.types import Turn, TurnReply, TurnRequest
from jobs import notices
from jobs.models import Job, Product, Scene, SceneStep

pytestmark = [pytest.mark.django_db]


class Claude:
    """Answers each turn; Bedrock is too busy for the first."""

    name = "anthropic"

    def __init__(self) -> None:
        self.asked: list[TurnRequest] = []

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        self.asked.append(request)
        if len(self.asked) == 1:
            if request.on_bedrock_busy is not None:
                request.on_bedrock_busy("Overloaded")
        return TurnReply(Turn(says="On it.", calls=()), input_tokens=10, output_tokens=5)


def ask(session: Session, text: str) -> None:
    from gateway.types import Said

    gateway.take_turn(
        session=session,
        purpose="produce",
        instructions="Make the ad.",
        conversation=[Said(by="user", text=text)],
        tools=[],
    )


def test_once_bedrock_was_too_busy_the_chats_next_turns_go_direct() -> None:
    session = Session.objects.create(owner=User.objects.create(username="shop"))
    claude = Claude()

    with gateway.use_model(claude):
        ask(session, "Make my ad.")
        ask(session, "Carry on.")

    assert [request.direct for request in claude.asked] == [False, True]
    session.refresh_from_db()
    assert session.claude_on_direct
    kinds = [warning["kind"] for warning in notices.warnings_for(session)]
    assert kinds == [notices.CLAUDE_BEDROCK_BUSY.name]


@pytest.mark.parametrize("owner", ["staff", "none"])
def test_a_staff_chat_keeps_to_bedrock(owner: str) -> None:
    staff = User.objects.create(username="julian", is_staff=True) if owner == "staff" else None
    session = Session.objects.create(owner=staff, claude_on_direct=True)
    claude = Claude()

    with gateway.use_model(claude):
        ask(session, "Make my ad.")

    [asked] = claude.asked
    assert not asked.direct
    assert asked.on_bedrock_busy is None


def test_a_users_chat_may_go_direct() -> None:
    user = User.objects.create(username="shop")
    claude = Claude()

    with gateway.use_model(claude):
        ask(Session.objects.create(owner=user), "Make my ad.")

    assert claude.asked[0].on_bedrock_busy is not None


def running_step(session: Session) -> SceneStep:
    job = Job.objects.create(session=session, product=Product.objects.create(session=session))
    scene = Scene.objects.create(job=job, number=1)
    call = ToolCall.objects.create(
        session=session, agent="producer", tool="film_scene", call_id="c1", arguments={}
    )
    return SceneStep.objects.create(
        scene=scene, kind=SceneStep.Kind.CLIP, tool_call=call, status=SceneStep.Status.RUNNING
    )


@pytest.mark.parametrize("step_running", [True, False])
def test_a_direct_chat_goes_back_to_bedrock_only_once_its_work_is_done(
    step_running: bool,
) -> None:
    session = Session.objects.create(claude_on_direct=True)
    elsewhere = Session.objects.create(claude_on_direct=True)
    if step_running:
        running_step(session)

    back_to_bedrock_when_done(session)

    session.refresh_from_db()
    elsewhere.refresh_from_db()
    assert session.claude_on_direct is step_running
    assert elsewhere.claude_on_direct


@pytest.mark.django_db(transaction=True)
def test_a_direct_chat_tries_bedrock_again_once_the_producer_has_replied_with_nothing_running(
    fake_model: FakeModel, session_id: str, say: Callable[..., None]
) -> None:
    Session.objects.filter(pk=session_id).update(claude_on_direct=True)
    fake_model.respond("produce", turn(says="What would you like an ad for?"))

    say("Hi")

    assert not Session.objects.get(pk=session_id).claude_on_direct
