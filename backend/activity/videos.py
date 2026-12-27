"""What a shop did with each of its videos and sounds, over its whole history: one entry each, in
numbers and one sentence (spec #2138, "Reading")."""

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from jobs.models import ProducedItem

from . import words
from .lines import Line
from .models import Row

FINISHED_AD = str(ProducedItem.Kind.FINISHED_AD)
# A play this close to the end reached it: the last moment is often not reported.
_NEAR_END = 1.0
# A download this soon after the ad was shown says how soon.
_SOON = timedelta(days=1)
_KINDS = (FINISHED_AD, "clip", "own_video", "sound", "video")
_AD_NUMBER = re.compile(r"\bad (\d+)", re.IGNORECASE)

type _Key = tuple[str, uuid.UUID | None, int | None, int | None, str]


@dataclass
class _Video:
    kind: str
    session: uuid.UUID | None
    ad: int | None
    scene: int | None
    key: str
    # Of a finished ad, as it was made: for one nobody played.
    made_length: float | None = None
    shown: list[datetime] = field(default_factory=list)
    seen_at: datetime | None = None
    plays: list[Line] = field(default_factory=list)
    never_started: list[datetime] = field(default_factory=list)
    failed_loads: list[datetime] = field(default_factory=list)
    downloads: list[datetime] = field(default_factory=list)
    downloads_stopped: int = 0
    links_made: int = 0

    @property
    def name(self) -> str:
        return words.capital(
            words.file_name({"what": self.kind, "ad": self.ad, "scene": self.scene})
        )

    @property
    def watched(self) -> float | None:
        said = [one.details["watched"] for one in self.plays if one.details.get("watched")]
        return round(sum(said), 1) if said else None

    @property
    def furthest(self) -> float | None:
        return max((one.details.get("furthest") or 0.0 for one in self.plays), default=None)

    @property
    def length(self) -> float | None:
        said = [one.details["length"] for one in self.plays if one.details.get("length")]
        return max(said, default=self.made_length)

    @property
    def to_the_end(self) -> int:
        return sum(_reached_the_end(one.details) for one in self.plays)

    @property
    def warn(self) -> bool:
        """It went wrong, and they have not played it since."""
        wrong = max([*self.never_started, *self.failed_loads], default=None)
        return wrong is not None and not any(one.at >= wrong for one in self.plays)


def _reached_the_end(said: dict[str, Any]) -> bool:
    length = float(said.get("length") or 0.0)
    near = length > 0 and (said.get("furthest") or 0.0) >= length - _NEAR_END
    return bool(said.get("ended")) or near


def told(lines: list[Line]) -> list[dict[str, Any]]:
    """An entry per finished ad the app showed, also one never played, newest first, then per
    clip, own video and sound that was played, newest played first. `lines` in time order. The
    chat is an id here, for the caller to name."""
    found: dict[_Key, _Video] = {}

    def at(line: Line, kind: str) -> _Video:
        said = line.details
        ad, scene = said.get("ad"), said.get("scene")
        # Two files no ad made are told apart by their address.
        file = str(said.get("video") or "") if ad is None else ""
        key = (kind, line.session, ad, scene, file)
        if key not in found:
            place = ":".join(str(one) for one in key if one not in (None, ""))
            found[key] = _Video(kind, line.session, ad, scene, place)
        return found[key]

    for line in lines:
        said = line.details
        if line.by == "visitor" or line.before_sign_in:
            continue
        what = said.get("what")
        kind = str(what) if what in _KINDS else "video"
        match line.kind:
            case "ad_finished":
                ad = at(line, FINISHED_AD)
                ad.shown.append(line.at)
                ad.made_length = said.get("length") or ad.made_length
            case "link_made" if line.by == "owner" and said.get("ad"):
                at(line, "clip" if said.get("scene") else FINISHED_AD).links_made += 1
            case Row.Kind.PLAY if words.moved(said):
                at(line, kind).plays.append(line)
            case Row.Kind.PLAY:
                at(line, kind).never_started.append(line.at)
            case Row.Kind.VIDEO_FAILED:
                at(line, kind).failed_loads.append(line.at)
            case Row.Kind.DOWNLOAD:
                at(line, kind).downloads.append(line.at)
            case Row.Kind.DOWNLOAD_STOPPED:
                at(line, kind).downloads_stopped += 1
    _came_on_screen(lines, list(found.values()))
    old = datetime.min.replace(tzinfo=words.PACIFIC)

    def newest_first(one: _Video) -> tuple[bool, float]:
        times = one.shown if one.kind == FINISHED_AD else []
        times = times or [play.at for play in one.plays] or one.never_started
        return one.kind != FINISHED_AD, -(times[0] if times else old).timestamp()

    # A file nobody played gets no entry, unless it is a finished ad or went wrong.
    listed = [
        one
        for one in found.values()
        if one.kind == FINISHED_AD
        or one.plays
        or one.never_started
        or one.failed_loads
        or one.downloads
    ]
    return [_json(one) for one in sorted(listed, key=newest_first)]


def _came_on_screen(lines: list[Line], found: list[_Video]) -> None:
    """When each finished ad first came on the person's screen. A mark that names no ad is the
    chat's only one."""
    ads = [one for one in found if one.kind == FINISHED_AD]
    for line in lines:
        said = line.details
        name = str(said.get("name") or "")
        if line.kind != Row.Kind.SEEN or "finished ad" not in name.lower():
            continue
        number = _AD_NUMBER.search(f"{said.get('thing') or ''} {name}")
        fits = [
            one
            for one in ads
            if (line.session is None or one.session == line.session)
            and (number is None or one.ad == int(number[1]))
        ]
        if len(fits) == 1 and fits[0].seen_at is None:
            fits[0].seen_at = line.at


def _json(video: _Video) -> dict[str, Any]:
    return {
        "key": video.key,
        "kind": video.kind,
        "name": video.name,
        "ad": video.ad,
        "scene": video.scene,
        "session": video.session,
        "shown_at": video.shown[0] if video.shown else None,
        "seen_at": video.seen_at,
        "plays": len(video.plays),
        "never_started": len(video.never_started),
        "failed_loads": len(video.failed_loads),
        "watched_seconds": video.watched,
        "furthest": video.furthest,
        "length": video.length,
        "to_the_end": video.to_the_end,
        "first_played_at": video.plays[0].at if video.plays else None,
        "last_played_at": video.plays[-1].at if video.plays else None,
        "downloads": video.downloads,
        "downloads_stopped": video.downloads_stopped,
        "links_made": video.links_made,
        "warn": video.warn,
        "sentence": _sentence(video),
    }


def _sentence(video: _Video) -> str:
    said = []
    if video.plays:
        played = f"played {words.times(len(video.plays))}"
        if (watched := video.watched) is not None:
            played += f", {words.seconds_words(watched)} watched"
        ends = video.to_the_end
        if ends:
            played += (
                f", to the end {words.times(ends)}" if len(video.plays) > 1 else ", to the end"
            )
        else:
            played += (
                f", to {words.played_to({'furthest': video.furthest, 'length': video.length})}"
            )
        said.append(f"{played}, last {_when(video.plays[-1].at)}")
    else:
        said.append("never played in the app")
    if tries := len(video.never_started):
        said.append(f"pressed play {words.times(tries)} but it never started")
    if fails := len(video.failed_loads):
        said.append(f"wouldn't load {words.times(fails)}")
    if video.downloads:
        said.append(_downloads(video))
    if stopped := video.downloads_stopped:
        said.append(f"started a download {words.times(stopped)} without finishing it")
    if video.links_made:
        said.append(f"made {words.count(video.links_made, 'shared link')}")
    return f"{video.name}: {' · '.join(said)}"


def _downloads(video: _Video) -> str:
    first = video.downloads[0]
    words_ = f"downloaded {_when(first)}"
    shown = max((one for one in video.shown if one <= first), default=None)
    if shown and first - shown < _SOON:
        words_ += f", {words.duration(first - shown)} after it was shown"
    if more := len(video.downloads) - 1:
        words_ += f", and {words.times(more)} more"
    return f"{words_} (what plays after a download can't be seen)"


def _when(at: datetime) -> str:
    """ "Dec 22, 10:00 PM": in Pacific time, as the whole page is."""
    return words.pacific(at).removesuffix(" PT")
