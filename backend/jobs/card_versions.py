"""A scene card's clip versions, for the shop owner to watch and swap one into the ad from the
card (clip version picker, Julian 2026-10-29 22:16): every clip the scene was shown, tries
included, in one numbering, each with the clip judge's verdict, whether it is the one in the
ad, and whether it can go in the ad for nothing. A swap is done here, by code, with nothing
made, judged or paid for: no producer step."""

from dataclasses import dataclass
from typing import Literal

from django.conf import settings
from django.db.models import Q

from . import assembly, owner_answers, work
from .models import AgentFixTry, ProducedItem, Scene, SceneStep

# What the clip checks said, as the card badges it. Old talking clips, and clips made with
# checks off, remain "not_checked".
Verdict = Literal["pass", "fail", "unsure", "not_checked"]
ClipStatus = Literal["checking", "redoing", "kept"]


@dataclass(frozen=True)
class CardVersion:
    """One clip of a scene as its card shows it."""

    # The scene version it is, as the card, read_ad and use_version number it: 2 for v2.
    number: int
    label: str
    clip: ProducedItem
    verdict: Verdict
    # What the judge saw wrong, in its words, when it failed the clip; blank otherwise.
    problem: str
    in_ad: bool
    # Whether its whole row and clip can return for free. Never true of the one in the ad.
    free: bool
    line: str = ""
    shows: str = ""
    refilm: str = ""
    status: ClipStatus | None = None


class CantUse(Exception):
    """A swap from the card that can't be done, saying why in the shop owner's words."""


def captions(version: CardVersion) -> list[assembly.Caption]:
    """The ad's caption wording and groups, timed from this original clip's start.

    A previous version keeps its own line even after the scene's line changes. Unlike the
    finished ad, a preview plays the whole clip, including its opening and closing silence.
    """
    clip = version.clip
    if clip.seconds is None:
        return []
    assert clip.scene is not None
    cut = assembly.Cut(
        clip.scene.number,
        clip.pk,
        0,
        clip.seconds,
        0,
        clip.seconds,
        "",
        0,
        clip.seconds,
        0,
        clip.seconds,
    )
    words = work.timed_caption_words(work.clip_transcript(clip), line=version.line)
    return assembly.captions([cut], [words])


def shown(scene: Scene, *, made: list[work.Version] | None = None) -> list[CardVersion]:
    """The scene's clips as its card shows them, oldest first. A clip brought back by going
    back is the version it was brought back from, shown once: going back to v2 and back again
    leaves the card with the versions it had."""
    if made is None:
        made = work.versions(scene)
    working, unselected = _tries_in_progress(scene)
    # Each version with a clip, as the version the card shows it as: a clip brought back is
    # the one it was brought back from.
    shown_as: dict[int, int] = {}
    for version in made:
        if version.clip is None:
            continue
        back = made[version.back_to - 1] if version.back_to else None
        copied = back is not None and back.clip is not None and back.clip.file == version.clip.file
        shown_as[version.number] = shown_as[back.number] if copied and back else version.number
    in_ad = _in_the_ad(scene, made, shown_as, unselected)
    found: list[CardVersion] = []
    for version in made:
        clip = version.clip
        if clip is None or shown_as[version.number] != version.number:
            continue
        here = version.number == in_ad
        verdict, problem = _judged(clip)
        row = work.version_scene_row(version)
        found.append(
            CardVersion(
                number=version.number,
                label=version.label,
                clip=clip,
                verdict=verdict,
                problem=problem,
                in_ad=here,
                free=not here and _free(scene, version),
                line=row.get("line", ""),
                shows=row.get("shows", ""),
                refilm=work.version_refilm_offer(scene, version)
                if work.version_refilm_reason(scene, clip)
                else "",
                status=_status(here, verdict, working=clip.step_id in working),
            )
        )
    return found


def use(scene: Scene, number: int) -> work.GoneBack:
    """Put the scene's version `number` in the ad from its card, for nothing, as the shop owner
    tapped: its clip is brought back as the scene's newest version and a question the fixing
    agent asked about the scene is withdrawn. The card shows it: the chat isn't shown the
    clip again under another version's number. Refuses, saying why, a
    version the card doesn't show, the one in the ad, one that no longer fits the scene, and
    while the scene's picture or clip is being made."""
    picked = next((each for each in shown(scene) if each.number == number), None)
    if picked is None:
        raise CantUse(f"Scene {scene.number} has no v{number} to use.")
    if picked.in_ad:
        raise CantUse(f"v{number} is already in the ad.")
    if not picked.free:
        raise CantUse(picked.refilm)
    try:
        gone = work.go_back(scene, number, show=False)
    except work.SceneBusy as busy:
        raise CantUse(
            f"Scene {scene.number}'s picture or clip is being made right now. Try again once "
            "it's ready."
        ) from busy
    except work.TryNotOnOffer as refused:
        raise CantUse(str(refused)) from refused
    # A newer version moves the scene past any question its fixing agent asked about it.
    owner_answers.withdraw(scene)
    return gone


def _tries_in_progress(scene: Scene) -> tuple[set[int], set[int]]:
    """The active try steps, and the steps whose clips have not been chosen for the scene.

    A try's clip step counts as finished for visibility even before the check starts.
    Its parent scene step is the one that is still running. A stopped step can also
    leave behind a saved clip whose judge never got to a result.
    """
    tries = AgentFixTry.objects.filter(
        agent_fix__step__scene=scene, agent_fix__is_scene_agent=True, step__isnull=False
    ).filter(Q(agent_fix__step__status=SceneStep.Status.RUNNING) | Q(clip__isnull=True))
    working = set()
    unselected = set()
    for step, parent_status, clip, first, passed, kept in tries.values_list(
        "step_id",
        "agent_fix__step__status",
        "clip_id",
        "agent_fix__first_clip_id",
        "agent_fix__passed_id",
        "agent_fix__kept_id",
    ):
        if parent_status == SceneStep.Status.RUNNING:
            working.add(step)
        if clip is None or clip not in (first, passed, kept):
            unselected.add(step)
    return working, unselected


def _status(here: bool, verdict: Verdict, *, working: bool) -> ClipStatus | None:
    if here:
        return "kept"
    if working and verdict == "fail":
        return "redoing"
    if working and verdict == "not_checked" and settings.QUALITY_CHECKS:
        return "checking"
    return None


def _in_the_ad(
    scene: Scene, made: list[work.Version], shown_as: dict[int, int], unselected: set[int]
) -> int | None:
    """The version the card shows the ad's clip for the scene as: its newest clip, while that
    still says the scene's line as it stands. None when the line changed since, as the scene
    waits for a clip of its new line."""
    newest = next(
        (
            version
            for version in reversed(made)
            if version.clip is not None
            # A version that copies a clip is an explicit selection even when its
            # original filming step stopped before the check finished.
            and (version.back_to is not None or version.clip.step_id not in unselected)
        ),
        None,
    )
    if newest is None or newest.clip is None:
        return None
    if not work.says_the_line_as_it_stands(scene, newest.clip):
        return None
    return shown_as[newest.number]


def _free(scene: Scene, version: work.Version) -> bool:
    """Whether `version`, not the one in the ad, can go in the ad for nothing."""
    assert version.clip is not None, "the card shows clips"
    return not work.version_refilm_reason(scene, version.clip)


def _judged(clip: ProducedItem) -> tuple[Verdict, str]:
    """The clip judge's verdict and first problem, including for historical clips."""
    ruling = clip.ruling or {}
    verdict = ruling.get("verdict")
    if verdict == "fail":
        return "fail", work.first_problem(ruling)
    if verdict in ("pass", "unsure"):
        return verdict, ""
    return "not_checked", ""
