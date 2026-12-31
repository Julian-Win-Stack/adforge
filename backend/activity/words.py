"""The words of Activity: what each recorded row says happened, as staff's pages, the emails to
staff and an agent read it (activity/timeline.py). A row stored before spec #2138 has fewer
details and keeps the sentence it always had."""

import re
from collections.abc import Set
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from jobs.models import ProducedItem

from . import box_steps, founder_video
from .models import Row, Visit
from .reported import MOST

# A wait or a stop to load shorter than this is not worth a word.
WORTH_SAYING = 1.0
# A play this close to the end, in seconds, reached it.
NEAR_END = 1.0
# How a row starts that a shop left on our pages before it had an account or signed in.
BEFORE_SIGN_IN = "Before signing in: "
# How a visit ended that signing out ended.
SIGNED_OUT = "signed_out"

PACIFIC = ZoneInfo("America/Los_Angeles")


def pacific(when: datetime) -> str:
    """`when` in Pacific time, like "Dec 18, 12:19 AM PT"."""
    return f"{moment(when)} PT"


def moment(when: datetime) -> str:
    """`when` in Pacific time, on a page that says so itself: "Dec 18, 12:19 AM"."""
    return f"{short_day(day_of(when))}, {time_of_day(when)}"


def day_of(when: datetime) -> date:
    """The Pacific day `when` is on."""
    return when.astimezone(PACIFIC).date()


def short_day(day: date) -> str:
    """ "Dec 18"."""
    return f"{day:%b} {day.day}"


def time_of_day(when: datetime) -> str:
    """ "3:48 PM", in Pacific time."""
    return f"{when.astimezone(PACIFIC):%I:%M %p}".lstrip("0")


def row_words(row: Row) -> str:
    """What a recorded row says happened, as the Activity page words it."""
    return recorded_label(row)[0]


def recorded_label(
    row: Row, person: str | None = None, unsent: Set[int] = frozenset()
) -> tuple[str, str | None]:
    """The sentence a recorded row reads as, and the control's name or what was said. A
    shared link's row names `person` ("Person 2"), or "Someone". `unsent`: see `shared_words`."""
    said = row.details
    who = person or "Someone"
    name = str(said.get("name") or "")
    area = _in(said)
    match row.kind:
        case Row.Kind.SIGNED_IN:
            return "Signed in", None
        case Row.Kind.SIGNED_OUT:
            return "Signed out", None
        case Row.Kind.LINK_OPENED if row.shop_link_id:
            return f"Opened their own link{_device(said)}", None
        case Row.Kind.LINK_OPENED:
            return f"Opened a sign-up link{_device(said)}", None
        case Row.Kind.CHAT_SHOWN:
            return "Opened the chat", None
        case Row.Kind.CLICK if said.get("control") is False:
            if name in ("video", "sound"):
                return f"Pressed on the {name} itself{_on(said)}{area}", None
            pressed = f"“{name}”" if name else "an empty spot"
            return f"Tapped {pressed}{_on(said)}{area} (not a button)", name or None
        case Row.Kind.CLICK:
            return _press(said), name or None
        case Row.Kind.PICKED:
            of = f" for “{name}”" if name else ""
            choice = said.get("choice")
            picked = f"“{choice}”" if choice else "a choice with no name"
            return f"Picked {picked}{of}{_on(said)}{area}", choice or None
        case Row.Kind.KEY:
            return f"Pressed the {said.get('key') or 'Escape'} key{area}", None
        case Row.Kind.TYPING:
            return _typing(said), name or None
        case Row.Kind.FILES_PICKED:
            return _files(said), None
        case Row.Kind.COPIED:
            did = "Cut" if said.get("how") == "cut" else "Copied"
            source = "a text box" if said.get("from") == "box" else "the page"
            many = count(int(said.get("chars") or 0), "character")
            return f"{did} {many} from {source}{area}", None
        case Row.Kind.SCROLL:
            return _scroll(said), None
        case Row.Kind.SEEN:
            seen = name[:1].upper() + name[1:] if name else "Something with no name"
            thing = str(said.get("thing") or "")
            thing = f" ({thing})" if thing and thing.lower() != name.lower() else ""
            where = "" if said.get("area") == seen else area
            return f"{seen}{thing} came on their screen{where}", None
        case Row.Kind.PAGE_LOADED:
            return _page_loaded(said), None
        case Row.Kind.PAGE_SHOWN:
            return f"Went to {_page_name(said.get('path'))}", None
        case Row.Kind.APP_ERROR:
            where = f" ({said['where']})" if said.get("where") else ""
            broke = str(said.get("message") or "an error with no message")
            return f"The app hit an error: {broke}{where}{times_words(said)}", None
        case Row.Kind.SLOW_CALL:
            what = _call_words(str(said.get("method", "")), str(said.get("path", "")))
            took = seconds_words((said.get("ms") or 0) / 1000)
            return f"The app took {took} for {what}", None
        case Row.Kind.OFFLINE:
            long = f" for {seconds_words(said['seconds'])}" if said.get("seconds") else ""
            return f"Lost the internet connection{long}", None
        case Row.Kind.FAILED_CALL:
            what = _call_words(str(said.get("method", "")), str(said.get("path", "")))
            told = said.get("said") or None
            many = times_words(said)
            if not said.get("status"):
                return f"The app got no answer to {what}{many}", told
            ending = f": “{told}”" if told else ""
            return f"The app answered {said['status']} to {what}{ending}{many}", told
        case Row.Kind.PLAY:
            return _play(said), None
        case Row.Kind.DOWNLOAD:
            how = " through the share menu" if said.get("how") == "share_menu" else ""
            return f"Downloaded {file_name(said)}{how}", None
        case Row.Kind.DOWNLOAD_STOPPED if said.get("why") == "closed":
            return (
                f"Opened the share menu to save {file_name(said)}, then closed it without saving",
                None,
            )
        case Row.Kind.DOWNLOAD_STOPPED:
            return f"Tried to download {file_name(said)}, but it failed", None
        case Row.Kind.MENU_OPENED:
            pressed = f"Right-clicked or held {file_name(said)}{area}"
            kept_off = ", where the app keeps the save menu off" if said.get("blocked") else ""
            return f"{pressed}{kept_off}", None
        case Row.Kind.VIDEO_FAILED:
            return f"{capital(file_name(said))} wouldn't load{area}{times_words(said)}", None
        case Row.Kind.SIGN_IN_FAILED:
            return f"Tried to sign in, but it failed{_device(said)}", None
        case Row.Kind.RESET_ASKED:
            return f"Asked to reset their password{_device(said)}", None
        case Row.Kind.PASSWORD_SET:
            what = {
                "first": "Set their first password",
                "reset": "Set a new password from the reset email",
                "changed": "Changed their password",
            }.get(str(said.get("how")), "Set a password")
            return f"{what}{_device(said)}", None
        case Row.Kind.OUT_OF_ADS_SHOWN:
            return "Saw the out-of-ads box", None
        case Row.Kind.OFFER_SEEN:
            where = {
                "stop": " in the out-of-ads stop",
                "meter": " in the usage meter",
                "download": " after pressing Download",
                founder_video.PAY_LINK: " on the pay link's page",
            }.get(str(said.get("where")), "")
            return f"Saw the founding offer{where}{founder_video.words(said)}", None
        case Row.Kind.SHARED_OPENED:
            return f"{who} opened the shared link to {_shared_video(row)}{_device(said)}", None
        case Row.Kind.SHARED_PLAY if not moved(said):
            return (
                f"{who} pressed play on the shared {_shared_video(row)}, but it never started",
                None,
            )
        case Row.Kind.SHARED_PLAY:
            return f"{who} played the shared {_shared_video(row)} to {played_to(said)}", None
        case Row.Kind.SHARED_DOWNLOAD:
            return f"{who} downloaded the shared {_shared_video(row)}", None
        case Row.Kind.SHARED_PRESSED:
            return (
                f"{who} pressed play on the shared {_shared_video(row)}, but it never started",
                None,
            )
        case Row.Kind.SHARED_FAILED:
            return f"The shared {_shared_video(row)} wouldn't load for {person or 'someone'}", None
        case Row.Kind.SHARED_ASKED if box_steps.step(row):
            return (
                f"{who} under the shared {_shared_video(row)} · {box_steps.words(row, unsent)}",
                None,
            )
        case Row.Kind.SHARED_ASKED:
            return f"{who} saw the question under the shared {_shared_video(row)}", None
        case Row.Kind.SHARED_LOCKED:
            return (
                f"{who} pressed Download on the shared {_shared_video(row)} and was asked for a"
                " card",
                None,
            )
        case Row.Kind.SHARED_CARD:
            return f"{who} opened the card page from the shared {_shared_video(row)}", None
        case Row.Kind.SHARED_OFFER:
            return (
                f"{who} saw the founding offer under the shared {_shared_video(row)}"
                f"{founder_video.words(said)}",
                None,
            )
        case Row.Kind.SHARED_STAY:
            return f"{who} on the page of the shared {_shared_video(row)}: {_stay(said)}", None
        case Row.Kind.SHARED_CLICK:
            return f"{who} on the page of the shared {_shared_video(row)}: {_press(said)}", None
        case _:
            return row.kind.replace("_", " ").capitalize(), None


# What a failed call was doing, in words, by its method and path.
_CALLS = (
    ("POST", re.compile(r"^/api/sessions/[^/]+/messages/$"), "sending a message"),
    ("POST", re.compile(r"^/api/sessions/$"), "starting a chat"),
    ("GET", re.compile(r"^/api/sessions/[^/]+/"), "loading the chat"),
    ("POST", re.compile(r"^/api/sessions/[^/]+/plan-cards/[^/]+/answer/$"), "picking an idea"),
    ("POST", re.compile(r"^/api/sessions/[^/]+/pause/$"), "stopping the agent"),
    ("POST", re.compile(r"^/api/sessions/.+/share/$"), "making a shared link"),
    ("DELETE", re.compile(r"^/api/sessions/[^/]+/$"), "deleting the chat"),
    ("POST", re.compile(r"^/api/auth/sign-out/$"), "signing out"),
    ("POST", re.compile(r"^/api/auth/password-reset/$"), "asking to reset the password"),
    ("POST", re.compile(r"^/api/auth/password(-reset/.+)?/$"), "setting a password"),
    ("POST", re.compile(r"^/api/auth/terms/$"), "agreeing to the Terms"),
    ("POST", re.compile(r"^/api/auth/pay-link/"), "opening the card page"),
    ("POST", re.compile(r"^/api/auth/"), "signing in"),
)


# What the app refused to do, from how `_CALLS` says it.
_TO = {
    "sending": "send",
    "starting": "start",
    "loading": "load",
    "picking": "pick",
    "stopping": "stop",
    "making": "make",
    "deleting": "delete",
    "signing": "sign",
    "asking": "ask",
    "setting": "set",
    "agreeing": "agree",
    "opening": "open",
}
_WHY = {401: "not signed in", 403: "not allowed", 404: "not found", 429: "too many at once"}


def failed_calls(said: dict[str, Any], many: int, over: timedelta) -> str:
    """The same call that failed `many` times: "the app refused to load the chat 29 times in 42 s
    (not signed in)"."""
    doing = _call_words(str(said.get("method", "")), str(said.get("path", "")))
    first, _, rest = doing.partition(" ")
    what = f"{_TO[first]} {rest}" if first in _TO else f"answer {doing}"
    status = said.get("status")
    how_often = f" {times(many)}" if many > 1 else ""
    if many > 1 and over >= timedelta(seconds=1):
        how_often += f" in {duration(over)}"
    if not status:
        return f"the app couldn't be reached to {what}{how_often}"
    verb = "failed" if status >= 500 else "refused"
    return f"the app {verb} to {what}{how_often} ({_WHY.get(status, f'error {status}')})"


def _call_words(method: str, path: str) -> str:
    for asked, pattern, words in _CALLS:
        if method == asked and pattern.match(path):
            return words
    return f"{method} {path}".strip() or "a call"


def file_name(said: dict[str, Any]) -> str:
    """What the server found a row's file to be: "finished ad 1", "scene 2's picture of ad 1"."""
    ad, scene = said.get("ad"), said.get("scene")
    what = said.get("what")
    match what:
        case ProducedItem.Kind.FINISHED_AD:
            return f"finished ad {ad}"
        case ProducedItem.Kind.CLIP:
            return f"scene {scene}'s clip of ad {ad}"
        case "own_video":
            return "their own video"
        case "picture" | "sound" if ad and scene:
            return f"scene {scene}'s {what} of ad {ad}"
        case "picture" | "sound" if ad:
            return f"a {what} of ad {ad}"
        case "picture" | "sound":
            return f"a {what}"
        case _:
            # A sound or picture the server could not match: the page still says what was held.
            on = said.get("on")
            return f"a {on}" if on in ("picture", "sound") else "a video"


def _shared_video(row: Row) -> str:
    link = row.shared_video
    return video_name(link.attachment.ad, link.attachment.scene) if link else "a video"


def video_name(ad: int | None, scene: int | None) -> str:
    """A shared video in words: "ad 1", "scene 2 of ad 1"."""
    if ad is None:
        return "a video"
    return f"scene {scene} of ad {ad}" if scene else f"ad {ad}"


# --- The parts of a sentence (spec #2138) ----------------------------------------------------


def _play(said: dict[str, Any]) -> str:
    """How a play really went. One from before `started` was kept says only how far it got."""
    video = file_name(said)
    if "started" not in said:
        return f"Played {video} to {played_to(said)}"
    waited = said.get("waited") or 0.0
    if not said["started"]:
        long = ""
        if waited >= WORTH_SAYING:
            did = "left after" if said.get("stopped") == "left" else "waited"
            long = f" ({did} {seconds_words(waited)})"
        by_itself = f"{capital(video)} tried to play by itself"
        return (
            f"{by_itself if said.get('auto') else f'Pressed play on {video}'},"
            f" but it never started{long}"
        )
    length = said.get("length")
    if said.get("ended"):
        words = f"Played {video} to the end" + (f" ({clock(length)})" if length else "")
    else:
        words = f"Played {video} to {played_to(said)}"
    if (since := said.get("from") or 0.0) >= WORTH_SAYING:
        words += f", from {clock(since)}"
    if said.get("watched") is not None:
        words += f", watched {seconds_words(said['watched'])}"
    if said.get("sound") is not None:
        words += ", sound on" if said["sound"] else ", no sound"
    if said.get("fullscreen"):
        words += ", full screen"
    if said.get("rate") not in (None, 1, 1.0):
        words += f", at {said['rate']:g} times the speed"
    if waited >= WORTH_SAYING:
        words += f", after waiting {seconds_words(waited)} for it to start"
    if (stalled := said.get("stalled") or 0.0) >= WORTH_SAYING:
        words += f", stopped {seconds_words(stalled)} to load"
    # The pause it ended on is not one they came back from.
    pauses = int(said.get("pauses") or 0) - (said.get("stopped") == "paused")
    if pauses > 0:
        words += f", paused {times(pauses)}"
    if back := int(said.get("back") or 0):
        words += f", went back {times(back)}"
    if said.get("auto"):
        words += ", started by itself"
    match said.get("stopped"):
        case "left":
            words += ", left while it played"
        case "switched":
            words += ", then the player went to another video"
    return words


def _press(said: dict[str, Any], many: int = 1) -> str:
    """A press by the control's name, what it is about, and where a link leads."""
    area = _in(said)
    to = str(said.get("to") or "")
    known = said.get("what") or to.startswith("/media/")
    if said.get("new_tab") and known and many == 1:
        file = file_name(said) if said.get("what") else "a file"
        return f"Opened {file} in a new tab"
    words = f"Pressed {control(said)}"
    if many > 1:
        words += f" {times(many)}"
    words += f"{_on(said) if many == 1 else ''}{area}"
    if said.get("off"):
        words += ", which was switched off"
    if to and not known:
        words += f", which leads to {to}{' in a new tab' if said.get('new_tab') else ''}"
    state = {"on": "now on", "off": "now off", "opened": "which opened", "closed": "which closed"}
    if many == 1 and said.get("state") in state:
        words += f", {state[said['state']]}"
    return words


def pressed_again(said: dict[str, Any], many: int, over: timedelta) -> str:
    """One control pressed again and again: "Pressed “Next” 4 times in Ideas card, over 9 s"."""
    return f"{_press(said, many)}, over {duration(over)}"


def control(said: dict[str, Any]) -> str:
    if name := said.get("name"):
        return f"“{name}”"
    return "a link with no name" if said.get("role") == "link" else "a button with no name"


def _typing(said: dict[str, Any]) -> str:
    box = f"“{said['name']}”" if said.get("name") else "a box with no name"
    where = f"{box}{_in(said)}"
    if "seconds" not in said and "chars" not in said:
        return f"Started typing in {where}"
    words = f"Typed in {where}"
    if (long := said.get("seconds") or 0.0) >= WORTH_SAYING:
        words += f" for {seconds_words(long)}"
    if (chars := said.get("chars")) is not None:
        words += f", {count(int(chars), 'character')} in it" if chars else ", left it empty"
    return words + (", pasted some of it" if said.get("pasted") else "")


def _files(said: dict[str, Any]) -> str:
    did = {"drop": "Dropped", "paste": "Pasted"}.get(str(said.get("how")), "Picked")
    kinds = [
        count(int(said[key]), what)
        for key, what in (("pictures", "picture"), ("videos", "video"), ("others", "other file"))
        if said.get(key)
    ]
    if size := said.get("bytes"):
        kinds.append(f"{size / 1_000_000:.1f} MB" if size >= 100_000 else f"{size / 1000:.0f} KB")
    inside = f" ({', '.join(kinds)})" if kinds else ""
    box = f" in “{said['name']}”" if said.get("name") else ""
    return f"{did} {count(int(said.get('count') or 0), 'file')}{inside}{box}{_in(said)}"


def _scroll(said: dict[str, Any]) -> str:
    way = " up" if said.get("up") else ""
    long = said.get("seconds") or 0.0
    took = f" for {seconds_words(long)}" if long >= WORTH_SAYING else ""
    end = f", to the {said['reached']}" if said.get("reached") else ""
    return f"Scrolled{way}{_in(said)}{took}{end}"


def _page_loaded(said: dict[str, Any]) -> str:
    page = _page_name(said.get("path"))
    source = str(said.get("from") or "")
    # Stripe sends a shop back with `card` in the address once a card was saved or charged.
    card = "card" in (said.get("keys") or [])
    match said.get("how"):
        case "reload":
            words = f"Reloaded {page}"
        case "back_forward":
            words = f"Came back to {page} with the browser's back or forward button"
        case _ if card or source.endswith("stripe.com"):
            saved = "with a card saved" if card else "without saving a card"
            words, source = f"Came back from Stripe's card page, {saved}", ""
        case _:
            words = f"Loaded {page}"
    if source:
        words += f", from {source}"
    if ready := said.get("ready_ms"):
        words += f", ready in {ready / 1000:.1f} s"
    return words + _device(said)


# The pages a link leads to, whose address has its secret cut.
_PAGES = {
    "start": "their own link's page",
    "invite": "the invite page",
    "confirm": "the confirm email page",
    "reset": "the new password page",
}


def _page_name(path: object) -> str:
    named = _PAGES.get(str(path or "").strip("/").split("/")[0])
    if named:
        return named
    return "the start page" if path in (None, "", "/") else f"the page {path}"


def _stay(said: dict[str, Any]) -> str:
    words = f"stayed {seconds_words(said.get('seconds') or 0.0)} on the page"
    did = []
    if active := said.get("active_seconds"):
        did.append(f"doing something for {seconds_words(active)}")
    if said.get("scrolled"):
        did.append("scrolled")
    return f"{words} ({', '.join(did)})" if did else words


def times_words(said: dict[str, Any]) -> str:
    """How often a failure that grows in one row happened: ", 20 times over 57 s"."""
    many = int(said.get("times") or 1)
    if many < 2:
        return ""
    long = said.get("seconds") or 0.0
    return f", {times(many)}" + (f" over {seconds_words(long)}" if long >= WORTH_SAYING else "")


def visit_opened(visit: Visit) -> str:
    return f"Opened the app on {_a(visit.device)} in {visit.browser}"


def visit_ended(how: str, told: bool, length: timedelta, *, on_page: bool = False) -> str:
    """How a visit ended. `told`: its page says why it leaves, so no reason means the calls
    just stopped; a page from before that says only that they left. With `on_page`, `length`
    is all the time on screen, the times away left out."""
    did = {
        "closed": "Closed or left the page",
        "hidden": "Switched away",
        SIGNED_OUT: "Left the app",
    }.get(how, "Lost contact" if told else "Left the app")
    return f"{did} after {duration(length)}{' on the page' if on_page else ''}"


def _in(said: dict[str, Any]) -> str:
    return f" in {said['area']}" if said.get("area") else ""


def _on(said: dict[str, Any]) -> str:
    """The named thing it was about, when the control's own name does not say it."""
    thing = said.get("thing")
    return f" on {thing}" if thing and thing != said.get("name") else ""


def _device(said: dict[str, Any]) -> str:
    return f" on {_a(said['device'])} in {said.get('browser')}" if said.get("device") else ""


def whose(name: str) -> str:
    return f"{name}'" if name.lower().endswith("s") else f"{name}'s"


def capital(words: str) -> str:
    return words[:1].upper() + words[1:]


def small(words: str) -> str:
    return words[:1].lower() + words[1:]


def times(many: int) -> str:
    return "once" if many == 1 else "twice" if many == 2 else f"{many} times"


def count(many: int, what: str) -> str:
    return f"{many} {what}{'' if many == 1 else 's'}"


def seconds_words(seconds: float) -> str:
    return duration(length_of(seconds))


def length_of(seconds: float | None) -> timedelta:
    """A row's seconds as a length. A stored number no real length has breaks no page."""
    return timedelta(seconds=round(min(max(seconds or 0.0, 0.0), MOST)))


def shared_words(row: Row, *, to_the_end: bool = False, unsent: Set[int] = frozenset()) -> str:
    """What happened on a shared link, as the Activity page says it: "opened", "played to 0:22 of
    0:22" (with `to_the_end`, ", to the end" when it ended), "downloaded", "pressed play, but
    it never started", "the video wouldn't load", "saw the question", "pressed Download, asked
    for a card", "opened the card page", "saw the founding offer" with what Julian's video did, or
    a step in the feedback box as `box_steps.words` says it (`unsent`: the writing rows that
    `box_steps.unsent` found)."""
    match row.kind:
        case Row.Kind.SHARED_OPENED:
            return "opened"
        case Row.Kind.SHARED_PLAY if not moved(row.details):
            return "pressed play, but it never started"
        case Row.Kind.SHARED_PLAY:
            ended = ", to the end" if to_the_end and row.details.get("ended") else ""
            return f"played to {played_to(row.details)}{ended}"
        case Row.Kind.SHARED_DOWNLOAD:
            return "downloaded"
        case Row.Kind.SHARED_PRESSED:
            return "pressed play, but it never started"
        case Row.Kind.SHARED_FAILED:
            return "the video wouldn't load"
        case Row.Kind.SHARED_ASKED if box_steps.step(row):
            return box_steps.words(row, unsent)
        case Row.Kind.SHARED_ASKED:
            return "saw the question"
        case Row.Kind.SHARED_LOCKED:
            return "pressed Download, asked for a card"
        case Row.Kind.SHARED_CARD:
            return "opened the card page"
        case Row.Kind.SHARED_OFFER:
            return f"saw the founding offer{founder_video.words(row.details)}"
        case Row.Kind.SHARED_STAY:
            return _stay(row.details)
        case Row.Kind.SHARED_CLICK:
            pressed = _press(row.details)
            return pressed[0].lower() + pressed[1:]
        case _:
            return row.kind.replace("_", " ")


def best_play(plays: list[Row]) -> Row:
    """The play that got the furthest through its video."""

    def reached(play: Row) -> tuple[bool, float, float]:
        furthest = float(play.details.get("furthest") or 0.0)
        length = play.details.get("length")
        return reached_the_end(play.details), furthest / length if length else 0.0, furthest

    return max(plays, key=reached)


def why_not_played(rows: list[Row]) -> Row | None:
    """The last thing that went wrong with a shared video nobody played, from its rows, newest
    first."""
    wrong = (Row.Kind.SHARED_FAILED, Row.Kind.SHARED_PRESSED)
    return next((one for one in rows if one.kind in wrong), None)


def play_briefly(said: dict[str, Any]) -> str:
    """A play in the app, and only how far it got."""
    video = file_name(said)
    if not moved(said):
        return f"Pressed play on {video}, but it never started"
    far = "the end" if reached_the_end(said) else played_to(said)
    return f"Played {video} to {far}{', started by itself' if said.get('auto') else ''}"


def tried_to_save(kind: str, said: dict[str, Any]) -> bool:
    """Whether it is a right-click or long press on a video whose save menu the app keeps off."""
    return kind == Row.Kind.MENU_OPENED and bool(said.get("blocked")) and said.get("on") == "video"


def moved(said: dict[str, Any]) -> bool:
    """Whether a play really played. One from before `started` was kept did."""
    return said.get("started") is not False


def reached_the_end(said: dict[str, Any]) -> bool:
    """Whether a play came to the end, or so near it that its last moment was not reported."""
    length = float(said.get("length") or 0.0)
    near = length > 0 and (said.get("furthest") or 0.0) >= length - NEAR_END
    return bool(said.get("ended")) or near


def played_to(said: dict[str, Any]) -> str:
    """How far a play's details say it got: "0:12 of 0:22"."""
    furthest = clock(said.get("furthest") or 0.0)
    length = said.get("length")
    return f"{furthest} of {clock(length)}" if length else furthest


def clock(seconds: float) -> str:
    """0:12, 1:05: how a video's place is said."""
    whole = int(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


def duration(length: timedelta) -> str:
    """12 min 4 s, 3 h 12 min, 2 d 5 h."""
    seconds = max(int(length.total_seconds()), 0)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    if days:
        return f"{days} d {hours} h" if hours else f"{days} d"
    if hours:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    if minutes:
        return f"{minutes} min {seconds} s" if seconds else f"{minutes} min"
    return f"{seconds} s"


def _a(device: str) -> str:
    return f"a {device}" if device else "a device"
