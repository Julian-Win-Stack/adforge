"""Dropping an ad on the shop owner's word, and bringing it back (spec #1192). A dropped ad
keeps everything made for it and its number; `Job.objects` (so `session.jobs`) leaves it out
of every list of the chat's ads, and every tool refuses it until it is brought back."""

from datetime import datetime

from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from pydantic import Field, StrictInt

from chat import messages
from chat.models import Message, Session
from jobs.models import Job, SceneStep

from . import owner_quotes
from .loop import Refused, Tool, mark_given
from .models import ToolCall


def cancellable() -> Q:
    """The steps a drop (or a worker restart after one) cancels, as Pause does: a fix's step
    queued again to carry it on has its paid clip in the ad already, so it is kept."""
    from .one_agent_scenes import MAKING_STEPS

    return Q(agent_fix__isnull=True) | Q(kind__in=MAKING_STEPS)


DROPPED_BEFORE_TAKEN = "The shop owner dropped the ad before a worker took it."
DROPPED_AT_RESTART = "The worker restarted after the shop owner dropped the ad."


def refusal(job: Job) -> str:
    """What every tool answers for a dropped ad."""
    return (
        f'ad {job.number} was dropped at the shop owner\'s word ("{job.dropped_words}"). Nothing '
        "is made for it. If they ask for it again, call bring_back_ad with their words."
    )


def dropped(session: Session) -> QuerySet[Job]:
    return Job.with_dropped.filter(session=session, dropped_at__isnull=False).order_by("number")


# How the line naming the dropped ads begins.
DROPPED_AT = "Dropped at the shop owner's word:"


def dropped_line(session: Session) -> str:
    """The line naming the dropped ads, or nothing."""
    ads = ", ".join(f"ad {number}" for number in dropped(session).values_list("number", flat=True))
    if not ads:
        return ""
    return (
        f"{DROPPED_AT} {ads}. Every tool refuses them; call bring_back_ad "
        "if the owner asks for one again."
    )


# Said once when no ad is dropped any more.
NONE_DROPPED = "No ad is dropped now."


def header(session: Session) -> str:
    """The dropped ad numbers for the messages poll, ascending, comma separated."""
    return ",".join(str(number) for number in dropped(session).values_list("number", flat=True))


def _owners_words(call: ToolCall, words: str, *, said_after: datetime, what: str) -> Message:
    """The message the owner typed, that the Producer was given, holding `words`, sent after
    `said_after`. Refuse with the reason otherwise."""
    found = [
        message
        for message in owner_quotes.whole_sentence_sources(
            call.session, words, through=call.read_up_to
        )
        if call.read_up_to is not None or message.created_at <= call.created_at
    ]
    if not found:
        raise Refused(
            "those words aren't whole sentences of a message the shop owner typed in this chat "
            "(a plan card answer or a pasted page doesn't count). Quote their whole sentence "
            "or sentences exactly."
        )
    recent = [message for message in found if message.created_at > said_after]
    if not recent:
        raise Refused(
            f"the shop owner wrote those words before; they must ask to {what} in a message "
            "sent after it."
        )
    return recent[-1]


class DropAd(Tool):
    """Drop one or more whole ads when the shop owner asks you to stop, cancel, ignore, skip
    or not make them. Needs the owner's exact words from a message they typed after the ads
    were started. A dropped ad keeps what was made for it, every tool refuses it, and nothing
    more is made for it. Never drop an ad on your own judgement: give up a hard scene with
    give_up_scene or explain it to the owner. To take one scene out, use remove_scene."""

    name = "drop_ad"
    runs_while_paused = True

    ads: list[StrictInt] = Field(
        min_length=1, description="The numbers of the ads the owner said not to make."
    )
    owner_words: str = Field(
        description="The shop owner's exact words asking not to make these ads, copied from "
        "their message."
    )

    def run(self, call: ToolCall) -> str:
        numbers = sorted(set(self.ads))
        with transaction.atomic():
            # The ads, then the chat, in the order a finishing step locks them.
            every = {job.number: job for job in _locked_ads(call)}
            session = Session.objects.select_for_update().get(pk=call.session_id)
            unknown = [number for number in numbers if number not in every]
            if unknown:
                raise Refused(f"this chat has no ad {listed_numbers(unknown)}.")
            already = [number for number in numbers if every[number].dropped_at is not None]
            numbers = [number for number in numbers if number not in already]
            already_line = ""
            if already:
                verb = "was" if len(already) == 1 else "were"
                already_line = f"{_ads(already).capitalize()} {verb} dropped already."
            if not numbers:
                return f"{already_line} Nothing changed."
            jobs = [every[number] for number in numbers]
            _owners_words(
                call,
                self.owner_words,
                said_after=max(job.created_at for job in jobs),
                what="drop these ads",
            )
            now = timezone.now()
            Job.with_dropped.filter(pk__in=[job.pk for job in jobs]).update(
                dropped_at=now, dropped_words=self.owner_words.strip()
            )
            waiting = SceneStep.objects.filter(scene__job__in=jobs, status=SceneStep.Status.RUNNING)
            cancelled = [
                pk
                for pk in waiting.filter(cancellable(), taken_at__isnull=True).values_list(
                    "pk", flat=True
                )
                if SceneStep.objects.filter(
                    pk=pk, status=SceneStep.Status.RUNNING, taken_at__isnull=True
                ).update(
                    status=SceneStep.Status.CANCELLED,
                    reason=DROPPED_BEFORE_TAKEN,
                    finished_at=now,
                )
            ]
            finishing = list(waiting.select_related("scene__job"))
            named = _ads(numbers)
            messages.add(
                session,
                role=Message.Role.NOTICE,
                level=Message.Level.INFO,
                text=f"{named[:1].upper()}{named[1:]} {'is' if len(numbers) == 1 else 'are'} "
                "dropped. Nothing more is made for "
                f"{'it' if len(numbers) == 1 else 'them'}.",
            )
            left = list(session.jobs.order_by("number").values_list("number", flat=True))
        said = [part for part in (already_line, f"Dropped {named}.") if part]
        said.append(
            f"Cancelled {len(cancelled)} step{'s' if len(cancelled) != 1 else ''} no worker had "
            "taken."
            if cancelled
            else "No step was waiting, so none was cancelled."
        )
        if finishing:
            said.append(
                "Still finishing a paid request, saved and not shown: "
                + "; ".join(
                    f"ad {step.scene.job.number} scene {step.scene.number}" for step in finishing
                )
                + "."
            )
        # Its exact line, so the Producer isn't told the drop again in a note (#1423).
        said.append(dropped_line(session))
        said.append(
            f"Ads left in the chat: {_ads(left)}." if left else "No ad is left in the chat."
        )
        return " ".join(said)


class BringBackAd(Tool):
    """Bring back an ad that was dropped, when the shop owner asks for it again. Needs the
    owner's exact words from a message they typed after the drop. The ad comes back as it
    was."""

    name = "bring_back_ad"
    runs_while_paused = True

    ad: StrictInt = Field(description="The number of the dropped ad.")
    owner_words: str = Field(
        description="The shop owner's exact words asking for the ad again, copied from their "
        "message."
    )

    def run(self, call: ToolCall) -> str:
        with transaction.atomic():
            # The ads, then the chat, in the order a finishing step locks them.
            job = next((ad for ad in _locked_ads(call) if ad.number == self.ad), None)
            session = Session.objects.select_for_update().get(pk=call.session_id)
            if job is None:
                raise Refused(f"this chat has no ad {self.ad}.")
            if job.dropped_at is None:
                return f"Ad {self.ad} isn't dropped, so there was nothing to bring back."
            _owners_words(
                call, self.owner_words, said_after=job.dropped_at, what="bring the ad back"
            )
            # What finished while it was dropped stays unsaid: the every-turn state shows it.
            mark_given(
                SceneStep.objects.filter(scene__job=job, finished_at__gte=job.dropped_at),
                timezone.now(),
            )
            Job.with_dropped.filter(pk=job.pk).update(dropped_at=None, dropped_words="")
            messages.add(
                session,
                role=Message.Role.NOTICE,
                level=Message.Level.INFO,
                text=f"Ad {job.number} is back.",
            )
        return (
            f"Ad {job.number} is back as it was. Nothing the drop cancelled was started again: "
            "call again what the ad still needs. " + (dropped_line(session) or NONE_DROPPED)
            # Its exact line, so the Producer isn't told it again in a note (#1423).
        )


def _locked_ads(call: ToolCall) -> list[Job]:
    return list(
        Job.with_dropped.select_for_update().filter(session_id=call.session_id).order_by("pk")
    )


def listed_numbers(numbers: list[int]) -> str:
    said = [str(number) for number in numbers]
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"


def _ads(numbers: list[int]) -> str:
    return f"ad{'s' if len(numbers) > 1 else ''} {listed_numbers(numbers)}"
