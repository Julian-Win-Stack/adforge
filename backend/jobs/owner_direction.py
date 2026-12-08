"""Keep the owner's checked words and facts separate from presentation defaults."""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from agents.owner_quotes import QuoteNotFound, check_session_quotes
from chat.models import Message

from . import notices
from .models import Scene, SceneAgentRun
from .notices import post_notice

_OWNER_FACTS_SOURCE = (
    "The shop owner's stated facts are authoritative, including their corrections, "
    "even when the product page, its videos or the old plan say something different. "
    "Read all their messages, respect later corrections, and never replace their fact "
    "with the page's conflicting value. Producer messages are not a source of facts."
)

OWNER_FACTS_RULE = (
    _OWNER_FACTS_SOURCE
    + " Only a claim the owner never stated and no other source supports is made up."
)

OWNER_WORDS_RULE = (
    "The owner's clear request wins over presentation defaults. Keep their checked exact words, "
    "especially a line or script they gave verbatim. Only an unsupported fact or video-model "
    "maximum may require changing it. Tell the owner the old line, the new line and why it "
    "changed. An exact owner line is never lengthened or refused for being short. Film it at "
    "the video model's minimum clip length. " + _OWNER_FACTS_SOURCE
)

OWNER_CHANGE_QUESTION = (
    "If the owner's change needs a choice you cannot make from their request, ask one short "
    "question with 2 or 3 concrete options. Wait for the answer before starting that change."
)

WHOLE_AD_NOTE = (
    'A line of the owner\'s that starts "Whole ad:" or "Ad N, whole ad:" is about all of '
    "that ad, not one scene. Check every part it touches (the music, the pace, the words on "
    "screen, the story and each scene) before you choose what to change."
)

_SAVED_SPEECH: ContextVar[tuple[UUID, frozenset[tuple[int, str]]] | None] = ContextVar(
    "saved_speech", default=None
)


@contextmanager
def replaying_saved_speech(session_id: UUID, lines: Iterable[tuple[int, str]]) -> Iterator[None]:
    """Keep the exact scene lines from a finished ad during its local eval replay."""
    token = _SAVED_SPEECH.set((session_id, frozenset(lines)))
    try:
        yield
    finally:
        _SAVED_SPEECH.reset(token)


def is_saved_speech(session_id: UUID | None, scene: int, line: str) -> bool:
    saved = _SAVED_SPEECH.get()
    return saved is not None and session_id == saved[0] and (scene, line) in saved[1]


def words_to_keep(scene: Scene, *, through: int | None = None) -> list[str]:
    """Checked scene notes and any exact line the owner supplied, each kept verbatim."""
    words: list[str] = list(scene.owner_words)
    run = (
        SceneAgentRun.objects.filter(agent_fix__step__scene=scene)
        .order_by("-created_at", "-pk")
        .first()
    )
    if run is not None:
        words.extend(quote["text"] for quote in run.quotes)
    if is_owner_line(scene, scene.line, through=through):
        words.append(scene.line)
    return list(dict.fromkeys(words))


def remember_line(scene: Scene, *, replace: bool = False, through: int | None = None) -> None:
    """Keep a checked exact line across rewrites; a new owner script replaces the old one."""
    if scene.owner_words and not replace:
        return
    scene.owner_words = [scene.line] if is_owner_line(scene, scene.line, through=through) else []


def tell_line_change(
    scene: Scene, before: str, after: str | None, reason: str, words: list[str]
) -> None:
    """Tell the owner when a real limit required changing their checked words."""
    if not words or (after is not None and " ".join(before.split()) == " ".join(after.split())):
        return
    if not scene.owner_words and not any(
        text.casefold() in before.casefold() or before.casefold() in text.casefold()
        for text in words
        if text.strip()
    ):
        return
    change = f'I left out "{before}"' if after is None else f'I changed "{before}" to "{after}"'
    post_notice(
        scene.job,
        notices.OWNER_LINE_CHANGED,
        f"Scene {scene.number}: {change} because {reason}",
        Message.Level.INFO,
        scene=scene.number,
    )


def owner_changed_scene(scene: Scene) -> bool:
    """Whether the scene’s checked line or latest run is an owner change."""
    if scene.owner_words:
        return True
    run = (
        SceneAgentRun.objects.filter(agent_fix__step__scene=scene)
        .order_by("-created_at", "-pk")
        .first()
    )
    return run is not None and any(quote.get("owner_asked") for quote in run.quotes)


def is_owner_line(scene: Scene, line: str, *, through: int | None = None) -> bool:
    """Whether this exact line can be checked against an owner message."""
    session = scene.job.session
    if session is None:
        return False
    try:
        check_session_quotes(session, [line], through=through)
    except QuoteNotFound:
        return False
    return True


def keeps_exact_line(scene: Scene, line: str | None = None) -> bool:
    """Keep archived speech during replay and the owner's checked exact script."""
    said = scene.line if line is None else line
    return is_saved_speech(scene.job.session_id, scene.number, said) or is_owner_line(scene, said)
