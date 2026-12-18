"""Product videos: the gallery videos the photo picker picks off the page are kept with the
job, as files with a few frames, or as links with a first frame when no file can be had.
Through the chat, with the picker's picked players set by the test."""

import dataclasses
import io
import json
import logging
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import PIL.Image
import pytest
import yt_dlp
from django.conf import settings
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from werkzeug import Request, Response

from adforge import file_store
from chat.models import Session
from gateway.fake import FakeModel, turn
from jobs import product_videos, work
from jobs.library import PictureLabel, ProductOnly, add_to_library, library_of
from jobs.models import Job, ProductVideo
from jobs.notices import warnings_for_ad
from jobs.work import PageRead, Picked

from .conftest import (
    PUBLIC_ADDRESS,
    READABLE,
    SHAMPOO_PHOTO_PATH,
    FakeDns,
    FakeFirecrawl,
    paid_for,
    picture,
    results_of,
    shop_owner,
)

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("producer_starts_page_read"),
]

POSTER = picture(320, 180, (30, 90, 160), format="JPEG")


@pytest.fixture(scope="module")
def tiny_mp4(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """A real two-second video, 64 by 96 px."""
    made = tmp_path_factory.mktemp("video") / "tiny.mp4"
    subprocess.run(
        [settings.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=64x96:rate=25"]
        + ["-t", "2", "-pix_fmt", "yuv420p", str(made)],
        check=True,
    )
    return made.read_bytes()


@pytest.fixture
def picks_videos(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[dict[str, Any]]]:
    """The video players the picker picks, as the page script lists them: a test fills it."""
    players: list[dict[str, Any]] = []
    picking = work.pick_photos

    def picks(job: Job, read: PageRead) -> Picked:
        return dataclasses.replace(picking(job, read), videos=tuple(players))

    monkeypatch.setattr(work, "pick_photos", picks)
    yield players


def player(n: int, src: str, *, kind: str = "video", poster: str = "") -> dict[str, Any]:
    """A video player as the page script numbers it."""
    return {
        "n": n,
        "kind": kind,
        "src": src,
        "poster": poster,
        "x": 0,
        "y": 400,
        "w": 600,
        "h": 600,
        "vis": 1.0,
        "shown": True,
        "box": 3,
        "href": "",
        "aria": "",
        "autoplay": True,
        "loop": True,
        "muted": True,
        "controls": False,
    }


def read(fake_model: FakeModel, say: Callable[..., None], link: str, *, times: int = 1) -> None:
    for _ in range(times):
        fake_model.respond(
            "produce",
            turn(calls=[("read_page", {"link": link, "target_seconds": None})]),
            turn(says="Done."),
        )
        fake_model.respond("check_page", READABLE)
        say(f"Make an ad for {link}")


def warnings() -> list[str]:
    """What the job's notices said, oldest first."""
    return [warning["text"] for warning in warnings_for_ad(Job.objects.get())]


def is_jpeg_picture(key: str) -> bool:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as shown:
        shown.load()
        return shown.width > 0


def hls_stream(folder: Path, seconds: int) -> list[Path]:
    """Make a real stream of one-second pieces (HLS) in `folder`, `stream.m3u8` and its
    pieces, and give back the pieces in order."""
    subprocess.run(
        [settings.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=64x96:rate=25"]
        + ["-t", str(seconds), "-c:v", "libx264", "-g", "25", "-f", "hls", "-hls_time", "1"]
        + ["-hls_playlist_type", "vod", "-hls_segment_filename", str(folder / "piece%d.ts")]
        + [str(folder / "stream.m3u8")],
        check=True,
    )
    return sorted(folder.glob("piece*.ts"))


def test_a_picked_gallery_video_is_kept_with_its_first_frame_four_frames_and_length(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
) -> None:
    httpserver.expect_request("/cdn/videos/gallery.mp4").respond_with_data(
        tiny_mp4, content_type="video/mp4"
    )
    src = f"{firecrawl.shop}/cdn/videos/gallery.mp4"
    picks_videos.append(player(1, src))

    read(fake_model, say, shampoo_page_url)

    assert "Kept 1 product photo." in results_of("read_page")[0]
    (video,) = Job.objects.get().product.videos.all()
    assert (video.position, video.source_url, video.kind) == (1, src, "video")
    assert file_store.read(video.file) == tiny_mp4
    assert video.duration == pytest.approx(2.0, abs=0.1)
    assert is_jpeg_picture(video.first_frame)
    assert len(video.frames) == product_videos.FRAMES == 4
    assert all(is_jpeg_picture(frame) for frame in video.frames)
    # Spread over the video, so no two frames are the same picture.
    assert len({file_store.read(frame) for frame in video.frames}) == 4


def test_a_second_ad_reuses_the_page_photos_videos_and_library_already_read(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
) -> None:
    httpserver.expect_request("/cdn/videos/gallery.mp4").respond_with_data(
        tiny_mp4, content_type="video/mp4"
    )
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/gallery.mp4"))
    read(fake_model, say, shampoo_page_url)
    first = Job.objects.get()
    assert first.session is not None

    second = Job.start(first.session, target_seconds=30)
    fake_model.respond(
        "produce",
        turn(calls=[("read_page", {"link": shampoo_page_url, "target_seconds": 30})]),
        turn(says="Done."),
    )
    say("Make a second ad from the same page.")

    assert paid_for().count("check_page") == 1
    assert (first.number, second.number) == (1, 2)
    assert first.target_seconds is None and second.target_seconds == 30
    assert first.product == second.product == first.session.product
    assert second.product.page_text == first.product.page_text != ""
    assert list(second.product.photos.values_list("pk", flat=True)) == [
        first.product.photos.get().pk
    ]
    assert list(second.product.videos.values_list("pk", flat=True)) == [
        first.product.videos.get().pk
    ]
    original = library_of(first)[0]
    added = add_to_library(
        second,
        original.file,
        PictureLabel(kind="side", side="front", alone="yes", colour="amber", label="A cut-out."),
        ProductOnly(of=original.number),
    )
    assert library_of(first)[-1] == added


def test_videos_with_no_file_to_keep_are_kept_as_links_with_a_first_frame_when_one_is_had(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shop = firecrawl.shop
    monkeypatch.setattr(product_videos, "NEVER_ENDING_BYTES", len(tiny_mp4) - 1)
    monkeypatch.setattr(product_videos, "YOUTUBE_THUMBNAIL", f"{shop}/youtube/{{id}}/hqdefault.jpg")
    httpserver.expect_request("/youtube/abcDEF12345/hqdefault.jpg").respond_with_data(
        POSTER, content_type="image/jpeg"
    )
    httpserver.expect_request("/cdn/videos/big.mp4").respond_with_data(
        tiny_mp4, content_type="video/mp4"
    )
    httpserver.expect_request("/cdn/videos/big-poster.jpg").respond_with_data(
        POSTER, content_type="image/jpeg"
    )
    httpserver.expect_request("/cdn/videos/gone.mp4").respond_with_data("Not found", status=404)
    httpserver.expect_request("/cdn/videos/stream.m3u8").respond_with_data(
        "#EXTM3U\n", content_type="application/vnd.apple.mpegurl"
    )
    youtube = "https://www.youtube.com/embed/abcDEF12345?autoplay=1"
    picks_videos += [
        player(1, youtube, kind="iframe"),
        # Never ending: the poster stands in for its first frame.
        player(2, f"{shop}/cdn/videos/big.mp4", poster=f"{shop}/cdn/videos/big-poster.jpg"),
        player(3, f"{shop}/cdn/videos/gone.mp4"),
        player(4, f"{shop}/cdn/videos/stream.m3u8"),
        player(5, "blob:https://shop.example/1f2e3d"),
        # The same player listed twice is kept once.
        player(6, youtube, kind="iframe"),
    ]

    read(fake_model, say, shampoo_page_url)

    videos = list(Job.objects.get().product.videos.all())
    assert [(video.position, video.source_url) for video in videos] == [
        (1, youtube),
        (2, f"{shop}/cdn/videos/big.mp4"),
        (3, f"{shop}/cdn/videos/gone.mp4"),
        (4, f"{shop}/cdn/videos/stream.m3u8"),
        (5, "blob:https://shop.example/1f2e3d"),
    ]
    assert all(video.file == "" and video.frames == [] for video in videos)
    assert all(video.duration is None for video in videos)
    assert file_store.read(videos[0].first_frame) == POSTER
    assert file_store.read(videos[1].first_frame) == POSTER
    assert [video.first_frame for video in videos[2:]] == ["", "", ""]
    # The photos were kept as ever.
    assert "Kept 1 product photo." in results_of("read_page")[0]
    # The YouTube player, the one left out for never ending and the empty playlist, tried
    # as a stream and failing, are told; a dead link or a blob: link isn't a video.
    told = [text for text in warnings() if "video" in text]
    stream = f"{shop}/cdn/videos/stream.m3u8"
    (playlist,) = [text for text in told if text.startswith(f"Your page's video 4 ({stream})")]
    assert playlist.startswith(
        f"Your page's video 4 ({stream}) couldn't be downloaded from its player, so it is kept "
        "as its link: "
    )
    # Downloads finish concurrently, so any notice can arrive first.
    assert sorted(told) == sorted(
        [
            f"Your page's video 1 ({youtube}) is a YouTube player, which isn't downloaded, so it "
            "is kept as its link and thumbnail.",
            f"Your page's video 2 ({shop}/cdn/videos/big.mp4) couldn't be fetched whole, so it is "
            f"left out of the ad: {shop}/cdn/videos/big.mp4 is too big to be a product video, at "
            f"over {len(tiny_mp4) - 1:,} bytes.",
            playlist,
        ]
    )


def test_a_page_read_again_keeps_its_videos_once(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
) -> None:
    # The page's photo can't be used, so the page isn't read yet and is read again when asked.
    httpserver.expect_request(SHAMPOO_PHOTO_PATH).respond_with_data(
        "<html>Gone</html>", content_type="text/html"
    )
    httpserver.expect_request("/cdn/videos/gallery.mp4").respond_with_data(
        tiny_mp4, content_type="video/mp4"
    )
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/gallery.mp4"))
    link = httpserver.url_for("/products/detox-shampoo")

    read(fake_model, say, link)
    (first,) = Job.objects.get().product.videos.values_list("pk", flat=True)
    read(fake_model, say, link)

    assert len(results_of("read_page")) == 2
    # Only what the job doesn't have is added: the video kept the first time stays as it is.
    (again,) = Job.objects.get().product.videos.all()
    assert again.pk == first
    assert file_store.read(again.file) == tiny_mp4


def test_a_file_that_isnt_a_video_is_kept_as_a_link(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
) -> None:
    # Says it is a video, and isn't one ffmpeg can read.
    httpserver.expect_request("/cdn/videos/broken.mp4").respond_with_data(
        b"not a video at all", content_type="video/mp4"
    )
    picks_videos.append(player(1, f"{firecrawl.shop}/cdn/videos/broken.mp4"))

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    assert (video.file, video.first_frame, video.frames, video.duration) == ("", "", [], None)
    broken = f"{firecrawl.shop}/cdn/videos/broken.mp4"
    assert [text for text in warnings() if "video" in text] == [
        f"Your page's video 1 ({broken}) was fetched, but it isn't a video that can be read, so "
        "it is kept as its link."
    ]


def test_a_job_with_no_picked_videos_keeps_none(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
) -> None:
    read(fake_model, say, shampoo_page_url)

    assert "Kept 1 product photo." in results_of("read_page")[0]
    assert not ProductVideo.objects.exists()


def test_a_video_whose_link_cant_be_stored_is_left_out(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
) -> None:
    picks_videos += [
        player(1, "data:video/mp4;base64,AAAA"),
        player(2, f"{firecrawl.shop}/cdn/videos/{'a' * 2000}.mp4"),
        player(3, "blob:https://shop.example/1234"),
    ]

    read(fake_model, say, shampoo_page_url)

    assert "Kept 1 product photo." in results_of("read_page")[0]
    assert [video.source_url for video in ProductVideo.objects.all()] == [
        "blob:https://shop.example/1234"
    ]


def test_frames_never_reach_past_the_file(tmp_path: Path) -> None:
    assert product_videos.frame_times(2.0) == [0.25, 0.75, 1.25, 1.75]
    assert product_videos.first_frame_time(2.0) == 0.5
    assert product_videos.first_frame_time(0.4) == 0.2


def test_a_video_that_takes_too_long_to_fetch_is_left_out_and_the_owner_is_told(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(product_videos, "NEVER_ENDING_SECONDS", 0.5)

    def trickle(_: Request) -> Response:
        def chunks() -> Iterator[bytes]:
            # About 3 s in all, well past the half second allowed.
            for start in range(0, len(tiny_mp4), 200):
                time.sleep(0.1)
                yield tiny_mp4[start : start + 200]

        return Response(chunks(), content_type="video/mp4")

    httpserver.expect_request("/cdn/videos/live.mp4").respond_with_handler(trickle)
    live = f"{firecrawl.shop}/cdn/videos/live.mp4"
    picks_videos.append(player(1, live))

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    assert (video.source_url, video.file) == (live, "")
    assert [text for text in warnings() if "video" in text] == [
        f"Your page's video 1 ({live}) couldn't be fetched whole, so it is left out of the ad: "
        f"{live} took over 0.5 s to fetch as a product video."
    ]
    assert "Kept 1 product photo." in results_of("read_page")[0]


def test_a_pages_videos_are_fetched_at_the_same_time(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
) -> None:
    # Neither video is sent until both are asked for.
    both_asked = threading.Barrier(2, timeout=10)

    def video(_: Request) -> Response:
        both_asked.wait()
        return Response(tiny_mp4, content_type="video/mp4")

    for name in ("one", "two"):
        httpserver.expect_request(f"/cdn/videos/{name}.mp4").respond_with_handler(video)
        picks_videos.append(
            player(len(picks_videos) + 1, f"{firecrawl.shop}/cdn/videos/{name}.mp4")
        )

    read(fake_model, say, shampoo_page_url)

    videos = Job.objects.get().product.videos.order_by("position")
    # Fetched one after the other, neither would come and both would be kept as links.
    assert [bool(video.file) for video in videos] == [True, True]
    assert [file_store.read(video.file) for video in videos] == [tiny_mp4, tiny_mp4]


class FakeYtDlp:
    """yt-dlp, as `keep_video` drives it: hands back the video for each link in `serves`,
    and for any other logs and raises the error real yt-dlp gives a private video. A link
    in `trickles` comes a piece every tenth of a second for 3 s; one in `parts` reports
    each of its files (its picture, its sound) reaching so many bytes; one in `no_file`
    ends with no file, as yt-dlp does when it skips a download; one in `live` is a live
    stream of that live status, skipped when the options' match filter refuses it. Keeps
    every link it was handed and the options it was handed with."""

    def __init__(
        self,
        serves: dict[str, bytes],
        *,
        trickles: frozenset[str] = frozenset(),
        parts: dict[str, dict[str, int]] | None = None,
        no_file: frozenset[str] = frozenset(),
        live: dict[str, str] | None = None,
    ) -> None:
        self.serves = serves
        self.trickles = trickles
        self.parts = parts or {}
        self.no_file = no_file
        self.live = live or {}
        self.asked: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, options: dict[str, Any]) -> FakeYtDlp._Run:
        return FakeYtDlp._Run(self, options)

    class _Run:
        def __init__(self, fake: FakeYtDlp, options: dict[str, Any]) -> None:
            self.fake, self.options = fake, options

        def __enter__(self) -> FakeYtDlp._Run:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def _progress(self, filename: str, downloaded: int) -> None:
            for hook in self.options["progress_hooks"]:
                hook(
                    {"status": "downloading", "filename": filename, "downloaded_bytes": downloaded}
                )

        def extract_info(self, url: str, *, download: bool) -> dict[str, Any]:
            self.fake.asked.append((url, self.options))
            if url not in self.fake.serves:
                said = "ERROR: [Wistia] abc123: This video is private"
                self.options["logger"].error(said)
                raise yt_dlp.utils.DownloadError(said)
            # As most players report themselves: with no live status at all, unless live.
            found: dict[str, Any] = {"id": "v1"}
            if url in self.fake.live:
                status = self.fake.live[url]
                found |= {"is_live": status == "is_live", "live_status": status}
            refuses = self.options.get("match_filter")
            if refuses is not None and refuses(found, incomplete=False):
                return found
            if url in self.fake.trickles:
                for piece in range(30):
                    time.sleep(0.1)
                    self._progress("video.mp4.part", piece * 200)
            for filename, downloaded in self.fake.parts.get(url, {}).items():
                self._progress(filename, downloaded)
            if url in self.fake.no_file:
                return {"requested_downloads": [{"format_id": "hls-1080"}]}
            file = Path(self.options["outtmpl"].replace("%(ext)s", "mp4"))
            file.write_bytes(self.fake.serves[url])
            return {"requested_downloads": [{"filepath": str(file)}]}


@pytest.mark.parametrize("fallback_enabled", [False, True])
def test_an_embedded_player_is_downloaded_or_kept_as_its_link(
    fallback_enabled: bool,
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
    monkeypatch: pytest.MonkeyPatch,
    dns: FakeDns,
    caplog: pytest.LogCaptureFixture,
    sentry_events: list[dict[str, Any]],
    apify: Callable[[Callable[[httpx.Request], httpx.Response]], None],
    settings: Settings,
) -> None:
    settings.APIFY_TOKEN = ""
    failed: list[httpx.Request] = []

    def unavailable(request: httpx.Request) -> httpx.Response:
        failed.append(request)
        return httpx.Response(503)

    if fallback_enabled:
        apify(unavailable)
    for host in ("localhost", "player.vimeo.com", "fast.wistia.net"):
        dns.records[host] = PUBLIC_ADDRESS
    shop = firecrawl.shop
    monkeypatch.setattr(product_videos, "YOUTUBE_THUMBNAIL", f"{shop}/youtube/{{id}}/hqdefault.jpg")
    httpserver.expect_request("/youtube/abcDEF12345/hqdefault.jpg").respond_with_data(
        POSTER, content_type="image/jpeg"
    )
    httpserver.expect_request("/wistia-poster.jpg").respond_with_data(
        POSTER, content_type="image/jpeg"
    )
    vimeo = "https://player.vimeo.com/video/134695542?h=1a2b"
    wistia = "https://fast.wistia.net/embed/iframe/abc123"
    youtube = "https://www.youtube.com/embed/abcDEF12345?autoplay=1"
    fake = FakeYtDlp({vimeo: tiny_mp4})
    monkeypatch.setattr(yt_dlp, "YoutubeDL", fake)
    picks_videos += [
        player(1, vimeo, kind="iframe"),
        player(2, wistia, kind="iframe", poster=f"{shop}/wistia-poster.jpg"),
        player(3, youtube, kind="iframe"),
    ]

    read(fake_model, say, shampoo_page_url)

    one, two, three = Job.objects.get().product.videos.order_by("position")
    # Vimeo: a normal page video, kept with its file, length and frames, and watched.
    assert (one.kind, one.source_url, bool(one.file)) == ("iframe", vimeo, True)
    assert file_store.read(one.file) == tiny_mp4
    assert one.duration == pytest.approx(2.0, abs=0.1)
    assert is_jpeg_picture(one.first_frame)
    assert len(one.frames) == 4
    assert one.watched is not None
    # Wistia wouldn't download: kept as its link and still.
    assert (two.kind, two.source_url, two.file, two.frames) == ("iframe", wistia, "", [])
    assert file_store.read(two.first_frame) == POSTER
    # YouTube is never handed to yt-dlp: its link and thumbnail.
    assert (three.kind, three.source_url, three.file) == ("iframe", youtube, "")
    assert file_store.read(three.first_frame) == POSTER
    assert [url for url, _ in fake.asked] == [vimeo, wistia] or [url for url, _ in fake.asked] == [
        wistia,
        vimeo,
    ]
    # Fetched as the page shows it: from the product page, as an mp4 (its formats:
    # test_a_players_video_is_its_best_up_to_720p_with_sound).
    for _, options in fake.asked:
        assert options["http_headers"]["Referer"] == shampoo_page_url
        assert options["merge_output_format"] == "mp4"
        # A single file that isn't an mp4 (a webm) is made one too.
        assert {"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"} in options["postprocessors"]
        # yt-dlp merges the picture and the sound with the app's ffmpeg, found as a file.
        assert Path(options["ffmpeg_location"]).is_file()
    assert len(failed) == int(fallback_enabled)
    if fallback_enabled:
        assert failed[0].url.path == "/v2/acts/streamers~youtube-scraper/runs"
    wistia_failure = (
        f"Your page's video 2 ({wistia}) couldn't be downloaded from its player, so it is "
        "kept as its link: ERROR: [Wistia] abc123: This video is private"
    )
    youtube_notice = (
        f"Your page's video 3 ({youtube}) wasn't fetched by the download service: "
        "streamers~youtube-scraper answered HTTP 503. It is kept as its link."
        if fallback_enabled
        else f"Your page's video 3 ({youtube}) is a YouTube player, which isn't downloaded, so "
        "it is kept as its link and thumbnail."
    )
    assert sorted(text for text in warnings() if "video" in text) == sorted(
        [wistia_failure, youtube_notice]
    )
    # The notice is the failure's one report: yt-dlp's own error line is no error of the
    # app's, so isn't sent to Sentry a second time.
    assert not [line for line in caplog.records if line.levelno >= logging.ERROR]
    # An unavailable fallback reaches Sentry alongside Wistia's failure.
    sent = [event.get("message") or event["logentry"]["message"] for event in sentry_events]
    expected = [f"page_video: {wistia_failure}"]
    if fallback_enabled:
        expected.append(f"video_fallback_failed: {youtube_notice}")
    assert sorted(text for text in sent if "video" in text) == sorted(expected)


def test_a_player_that_takes_too_long_to_download_is_kept_as_its_link_and_told(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
    monkeypatch: pytest.MonkeyPatch,
    dns: FakeDns,
) -> None:
    for host in ("localhost", "fast.wistia.net"):
        dns.records[host] = PUBLIC_ADDRESS
    monkeypatch.setattr(product_videos, "NEVER_ENDING_SECONDS", 0.5)
    live = "https://fast.wistia.net/embed/iframe/live1"
    monkeypatch.setattr(
        yt_dlp, "YoutubeDL", FakeYtDlp({live: tiny_mp4}, trickles=frozenset({live}))
    )
    picks_videos.append(player(1, live, kind="iframe"))

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    assert (video.source_url, video.file) == (live, "")
    assert [text for text in warnings() if "video" in text] == [
        f"Your page's video 1 ({live}) couldn't be downloaded from its player, so it is kept "
        f"as its link: {live} took over 0.5 s to download as a product video."
    ]
    assert "Kept 1 product photo." in results_of("read_page")[0]


def test_a_player_at_a_private_address_is_never_downloaded(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
    monkeypatch: pytest.MonkeyPatch,
    dns: FakeDns,
) -> None:
    dns.records["localhost"] = PUBLIC_ADDRESS
    dns.records["player.inside.example"] = "10.0.0.5"
    inside = "http://player.inside.example/embed/1"
    fake = FakeYtDlp({inside: tiny_mp4})
    monkeypatch.setattr(yt_dlp, "YoutubeDL", fake)
    picks_videos.append(player(1, inside, kind="iframe"))

    read(fake_model, say, shampoo_page_url)

    assert fake.asked == []
    (video,) = Job.objects.get().product.videos.all()
    assert (video.source_url, video.file) == (inside, "")
    assert [text for text in warnings() if "video" in text] == [
        f"Your page's video 1 ({inside}) couldn't be downloaded from its player, so it is kept "
        f"as its link: {inside} leads to a private network address, which is never fetched."
    ]


def test_a_player_too_big_to_download_is_kept_as_its_link_and_told(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
    monkeypatch: pytest.MonkeyPatch,
    dns: FakeDns,
) -> None:
    for host in ("localhost", "player.vimeo.com"):
        dns.records[host] = PUBLIC_ADDRESS
    monkeypatch.setattr(product_videos, "NEVER_ENDING_BYTES", 1000)
    big = "https://player.vimeo.com/video/1"
    # Its picture and its sound each come under the cap, and over it together.
    parts = {big: {"video.f1.mp4.part": 600, "video.f2.m4a.part": 600}}
    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYtDlp({big: tiny_mp4}, parts=parts))
    picks_videos.append(player(1, big, kind="iframe"))

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    assert (video.source_url, video.file) == (big, "")
    assert [text for text in warnings() if "video" in text] == [
        f"Your page's video 1 ({big}) couldn't be downloaded from its player, so it is kept "
        f"as its link: {big} is too big to be a product video, at over 1,000 bytes."
    ]


def test_a_player_that_yt_dlp_gives_no_file_for_is_kept_as_its_link_and_told(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
    monkeypatch: pytest.MonkeyPatch,
    dns: FakeDns,
) -> None:
    for host in ("localhost", "player.vimeo.com"):
        dns.records[host] = PUBLIC_ADDRESS
    skipped = "https://player.vimeo.com/video/2"
    fake = FakeYtDlp({skipped: tiny_mp4}, no_file=frozenset({skipped}))
    monkeypatch.setattr(yt_dlp, "YoutubeDL", fake)
    picks_videos.append(player(1, skipped, kind="iframe"))

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    assert (video.source_url, video.file) == (skipped, "")
    assert [text for text in warnings() if "video" in text] == [
        f"Your page's video 1 ({skipped}) couldn't be downloaded from its player, so it is "
        "kept as its link: yt-dlp gave back no file."
    ]
    assert "Kept 1 product photo." in results_of("read_page")[0]


def test_a_downloaded_file_that_isnt_a_video_is_kept_as_its_link_and_told(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    dns: FakeDns,
) -> None:
    for host in ("localhost", "player.vimeo.com"):
        dns.records[host] = PUBLIC_ADDRESS
    broken = "https://player.vimeo.com/video/3"
    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYtDlp({broken: b"not a video at all"}))
    picks_videos.append(player(1, broken, kind="iframe"))

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    assert (video.source_url, video.file, video.frames) == (broken, "", [])
    assert [text for text in warnings() if "video" in text] == [
        f"Your page's video 1 ({broken}) was fetched, but it isn't a video that can be read, so "
        "it is kept as its link."
    ]


@pytest.mark.parametrize("status", ["is_live", "is_upcoming"])
def test_a_live_player_is_never_downloaded_and_is_told(
    status: str,
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
    monkeypatch: pytest.MonkeyPatch,
    dns: FakeDns,
) -> None:
    for host in ("localhost", "player.vimeo.com"):
        dns.records[host] = PUBLIC_ADDRESS
    # Recorded by ffmpeg until it ends, with no progress told on the way: never fetched.
    live = "https://player.vimeo.com/video/4"
    fake = FakeYtDlp({live: tiny_mp4}, live={live: status})
    monkeypatch.setattr(yt_dlp, "YoutubeDL", fake)
    picks_videos.append(player(1, live, kind="iframe"))

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    assert (video.source_url, video.file) == (live, "")
    assert [text for text in warnings() if "video" in text] == [
        f"Your page's video 1 ({live}) couldn't be downloaded from its player, so it is kept "
        "as its link: it is a live stream, which can't be fetched whole."
    ]


def test_an_embedded_player_with_no_link_is_kept_quietly(
    fake_model: FakeModel,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tiny_mp4: bytes,
    monkeypatch: pytest.MonkeyPatch,
    dns: FakeDns,
) -> None:
    dns.records["localhost"] = PUBLIC_ADDRESS
    fake = FakeYtDlp({})
    monkeypatch.setattr(yt_dlp, "YoutubeDL", fake)
    # A player drawn from inside the page has no link of its own: nothing to download.
    picks_videos.append(player(1, "", kind="iframe", poster=f"{firecrawl.shop}/p.jpg"))

    read(fake_model, say, shampoo_page_url)

    assert fake.asked == []
    (video,) = Job.objects.get().product.videos.all()
    assert (video.source_url, video.file) == ("", "")
    assert [text for text in warnings() if "video" in text] == []


@pytest.mark.parametrize(
    ("formats", "picked"),
    [
        # A player with its picture and sound apart: the best picture up to 720p, and sound.
        (
            [
                {"format_id": "v1080", "height": 1080, "vcodec": "avc1", "acodec": "none"},
                {"format_id": "v720", "height": 720, "vcodec": "avc1", "acodec": "none"},
                {"format_id": "v360", "height": 360, "vcodec": "avc1", "acodec": "none"},
                {"format_id": "a", "vcodec": "none", "acodec": "mp4a"},
            ],
            "v720+a",
        ),
        # One file each, with sound: the best up to 720p.
        (
            [
                {"format_id": "f1080", "height": 1080, "vcodec": "avc1", "acodec": "mp4a"},
                {"format_id": "f480", "height": 480, "vcodec": "avc1", "acodec": "mp4a"},
            ],
            "f480",
        ),
        # A plain file a site gives no height for, as yt-dlp's reader of any page finds it.
        ([{"format_id": "mp4", "ext": "mp4"}], "mp4"),
    ],
)
def test_a_players_video_is_its_best_up_to_720p_with_sound(
    formats: list[dict[str, Any]], picked: str
) -> None:
    for each in formats:
        each.setdefault("url", f"https://player.example/{each['format_id']}")
        each.setdefault("ext", "mp4")
        each.setdefault("protocol", "https")
    found = {"id": "v1", "title": "Video", "formats": formats, "extractor": "generic"}
    found |= {"extractor_key": "Generic", "webpage_url": "https://player.example/v1"}
    options = {"format": product_videos._PLAYER_FORMAT, "quiet": True, "simulate": True}
    with yt_dlp.YoutubeDL(options) as downloader:
        chosen = downloader.process_ie_result(found, download=True)
    assert chosen["format_id"] == picked


@pytest.mark.real_ffmpeg
def test_a_players_file_that_isnt_an_mp4_is_kept_as_one(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tmp_path: Path,
) -> None:
    # Real yt-dlp, reading a plain webm file as it reads a player it has no reader of its own
    # for.
    webm = tmp_path / "clip.webm"
    subprocess.run(
        [settings.FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=64x96:rate=25"]
        + ["-f", "lavfi", "-i", "sine", "-t", "2", "-c:v", "libvpx-vp9", "-c:a", "libopus"]
        + [str(webm)],
        check=True,
    )
    httpserver.expect_request("/player/clip.webm").respond_with_data(
        webm.read_bytes(), content_type="video/webm"
    )
    src = f"{firecrawl.shop}/player/clip.webm"
    picks_videos.append(player(1, src, kind="iframe"))

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    assert video.file.endswith(".mp4")
    assert file_store.read(video.file)[4:8] == b"ftyp"
    assert video.duration == pytest.approx(2.0, abs=0.2)
    assert len(video.frames) == 4


@pytest.mark.real_ffmpeg
def test_a_player_whose_stream_misses_a_piece_is_kept_as_its_link_and_told(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tmp_path: Path,
) -> None:
    # Real yt-dlp, reading a stream of pieces (HLS) one of whose pieces is gone.
    pieces = hls_stream(tmp_path, 6)
    assert len(pieces) >= 4
    httpserver.expect_request("/player/stream.m3u8").respond_with_data(
        (tmp_path / "stream.m3u8").read_text(), content_type="application/vnd.apple.mpegurl"
    )
    gone = pieces[2].name
    for piece in pieces:
        found = httpserver.expect_request(f"/player/{piece.name}")
        if piece.name == gone:
            found.respond_with_data("Not found", status=404)
        else:
            found.respond_with_data(piece.read_bytes(), content_type="video/mp2t")
    src = f"{firecrawl.shop}/player/stream.m3u8"
    picks_videos.append(player(1, src, kind="iframe"))

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    assert (video.source_url, video.file) == (src, "")
    (told,) = [text for text in warnings() if "video" in text]
    assert told.startswith(
        f"Your page's video 1 ({src}) couldn't be downloaded from its player, so it is kept as "
        "its link: "
    )


@pytest.fixture
def job(db: None) -> Job:
    return Job.start(Session.objects.create(owner=shop_owner()))


@pytest.fixture
def apify(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> Callable[[Callable[[httpx.Request], httpx.Response]], None]:
    def install(answer: Callable[[httpx.Request], httpx.Response]) -> None:
        settings.APIFY_TOKEN = "fake-apify-token"
        client = httpx.Client

        def mocked_client(**kwargs: Any) -> httpx.Client:
            if kwargs.get("headers", {}).get("Authorization") == "Bearer fake-apify-token":
                kwargs["transport"] = httpx.MockTransport(answer)
            return client(**kwargs)

        monkeypatch.setattr(httpx, "Client", mocked_client)

    return install


def test_youtube_fallback_keeps_a_video_for_the_watcher(
    job: Job,
    tiny_mp4: bytes,
    httpserver: HTTPServer,
    apify: Callable[[Callable[[httpx.Request], httpx.Response]], None],
) -> None:
    src = "https://www.youtube-nocookie.com/embed/AbCd1234_xyz"
    watch_url = "https://www.youtube.com/watch?v=AbCd1234_xyz"
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST" and request.url.path.endswith("/runs"):
            dataset = "length" if "youtube-scraper" in request.url.path else "video"
            return httpx.Response(
                201, json={"data": {"status": "SUCCEEDED", "defaultDatasetId": dataset}}
            )
        if request.url.path == "/v2/datasets/length/items":
            return httpx.Response(200, json=[{"duration": "0:02"}])
        if request.url.path == "/v2/datasets/video/items":
            return httpx.Response(
                200,
                json=[
                    {
                        "downloadedFileUrl": "https://api.apify.com/v2/key-value-stores/abc/records/video"
                    }
                ],
            )
        if request.url.path == "/v2/key-value-stores/abc/records/video":
            return httpx.Response(200, content=tiny_mp4)
        raise AssertionError(request.url)

    apify(answer)
    httpserver.expect_request("/poster.jpg").respond_with_data(POSTER, content_type="image/jpeg")
    video = product_videos.keep_video(
        job,
        1,
        player(1, src, kind="iframe", poster=httpserver.url_for("/poster.jpg")),
        "https://shop.example/p",
    )

    assert video.file.endswith(".mp4")
    assert video.duration == pytest.approx(2.0, abs=0.2)
    assert file_store.read(video.file) == tiny_mp4
    assert len(video.frames) == product_videos.FRAMES
    length, download = [request for request in requests if request.method == "POST"]
    assert length.url.path == "/v2/acts/streamers~youtube-scraper/runs"
    assert download.url.path == "/v2/acts/streamers~youtube-video-downloader/runs"
    assert float(length.url.params["maxTotalChargeUsd"]) == 0.05
    assert float(download.url.params["maxTotalChargeUsd"]) == 0.06
    assert json.loads(length.content) == {"startUrls": [{"url": watch_url}], "maxResults": 1}
    assert json.loads(download.content) == {
        "videos": [{"url": watch_url}],
        "preferredQuality": "720p",
        "preferredFormat": "mp4",
        "storeInKVStore": True,
    }
    assert [notice["kind"] for notice in warnings_for_ad(job)] == ["video_fallback_used"]


def test_youtube_fallback_caps_parallel_downloads_and_skips_videos_past_the_watch_limit(
    job: Job,
    httpserver: HTTPServer,
    settings: Settings,
    apify: Callable[[Callable[[httpx.Request], httpx.Response]], None],
) -> None:
    settings.WATCH_PAGE_VIDEO_MOST_SECONDS = 1_200
    starts: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/acts/streamers~youtube-scraper/runs":
            video = json.loads(request.content)["startUrls"][0]["url"]
            dataset = "long" if "toolong" in video else "short"
            return httpx.Response(
                201, json={"data": {"status": "SUCCEEDED", "defaultDatasetId": dataset}}
            )
        if request.url.path == "/v2/datasets/short/items":
            return httpx.Response(200, json=[{"duration": "12:00"}])
        if request.url.path == "/v2/datasets/long/items":
            return httpx.Response(200, json=[{"duration": "20:01"}])
        if request.url.path == "/v2/acts/streamers~youtube-video-downloader/runs":
            starts.append(request)
            # The actor may have billed before giving an error. The cap is still reserved.
            return httpx.Response(503)
        raise AssertionError(request.url)

    apify(answer)
    httpserver.expect_request("/poster.jpg").respond_with_data(POSTER, content_type="image/jpeg")
    picked = [
        player(
            position,
            f"https://www.youtube.com/embed/{video_id}",
            kind="iframe",
            poster=httpserver.url_for("/poster.jpg"),
        )
        for position, video_id in enumerate(
            ("toolong", "justfine01", "justfine02", "justfine03"), 1
        )
    ]
    videos = product_videos.save_videos(job, picked, page_url="https://shop.example/p")

    assert [video.file for video in videos] == ["", "", "", ""]
    assert all(video.first_frame for video in videos)
    assert [request.url.params["maxTotalChargeUsd"] for request in starts] == ["0.95", "0.95"]
    assert all(
        "toolong" not in json.loads(request.content)["videos"][0]["url"] for request in starts
    )
    told = warnings_for_ad(Job.objects.get(pk=job.pk))
    left_out = [notice["text"] for notice in told if notice["kind"] == "video_fallback_left_out"]
    assert len(left_out) == 2
    assert any("1201 s long, over the 1200 s" in message for message in left_out)
    assert any("would exceed the $2 page allowance" in message for message in left_out)

    # A replacement page gets its own allowance even when the app keeps the same Product.
    replacement = player(
        5,
        "https://www.youtube.com/embed/replacement",
        kind="iframe",
        poster=httpserver.url_for("/poster.jpg"),
    )
    product_videos.save_videos(job, [replacement], page_url="https://shop.example/other")
    assert [request.url.params["maxTotalChargeUsd"] for request in starts] == [
        "0.95",
        "0.95",
        "0.95",
    ]

    # Returning to the first page keeps its previous reservations, including across fragments.
    original = dict(replacement, src="https://www.youtube.com/embed/newonoldpage")
    product_videos.save_videos(job, [original], page_url="https://shop.example/p#demo")
    assert len(starts) == 3


@pytest.mark.real_ffmpeg
def test_a_video_players_whole_stream_is_downloaded_with_its_length_and_frames(
    httpserver: HTTPServer, job: Job, tmp_path: Path
) -> None:
    # Real yt-dlp, reading a <video> player's stream of pieces (HLS) rather than a file.
    pieces = hls_stream(tmp_path, 4)
    httpserver.expect_request("/cdn/videos/stream.m3u8").respond_with_data(
        (tmp_path / "stream.m3u8").read_text(), content_type="application/vnd.apple.mpegurl"
    )
    for piece in pieces:
        httpserver.expect_request(f"/cdn/videos/{piece.name}").respond_with_data(
            piece.read_bytes(), content_type="video/mp2t"
        )
    src = httpserver.url_for("/cdn/videos/stream.m3u8")

    video = product_videos.keep_video(job, 1, player(1, src), httpserver.url_for("/products/x"))

    assert (video.source_url, video.kind) == (src, "video")
    assert file_store.read(video.file)[4:8] == b"ftyp"
    assert video.duration == pytest.approx(4.0, abs=0.3)
    assert is_jpeg_picture(video.first_frame)
    assert len(video.frames) == product_videos.FRAMES
    assert warnings() == []


class PlayerFiles:
    """`_player_file` stood in for: keeps each link it was handed, and gives back the file
    `FETCHED` without fetching anything."""

    FETCHED = Path("player-video.mp4")

    def __init__(self) -> None:
        self.asked: list[str] = []

    def __call__(self, job: Job, position: int, src: str, page_url: str, folder: Path) -> Path:
        self.asked.append(src)
        return self.FETCHED


@pytest.mark.parametrize(
    ("path", "content_type", "as_stream"),
    [
        # Known by its content type alone, either of the two HLS names.
        ("/media/abc", "application/vnd.apple.mpegurl", True),
        ("/media/abc", "application/x-mpegURL", True),
        # Known by its path, whatever the case and with a query, served as plain text.
        ("/media/Stream.M3U8", "text/plain", True),
        # A web page is no video and no stream.
        ("/media/abc", "text/html", False),
    ],
)
def test_a_video_players_stream_playlist_is_downloaded_as_a_players(
    httpserver: HTTPServer,
    job: Job,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    content_type: str,
    as_stream: bool,
) -> None:
    httpserver.expect_request(path).respond_with_data("#EXTM3U\n", content_type=content_type)
    src = httpserver.url_for(path) + "?token=1"
    players = PlayerFiles()
    monkeypatch.setattr(product_videos, "_player_file", players)

    found = product_videos._fetched(job, 1, ProductVideo.Kind.VIDEO, src, "", tmp_path)

    assert found == (PlayerFiles.FETCHED if as_stream else None)
    assert players.asked == ([src] if as_stream else [])


def test_a_video_players_file_or_dead_link_is_never_downloaded_as_a_stream(
    httpserver: HTTPServer, job: Job, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    httpserver.expect_request("/cdn/videos/clip.mp4").respond_with_data(
        b"mp4 bytes", content_type="video/mp4"
    )
    httpserver.expect_request("/cdn/videos/gone.m3u8").respond_with_data("Not found", status=404)
    players = PlayerFiles()
    monkeypatch.setattr(product_videos, "_player_file", players)

    file = product_videos._fetched(
        job, 1, ProductVideo.Kind.VIDEO, httpserver.url_for("/cdn/videos/clip.mp4"), "", tmp_path
    )
    dead = product_videos._fetched(
        job, 2, ProductVideo.Kind.VIDEO, httpserver.url_for("/cdn/videos/gone.m3u8"), "", tmp_path
    )

    assert file is not None and file.read_bytes() == b"mp4 bytes"
    assert dead is None
    assert players.asked == []
    assert warnings() == []


@pytest.mark.real_ffmpeg
def test_a_player_whose_stream_piece_fails_once_is_downloaded_whole(
    fake_model: FakeModel,
    httpserver: HTTPServer,
    firecrawl: FakeFirecrawl,
    shampoo_page_url: str,
    say: Callable[..., None],
    picks_videos: list[dict[str, Any]],
    tmp_path: Path,
) -> None:
    # Real yt-dlp, reading a stream of pieces (HLS) one of whose pieces fails once, as a
    # busy site's can, then comes.
    pieces = hls_stream(tmp_path, 6)
    httpserver.expect_request("/player/stream.m3u8").respond_with_data(
        (tmp_path / "stream.m3u8").read_text(), content_type="application/vnd.apple.mpegurl"
    )
    httpserver.expect_oneshot_request(f"/player/{pieces[2].name}").respond_with_data(
        "Busy", status=503
    )
    for piece in pieces:
        httpserver.expect_request(f"/player/{piece.name}").respond_with_data(
            piece.read_bytes(), content_type="video/mp2t"
        )
    picks_videos.append(player(1, f"{firecrawl.shop}/player/stream.m3u8", kind="iframe"))

    read(fake_model, say, shampoo_page_url)

    (video,) = Job.objects.get().product.videos.all()
    assert video.duration == pytest.approx(6.0, abs=0.3)
    assert [text for text in warnings() if "video" in text] == []
