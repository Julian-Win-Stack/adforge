"""Draw the words page as a transparent layer over an ad.

Write HTML and inline CSS. A timed element has data-start and/or data-end. Values are
seconds (such as "1.5") or refer to a cut, numbered from 1 ("cut:2:start",
"cut:2:end", "cut:2:start+0.25"). The element shows from its start up to its end,
excluding the end. Omitted bounds default to the ad's start and end.

CSS animations play from the start of the element they animate, or its closest timed
ancestor. For an entry transition, write the starting style on the element and the
ending style under [data-active]. The renderer adds data-active to timed elements
to start the transition and samples it on the ad's clock. Use keyframes for other
changes within an element's time. The canvas defaults to transparent.

Refer to named files by their file name, for example <img src="shop-logo.png">.
Use Inter, Cormorant Garamond and Archivo Black by font-family name. Use static
pictures. Scripts, event handlers, embedded pages and outside resources are refused.
"""

import asyncio
import io
import logging
import math
import mimetypes
import os
import re
import subprocess
import time
from base64 import b64decode
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup
from django.conf import settings
from PIL import Image
from playwright.async_api import Error as BrowserError
from playwright.async_api import Route, async_playwright
from tinycss2 import parse_component_value_list  # type: ignore[import-untyped]

from jobs.assembly import FONT_FILES, FONTS, FRAME_HEIGHT, FRAME_RATE, FRAME_WIDTH

logger = logging.getLogger(__name__)

DRAW_LIMIT_SECONDS = 180.0
DRAW_LIMIT_BYTES = 256 * 1024 * 1024
_DRAW_SPACE_PROBLEM = "Drawing the words page would use too much disk space."
_DRAW_OUTPUT_PROBLEM = "The words page could not be written to its output file."
# MOV copies the PNG packets and adds metadata and sample tables. Leave room for both
# the PNG input files and the output, including the per-frame sample table entries.
_MOV_HEADER_BYTES = 64 * 1024
_MOV_SAMPLE_BYTES = 128
_BROWSER_ENV = {"HOME", "LANG", "LC_ALL", "PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR"}
_ORIGIN = "https://words-page.invalid"
_PAGE_URL = f"{_ORIGIN}/"
_TIMING = re.compile(r"cut:([1-9][0-9]*):(start|end)([+][0-9]+(?:\.[0-9]+)?)?")
_DOM_ID = "data-words-page-item"
_CSP = (
    "default-src 'none'; img-src 'self'; font-src 'self'; style-src 'unsafe-inline'; "
    "script-src 'none'; base-uri 'none'; form-action 'none'"
)
_UNSAFE_TAGS = {"applet", "embed", "frame", "iframe", "object", "portal", "fencedframe"}
_MOVING_TAGS = {"audio", "video"}
_URL_ATTRS = {
    "action",
    "background",
    "cite",
    "data",
    "formaction",
    "href",
    "longdesc",
    "poster",
    "src",
    "xlink:href",
}
_CLOCK_CSS = """
@layer wordsPageClock {
    *, *::before, *::after {animation-play-state:paused!important;}
}
"""

_FONT_FILES = (
    *(
        (FONTS / FONT_FILES[name], "Inter", weight)
        for name, weight in (
            ("Inter Medium", 500),
            ("Inter SemiBold", 600),
            ("Inter Bold", 700),
            ("Inter ExtraBold", 800),
        )
    ),
    (FONTS.parent / "cormorant" / "CormorantGaramond.ttf", "Cormorant Garamond", "300 700"),
    (FONTS.parent / "archivo" / "ArchivoBlack-Regular.ttf", "Archivo Black", 400),
)

_BOOTSTRAP = """
document.addEventListener("securitypolicyviolation", event => {
    window.reportWordsPageResource(event.blockedURI);
});
"""

_SETUP_CLOCK = """
(intervals) => {
    const timed = new Map([...document.querySelectorAll("[data-words-page-item]")]
        .map(element => [element, intervals[Number(element.dataset.wordsPageItem)]]));
    const bounds = element => {
        while (element && !timed.has(element)) element = element.parentElement;
        return timed.get(element) ?? [0, Infinity];
    };

    // Snapshot both styles before the real clock can advance a transition.
    document.documentElement.getBoundingClientRect();
    for (const element of timed.keys()) element.setAttribute("data-active", "");
    document.documentElement.getBoundingClientRect();

    const animations = document.getAnimations().map(source => {
        const effect = source.effect;
        const target = effect.target;
        let animation = source;
        if (source instanceof CSSTransition) {
            // Keep entry transitions while disabling browser-triggered transitions on
            // timed elements. Their paint must stop immediately at the end of a window.
            animation = new Animation(new KeyframeEffect(target, effect.getKeyframes(), {
                ...effect.getTiming(), pseudoElement: effect.pseudoElement ?? undefined,
            }), document.timeline);
            source.cancel();
        }
        animation.pause();
        return [animation, bounds(target instanceof Element ? target : target?.element)[0]];
    });
    const authorOpacity = new Map();
    for (const element of timed.keys()) {
        const style = element.style;
        authorOpacity.set(element, [style.getPropertyValue("opacity"),
                                    style.getPropertyPriority("opacity")]);
        style.setProperty("transition-property", "none", "important");
    }
    const svgs = [...document.querySelectorAll("svg")].filter(svg => !svg.ownerSVGElement);
    for (const svg of svgs) svg.pauseAnimations();
    let previous = [];

    window.drawWordsClock = (second) => {
        const visibleState = [];
        for (const [element, [start, end]] of timed) {
            const hidden = second < start || second >= end;
            if (hidden !== previous[visibleState.length]) {
                // Group opacity covers the element's descendants and pseudo-elements,
                // including an author's inline visibility and opacity declarations.
                const [value, priority] = hidden ? ["0", "important"] : authorOpacity.get(element);
                element.style.setProperty("opacity", value, priority);
            }
            visibleState.push(hidden);
        }
        for (const [animation, start] of animations) {
            animation.currentTime = Math.max(0, second - start) * 1000;
            const timing = animation.effect.getComputedTiming();
            visibleState.push(timing.progress, timing.currentIteration);
        }
        for (const svg of svgs) svg.setCurrentTime(Math.max(0, second - bounds(svg)[0]));
        const changed = svgs.length > 0 ||
            visibleState.some((value, index) => value !== previous[index]);
        previous = visibleState;
        return changed;
    };
    return animations.length > 0 || svgs.length > 0;
}
"""


@dataclass(frozen=True)
class Cut:
    """A cut's start and end on the ad timeline, in seconds."""

    start: float
    end: float


@dataclass(frozen=True)
class Drawing[Value]:
    value: Value | None
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class _WordsPage:
    html: str
    intervals: tuple[tuple[float, float], ...]
    problems: tuple[str, ...]
    assets: Mapping[str, tuple[Path | bytes, str]]
    font_css: str


def frame_count(seconds: float, frame_rate: int) -> int:
    """Count the frame starts strictly before the ad's end."""
    if not math.isfinite(seconds) or seconds <= 0 or frame_rate <= 0:
        raise ValueError("The drawing needs a positive length and frame rate.")
    return int((Decimal(str(seconds)) * frame_rate).to_integral_value(rounding=ROUND_CEILING))


def _second(value: str, cuts: Sequence[Cut]) -> float:
    if matched := _TIMING.fullmatch(value):
        number, point, offset = matched.groups()
        index = int(number) - 1
        if index >= len(cuts):
            raise ValueError(f"There is no cut {number} on the ad's timeline.")
        cut = cuts[index]
        base = cut.start if point == "start" else cut.end
        return float(Decimal(str(base)) + Decimal(offset or "0"))
    try:
        return float(value)
    except ValueError:
        raise ValueError(f'The time "{value}" must be seconds or refer to a cut.') from None


def _css_addresses(tokens: Iterable[Any], *, use_strings: bool = False) -> Iterator[str]:
    after_import = False
    for token in tokens:
        if token.type in {"comment", "whitespace"}:
            continue
        if token.type == "url" or (token.type == "string" and (use_strings or after_import)):
            yield token.value
        children = getattr(token, "content", ())
        if token.type == "function":
            children = token.arguments
        if children:
            yield from _css_addresses(
                children,
                use_strings=token.type == "function"
                and token.lower_name in {"url", "image-set", "-webkit-image-set"},
            )
        after_import = token.type == "at-keyword" and token.lower_value == "import"


def _srcset_addresses(value: str) -> Iterator[str]:
    # A URL can contain commas (for example in data:). Its descriptor, when given,
    # ends at the next comma. A URL without a descriptor may end with a comma.
    while value := value.lstrip(" ,\t\n\f\r"):
        matched = re.match(r"[^\t\n\f\r ]+", value)
        assert matched is not None
        address = matched.group()
        yield address.rstrip(",")
        remainder = value[matched.end() :]
        value = remainder if address.endswith(",") else remainder.partition(",")[2]


def _asset_url(url: str) -> str:
    parsed = urlsplit(url)
    path = quote(unquote(parsed.path), safe="/")
    return parsed._replace(path=path, fragment="").geturl()


def _unlisted(address: str, allowed: Collection[str]) -> str | None:
    address = re.sub(r"[\r\n\t]", "", address).strip()
    if not address or address.startswith("#"):
        return None
    try:
        resolved = urljoin(_PAGE_URL, address)
        return _resource_problem(resolved) if _asset_url(resolved) not in allowed else None
    except ValueError:
        return "The words page names an invalid resource address."


def _prepare(
    html: str, seconds: float, cuts: Sequence[Cut], files: Mapping[str, bytes]
) -> _WordsPage:
    soup = BeautifulSoup(html, "html.parser")
    problems: list[str] = []
    assets, font_css = _files(files, problems)
    intervals: list[tuple[float, float]] = []
    for tag in soup.find_all(True):
        if tag.decomposed:
            continue
        if tag.name == "script":
            problems.append("The words page contains a script.")
            tag.decompose()
            continue
        if tag.name in _UNSAFE_TAGS | _MOVING_TAGS or (
            tag.name == "meta" and tag.has_attr("http-equiv")
        ):
            problems.append(f"The words page uses an unsupported <{tag.name}> element.")
            tag.decompose()
            continue
        # External styles and resource hints are outside inline CSS. Collect the address
        # before discarding the tag, since DNS hints need not make an HTTP request.
        if tag.name in {"link", "base"}:
            if address := tag.get("href"):
                problems.append(_resource_problem(str(address)))
            else:
                problems.append(f"The words page uses an unsupported <{tag.name}> element.")
            tag.decompose()
            continue
        for name, value in list(tag.attrs.items()):
            address = re.sub(r"[\r\t\n]", "", str(value)).strip().lower()
            if name.startswith("on") or (name in _URL_ATTRS and address.startswith("javascript:")):
                problems.append("The words page contains an inline script or event handler.")
                del tag[name]
                continue
            addresses: Iterable[str] = ()
            if name in _URL_ATTRS:
                addresses = (str(value),)
            elif name in {"srcset", "imagesrcset"}:
                addresses = _srcset_addresses(str(value))
            elif name == "style":
                addresses = _css_addresses(parse_component_value_list(str(value)))
            for resource in addresses:
                if issue := _unlisted(resource, assets):
                    problems.append(issue)
        if tag.name == "style":
            for resource in _css_addresses(parse_component_value_list(tag.get_text())):
                if issue := _unlisted(resource, assets):
                    problems.append(issue)
        if tag.name == "img":
            tag["loading"] = "eager"
        tag.attrs.pop(_DOM_ID, None)
        tag.attrs.pop("data-active", None)
        if tag.has_attr("data-start") or tag.has_attr("data-end"):
            start, end = 0.0, seconds
            try:
                start = (
                    _second(str(tag["data-start"]), cuts) if tag.has_attr("data-start") else start
                )
                end = _second(str(tag["data-end"]), cuts) if tag.has_attr("data-end") else end
                if not 0 <= start < end <= seconds:
                    raise ValueError("An element's start and end must be in order within the ad.")
            except ValueError as problem:
                problems.append(str(problem))
            tag[_DOM_ID] = str(len(intervals))
            intervals.append((start, end))

    # Pause CSS animations before the first paint, including ones that would finish
    # before the browser reports that resources have finished loading.
    style = soup.new_tag("style")
    style.string = _CLOCK_CSS
    if soup.html is not None:
        head = soup.html.head or soup.new_tag("head")
        if head.parent is None:
            soup.html.insert(0, head)
        head.insert(0, style)
    else:
        soup.insert(0, style)
    return _WordsPage(
        f"<!doctype html>{soup}", tuple(intervals), tuple(dict.fromkeys(problems)), assets, font_css
    )


def _resource_problem(address: str) -> str:
    try:
        parsed = urlsplit(address)
        if address.startswith("//") or parsed.scheme in {"https", "http", "ftp", "ws", "wss"}:
            if parsed.hostname != "words-page.invalid":
                return f"The words page tried to reach an internet address ({parsed.hostname})."
        scheme = address if address in {"file", "data", "blob"} else parsed.scheme
        if scheme and scheme not in {"http", "https"}:
            return f"The words page tried to open a resource using {scheme}:."
        name = unquote(parsed.path).lstrip("/")
        return f'The words page names a file that was not given ("{name}").'
    except ValueError:
        return "The words page names an invalid resource address."


def _files(
    files: Mapping[str, bytes], problems: list[str]
) -> tuple[dict[str, tuple[Path | bytes, str]], str]:
    assets: dict[str, tuple[Path | bytes, str]] = {}
    font_rules = []
    for number, (file, family, weight) in enumerate(_FONT_FILES):
        url = f"{_ORIGIN}/.font/{number}.ttf"
        assets[url] = (file, "font/ttf")
        font_rules.append(
            f'@font-face {{font-family:"{family}"; src:url("{url}"); font-weight:{weight};}}'
        )
    for name, data in files.items():
        if name in {"", ".", ".."} or "/" in name or "\\" in name:
            problems.append(f'The file "{name}" needs a name without a folder.')
            continue
        content_type, _ = mimetypes.guess_type(name)
        assets[f"{_ORIGIN}/{quote(name)}"] = (data, content_type or "application/octet-stream")

    return assets, "\n".join(font_rules)


def _checked_image(name: str, data: bytes) -> str | None:
    try:
        with Image.open(io.BytesIO(data)) as picture:
            if getattr(picture, "is_animated", False):
                return f'The words page picture "{name}" must be static.'
    except OSError, Image.DecompressionBombError:
        return f'The words page picture "{name}" could not be opened.'
    return None


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


async def _draw(
    source: _WordsPage,
    seconds: Iterable[float],
    folder: Path | None,
    deadline: float,
    byte_limit: int,
    problems: list[str],
) -> bytes | None:
    loaded: dict[str, bytes] = {}

    async def route_asset(route: Route) -> None:
        url = route.request.url
        if url == _PAGE_URL and route.request.is_navigation_request():
            await route.fulfill(
                content_type="text/html; charset=utf-8",
                headers={"Content-Security-Policy": _CSP},
                body=source.html.encode(),
            )
            return
        if (
            (asset := source.assets.get(_asset_url(url))) is not None
            and route.request.method == "GET"
            and route.request.resource_type in {"image", "font"}
        ):
            file, content_type = asset
            if url not in loaded:
                try:
                    data = file.read_bytes() if isinstance(file, Path) else file
                except OSError:
                    problems.append(
                        f'The words page file "{urlsplit(url).path[1:]}" could not be opened.'
                    )
                    await route.abort()
                    return
                if route.request.resource_type == "image":
                    name = unquote(urlsplit(url).path[1:])
                    if error := _checked_image(name, data):
                        problems.append(error)
                        await route.abort()
                        return
                loaded[url] = data
            await route.fulfill(content_type=content_type, body=loaded[url])
            return
        problems.append(_resource_problem(url))
        await route.abort()

    async with asyncio.timeout(_remaining(deadline)), async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            args=["--host-resolver-rules=MAP * ~NOTFOUND", "--disable-gpu"],
            chromium_sandbox=True,
            executable_path=os.environ.get("WORDS_PAGE_CHROMIUM"),
            timeout=_remaining(deadline) * 1000,
            env={name: os.environ[name] for name in _BROWSER_ENV if name in os.environ},
        )
        try:
            context = await browser.new_context(
                viewport={"width": FRAME_WIDTH, "height": FRAME_HEIGHT},
                service_workers="block",
                accept_downloads=False,
                offline=True,
            )
            await context.expose_function(
                "reportWordsPageResource",
                lambda address: problems.append(_resource_problem(address)),
            )
            await context.add_init_script(_BOOTSTRAP)
            await context.route("**/*", route_asset)
            page = await context.new_page()
            try:
                await page.goto(_PAGE_URL, wait_until="networkidle")
            except BrowserError:
                logger.warning("Could not load the words page", exc_info=True)
                problems.append("The words page could not load.")
                return None
            await page.add_style_tag(content=source.font_css)
            moving = await page.evaluate(_SETUP_CLOCK, source.intervals)
            await page.evaluate("() => document.fonts.ready.then(() => true)")
            await page.wait_for_load_state("networkidle")
            compositor = await context.new_cdp_session(page)
            await compositor.send(
                "Emulation.setDefaultBackgroundColorOverride",
                {"color": {"r": 0, "g": 0, "b": 0, "a": 0}},
            )
            frame = None
            input_bytes = 0
            last_visibility = None
            for number, second in enumerate(seconds):
                if problems:
                    return None
                visibility = tuple(start <= second < end for start, end in source.intervals)
                changed = False
                if moving or visibility != last_visibility:
                    changed = await page.evaluate(
                        "(second) => window.drawWordsClock(second)", second
                    )
                    last_visibility = visibility
                if frame is None or changed:
                    picture = await compositor.send(
                        "Page.captureScreenshot",
                        {"format": "png", "captureBeyondViewport": False, "optimizeForSpeed": True},
                    )
                    frame = b64decode(picture["data"])
                if folder is None:
                    return frame
                input_bytes += len(frame)
                if (
                    2 * input_bytes + _MOV_HEADER_BYTES + (number + 1) * _MOV_SAMPLE_BYTES
                    > byte_limit
                ):
                    raise ValueError(_DRAW_SPACE_PROBLEM)
                (folder / f"frame-{number:06d}.png").write_bytes(frame)
        finally:
            await browser.close()
    return None


def _render[Value](
    source: _WordsPage,
    seconds: Iterable[float],
    folder: Path | None,
    deadline: float,
    byte_limit: int,
    finish: Callable[[bytes | None], Value | None],
) -> Drawing[Value]:
    if source.problems:
        return Drawing(None, source.problems)
    problems: list[str] = []
    value = None
    try:
        frame = asyncio.run(_draw(source, seconds, folder, deadline, byte_limit, problems))
        if not problems:
            value = finish(frame)
    except TimeoutError, subprocess.TimeoutExpired:
        problems.append("Drawing the words page took too long.")
    except BrowserError, OSError, subprocess.CalledProcessError:
        logger.warning("Could not draw the words page", exc_info=True)
        problems.append("The words page could not be drawn for the whole length.")
    except ValueError as problem:
        problems.append(str(problem))
    return Drawing(value, tuple(dict.fromkeys(problems)))


def draw_words_frame(
    html: str,
    *,
    seconds: float,
    at: float,
    cuts: Sequence[Cut] = (),
    files: Mapping[str, bytes] | None = None,
    time_limit: float = DRAW_LIMIT_SECONDS,
) -> Drawing[bytes]:
    """Return the PNG of one frame with its alpha channel."""
    if not 0 <= at < seconds or not math.isfinite(seconds):
        return Drawing(None, ("The requested picture must be within the ad.",))
    deadline = time.monotonic() + time_limit
    return _render(
        _prepare(html, seconds, cuts, files or {}),
        (at,),
        None,
        deadline,
        DRAW_LIMIT_BYTES,
        lambda frame: frame,
    )


def draw_words_page(
    html: str,
    *,
    seconds: float,
    output: Path,
    frame_rate: int = FRAME_RATE,
    cuts: Sequence[Cut] = (),
    files: Mapping[str, bytes] | None = None,
    time_limit: float = DRAW_LIMIT_SECONDS,
    byte_limit: int = DRAW_LIMIT_BYTES,
) -> Drawing[Path]:
    """Draw a lossless RGBA PNG stream in a MOV file at output."""
    deadline = time.monotonic() + time_limit
    try:
        count = frame_count(seconds, frame_rate)
    except ValueError as problem:
        return Drawing(None, (str(problem),))
    source = _prepare(html, seconds, cuts, files or {})
    try:
        with TemporaryDirectory(prefix="words-page-", dir=output.parent) as directory:
            folder = Path(directory)
            return _render(
                source,
                (index / frame_rate for index in range(count)),
                folder,
                deadline,
                byte_limit,
                lambda _: _encode(folder, output, frame_rate, deadline, byte_limit),
            )
    except OSError:
        logger.warning("Could not create a temporary directory for the words page", exc_info=True)
        return Drawing(None, (*source.problems, _DRAW_OUTPUT_PROBLEM))


def _encode(folder: Path, output: Path, frame_rate: int, deadline: float, byte_limit: int) -> Path:
    candidate = folder / "words.mov"
    input_bytes = sum(frame.stat().st_size for frame in folder.glob("frame-*.png"))
    output_limit = byte_limit - input_bytes
    subprocess.run(
        [
            settings.FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-framerate",
            str(frame_rate),
            "-i",
            str(folder / "frame-%06d.png"),
            "-c:v",
            "copy",
            "-fs",
            str(output_limit),
            str(candidate),
        ],
        check=True,
        capture_output=True,
        timeout=_remaining(deadline),
    )
    if not input_bytes <= candidate.stat().st_size <= output_limit:
        raise ValueError(_DRAW_SPACE_PROBLEM)
    try:
        return candidate.replace(output)
    except OSError:
        logger.warning("Could not write the words page output file", exc_info=True)
        raise ValueError(_DRAW_OUTPUT_PROBLEM) from None
