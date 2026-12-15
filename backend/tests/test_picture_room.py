"""Old pictures leave the Producer's conversation when its request would carry too many
picture bytes inside it (Bedrock, spec #1745)."""

from collections.abc import Sequence

import pytest
from pytest_django import Settings

from agents import picture_room
from agents.models import PictureLeft
from agents.producer_summary import with_summaries
from chat.models import Message, Session
from gateway import anthropic_adapter, gateway
from gateway.models import ModelCall
from gateway.types import Happened, LoadedImage, Said, Shown, StepFinished, ToolUse
from jobs import notices

_MB = 1_000_000


def _see(pk: int, *keys: str, reasoning: bool = False) -> ToolUse:
    return ToolUse(
        call_id=f"call_{pk}",
        tool="see",
        arguments={"what": "scene", "scene": pk},
        result=f"Scene {pk}.",
        pictures=[Shown(label=f"Picture {key}", key=key) for key in keys],
        reasoning=[{"type": "thinking", "thinking": "Look.", "signature": "s"}]
        if reasoning
        else [],
        source_id=f"tool:{pk}",
    )


def _keys(history: Sequence[Happened]) -> list[str]:
    return [picture.key for item in history for picture in item.pictures]


def _choose(
    history: Sequence[Happened], *, groups: dict[str, int] | None = None
) -> list[str] | None:
    leaving = picture_room.choose(
        history,
        weigh=lambda _: 4 * _MB,
        most=24 * _MB,
        down_to=12 * _MB,
        current_down_to=18 * _MB,
        group=lambda _, picture: (groups or {}).get(picture.key, picture_room.OTHER),
    )
    return leaving.keys if leaving is not None else None


def test_nothing_leaves_while_the_request_fits() -> None:
    assert _choose([_see(1, *"abcdef")]) is None


def test_the_oldest_leave_down_to_the_lower_size() -> None:
    history = [_see(1, "a", "b"), _see(2, "c", "d"), _see(3, "e", "f", "g")]
    # 7 pictures of 4 MB = 28 MB: the oldest four leave, 12 MB is left.
    assert _choose(history) == ["a", "b", "c", "d"]


def test_a_picture_that_stays_is_skipped_and_a_repeat_weighs_once() -> None:
    history = [_see(1, "shop", "b"), _see(2, "c", "d", "b"), _see(3, "e", "f", "g")]
    assert _choose(history, groups={"shop": picture_room.STAYS}) == ["b", "c", "d", "e"]


def test_pictures_leave_by_group_and_a_current_drawing_only_down_to_its_line() -> None:
    history = [_see(1, "draw1", "old1", "frame"), _see(2, "draw2", "other", "draw3")]
    groups = {
        "draw1": picture_room.CURRENT,
        "draw2": picture_room.CURRENT,
        "draw3": picture_room.CURRENT,
        "old1": picture_room.REPLACED,
        "frame": picture_room.JUDGED_ONCE,
    }
    # 6 pictures of 4 MB: 24 MB fits.
    assert _choose(history, groups=groups) is None
    history.append(_see(3, "draw4"))
    groups["draw4"] = picture_room.STAYS
    # 28 MB: the frame, then the replaced drawing, then the other picture leave. 16 MB is
    # left, under the 18 MB line, so every current drawing stays.
    assert _choose(history, groups=groups) == ["frame", "old1", "other"]
    history.append(_see(4, "draw5", "draw6"))
    groups |= {"draw5": picture_room.STAYS, "draw6": picture_room.STAYS}
    # 36 MB: the three leave (24 MB), then current drawings oldest first down to 18 MB.
    assert _choose(history, groups=groups) == ["frame", "old1", "other", "draw1", "draw2"]


def test_a_scenes_newest_drawing_is_current_and_its_older_ones_replaced(
    settings: Settings,
) -> None:
    settings.PRODUCER_PICTURES_MOST_MB = 8
    settings.PRODUCER_PICTURES_LEFT_MB = 4
    settings.PRODUCER_PICTURES_CURRENT_MB = 6

    def step(pk: int, label: str) -> StepFinished:
        return StepFinished(
            text="[System note] Drawn.",
            pictures=[Shown(label=label, key=f"k{pk}")],
            scene_step_id=pk,
            source_id=f"step:{pk}",
        )

    history: list[Happened] = [
        step(1, "Starting picture 1"),
        step(2, "Starting picture 2"),
        step(3, "Try 1, new clip, Frames at 0 s, 1 s, left to right"),
        step(4, "Starting picture 3"),
    ]
    chosen = picture_room.choose_step(
        history,
        history,
        seen={"k1", "k2", "k3", "k4"},
        owner_photos=set(),
        weigh=lambda _: 3 * _MB,
        scene_of=lambda item: {1: "a", 2: "a", 3: "a", 4: "b"}.get(
            getattr(item, "scene_step_id", 0) or 0
        ),
    )
    assert chosen is not None
    # The clip frames, then scene a's replaced first drawing; its newest stays at 6 MB.
    assert chosen[0].keys == ["k3", "k1"]


@pytest.fixture
def session(db: None) -> Session:
    return Session.objects.create()


@pytest.fixture
def inline(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    settings.PRODUCER_PICTURES_MOST_MB = 24
    settings.PRODUCER_PICTURES_LEFT_MB = 12
    monkeypatch.setattr(picture_room, "sends_pictures_inline", lambda: True)
    monkeypatch.setattr(gateway, "inline_size", lambda _: 4 * _MB)


def _turn(session: Session, history: list[Happened]) -> tuple[bool, list[Happened]]:
    """What before_turn does: make room, then render the request, which Claude answers."""
    made = picture_room.make_room(session, history, with_summaries(session, history))
    sent = with_summaries(session, history)
    _answered(session, sent)
    return made, sent


def _answered(session: Session, sent: Sequence[Happened]) -> None:
    ModelCall.objects.create(
        session=session,
        purpose="produce",
        handoff={},
        images=[
            {"label": picture.label, "key": picture.key}
            for item in sent
            for picture in item.pictures
        ],
        attempt=1,
        duration_ms=1,
        outcome=ModelCall.Outcome.SUCCEEDED,
    )


@pytest.mark.usefixtures("inline")
def test_old_pictures_leave_once_and_each_place_says_so(session: Session) -> None:
    history: list[Happened] = [
        _see(1, "a", "b", reasoning=True),
        _see(2, "c", "d"),
        Said(by="agent", text="Here.", source_id="message:1"),
        _see(3, "e", "f", "g", reasoning=True),
    ]
    _answered(session, history[:3])
    made, sent = _turn(session, history)
    assert made
    assert _keys(sent) == ["e", "f", "g"]
    first = sent[0]
    assert isinstance(first, ToolUse)
    assert first.result == (
        "Scene 1.\nPicture a and Picture b have left the conversation to save room: each "
        "request to the AI model has a size limit, so older pictures leave. "
        'Call see again with {"what": "scene", "scene": 1} to show the pictures again.'
    )
    assert recorded_kinds(session) == [notices.PICTURES_LEFT_FOR_ROOM.name]
    # Claude refuses thinking written before the conversation's start changed.
    assert Session.objects.get(pk=session.pk).producer_thinking_left_through == 3

    # The next turn adds 12 MB: not over 24 MB, nothing more leaves and the start is the same.
    history.append(_see(4, "h", "i", "j"))
    made, later = _turn(session, history)
    assert not made
    assert later[: len(sent)] == [*sent[:-1], history[3]]
    assert _keys(later) == list("efghij")
    assert len(recorded_kinds(session)) == 1


@pytest.mark.usefixtures("inline")
def test_shop_photos_and_the_answers_about_to_be_read_stay(session: Session) -> None:
    owner = Message.objects.create(session=session, seq=1, role=Message.Role.USER, text="Mine.")
    owner.attachments.create(position=1, kind="picture", file="owner.jpg")
    history: list[Happened] = [
        Said(
            by="user",
            text="Mine.",
            pictures=[Shown(label="Owner photo 1", key="owner.jpg")],
            source_id=f"message:{owner.pk}",
        ),
        _see(1, "a"),
        Said(by="agent", text="Next.", source_id="message:900"),
        _see(2, *"bcdefg"),
    ]
    _answered(session, history[:3])
    made, sent = _turn(session, history)
    assert made
    # The newest reply's 6 pictures (24 MB) alone pass 12 MB, and still stay.
    assert _keys(sent) == ["owner.jpg", *"bcdefg"]


@pytest.mark.usefixtures("inline")
def test_a_picture_shown_again_after_it_left_is_shown_and_weighed(session: Session) -> None:
    history: list[Happened] = [_see(1, *"abcd"), _see(2, *"efg")]
    _answered(session, history)
    history.append(_see(4, "h"))
    assert _turn(session, history)[0]
    history.append(_see(3, "a"))
    made, sent = _turn(session, history)
    assert not made
    assert _keys(sent) == ["f", "g", "h", "a"]
    assert sent[-1] == history[-1]


@pytest.mark.usefixtures("inline")
def test_a_later_repeat_of_a_picture_that_left_leaves_too(session: Session) -> None:
    history: list[Happened] = [_see(1, *"abcd"), _see(2, "a", "e"), _see(3, *"fg")]
    _answered(session, history)
    assert _turn(session, history)[0]
    sent = with_summaries(session, history)
    assert "a" not in _keys(sent)
    second = sent[1]
    assert isinstance(second, ToolUse) and "Picture a has left" in second.result


def test_nothing_leaves_where_pictures_go_by_file(
    session: Session, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    settings.CLAUDE_BEDROCK_API_KEY = ""
    monkeypatch.setattr(gateway, "inline_size", lambda _: 100 * _MB)
    history: list[Happened] = [_see(1, *"abc"), _see(2, *"de")]
    assert not picture_room.make_room(session, history, history)
    assert not PictureLeft.objects.exists()


@pytest.mark.usefixtures("inline")
def test_a_step_picture_says_to_read_its_step_again(session: Session) -> None:
    step = StepFinished(
        text="[System note] Scene 1 drawn.",
        pictures=[Shown(label=f"Drawing {key}", key=key) for key in "abcdefg"],
        scene_step_id=41,
        source_id="step:41",
    )
    history: list[Happened] = [step, Said(by="agent", text="Ok.", source_id="message:2")]
    _answered(session, history)
    assert _turn(session, history)[0]
    sent = with_summaries(session, history)[0]
    assert isinstance(sent, StepFinished)
    assert sent.text.endswith(
        'Call read_earlier_call with call_id "scene_step_41" to see the '
        "pictures from this step again."
    )


def test_a_picture_weighs_what_it_takes_inside_the_request() -> None:
    import base64
    import io

    import PIL.Image

    picture = io.BytesIO()
    PIL.Image.new("RGB", (64, 32), (200, 10, 10)).save(picture, format="PNG")
    loaded = LoadedImage(
        label="Picture", key="p.png", media_type="image/png", data=picture.getvalue()
    )
    sent = anthropic_adapter._inline_pictures([loaded], None)["p.png"]["data"]
    assert anthropic_adapter.inline_size(loaded) == len(sent)
    assert base64.b64decode(sent)[:2] == b"\xff\xd8"


def recorded_kinds(session: Session) -> list[str]:
    return [
        warning["kind"]
        for warning in notices.warnings_for(session)
        if warning["kind"] == notices.PICTURES_LEFT_FOR_ROOM.name
    ]
