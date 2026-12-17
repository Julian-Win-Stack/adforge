"""A user's chat whose Claude call Bedrock was too busy for moves to the direct API, and stays
there until its work is done (issue #1756). The route itself is in test_anthropic_provider.py;
the switch back as the Producer works is checked in test_producer_order.py."""

import pytest
from django.contrib.auth.models import User
from pytest_django import Settings

from agents.loop import back_to_bedrock_when_done
from agents.models import ToolCall
from chat.models import Session
from gateway import gateway
from gateway.types import Said, Turn, TurnReply, TurnRequest
from jobs import notices
from jobs.models import Job, PageVideoWatch, Product, Scene, SceneStep

pytestmark = [pytest.mark.django_db]


@pytest.fixture(autouse=True)
def both_keys(settings: Settings) -> None:
    settings.CLAUDE_BEDROCK_API_KEY = "bedrock-key"
    settings.CLAUDE_API_KEY = "direct-key"
    settings.CLAUDE_FALLBACK_TO_DIRECT = True


class Claude:
    """Answers each turn; Bedrock is too busy for the first, which the direct API answers."""

    name = "anthropic"

    def __init__(self) -> None:
        self.asked: list[TurnRequest] = []

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        self.asked.append(request)
        if len(self.asked) == 1 and request.on_bedrock_busy is not None:
            request.on_bedrock_busy("Overloaded")
        return TurnReply(Turn(says="On it.", calls=()), input_tokens=10, output_tokens=5)


def ask(session: Session, text: str) -> None:
    gateway.take_turn(
        session=session,
        purpose="produce",
        instructions="Make the ad.",
        conversation=[Said(by="user", text=text)],
        tools=[],
    )


def a_users_chat(**fields: object) -> Session:
    user = User.objects.create(username=f"shop{User.objects.count()}")
    return Session.objects.create(owner=user, **fields)


def test_once_bedrock_was_too_busy_the_chats_next_turns_go_direct() -> None:
    session = a_users_chat()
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


def test_with_the_fallback_off_a_users_chat_keeps_to_bedrock(settings: Settings) -> None:
    settings.CLAUDE_FALLBACK_TO_DIRECT = False
    claude = Claude()

    with gateway.use_model(claude):
        ask(a_users_chat(claude_on_direct=True), "Make my ad.")

    [asked] = claude.asked
    assert not asked.direct
    assert asked.on_bedrock_busy is None


def test_a_summary_bedrock_was_too_busy_for_does_not_move_the_chat() -> None:
    session = a_users_chat()
    told = gateway._may_go_direct(session, moves_chat=False)
    assert told is not None

    told("Overloaded")

    session.refresh_from_db()
    assert not session.claude_on_direct
    kinds = [warning["kind"] for warning in notices.warnings_for(session)]
    assert kinds == [notices.CLAUDE_BEDROCK_BUSY.name]


def test_once_bedrock_failed_for_a_users_turn_the_chat_goes_direct() -> None:
    session = a_users_chat()
    claude = Claude()

    with gateway.use_model(claude):
        ask(session, "Make my ad.")

    [asked] = claude.asked
    assert asked.on_bedrock_failed is not None
    asked.on_bedrock_failed("Access to Anthropic models is not allowed for this account.")
    session.refresh_from_db()
    assert session.claude_on_direct
    [failed] = [
        warning
        for warning in notices.warnings_for(session)
        if warning["kind"] == notices.CLAUDE_BEDROCK_FAILED.name
    ]
    assert "Access to Anthropic models is not allowed" in failed["text"]
    assert notices.CLAUDE_BEDROCK_FAILED.failure and not notices.CLAUDE_BEDROCK_BUSY.failure


@pytest.mark.parametrize("owner", ["staff", "none"])
def test_a_staff_chat_is_never_sent_direct_when_bedrock_fails(owner: str) -> None:
    staff = User.objects.create(username="julian", is_staff=True) if owner == "staff" else None
    claude = Claude()

    with gateway.use_model(claude):
        ask(Session.objects.create(owner=staff), "Make my ad.")

    [asked] = claude.asked
    assert asked.on_bedrock_failed is None


def test_with_the_fallback_off_a_failed_bedrock_is_not_sent_direct(settings: Settings) -> None:
    settings.CLAUDE_FALLBACK_TO_DIRECT = False

    assert gateway._may_go_direct(a_users_chat(), failed=True) is None


def test_a_summary_bedrock_failed_for_does_not_move_the_chat() -> None:
    session = a_users_chat()
    told = gateway._may_go_direct(session, moves_chat=False, failed=True)
    assert told is not None

    told("Access to Anthropic models is not allowed for this account.")

    session.refresh_from_db()
    assert not session.claude_on_direct
    kinds = [warning["kind"] for warning in notices.warnings_for(session)]
    assert kinds == [notices.CLAUDE_BEDROCK_FAILED.name]


def running_step(session: Session) -> None:
    job = Job.objects.create(session=session, product=Product.objects.create(session=session))
    scene = Scene.objects.create(job=job, number=1)
    call = ToolCall.objects.create(
        session=session, agent="producer", tool="film_scene", call_id="c1", arguments={}
    )
    SceneStep.objects.create(
        scene=scene, kind=SceneStep.Kind.CLIP, tool_call=call, status=SceneStep.Status.RUNNING
    )


def page_video_watched(session: Session) -> None:
    product = Product.objects.create(session=session, page_html_key="page.html")
    job = Job.objects.create(session=session, product=product)
    PageVideoWatch.objects.create(
        product=product,
        job=job,
        page_url="https://shop.example/p",
        page_key="page.html",
        status=PageVideoWatch.Status.RUNNING,
    )


@pytest.mark.parametrize("working", ["nothing", "a scene step", "a page video watch"])
def test_a_direct_chat_goes_back_to_bedrock_only_once_its_work_is_done(working: str) -> None:
    session = Session.objects.create(claude_on_direct=True)
    elsewhere = Session.objects.create(claude_on_direct=True)
    if working == "a scene step":
        running_step(session)
    elif working == "a page video watch":
        page_video_watched(session)

    back_to_bedrock_when_done(session)

    session.refresh_from_db()
    elsewhere.refresh_from_db()
    assert session.claude_on_direct is (working != "nothing")
    assert elsewhere.claude_on_direct


@pytest.mark.parametrize("owner", ["staff", "none"])
def test_a_staff_chat_waits_out_an_overload_and_the_wait_is_recorded(owner: str) -> None:
    staff = User.objects.create(username="julian", is_staff=True) if owner == "staff" else None
    session = Session.objects.create(owner=staff)
    claude = Claude()

    with gateway.use_model(claude):
        ask(session, "Make my ad.")

    [asked] = claude.asked
    assert asked.on_overload_wait is not None
    asked.on_overload_wait(95.0, True)
    asked.on_overload_wait(480.0, False)
    [answered, gave_up] = notices.warnings_for(session)
    assert answered["kind"] == gave_up["kind"] == notices.CLAUDE_BEDROCK_WAITED.name
    assert "95 s" in answered["text"] and "answered" in answered["text"]
    assert "480 s" in gave_up["text"] and "still overloaded" in gave_up["text"]


@pytest.mark.parametrize("fallback", [True, False])
def test_a_users_chat_never_waits_out_an_overload(settings: Settings, fallback: bool) -> None:
    settings.CLAUDE_FALLBACK_TO_DIRECT = fallback
    claude = Claude()

    with gateway.use_model(claude):
        ask(a_users_chat(), "Make my ad.")

    [asked] = claude.asked
    assert asked.on_overload_wait is None


class GlobalDoor:
    """Today's Bedrock door is too busy for the first turn, which the global door answers."""

    name = "anthropic"

    def __init__(self) -> None:
        self.asked: list[TurnRequest] = []

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        self.asked.append(request)
        if len(self.asked) == 1 and request.on_bedrock_door is not None:
            request.on_bedrock_door("global", "Overloaded")
        return TurnReply(Turn(says="On it.", calls=()), input_tokens=10, output_tokens=5)


@pytest.mark.parametrize("owner", ["user", "staff", "none"])
def test_once_the_global_door_answered_the_chats_next_turns_start_there(owner: str) -> None:
    if owner == "user":
        session = a_users_chat()
    else:
        staff = User.objects.create(username="julian", is_staff=True) if owner == "staff" else None
        session = Session.objects.create(owner=staff)
    claude = GlobalDoor()

    with gateway.use_model(claude):
        ask(session, "Make my ad.")
        ask(session, "Carry on.")

    assert [request.bedrock_door for request in claude.asked] == ["", "global"]
    session.refresh_from_db()
    assert session.claude_bedrock_door == "global"
    kinds = [warning["kind"] for warning in notices.warnings_for(session)]
    assert kinds == [notices.CLAUDE_BEDROCK_OTHER_DOOR.name]


def test_a_summary_on_the_global_door_does_not_move_the_chat() -> None:
    session = a_users_chat()
    told = gateway._may_change_door(session, moves_chat=False)

    told("global", "Overloaded")

    session.refresh_from_db()
    assert session.claude_bedrock_door == ""
    kinds = [warning["kind"] for warning in notices.warnings_for(session)]
    assert kinds == [notices.CLAUDE_BEDROCK_OTHER_DOOR.name]


@pytest.mark.parametrize("working", ["nothing", "a scene step"])
def test_a_chat_on_the_global_door_goes_back_only_once_its_work_is_done(working: str) -> None:
    session = Session.objects.create(claude_bedrock_door="global")
    if working == "a scene step":
        running_step(session)

    back_to_bedrock_when_done(session)

    session.refresh_from_db()
    assert session.claude_bedrock_door == ("global" if working != "nothing" else "")
