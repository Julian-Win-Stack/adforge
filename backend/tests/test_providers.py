"""Our real picture and voice code, talking to stand-in services on this machine that reply
the way the real ones did on 2026-09-19 (docs/adr/0012-legacy/real-api-replies.md)."""

import base64
import io
import json
import socket
import threading
import time
import wave
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import httpx
import PIL.Image
import pytest
from pytest_django import Settings
from pytest_httpserver import HTTPServer
from werkzeug import Request, Response

from adforge import file_store, retry
from adforge import settings as app_settings
from adforge.retry import OutsideServiceDown
from adforge.settings import (
    azure_pictures_account,
    openai_account,
    openai_pictures_account,
    second_azure_account,
)
from chat.models import Session
from gateway import catalog, creatify_adapter, fal_adapter, gateway
from gateway.creatify_adapter import CreatifyProvider
from gateway.elevenlabs_adapter import ElevenLabsProvider
from gateway.fal_adapter import FalProvider
from gateway.gateway import (
    collect_clip,
    draw_picture,
    edit_picture,
    make_music,
    relight_picture,
    see_in_picture,
    segment_by_box,
    submit_broll_clip,
    take_turn,
    transcribe,
    upscale_picture,
    use_model,
)
from gateway.models import ModelCall
from gateway.openai_adapter import OpenAIProvider
from gateway.types import (
    BlockedBySafetyFilter,
    ClipFailed,
    MusicDownloadFailed,
    MusicRefused,
    NotSetUp,
    PictureQuality,
    ReferenceVideo,
    RefusedForMoney,
    RelightFailed,
    Said,
    SeeFailed,
    SegmentFailed,
    UpscaleFailed,
    Word,
)
from jobs import page
from jobs.models import Job
from jobs.notices import warnings_for_ad

from .conftest import openai_turn, picture, shop_owner
from .test_assembly import generate

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("azure_limit", "gpt_window"), [(0, 922_000), (300_000, 300_000), (2_000_000, 922_000)]
)
def test_the_producer_uses_its_opus_window_when_azure_sets_a_gpt_limit(
    settings: Settings, azure_limit: int, gpt_window: int
) -> None:
    settings.AZURE_OPENAI_MAX_INPUT_TOKENS = azure_limit

    assert catalog.max_input_tokens(catalog.PRODUCER_MODEL) == 936_000
    assert catalog.max_input_tokens("gpt-6.2-sol") == gpt_window


def wav(seconds: float) -> bytes:
    """Silence as a whole WAV file: 48 kHz, mono, 16-bit."""
    audio = io.BytesIO()
    with wave.open(audio, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(48_000)
        file.writeframes(b"\0\0" * round(seconds * 48_000))
    return audio.getvalue()


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> list[float]:
    """Every wait between tries, at the app's own delays, none of them waited."""
    settings.RETRY_DELAYS_SECONDS = app_settings.RETRY_DELAYS_SECONDS
    waits: list[float] = []
    monkeypatch.setattr(retry, "_sleep", waits.append)
    return waits


def test_a_wait_said_as_a_date_is_waited_until_then() -> None:
    later = (datetime.now(UTC) + timedelta(seconds=90)).replace(microsecond=0)

    before = datetime.now(UTC)
    wait = retry.retry_after({"retry-after": format_datetime(later, usegmt=True)})
    after = datetime.now(UTC)

    assert wait is not None
    assert (later - after).total_seconds() <= wait <= (later - before).total_seconds()


def test_a_date_said_with_no_zone_is_taken_as_gmt() -> None:
    wait = retry.retry_after({"retry-after": "Wed, 21 Oct 2015 07:28:00 -0000"})

    assert wait == 0.0


def test_elevenlabs_says_how_long_to_wait_when_busy(
    httpserver: HTTPServer, elevenlabs: ElevenLabsProvider, slept: list[float]
) -> None:
    key = file_store.save("speak_line.wav", wav(1.0))
    httpserver.expect_ordered_request("/v1/speech-to-text").respond_with_data(
        "busy", status=429, headers={"Retry-After": "7"}
    )
    httpserver.expect_ordered_request("/v1/speech-to-text").respond_with_json(
        heard(("mug", 0.1, 0.5))
    )

    with use_model(elevenlabs):
        transcribe(job=None, purpose="transcribe_line", audio_key=key)

    assert slept == [7.0]


def test_openai_text_says_how_long_to_wait_when_busy(
    httpserver: HTTPServer, settings: Settings, slept: list[float]
) -> None:
    settings.OPENAI_API_KEY = "sk-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")
    httpserver.expect_ordered_request("/v1/responses").respond_with_json(
        {"error": {"message": "Rate limit reached.", "code": "429"}},
        status=429,
        headers={"Retry-After": "9"},
    )
    httpserver.expect_ordered_request("/v1/responses").respond_with_json(openai_turn("Hello!"))

    with use_model(OpenAIProvider()):
        said = take_turn(
            session=Session.objects.create(owner=shop_owner()),
            purpose="produce",
            instructions="You are the producer.",
            conversation=[Said(by="user", text="Hi")],
            tools=[],
        )

    assert said.says == "Hello!"
    assert slept == [9.0]


def test_a_picture_is_made_from_other_pictures_through_openai(
    httpserver: HTTPServer, settings: Settings
) -> None:
    settings.OPENAI_API_KEY = "sk-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")
    settings.OPENAI_PICTURES_KEY = "sk-test"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/v1")
    portrait = file_store.save("portrait.png", picture(720, 1280, (180, 150, 120)))
    # As big as a phone takes them: the picture model is sent the whole photo, not a copy
    # shrunk for looking at.
    photo_content = picture(1600, 1200, (143, 170, 140), format="JPEG")
    photo = file_store.save("photo.jpg", photo_content)
    made = picture(1152, 2048, (200, 180, 160))
    sent: list[Request] = []

    def reply(request: Request) -> Response:
        sent.append(request)
        return Response(
            json.dumps(
                {
                    "created": 1_789_849_905,
                    "data": [{"b64_json": base64.b64encode(made).decode()}],
                    "usage": {
                        "input_tokens": 1_060,
                        "input_tokens_details": {"image_tokens": 1_000, "text_tokens": 60},
                        "output_tokens": 2_000,
                        "output_tokens_details": {"image_tokens": 2_000, "text_tokens": 0},
                        "total_tokens": 3_060,
                    },
                }
            ),
            content_type="application/json",
        )

    httpserver.expect_oneshot_request("/v1/images/edits", method="POST").respond_with_handler(reply)

    with use_model(OpenAIProvider()):
        key = edit_picture(
            job=None,
            purpose="make_starting_picture",
            prompt="She holds the mug up beside her face.",
            pictures=[portrait, photo],
        )

    (request,) = sent
    assert request.form.to_dict() == {
        "model": "gpt-image-2.5-sunburst",
        "prompt": "She holds the mug up beside her face.",
        "size": "1152x2048",
        "quality": "high",
    }
    assert [file.read() for file in request.files.getlist("image[]")] == [
        file_store.read(portrait),
        photo_content,
    ]
    # OpenAI refuses a picture sent without its type.
    assert [file.content_type for file in request.files.getlist("image[]")] == [
        "image/png",
        "image/jpeg",
    ]
    assert file_store.read(key) == made
    edited = ModelCall.objects.get()
    assert edited.handoff == {
        "prompt": "She holds the mug up beside her face.",
        "pictures": [portrait, photo],
    }
    # 60 text tokens at $5 a million, 1,000 picture tokens in at $8 and 2,000 out at $30.
    assert (edited.input_tokens, edited.output_tokens, edited.cost_usd) == (
        1_060,
        2_000,
        Decimal("0.068300"),
    )


def test_a_portrait_is_drawn_through_openai(httpserver: HTTPServer, settings: Settings) -> None:
    settings.OPENAI_API_KEY = "sk-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")
    settings.OPENAI_PICTURES_KEY = "sk-test"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/v1")
    portrait = picture(720, 1280, (180, 150, 120))
    httpserver.expect_oneshot_request(
        "/v1/images/generations",
        method="POST",
        json={
            "model": "gpt-image-2.5-sunburst",
            "prompt": "A potter in her thirties in a linen apron.",
            "size": "720x1280",
            "quality": "high",
        },
    ).respond_with_json(
        {
            "created": 1_789_849_905,
            "background": "opaque",
            "data": [
                {
                    "b64_json": base64.b64encode(portrait).decode(),
                    "revised_prompt": None,
                    "url": None,
                }
            ],
            "output_format": "png",
            "quality": "high",
            "size": "720x1280",
            "usage": {
                "input_tokens": 42,
                "input_tokens_details": {"image_tokens": 0, "text_tokens": 42},
                "output_tokens": 947,
                "output_tokens_details": {"image_tokens": 947, "text_tokens": 0},
                "total_tokens": 989,
            },
        }
    )

    with use_model(OpenAIProvider()):
        key = draw_picture(
            job=None, purpose="draw_person", prompt="A potter in her thirties in a linen apron."
        )

    assert key.endswith(".png")
    assert file_store.read(key) == portrait
    drawn = ModelCall.objects.get()
    # 42 text tokens at $5 a million and 947 picture tokens at $30 a million.
    assert (drawn.input_tokens, drawn.output_tokens, drawn.cost_usd) == (
        42,
        947,
        Decimal("0.028620"),
    )


@pytest.fixture
def elevenlabs(httpserver: HTTPServer, settings: Settings) -> ElevenLabsProvider:
    settings.ELEVENLABS_API_KEY = "elevenlabs-test-key"
    settings.ELEVENLABS_BASE_URL = httpserver.url_for("")
    return ElevenLabsProvider()


def heard(*words: tuple[str, float, float]) -> dict[str, Any]:
    """A transcript as ElevenLabs sends it: each word, with the spaces between them as
    entries of their own."""
    entries: list[dict[str, Any]] = []
    for text, start, end in words:
        if entries:
            entries.append({"text": " ", "type": "spacing", "start": start, "end": start})
        entries.append({"text": text, "type": "word", "start": start, "end": end, "logprob": 0})
    return {
        "language_code": "eng",
        "language_probability": 0.99,
        "text": " ".join(text for text, _, _ in words),
        "words": entries,
        "audio_duration_secs": 5.4,
        "transcription_id": "tr-1",
    }


def test_audio_is_transcribed_word_by_word_through_elevenlabs(
    httpserver: HTTPServer, elevenlabs: ElevenLabsProvider
) -> None:
    speech = wav(5.4)
    key = file_store.save("speak_line.wav", speech)
    sent: list[Request] = []
    reply = heard(("Hand-thrown,", 0.1, 0.7), ("holds", 0.8, 1.1), ("350", 1.2, 1.9))
    # A sound that isn't a word is left out: only what was said is kept.
    reply["words"].insert(0, {"text": "(breath)", "type": "audio_event", "start": 0, "end": 0.1})

    def replying(request: Request) -> Response:
        sent.append(request)
        return Response(json.dumps(reply), content_type="application/json")

    httpserver.expect_oneshot_request(
        "/v1/speech-to-text", method="POST", headers={"xi-api-key": "elevenlabs-test-key"}
    ).respond_with_handler(replying)

    with use_model(elevenlabs):
        transcription = transcribe(job=None, purpose="transcribe_line", audio_key=key)

    (request,) = sent
    # Exactly as spoken: filler words, repeats and false starts are kept, not tidied away.
    assert request.form.to_dict() == {
        "model_id": "scribe_v2",
        "timestamps_granularity": "word",
        "tag_audio_events": "false",
        "no_verbatim": "false",
    }
    assert request.files["file"].read() == speech
    assert transcription.text == "Hand-thrown, holds 350"
    assert transcription.words == (
        Word(text="Hand-thrown,", start=0.1, end=0.7),
        Word(text="holds", start=0.8, end=1.1),
        Word(text="350", start=1.2, end=1.9),
    )
    heard_call = ModelCall.objects.get()
    assert heard_call.handoff == {"audio": key}
    assert heard_call.output == {
        "text": "Hand-thrown, holds 350",
        "words": [
            {"text": "Hand-thrown,", "start": 0.1, "end": 0.7},
            {"text": "holds", "start": 0.8, "end": 1.1},
            {"text": "350", "start": 1.2, "end": 1.9},
        ],
        "audio_seconds": 5.4,
    }
    # ElevenLabs billed the 5.4 seconds it heard, at $0.22 an hour.
    assert (heard_call.provider, heard_call.audio_seconds, heard_call.cost_usd) == (
        "elevenlabs",
        5.4,
        Decimal("0.000330"),
    )


def test_elevenlabs_is_tried_again_when_it_is_down_and_every_try_is_recorded(
    httpserver: HTTPServer, elevenlabs: ElevenLabsProvider
) -> None:
    key = file_store.save("speak_line.wav", wav(5.4))
    httpserver.expect_ordered_request("/v1/speech-to-text", method="POST").respond_with_data(
        "busy", status=503
    )
    # Said twice, so heard twice: the transcript is what was said, not what should have been.
    httpserver.expect_ordered_request("/v1/speech-to-text", method="POST").respond_with_json(
        heard(("the", 0.1, 0.3), ("the", 0.4, 0.6), ("mug", 0.7, 1.0))
    )

    with use_model(elevenlabs):
        transcription = transcribe(job=None, purpose="transcribe_line", audio_key=key)

    assert [word.text for word in transcription.words] == ["the", "the", "mug"]
    first, second = ModelCall.objects.all()
    assert (first.attempt, first.outcome, first.cost_usd) == (1, "failed", None)
    assert "503" in first.error
    assert (second.attempt, second.outcome, second.audio_seconds) == (2, "succeeded", 5.4)
    assert second.cost_usd == Decimal("0.000330")
    assert second.duration_ms is not None


# ElevenLabs' replies when nothing is said: no text, or only a sound with no word in it.
NO_WORDS = [
    {"language_code": "eng", "text": "", "audio_duration_secs": 1.0},
    # Only a sound was heard: there is text, but not one word.
    {
        "language_code": "eng",
        "text": "(laughs)",
        "words": [{"text": "(laughs)", "type": "audio_event", "start": 0.1, "end": 0.9}],
        "audio_duration_secs": 1.0,
    },
]


@pytest.mark.parametrize("reply", NO_WORDS)
def test_a_transcript_with_no_words_is_refused(
    httpserver: HTTPServer, elevenlabs: ElevenLabsProvider, reply: dict[str, Any]
) -> None:
    key = file_store.save("speak_line.wav", wav(1))
    httpserver.expect_oneshot_request("/v1/speech-to-text", method="POST").respond_with_json(reply)

    with use_model(elevenlabs), pytest.raises(ValueError, match="no words"):
        transcribe(job=None, purpose="transcribe_line", audio_key=key)
    assert ModelCall.objects.get().outcome == ModelCall.Outcome.FAILED


def test_audio_whose_length_elevenlabs_doesnt_say_is_measured(
    httpserver: HTTPServer, elevenlabs: ElevenLabsProvider
) -> None:
    key = file_store.save("speak_line.wav", wav(2.5))
    reply = heard(("Yours", 0.1, 0.4))
    del reply["audio_duration_secs"]
    httpserver.expect_oneshot_request("/v1/speech-to-text", method="POST").respond_with_json(reply)

    with use_model(elevenlabs):
        transcription = transcribe(job=None, purpose="transcribe_line", audio_key=key)

    # Paid for, so kept: billed by the audio's own length.
    assert transcription.audio_seconds == 2.5
    assert ModelCall.objects.get().outcome == ModelCall.Outcome.SUCCEEDED


# --- fal -----------------------------------------------------------------------------------


@pytest.fixture
def fal(httpserver: HTTPServer, settings: Settings) -> FalProvider:
    settings.FAL_KEY = "fal-test-key"
    settings.FAL_BASE_URL = httpserver.url_for("")
    return FalProvider()


@pytest.fixture
def fal_music(tmp_path: Path) -> bytes:
    return generate(tmp_path / "track.mp3", "sine=frequency=110", seconds=4).read_bytes()


@pytest.mark.parametrize("file_object", [False, True])
def test_music_is_made_through_fal_and_fetched_from_where_fal_keeps_it(
    httpserver: HTTPServer, fal: FalProvider, fal_music: bytes, file_object: bool
) -> None:
    url = httpserver.url_for("/files/music.mp3")
    httpserver.expect_oneshot_request(
        "/fal-ai/lyria3/pro",
        method="POST",
        headers={"Authorization": "Key fal-test-key"},
        json={"prompt": "Calm. Instrumental only."},
    ).respond_with_json({"audio": {"url": url} if file_object else url, "lyrics": ""})
    # Fetched without the API key: the link is somewhere other than fal's API.
    httpserver.expect_oneshot_request("/files/music.mp3", method="GET").respond_with_data(
        fal_music, content_type="audio/mpeg"
    )

    with use_model(fal):
        track = make_music(
            job=None, purpose="make_music", prompt="Calm. Instrumental only.", seconds=14
        )

    assert file_store.read(track.file) == fal_music
    assert track.file.endswith(".mp3")
    assert track.seconds == pytest.approx(4, abs=0.05)
    assert "Authorization" not in httpserver.log[-1][0].headers
    (made,) = ModelCall.objects.all()
    assert (made.provider, made.model) == ("fal", "fal-ai/lyria3/pro")
    assert made.audio_seconds == track.seconds
    assert made.cost_usd == Decimal("0.08")
    httpserver.check_assertions()


def test_a_picture_is_relit_through_fal_once_and_fetched_from_where_fal_keeps_it(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("relight-sent.png", b"the crop")
    httpserver.expect_oneshot_request(
        "/fal-ai/nano-banana-pro/edit",
        method="POST",
        headers={"Authorization": "Key fal-test-key"},
        json={
            "prompt": "Relight it.",
            "image_urls": ["data:image/png;base64," + base64.b64encode(b"the crop").decode()],
            "num_images": 1,
        },
    ).respond_with_json({"images": [{"url": httpserver.url_for("/files/relit.png")}]})
    httpserver.expect_oneshot_request("/files/relit.png", method="GET").respond_with_data(
        b"relit", content_type="image/png"
    )

    with use_model(fal):
        key = relight_picture(
            job=None, purpose="relight_pasted_product", prompt="Relight it.", picture=sent
        )

    assert file_store.read(key) == b"relit"
    assert "Authorization" not in httpserver.log[-1][0].headers
    (made,) = ModelCall.objects.all()
    assert (made.provider, made.model) == ("fal", "fal-ai/nano-banana-pro/edit")
    assert made.cost_usd == Decimal("0.15")
    httpserver.check_assertions()


def test_a_relight_is_asked_once_even_when_fal_is_down(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("relight-sent.png", b"the crop")
    httpserver.expect_request("/fal-ai/nano-banana-pro/edit").respond_with_data("busy", status=503)

    with use_model(fal), pytest.raises(OutsideServiceDown):
        relight_picture(job=None, purpose="relight_pasted_product", prompt="Relight.", picture=sent)

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", None)


def test_a_relight_refused_by_fals_content_policy_is_recorded_with_its_cost(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("relight-sent.png", b"the crop")
    httpserver.expect_oneshot_request("/fal-ai/nano-banana-pro/edit").respond_with_json(
        {"detail": [{"type": "content_policy_violation", "msg": "flagged"}]},
        status=422,
        headers={"X-Fal-Billable-Units": "1"},
    )

    with use_model(fal), pytest.raises(RelightFailed):
        relight_picture(job=None, purpose="relight_pasted_product", prompt="Relight.", picture=sent)

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", Decimal("0.15"))


def test_a_relit_picture_that_cannot_be_fetched_is_still_billed(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("relight-sent.png", b"the crop")
    httpserver.expect_oneshot_request("/fal-ai/nano-banana-pro/edit").respond_with_json(
        {"images": [{"url": httpserver.url_for("/files/relit.png")}]}
    )
    httpserver.expect_request("/files/relit.png").respond_with_data("gone", status=404)

    with use_model(fal), pytest.raises(RelightFailed):
        relight_picture(job=None, purpose="relight_pasted_product", prompt="Relight.", picture=sent)

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", Decimal("0.15"))


def test_a_picture_is_upscaled_through_fal_once_and_fetched_from_where_fal_keeps_it(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("sharpen-sent.png", b"the photo")
    httpserver.expect_oneshot_request(
        "/fal-ai/recraft/upscale/crisp",
        method="POST",
        headers={"Authorization": "Key fal-test-key"},
        json={"image_url": "data:image/png;base64," + base64.b64encode(b"the photo").decode()},
    ).respond_with_json({"image": {"url": httpserver.url_for("/files/big.png")}})
    httpserver.expect_oneshot_request("/files/big.png", method="GET").respond_with_data(
        b"bigger", content_type="image/png"
    )

    with use_model(fal):
        key = upscale_picture(job=None, purpose="sharpen_shop_photo", picture=sent)

    assert file_store.read(key) == b"bigger"
    assert "Authorization" not in httpserver.log[-1][0].headers
    (made,) = ModelCall.objects.all()
    assert (made.provider, made.model) == ("fal", "fal-ai/recraft/upscale/crisp")
    assert made.cost_usd == Decimal("0.004")
    httpserver.check_assertions()


def test_an_upscale_is_asked_once_even_when_fal_is_down(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("sharpen-sent.png", b"the photo")
    httpserver.expect_request("/fal-ai/recraft/upscale/crisp").respond_with_data("busy", status=503)

    with use_model(fal), pytest.raises(OutsideServiceDown):
        upscale_picture(job=None, purpose="sharpen_shop_photo", picture=sent)

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", None)


def test_an_upscale_refused_by_fals_content_policy_is_recorded_with_its_cost(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("sharpen-sent.png", b"the photo")
    httpserver.expect_oneshot_request("/fal-ai/recraft/upscale/crisp").respond_with_json(
        {"detail": [{"type": "content_policy_violation", "msg": "flagged"}]},
        status=422,
        headers={"X-Fal-Billable-Units": "1"},
    )

    with use_model(fal), pytest.raises(UpscaleFailed, match="upscale request"):
        upscale_picture(job=None, purpose="sharpen_shop_photo", picture=sent)

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", Decimal("0.004"))


def test_a_billed_upscale_answer_without_a_picture_is_still_billed(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("sharpen-sent.png", b"the photo")
    httpserver.expect_oneshot_request("/fal-ai/recraft/upscale/crisp").respond_with_json({})

    with use_model(fal), pytest.raises(UpscaleFailed):
        upscale_picture(job=None, purpose="sharpen_shop_photo", picture=sent)

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", Decimal("0.004"))


def test_an_upscaled_picture_that_cannot_be_fetched_is_still_billed(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("sharpen-sent.png", b"the photo")
    httpserver.expect_oneshot_request("/fal-ai/recraft/upscale/crisp").respond_with_json(
        {"image": {"url": httpserver.url_for("/files/big.png")}}
    )
    httpserver.expect_request("/files/big.png").respond_with_data("gone", status=404)

    with use_model(fal), pytest.raises(UpscaleFailed):
        upscale_picture(job=None, purpose="sharpen_shop_photo", picture=sent)

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", Decimal("0.004"))


def test_a_picture_is_looked_in_through_fal_once_and_each_mask_fetched(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("see-sent.jpg", b"the drawing")
    httpserver.expect_oneshot_request(
        "/fal-ai/sam-3/image",
        method="POST",
        headers={"Authorization": "Key fal-test-key"},
        json={
            "image_url": "data:image/jpeg;base64," + base64.b64encode(b"the drawing").decode(),
            "prompt": "hand",
            "return_multiple_masks": True,
            "max_masks": 8,
            "apply_mask": False,
        },
    ).respond_with_json(
        {
            "masks": [
                {"url": httpserver.url_for("/files/one.png")},
                {"url": httpserver.url_for("/files/two.png")},
            ]
        }
    )
    httpserver.expect_oneshot_request("/files/one.png", method="GET").respond_with_data(b"one")
    httpserver.expect_oneshot_request("/files/two.png", method="GET").respond_with_data(b"two")

    with use_model(fal):
        keys = see_in_picture(job=None, purpose="see_in_picture", picture=sent, prompt="hand")

    assert [file_store.read(key) for key in keys] == [b"one", b"two"]
    assert "Authorization" not in httpserver.log[-1][0].headers
    (made,) = ModelCall.objects.all()
    assert (made.provider, made.model) == ("fal", "fal-ai/sam-3/image")
    assert made.cost_usd == Decimal("0.005")
    httpserver.check_assertions()


def test_a_look_that_finds_nothing_gives_no_masks(httpserver: HTTPServer, fal: FalProvider) -> None:
    sent = file_store.save("see-sent.jpg", b"the drawing")
    httpserver.expect_oneshot_request("/fal-ai/sam-3/image").respond_with_json({"masks": []})

    with use_model(fal):
        keys = see_in_picture(job=None, purpose="see_in_picture", picture=sent, prompt="hand")

    assert keys == []


def test_a_look_is_asked_once_even_when_fal_is_down(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("see-sent.jpg", b"the drawing")
    httpserver.expect_request("/fal-ai/sam-3/image").respond_with_data("busy", status=503)

    with use_model(fal), pytest.raises(OutsideServiceDown):
        see_in_picture(job=None, purpose="see_in_picture", picture=sent, prompt="hand")

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", None)


def test_a_look_whose_mask_cannot_be_fetched_is_still_billed(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("see-sent.jpg", b"the drawing")
    httpserver.expect_oneshot_request("/fal-ai/sam-3/image").respond_with_json(
        {"masks": [{"url": httpserver.url_for("/files/one.png")}]}
    )
    httpserver.expect_request("/files/one.png").respond_with_data("gone", status=404)

    with use_model(fal), pytest.raises(SeeFailed):
        see_in_picture(job=None, purpose="see_in_picture", picture=sent, prompt="hand")

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", Decimal("0.005"))


def test_a_thing_is_cut_from_a_photo_by_its_box_through_fal_and_its_masks_fetched(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("split-sent.jpg", b"the photo")
    httpserver.expect_oneshot_request(
        "/fal-ai/sam-3/image",
        method="POST",
        headers={"Authorization": "Key fal-test-key"},
        json={
            "image_url": "data:image/jpeg;base64," + base64.b64encode(b"the photo").decode(),
            "box_prompts": [{"x_min": 1, "y_min": 2, "x_max": 30, "y_max": 40}],
            "return_multiple_masks": False,
            "apply_mask": False,
        },
    ).respond_with_json({"masks": [{"url": httpserver.url_for("/files/mask.png")}]})
    httpserver.expect_oneshot_request("/files/mask.png", method="GET").respond_with_data(
        b"a mask", content_type="image/png"
    )

    with use_model(fal):
        masks = segment_by_box(
            job=None, purpose="cut_thing_from_photo", picture=sent, box=(1, 2, 30, 40)
        )

    assert masks == [b"a mask"]
    assert "Authorization" not in httpserver.log[-1][0].headers
    (made,) = ModelCall.objects.all()
    assert (made.provider, made.model) == ("fal", "fal-ai/sam-3/image")
    assert made.cost_usd == Decimal("0.005")
    httpserver.check_assertions()


def test_a_cut_by_box_is_asked_once_even_when_fal_is_down(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("split-sent.jpg", b"the photo")
    httpserver.expect_request("/fal-ai/sam-3/image").respond_with_data("busy", status=503)

    with use_model(fal), pytest.raises(OutsideServiceDown):
        segment_by_box(job=None, purpose="cut_thing_from_photo", picture=sent, box=(0, 0, 9, 9))

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", None)


def test_a_cut_by_box_whose_mask_cannot_be_fetched_is_still_billed(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("split-sent.jpg", b"the photo")
    httpserver.expect_oneshot_request("/fal-ai/sam-3/image").respond_with_json(
        {"masks": [{"url": httpserver.url_for("/files/mask.png")}]}
    )
    httpserver.expect_request("/files/mask.png").respond_with_data("gone", status=404)

    with use_model(fal), pytest.raises(SegmentFailed):
        segment_by_box(job=None, purpose="cut_thing_from_photo", picture=sent, box=(0, 0, 9, 9))

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", Decimal("0.005"))


def test_a_cut_by_box_answered_with_no_mask_is_a_failure_and_still_billed(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    sent = file_store.save("split-sent.jpg", b"the photo")
    httpserver.expect_oneshot_request("/fal-ai/sam-3/image").respond_with_json({"masks": []})

    with use_model(fal), pytest.raises(SegmentFailed):
        segment_by_box(job=None, purpose="cut_thing_from_photo", picture=sent, box=(0, 0, 9, 9))

    (made,) = ModelCall.objects.all()
    assert (made.outcome, made.cost_usd) == ("failed", Decimal("0.005"))


def test_fal_is_tried_again_when_it_is_down_and_every_try_is_recorded(
    httpserver: HTTPServer, fal: FalProvider, fal_music: bytes
) -> None:
    httpserver.expect_ordered_request("/fal-ai/lyria3/pro").respond_with_data("busy", status=503)
    httpserver.expect_ordered_request("/fal-ai/lyria3/pro").respond_with_json(
        {"audio": {"url": httpserver.url_for("/files/music.mp3")}}
    )
    httpserver.expect_ordered_request("/files/music.mp3").respond_with_data(fal_music)

    with use_model(fal):
        make_music(job=None, purpose="make_music", prompt="Calm.", seconds=5)

    first, second = ModelCall.objects.all()
    assert (first.attempt, first.outcome, first.cost_usd) == (1, "failed", None)
    assert "503" in first.error
    assert (second.attempt, second.outcome) == (2, "succeeded")


def test_fal_retries_fetching_the_same_music_after_a_download_outage(
    httpserver: HTTPServer, fal: FalProvider, fal_music: bytes, slept: list[float]
) -> None:
    httpserver.expect_ordered_request("/fal-ai/lyria3/pro", method="POST").respond_with_json(
        {"audio": httpserver.url_for("/files/music.mp3")}
    )
    httpserver.expect_ordered_request("/files/music.mp3", method="GET").respond_with_data(
        "unavailable", status=503
    )
    httpserver.expect_ordered_request("/files/music.mp3", method="GET").respond_with_data(fal_music)

    with use_model(fal):
        track = make_music(job=None, purpose="make_music", prompt="Calm.", seconds=5)

    assert file_store.read(track.file) == fal_music
    call = ModelCall.objects.get()
    assert (call.attempt, call.outcome, call.cost_usd) == (1, "succeeded", Decimal("0.08"))
    assert len(slept) == 1
    httpserver.check_assertions()


def test_fal_accounts_for_music_when_the_paid_tracks_download_exhausts_retries(
    httpserver: HTTPServer, fal: FalProvider, settings: Settings, slept: list[float]
) -> None:
    settings.RETRY_DELAYS_SECONDS = [0]
    httpserver.expect_oneshot_request("/fal-ai/lyria3/pro", method="POST").respond_with_json(
        {"audio": httpserver.url_for("/files/music.mp3")}
    )
    httpserver.expect_request("/files/music.mp3", method="GET").respond_with_data(
        "unavailable", status=503
    )

    with use_model(fal), pytest.raises(MusicDownloadFailed, match="fal made the music"):
        make_music(job=None, purpose="make_music", prompt="Calm.", seconds=5)

    call = ModelCall.objects.get()
    assert (call.attempt, call.outcome, call.cost_usd) == (1, "failed", Decimal("0.08"))
    assert call.output is None
    assert len(slept) == 1
    assert [request.method for request, _ in httpserver.log] == ["POST", "GET", "GET"]


@pytest.mark.parametrize(("units", "cost"), [(None, None), ("1", Decimal("0.08"))])
def test_music_fal_refuses_under_its_policy_is_not_asked_for_again(
    httpserver: HTTPServer,
    fal: FalProvider,
    slept: list[float],
    units: str | None,
    cost: Decimal | None,
) -> None:
    headers = {"X-Fal-Billable-Units": units} if units is not None else {}
    httpserver.expect_oneshot_request("/fal-ai/lyria3/pro").respond_with_json(
        {"detail": [{"type": "content_policy_violation", "loc": ["body", "prompt"]}]},
        status=422,
        headers=headers,
    )

    with use_model(fal), pytest.raises(MusicRefused):
        make_music(job=None, purpose="make_music", prompt="Calm.", seconds=5)

    call = ModelCall.objects.get()
    assert (call.attempt, call.outcome, call.cost_usd) == (1, "failed", cost)
    assert slept == []


# --- Boreal-H3 on Creatify's own API ------------------------------------------------------------
# Its `done` replies and its refusal are Creatify's real ones from the scene #16 check
# (docs/runs/second-run-review/check/, copied into tests/creatify/). The reply to a new task,
# and those of a task still being made, failed or rejected, are written in the same shape.
# fal's storage replies as it did on 2026-09-27 (docs/adr/0012-legacy/real-api-replies.md).

REPLIES = Path(__file__).parent / "creatify"
# The check asked for a clip from a start and an end picture; the app sends only a starting
# picture, and Creatify's reply has the same shape either way.
DONE_FROM_START_AND_END_PICTURES: dict[str, Any] = json.loads(
    (REPLIES / "done-from-start-and-end-pictures.json").read_text()
)
DONE_FROM_EXAMPLE_PICTURES: dict[str, Any] = json.loads(
    (REPLIES / "done-from-example-pictures.json").read_text()
)
TASK_ID = DONE_FROM_START_AND_END_PICTURES["id"]
# The task as Creatify has it before it is made: what it was asked for, and no clip yet.
WAITING = {
    **DONE_FROM_START_AND_END_PICTURES,
    "status": "pending",
    "video_output": None,
    "progress": 0,
}
MAKING = {**WAITING, "status": "running", "progress": 0.4}
TASKS = "/api/boreal/"
TASK = f"/api/boreal/{TASK_ID}/"
CREATIFY_AUTHORISED = {"X-API-ID": "creatify-test-id", "X-API-KEY": "creatify-test-key"}
AUTHORISED = {"Authorization": "Key fal-test-key"}
# Where fal's storage gives a token to store files with, where a file is stored with it, and
# the link it then gives the file.
TOKEN = "/storage/auth/token"
UPLOADING = "/cdn/files/upload"
STORED_LINK = "https://v3b.fal.media/files/b/0aacf0df/qUpksHBlsM-2Yx0VgOUTX_picture.png"
CLIP_LINK = "/files/out.mp4"
MADE = b"\0\0\0\x18ftypmp42 a whole clip"
STARTING_PICTURE = picture(768, 1365, (200, 180, 160))
EXAMPLE_PICTURES = [picture(800, 800, (10, 20, 30)), picture(600, 900, (40, 50, 60), "JPEG")]
PROMPT = "The hand squeezes the bottle; clear gel clings to the bowl."


@pytest.fixture
def creatify(httpserver: HTTPServer, settings: Settings) -> CreatifyProvider:
    settings.CREATIFY_API_ID = "creatify-test-id"
    settings.CREATIFY_API_KEY = "creatify-test-key"
    settings.CREATIFY_BASE_URL = httpserver.url_for("")
    settings.FAL_KEY = "fal-test-key"
    settings.FAL_STORAGE_URL = httpserver.url_for("")
    return CreatifyProvider()


def asking_creatify(
    *,
    start: bytes | None = STARTING_PICTURE,
    end: bytes | None = None,
    examples: Sequence[bytes] = (),
    pieces: Sequence[bytes] = (),
    seconds: int = 7,
) -> str:
    """Ask for a B-roll clip of pictures kept in the file store: from a starting picture, or
    from example pictures when there is none, with each piece of video, three seconds of a
    page video each."""
    return submit_broll_clip(
        job=None,
        purpose="make_broll_clip",
        starting_picture_key=None if start is None else file_store.save("start.png", start),
        end_picture_key=None if end is None else file_store.save("end.png", end),
        example_picture_keys=[file_store.save("example", data) for data in examples],
        reference_videos=[
            ReferenceVideo(
                file=file_store.save("piece.mp4", data),
                video="page.mp4",
                start=3 * number,
                end=3 * number + 3,
            )
            for number, data in enumerate(pieces)
        ],
        seconds=seconds,
        prompt=PROMPT,
        prompt_enhancement=False,
    )


def collecting_from_creatify() -> str:
    """Wait for the task to be made, then fetch its clip."""
    return collect_clip(job=None, purpose="collect_broll_clip", video_id=TASK_ID)


@pytest.fixture
def stored(httpserver: HTTPServer) -> list[dict[str, Any]]:
    """fal's storage giving a token to our key, and taking every file stored with it, at
    STORED_LINK. Gives each file's name, what it was said to be, what it held, and what it
    was sent with."""
    files: list[dict[str, Any]] = []

    def uploading(request: Request) -> Response:
        files.append(
            {
                "name": request.headers.get("X-Fal-File-Name"),
                "type": request.content_type,
                "held": request.get_data(),
                "sent with": request.headers.get("Authorization"),
            }
        )
        link = STORED_LINK.replace("picture.png", f"{len(files)}-{files[-1]['name']}")
        return Response(
            json.dumps({"access_url": link, "uploaded": True}), content_type="application/json"
        )

    httpserver.expect_request(
        TOKEN, method="POST", query_string="storage_type=fal-cdn-v3", headers=AUTHORISED
    ).respond_with_json(
        {
            "token": "cdn-token",
            "created_at": "2026-09-27T21:46:36.102130+00:00",
            "expires_at": "2026-10-27T21:46:36.102130+00:00",
            "base_url": httpserver.url_for("/cdn"),
            "token_type": "Bearer",
        }
    )
    httpserver.expect_request(UPLOADING, method="POST").respond_with_handler(uploading)
    return files


def stored_link(number: int, name: str) -> str:
    """The link fal's storage gives the `number`th file stored, named `name`."""
    return STORED_LINK.replace("picture.png", f"{number}-{name}")


@pytest.fixture
def tasked(httpserver: HTTPServer, stored: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Creatify taking every task asked of it with our keys, and every picture put in fal's
    storage. Gives what each task asked for."""
    bodies: list[dict[str, Any]] = []

    def taking(request: Request) -> Response:
        bodies.append(request.get_json())
        return Response(json.dumps(WAITING), status=201, content_type="application/json")

    httpserver.expect_request(
        TASKS, method="POST", headers=CREATIFY_AUTHORISED
    ).respond_with_handler(taking)
    return bodies


@pytest.fixture
def done(httpserver: HTTPServer) -> None:
    """Creatify having made the task: it says so, with the link to the clip, and the link
    hands it over."""
    httpserver.expect_request(TASK, headers=CREATIFY_AUTHORISED).respond_with_json(
        {**DONE_FROM_START_AND_END_PICTURES, "video_output": httpserver.url_for(CLIP_LINK)}
    )
    httpserver.expect_request(CLIP_LINK).respond_with_data(MADE)


def hanging_up(request: Request) -> Response:
    """The line going dead once the request has arrived, before it is answered."""
    request.environ["werkzeug.socket"].shutdown(socket.SHUT_RDWR)
    return Response(status=502)


def too_busy(request: Request) -> Response:
    return Response("Too Many Requests", status=429)


def broken(request: Request) -> Response:
    return Response("Internal Server Error", status=500)


def test_a_gif_photo_is_sent_to_the_picture_model_as_a_png_of_its_first_frame(
    httpserver: HTTPServer, settings: Settings
) -> None:
    # The picture model refuses a GIF: a shop's GIF photo failed every starting picture
    # (BrüMate can cooler, small run 2026-10-08).
    settings.OPENAI_API_KEY = "sk-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")
    settings.OPENAI_PICTURES_KEY = "sk-test"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/v1")
    gif = file_store.save("photo.gif", picture(40, 30, (200, 20, 20), format="GIF"))
    made = picture(1152, 2048, (200, 180, 160))
    sent: list[Request] = []

    def reply(request: Request) -> Response:
        sent.append(request)
        return Response(
            json.dumps({"created": 1, "data": [{"b64_json": base64.b64encode(made).decode()}]}),
            content_type="application/json",
        )

    httpserver.expect_oneshot_request("/v1/images/edits", method="POST").respond_with_handler(reply)

    with use_model(OpenAIProvider()):
        edit_picture(job=None, purpose="make_starting_picture", prompt="A can.", pictures=[gif])

    (request,) = sent
    (image,) = request.files.getlist("image[]")
    assert image.content_type == "image/png"
    with PIL.Image.open(image.stream) as png:
        assert (png.format, png.size, png.convert("RGB").getpixel((0, 0))) == (
            "PNG",
            (40, 30),
            (200, 20, 20),
        )


def test_a_b_roll_clip_from_a_starting_picture_is_asked_of_boreal_h3_at_768p(
    creatify: CreatifyProvider, tasked: list[dict[str, Any]], stored: list[dict[str, Any]]
) -> None:
    with use_model(creatify):
        asking_creatify(start=STARTING_PICTURE, seconds=7)

    (body,) = tasked
    # The prompt as it is. No shape: with a starting picture, Boreal-H3 takes only its own.
    assert body == {
        "model": "boreal-h3",
        "resolution": "768p",
        "duration": 7,
        "prompt": PROMPT,
        "prompt_enhancement": "none",
        "image_url": stored_link(1, "starting-picture.png"),
    }
    # The picture is put on fal's storage first, with the storage's token, not our key.
    assert stored == [
        {
            "name": "starting-picture.png",
            "type": "image/png",
            "held": STARTING_PICTURE,
            "sent with": "Bearer cdn-token",
        }
    ]


def test_every_request_to_creatifys_api_says_it_comes_from_adforge(
    httpserver: HTTPServer, creatify: CreatifyProvider, tasked: list[dict[str, Any]], done: None
) -> None:
    # Creatify counts AdForge's use of its API by the user-agent "adforge".
    with use_model(creatify):
        asking_creatify()
        collecting_from_creatify()

    # The clip's own link is Creatify's too, so its download says so as well.
    to_creatify = [
        request
        for request, _ in httpserver.log
        if request.path.startswith(TASKS) or request.path == CLIP_LINK
    ]
    assert [request.method for request in to_creatify] == ["POST", "GET", "GET"]
    assert {request.headers.get("User-Agent") for request in to_creatify} == {"adforge"}


def test_a_b_roll_clip_sends_its_end_picture_in_h3s_dedicated_field(
    creatify: CreatifyProvider, tasked: list[dict[str, Any]], stored: list[dict[str, Any]]
) -> None:
    with use_model(creatify):
        asking_creatify(start=STARTING_PICTURE, end=EXAMPLE_PICTURES[0])
    body = tasked[0]
    assert body["image_url"] == stored_link(1, "starting-picture.png")
    assert body["end_image_url"] == stored_link(2, "end-picture.png")
    assert "reference_image_urls" not in body
    assert stored[1]["held"] == EXAMPLE_PICTURES[0]


def test_a_b_roll_clip_from_example_pictures_is_asked_for_upright_with_each_in_order(
    creatify: CreatifyProvider, tasked: list[dict[str, Any]], stored: list[dict[str, Any]]
) -> None:
    with use_model(creatify):
        asking_creatify(start=None, examples=EXAMPLE_PICTURES, seconds=5)

    (body,) = tasked
    # In order, as the prompt names them: Image 1, Image 2. Any picture's shape works: the
    # video's is set (shape check, 2026-10-03).
    assert body == {
        "model": "boreal-h3",
        "resolution": "768p",
        "duration": 5,
        "prompt": PROMPT,
        "prompt_enhancement": "none",
        "aspect_ratio": "9:16",
        "reference_image_urls": [
            stored_link(1, "example-picture-1.png"),
            stored_link(2, "example-picture-2.jpeg"),
        ],
    }
    assert [(file["type"], file["held"]) for file in stored] == [
        ("image/png", EXAMPLE_PICTURES[0]),
        ("image/jpeg", EXAMPLE_PICTURES[1]),
    ]


def test_pieces_of_video_are_sent_as_reference_videos_beside_the_example_pictures(
    creatify: CreatifyProvider, tasked: list[dict[str, Any]], stored: list[dict[str, Any]]
) -> None:
    pieces = [b"\0\0\0\x18ftypisom the first piece", b"\0\0\0\x18ftypisom the second"]

    with use_model(creatify):
        asking_creatify(start=None, examples=EXAMPLE_PICTURES, pieces=pieces, seconds=5)

    (body,) = tasked
    # The rest of the call is as it is without them.
    assert body == {
        "model": "boreal-h3",
        "resolution": "768p",
        "duration": 5,
        "prompt": PROMPT,
        "prompt_enhancement": "none",
        "aspect_ratio": "9:16",
        "reference_image_urls": [
            stored_link(1, "example-picture-1.png"),
            stored_link(2, "example-picture-2.jpeg"),
        ],
        "reference_video_urls": [
            stored_link(3, "reference-video-1.mp4"),
            stored_link(4, "reference-video-2.mp4"),
        ],
    }
    # Each is put on fal's storage as the video it is, never opened as a picture.
    assert [(file["name"], file["type"], file["held"]) for file in stored[2:]] == [
        ("reference-video-1.mp4", "video/mp4", pieces[0]),
        ("reference-video-2.mp4", "video/mp4", pieces[1]),
    ]


def test_a_scene_agent_disables_creatify_prompt_rewriting_per_clip(
    creatify: CreatifyProvider, tasked: list[dict[str, Any]]
) -> None:
    with use_model(creatify):
        submit_broll_clip(
            job=None,
            purpose="make_broll_clip",
            starting_picture_key=file_store.save("start.png", STARTING_PICTURE),
            example_picture_keys=[],
            seconds=7,
            prompt=PROMPT,
            prompt_enhancement=False,
        )
    assert [body["prompt_enhancement"] for body in tasked] == ["none"]


def test_a_b_roll_clip_is_billed_for_every_second_asked_for(
    creatify: CreatifyProvider, tasked: list[dict[str, Any]]
) -> None:
    with use_model(creatify):
        video_id = asking_creatify(seconds=7)

    submitted = ModelCall.objects.get()
    # 0.4 credits a second at 768p, at $99 for 500 credits: $0.0792 a second.
    assert (
        submitted.provider,
        submitted.model,
        submitted.video_seconds,
        submitted.cost_usd,
        submitted.output,
    ) == ("creatify", "creatify/boreal-h3", 7, Decimal("0.5544"), {"video_id": TASK_ID})
    assert video_id == TASK_ID


def test_a_b_roll_clip_is_fetched_once_creatify_says_it_is_done(
    httpserver: HTTPServer, creatify: CreatifyProvider
) -> None:
    finished = {**DONE_FROM_START_AND_END_PICTURES, "video_output": httpserver.url_for(CLIP_LINK)}
    for reply in (WAITING, MAKING, finished):
        httpserver.expect_oneshot_request(TASK, headers=CREATIFY_AUTHORISED).respond_with_json(
            reply
        )
    httpserver.expect_oneshot_request(CLIP_LINK).respond_with_data(MADE)

    with use_model(creatify):
        key = collecting_from_creatify()

    assert file_store.read(key) == MADE
    assert [request.path for request, _ in httpserver.log] == [TASK, TASK, TASK, CLIP_LINK]
    # The link to the clip is somewhere other than Creatify's API: it isn't sent the keys.
    clip_request = httpserver.log[-1][0]
    assert "X-API-KEY" not in clip_request.headers


def test_creatifys_real_reply_for_a_clip_from_example_pictures_is_read_as_done(
    httpserver: HTTPServer, creatify: CreatifyProvider
) -> None:
    httpserver.expect_oneshot_request(TASK).respond_with_json(
        {**DONE_FROM_EXAMPLE_PICTURES, "video_output": httpserver.url_for(CLIP_LINK)}
    )
    httpserver.expect_oneshot_request(CLIP_LINK).respond_with_data(MADE)

    with use_model(creatify):
        assert file_store.read(collecting_from_creatify()) == MADE


FLAGGED = "The prompt was flagged by the content checker."


@pytest.mark.parametrize(
    ("said", "why"),
    [
        pytest.param(
            {"status": "failed", "failed_reason": FLAGGED},
            r"^The prompt was flagged by the content checker\.$",
            id="failed, with its reason",
        ),
        pytest.param(
            {"status": "rejected", "failed_reason": FLAGGED},
            r"^The prompt was flagged by the content checker\.$",
            id="rejected, with its reason",
        ),
        pytest.param({"status": "failed"}, "^Creatify gave no reason$", id="failed, no reason"),
    ],
)
def test_a_clip_creatify_failed_or_rejected_fails_with_its_reason_and_isnt_asked_for_again(
    httpserver: HTTPServer, creatify: CreatifyProvider, said: dict[str, str], why: str
) -> None:
    httpserver.expect_oneshot_request(TASK).respond_with_json({**WAITING, **said})

    with use_model(creatify), pytest.raises(ClipFailed, match=why):
        collecting_from_creatify()
    assert ModelCall.objects.get().outcome == ModelCall.Outcome.FAILED


def test_a_clip_creatify_no_longer_knows_of_counts_as_one_it_couldnt_make(
    httpserver: HTTPServer, creatify: CreatifyProvider
) -> None:
    httpserver.expect_oneshot_request(TASK).respond_with_json(
        {"detail": "No Boreal task matches the given query."}, status=404
    )

    with (
        use_model(creatify),
        pytest.raises(
            ClipFailed,
            match="^Creatify no longer knows of this clip: No Boreal task matches",
        ),
    ):
        collecting_from_creatify()


def test_a_not_found_that_isnt_creatifys_own_reply_doesnt_count_as_the_clip_failing(
    httpserver: HTTPServer, creatify: CreatifyProvider
) -> None:
    # Such as its address having moved: the clip may still be made, and counting it as
    # failed would pay for it again.
    httpserver.expect_oneshot_request(TASK).respond_with_data("Not Found", status=404)

    with use_model(creatify), pytest.raises(httpx.HTTPStatusError, match="404 NOT FOUND"):
        collecting_from_creatify()


@pytest.mark.parametrize(
    "asking", [TASK, CLIP_LINK], ids=["how the clip is getting on", "the clip itself"]
)
@pytest.mark.parametrize(
    "failing",
    [
        pytest.param(hanging_up, id="reply lost"),
        pytest.param(too_busy, id="too busy"),
        pytest.param(broken, id="server error"),
    ],
)
def test_a_made_clip_is_still_fetched_when_creatify_fails_for_a_moment(
    httpserver: HTTPServer,
    creatify: CreatifyProvider,
    done: None,
    asking: str,
    failing: Callable[[Request], Response],
) -> None:
    # Asking about a clip, or fetching it, costs nothing, so it is asked again.
    httpserver.expect_oneshot_request(asking).respond_with_handler(failing)

    with use_model(creatify):
        key = collecting_from_creatify()

    assert file_store.read(key) == MADE
    assert [(c.attempt, c.outcome) for c in ModelCall.objects.all()] == [
        (1, ModelCall.Outcome.FAILED),
        (2, ModelCall.Outcome.SUCCEEDED),
    ]


def test_a_fetched_clip_is_recorded_at_no_cost(creatify: CreatifyProvider, done: None) -> None:
    with use_model(creatify):
        key = collecting_from_creatify()

    collected = ModelCall.objects.get()
    assert (collected.handoff, collected.output, collected.cost_usd) == (
        {"video_id": TASK_ID},
        {"file": key},
        Decimal(0),
    )


def test_a_clip_creatify_is_too_busy_for_is_asked_for_again(
    httpserver: HTTPServer, creatify: CreatifyProvider, stored: list[dict[str, Any]]
) -> None:
    # Too busy to take it, so nothing was made: asking again can't pay twice.
    httpserver.expect_oneshot_request(TASKS, method="POST").respond_with_data(
        "Service Unavailable", status=503
    )
    httpserver.expect_oneshot_request(TASKS, method="POST").respond_with_json(WAITING, status=201)

    with use_model(creatify):
        assert asking_creatify() == TASK_ID

    assert [(c.attempt, c.outcome, c.cost_usd) for c in ModelCall.objects.all()] == [
        (1, ModelCall.Outcome.FAILED, None),
        (2, ModelCall.Outcome.SUCCEEDED, Decimal("0.5544")),
    ]


@pytest.mark.parametrize("status", [500, 502, 504])
def test_a_clip_creatify_errors_on_isnt_asked_for_again(
    httpserver: HTTPServer, creatify: CreatifyProvider, stored: list[dict[str, Any]], status: int
) -> None:
    # It got there, so it may have been made and charged for: asking again could pay twice.
    httpserver.expect_request(TASKS, method="POST").respond_with_data("Oops", status=status)

    with (
        use_model(creatify),
        pytest.raises(
            ClipFailed, match=f"^Creatify answered {status} after the clip was asked for"
        ),
    ):
        asking_creatify()

    assert [request.path for request, _ in httpserver.log].count(TASKS) == 1
    assert ModelCall.objects.get().outcome == ModelCall.Outcome.FAILED


def test_a_clip_creatify_refuses_fails_with_its_words_and_isnt_asked_for_again(
    httpserver: HTTPServer, creatify: CreatifyProvider, stored: list[dict[str, Any]]
) -> None:
    refused = (REPLIES / "refused-both-ways.json").read_text()
    httpserver.expect_request(TASKS, method="POST").respond_with_data(
        refused, status=400, content_type="application/json"
    )

    with (
        use_model(creatify),
        pytest.raises(ClipFailed, match="^Creatify refused it .400.: .*takes no image_url"),
    ):
        asking_creatify()

    # Asked again, it would only be refused again.
    assert len([r for r, _ in httpserver.log if r.path == TASKS]) == 1
    # Our keys are never written into what is recorded.
    failed = ModelCall.objects.get()
    assert "creatify-test-key" not in failed.error
    assert "creatify-test-key" not in json.dumps(failed.handoff)


@pytest.mark.parametrize(
    "asking", [TOKEN, UPLOADING], ids=["a token to store a picture", "storing a picture"]
)
@pytest.mark.parametrize(
    "failing",
    [
        pytest.param(hanging_up, id="reply lost"),
        pytest.param(too_busy, id="too busy"),
        pytest.param(broken, id="server error"),
    ],
)
def test_a_b_roll_clip_is_asked_for_again_when_fals_storage_fails_for_a_moment(
    httpserver: HTTPServer,
    creatify: CreatifyProvider,
    tasked: list[dict[str, Any]],
    asking: str,
    failing: Callable[[Request], Response],
) -> None:
    # Storing a picture costs nothing, and the clip isn't asked for until it's there, so
    # asking again can't pay twice.
    httpserver.expect_oneshot_request(asking).respond_with_handler(failing)

    with use_model(creatify):
        assert asking_creatify() == TASK_ID

    assert len(tasked) == 1
    assert [(c.attempt, c.outcome) for c in ModelCall.objects.all()] == [
        (1, ModelCall.Outcome.FAILED),
        (2, ModelCall.Outcome.SUCCEEDED),
    ]


def test_a_b_roll_clip_isnt_asked_for_while_fals_storage_cant_be_reached(
    creatify: CreatifyProvider, tasked: list[dict[str, Any]], settings: Settings
) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        settings.FAL_STORAGE_URL = f"http://127.0.0.1:{unused.getsockname()[1]}"
    unreachable = CreatifyProvider()

    with (
        use_model(unreachable),
        pytest.raises(
            OutsideServiceDown,
            match="still down after 3 tries: fal's storage could not be reached",
        ),
    ):
        asking_creatify()

    # With nowhere for the picture, the clip is never asked for, so nothing is paid for.
    assert tasked == []


def test_a_clip_creatify_cant_be_reached_for_is_asked_for_again(
    creatify: CreatifyProvider, stored: list[dict[str, Any]], settings: Settings
) -> None:
    # Nothing answers where Creatify should be, so the request never left: nothing was paid.
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        settings.CREATIFY_BASE_URL = f"http://127.0.0.1:{unused.getsockname()[1]}"
    unreachable = CreatifyProvider()

    with (
        use_model(unreachable),
        pytest.raises(
            OutsideServiceDown, match="still down after 3 tries: Creatify could not be reached"
        ),
    ):
        asking_creatify()

    assert [(c.attempt, c.outcome) for c in ModelCall.objects.all()] == [
        (1, ModelCall.Outcome.FAILED),
        (2, ModelCall.Outcome.FAILED),
        (3, ModelCall.Outcome.FAILED),
    ]


def waiting_for_the_late_answer(httpserver: HTTPServer, path: str) -> None:
    """The stand-in logs a request only once it has answered it. A late answer must land in this
    test's log, not in the next test's."""
    deadline = time.monotonic() + 5
    while not any(request.path == path for request, _ in httpserver.log):
        assert time.monotonic() < deadline, f"{path} was never answered"
        time.sleep(0.01)


def test_a_clip_whose_reply_from_creatify_is_lost_isnt_asked_for_again(
    httpserver: HTTPServer,
    creatify: CreatifyProvider,
    stored: list[dict[str, Any]],
    settings: Settings,
) -> None:
    settings.CREATIFY_TIMEOUT_SECONDS = 0.2
    impatient = CreatifyProvider()
    taken: list[str] = []

    gave_up = threading.Event()

    def answering_too_late(request: Request) -> Response:
        taken.append(request.path)
        gave_up.wait(timeout=5)
        return Response(json.dumps(WAITING), status=201)

    httpserver.expect_request(TASKS, method="POST").respond_with_handler(answering_too_late)

    with (
        use_model(impatient),
        pytest.raises(ClipFailed, match="^Creatify's reply was lost after the clip was asked for"),
    ):
        asking_creatify()
    gave_up.set()
    waiting_for_the_late_answer(httpserver, TASKS)

    # Creatify may have taken it, and charged for it: asking again could pay twice.
    assert taken == [TASKS]
    assert ModelCall.objects.get().outcome == ModelCall.Outcome.FAILED


def test_with_azure_set_up_a_portrait_is_still_drawn_on_openai(
    httpserver: HTTPServer, settings: Settings
) -> None:
    # Pictures always go to OpenAI's own API, while Azure answers the other calls (Julian
    # 2026-10-20: "always use OpenAI API for image generation").
    environ = {
        "OPENAI_API_KEY": "sk-openai",
        "OPENAI_BASE_URL": httpserver.url_for("/v1"),
        "AZUREE_OPENAI_KEY": "azure-key",
        "AZUREE_OPENAI_BASE_URL": httpserver.url_for("/openai/v1/"),
    }
    settings.OPENAI_API_KEY, settings.OPENAI_BASE_URL = openai_account(environ)
    settings.OPENAI_PICTURES_KEY, settings.OPENAI_PICTURES_BASE_URL = openai_pictures_account(
        environ
    )
    portrait = picture(720, 1280, (180, 150, 120))
    httpserver.expect_oneshot_request(
        "/v1/images/generations",
        method="POST",
        headers={"Authorization": "Bearer sk-openai"},
        json={
            "model": "gpt-image-2.5-sunburst",
            "prompt": "A potter in her thirties in a linen apron.",
            "size": "720x1280",
            "quality": "high",
        },
    ).respond_with_json(
        {"created": 1_789_849_905, "data": [{"b64_json": base64.b64encode(portrait).decode()}]}
    )

    provider = OpenAIProvider()
    with use_model(provider):
        key = draw_picture(
            job=None, purpose="draw_person", prompt="A potter in her thirties in a linen apron."
        )

    assert file_store.read(key) == portrait
    # Text and vision calls still go to Azure.
    assert (provider._client.api_key, str(provider._client.base_url)) == (
        "azure-key",
        httpserver.url_for("/openai/v1/"),
    )


def test_without_an_openai_key_a_picture_fails_saying_so(
    httpserver: HTTPServer, settings: Settings
) -> None:
    # Never drawn on Azure instead: the owner is told why the picture failed.
    settings.OPENAI_API_KEY = "azure-key"
    settings.OPENAI_BASE_URL = httpserver.url_for("/openai/v1/")
    settings.OPENAI_PICTURES_KEY, settings.OPENAI_PICTURES_BASE_URL = openai_pictures_account(
        {"AZUREE_OPENAI_KEY": "azure-key", "AZUREE_OPENAI_BASE_URL": settings.OPENAI_BASE_URL}
    )

    with use_model(OpenAIProvider()), pytest.raises(NotSetUp, match="OPENAI_API_KEY"):
        draw_picture(job=None, purpose="draw_person", prompt="A potter.")

    assert httpserver.log == []
    assert ModelCall.objects.get().outcome == ModelCall.Outcome.FAILED


def _second_azure_account_answers(
    httpserver: HTTPServer, settings: Settings, models: str
) -> OpenAIProvider:
    """Our main Azure account at /main/, and a second one (in another region) at /second/
    that answers only `models`."""
    settings.OPENAI_API_KEY = "main-key"
    settings.OPENAI_BASE_URL = httpserver.url_for("/main/openai/v1/")
    settings.OPENAI_TEXT_ON_AZURE = True
    settings.AZURE_SECOND_KEY, settings.AZURE_SECOND_BASE_URL, settings.AZURE_SECOND_MODELS = (
        second_azure_account(
            {
                "AZURE_OPENAI_SECOND_KEY": "second-key",
                "AZURE_OPENAI_SECOND_BASE_URL": httpserver.url_for("/second/openai/v1/"),
                "AZURE_OPENAI_SECOND_MODELS": models,
            }
        )
    )
    return OpenAIProvider()


def _producer_turn(provider: OpenAIProvider) -> str:
    with use_model(provider):
        return take_turn(
            session=Session.objects.create(owner=shop_owner()),
            purpose="produce",
            instructions="You are the producer.",
            conversation=[Said(by="user", text="Hi")],
            tools=[],
        ).says


def test_a_model_the_second_azure_account_serves_is_asked_of_it(
    httpserver: HTTPServer, settings: Settings
) -> None:
    # A model our main Azure region can't deploy is deployed in another region's account,
    # with its own key (Julian 2026-11-25: gpt-6.2-sol isn't offered in East US 2).
    httpserver.expect_oneshot_request(
        "/second/openai/v1/responses",
        method="POST",
        headers={"Authorization": "Bearer second-key"},
    ).respond_with_json(openai_turn("Hello!"))
    provider = _second_azure_account_answers(
        httpserver, settings, f" gpt-5-mini , {catalog.PRODUCER_MODEL} "
    )

    assert _producer_turn(provider) == "Hello!"
    assert [request.path for request, _ in httpserver.log] == ["/second/openai/v1/responses"]


def test_a_model_the_second_azure_account_does_not_serve_stays_on_the_main_one(
    httpserver: HTTPServer, settings: Settings
) -> None:
    httpserver.expect_oneshot_request(
        "/main/openai/v1/responses", method="POST", headers={"Authorization": "Bearer main-key"}
    ).respond_with_json(openai_turn("Hello!"))
    provider = _second_azure_account_answers(httpserver, settings, "gpt-5-mini")

    assert _producer_turn(provider) == "Hello!"
    assert [request.path for request, _ in httpserver.log] == ["/main/openai/v1/responses"]


def test_without_the_main_azure_account_the_second_one_is_not_used(
    httpserver: HTTPServer, settings: Settings
) -> None:
    httpserver.expect_oneshot_request(
        "/main/openai/v1/responses", method="POST", headers={"Authorization": "Bearer main-key"}
    ).respond_with_json(openai_turn("Hello!"))
    provider = _second_azure_account_answers(httpserver, settings, catalog.PRODUCER_MODEL)
    settings.OPENAI_TEXT_ON_AZURE = False
    provider = OpenAIProvider()

    assert _producer_turn(provider) == "Hello!"
    assert [request.path for request, _ in httpserver.log] == ["/main/openai/v1/responses"]


def test_without_all_three_second_azure_settings_no_model_moves_to_it() -> None:
    full = {
        "AZURE_OPENAI_SECOND_KEY": "second-key",
        "AZURE_OPENAI_SECOND_BASE_URL": "https://second/openai/v1/",
        "AZURE_OPENAI_SECOND_MODELS": "gpt-6.2-sol",
    }

    assert second_azure_account(full) == (
        "second-key",
        "https://second/openai/v1/",
        frozenset({"gpt-6.2-sol"}),
    )
    for missing in full:
        partial = {name: value for name, value in full.items() if name != missing}
        assert second_azure_account(partial) == ("", "", frozenset())


def test_without_both_azure_settings_openai_is_used() -> None:
    environ = {"OPENAI_API_KEY": "sk-openai", "AZUREE_OPENAI_KEY": "azure-key"}

    assert openai_account(environ) == ("sk-openai", "")


def test_a_call_the_safety_filter_blocks_is_said_to_be_blocked(
    httpserver: HTTPServer, settings: Settings
) -> None:
    settings.OPENAI_API_KEY = "sk-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")
    settings.OPENAI_PICTURES_KEY = "sk-test"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/v1")
    httpserver.expect_request("/v1/images/generations", method="POST").respond_with_json(
        {
            "error": {
                "message": "Image processing blocked due to content policy violation.",
                "type": "invalid_request_error",
                "param": "input",
                "code": "content_policy_violation",
            }
        },
        status=400,
    )

    with use_model(OpenAIProvider()), pytest.raises(BlockedBySafetyFilter, match="blocked"):
        draw_picture(job=None, purpose="draw_person", prompt="A man's stubbled neck.")
    assert ModelCall.objects.get().outcome == ModelCall.Outcome.FAILED


# What OpenAI's picture model answered in round 7 when its safety filter refused the picture
# it had just drawn (docs/adr/0012-legacy/real-api-replies.md); "input" in its place is a refusal
# of what it
# was sent.
def moderation_blocked(stage: str) -> dict[str, Any]:
    return {
        "error": {
            "message": "Your request was rejected by the safety system. If you believe this is "
            "an error, contact us at help.openai.com and include the request ID "
            "req_5f725d35aaa94df696eb2f4178154822. safety_violations=[sexual].",
            "type": "image_generation_user_error",
            "param": None,
            "code": "moderation_blocked",
            "moderation_details": {"moderation_stage": stage, "categories": ["sexual"]},
        }
    }


@pytest.fixture
def openai_pictures(httpserver: HTTPServer, settings: Settings) -> OpenAIProvider:
    settings.OPENAI_PICTURES_KEY = "sk-test"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/v1")
    return OpenAIProvider()


def test_a_picture_the_filter_refuses_once_drawn_is_drawn_again_and_kept(
    httpserver: HTTPServer, openai_pictures: OpenAIProvider
) -> None:
    portrait = picture(720, 1280, (180, 150, 120))
    httpserver.expect_ordered_request("/v1/images/generations").respond_with_json(
        moderation_blocked("output"), status=400
    )
    httpserver.expect_ordered_request("/v1/images/generations").respond_with_json(
        {"created": 1, "data": [{"b64_json": base64.b64encode(portrait).decode()}]}
    )

    with use_model(openai_pictures):
        key = draw_picture(job=None, purpose="draw_person", prompt="A woman holds a lipstick.")

    assert file_store.read(key) == portrait
    first, second = ModelCall.objects.order_by("id")
    assert (first.attempt, first.outcome) == (1, "failed")
    assert first.error.startswith("BlockedBySafetyFilter: ")
    assert "moderation_blocked" in first.error
    assert (second.attempt, second.outcome) == (2, "succeeded")


def test_a_picture_refused_every_time_it_is_drawn_fails_as_a_safety_refusal(
    httpserver: HTTPServer, openai_pictures: OpenAIProvider
) -> None:
    httpserver.expect_request("/v1/images/generations").respond_with_json(
        moderation_blocked("output"), status=400
    )

    with use_model(openai_pictures), pytest.raises(BlockedBySafetyFilter, match="safety system"):
        draw_picture(job=None, purpose="draw_person", prompt="A woman holds a lipstick.")

    # Drawn three times in all, each its own call on the record.
    assert len(httpserver.log) == 3
    assert list(ModelCall.objects.order_by("id").values_list("attempt", "outcome")) == [
        (1, "failed"),
        (2, "failed"),
        (3, "failed"),
    ]


def test_a_picture_the_filter_refuses_for_what_it_was_sent_isnt_drawn_again(
    httpserver: HTTPServer, openai_pictures: OpenAIProvider
) -> None:
    httpserver.expect_request("/v1/images/generations").respond_with_json(
        moderation_blocked("input"), status=400
    )

    with use_model(openai_pictures), pytest.raises(BlockedBySafetyFilter):
        draw_picture(job=None, purpose="draw_person", prompt="A woman holds a lipstick.")

    assert len(httpserver.log) == 1


def test_the_app_says_at_start_where_pictures_and_other_calls_go(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    from django.apps import apps

    settings.OPENAI_API_KEY = "azure-key"
    settings.OPENAI_BASE_URL = "https://ours.openai.azure.com/openai/v1/"
    settings.OPENAI_PICTURES_KEY = "sk-openai"
    settings.OPENAI_PICTURES_BASE_URL = ""

    apps.get_app_config("gateway").ready()

    assert (
        "Pictures are drawn on api.openai.com; text and vision calls go to "
        "ours.openai.azure.com" in caplog.text
    )


def test_the_app_says_at_start_when_pictures_have_no_openai_key(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    from django.apps import apps

    settings.OPENAI_API_KEY = "azure-key"
    settings.OPENAI_BASE_URL = "https://ours.openai.azure.com/openai/v1/"
    settings.OPENAI_PICTURES_KEY = ""

    apps.get_app_config("gateway").ready()

    assert "OPENAI_API_KEY is not set: every picture will fail" in caplog.text


# What OpenAI answers a call with once the account's spend limit or quota is reached.
OUT_OF_MONEY = {
    "error": {
        "message": "You exceeded your current quota, please check your plan and billing details.",
        "type": "insufficient_quota",
        "param": None,
        "code": "insufficient_quota",
    }
}


def test_a_picture_openai_refuses_for_money_is_said_so_and_not_asked_again(
    httpserver: HTTPServer, settings: Settings
) -> None:
    # It arrives as a rate limit, but waiting a few seconds won't bring money back.
    settings.OPENAI_PICTURES_KEY = "sk-test"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/v1")
    settings.AZURE_PICTURES_KEY = ""
    httpserver.expect_request("/v1/images/generations", method="POST").respond_with_json(
        OUT_OF_MONEY, status=429
    )

    with use_model(OpenAIProvider()), pytest.raises(RefusedForMoney, match="quota"):
        draw_picture(job=None, purpose="draw_person", prompt="A potter.")

    assert len(httpserver.log) == 1
    assert ModelCall.objects.get().outcome == ModelCall.Outcome.FAILED


@pytest.mark.parametrize("quality", [None, "medium"], ids=["default-high", "explicit-medium"])
def test_once_openai_refuses_a_picture_for_money_it_is_drawn_on_azures_deployment(
    httpserver: HTTPServer,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    quality: PictureQuality | None,
) -> None:
    settings.OPENAI_PICTURES_KEY = "sk-openai"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/v1")
    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = httpserver.url_for("/openai/v1/")
    settings.AZURE_PICTURES_DEPLOYMENT = "our-picture-deployment"
    monkeypatch.setattr(gateway, "_wait", lambda seconds: None)
    portrait = picture(720, 1280, (180, 150, 120))
    purpose = "draw_person" if quality is None else "make_picture"
    request = {"prompt": "A potter.", "size": "720x1280", "quality": quality or "high"}
    httpserver.expect_oneshot_request(
        "/v1/images/generations",
        method="POST",
        headers={"Authorization": "Bearer sk-openai"},
        json={**request, "model": catalog.MODEL_FOR_PURPOSE[purpose]},
    ).respond_with_json(OUT_OF_MONEY, status=429)
    httpserver.expect_oneshot_request(
        "/openai/v1/images/generations",
        method="POST",
        headers={"Authorization": "Bearer azure-key"},
        json={**request, "model": "our-picture-deployment"},
    ).respond_with_json(
        {"created": 1_789_849_905, "data": [{"b64_json": base64.b64encode(portrait).decode()}]}
    )

    with use_model(OpenAIProvider()):
        key = draw_picture(job=None, purpose=purpose, prompt="A potter.", quality=quality)

    assert file_store.read(key) == portrait
    assert [(call.provider, call.outcome) for call in ModelCall.objects.order_by("id")] == [
        ("openai", "failed"),
        ("azure", "succeeded"),
    ]


def test_the_app_says_at_start_where_pictures_go_once_openai_refuses_for_money(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    from django.apps import apps

    settings.OPENAI_PICTURES_KEY = "sk-openai"
    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = "https://ours.openai.azure.com/openai/v1/"
    settings.AZURE_PICTURES_DEPLOYMENT = "our-picture-deployment"
    settings.AZURE_PICTURES_PER_MINUTE = 2

    apps.get_app_config("gateway").ready()

    assert (
        "Once OpenAI refuses a picture for money, that session's pictures are drawn on "
        "ours.openai.azure.com (deployment our-picture-deployment), at most 2 a minute"
        in caplog.text
    )


def test_the_app_says_at_start_when_nothing_draws_pictures_openai_refuses_for_money(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    from django.apps import apps

    settings.OPENAI_PICTURES_KEY = "sk-openai"
    settings.AZURE_PICTURES_KEY = ""

    apps.get_app_config("gateway").ready()

    assert "a picture OpenAI refuses for money fails" in caplog.text


def test_without_both_azure_settings_no_picture_is_drawn_on_azure() -> None:
    assert azure_pictures_account({"AZUREE_OPENAI_KEY": "azure-key"}) == ("", "")
    assert azure_pictures_account(
        {"AZUREE_OPENAI_KEY": "azure-key", "AZUREE_OPENAI_BASE_URL": "https://ours/openai/v1/"}
    ) == ("azure-key", "https://ours/openai/v1/")


@pytest.mark.parametrize("quality", ["high", "medium"])
def test_a_picture_made_from_others_on_azure_is_asked_of_azures_deployment(
    httpserver: HTTPServer, settings: Settings, quality: PictureQuality
) -> None:
    settings.OPENAI_PICTURES_KEY = "sk-openai"
    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = httpserver.url_for("/openai/v1/")
    settings.AZURE_PICTURES_DEPLOYMENT = "our-picture-deployment"
    made = picture(1152, 2048, (200, 180, 160))
    sent: list[Request] = []

    def reply(request: Request) -> Response:
        sent.append(request)
        return Response(
            json.dumps({"created": 1, "data": [{"b64_json": base64.b64encode(made).decode()}]}),
            content_type="application/json",
        )

    httpserver.expect_oneshot_request(
        "/openai/v1/images/edits", method="POST", headers={"Authorization": "Bearer azure-key"}
    ).respond_with_handler(reply)

    drawn = OpenAIProvider().edit(
        model="gpt-image-2.5-sunburst",
        prompt="She holds the mug up.",
        pictures=[picture(720, 1280, (180, 150, 120))],
        size="1376x1712",
        quality=quality,
        on_azure=True,
    )

    assert drawn.data == made
    (request,) = sent
    assert request.form["model"] == "our-picture-deployment"
    assert request.form["size"] == "1376x1712"
    assert request.form["quality"] == quality


def test_a_picture_refused_at_the_accounts_hard_spend_limit_is_said_so_and_not_asked_again(
    httpserver: HTTPServer, settings: Settings
) -> None:
    # OpenAI says the hard spend limit is reached as a bad request, not a rate limit.
    settings.OPENAI_PICTURES_KEY = "sk-test"
    settings.OPENAI_PICTURES_BASE_URL = httpserver.url_for("/v1")
    settings.AZURE_PICTURES_KEY = ""
    httpserver.expect_request("/v1/images/generations", method="POST").respond_with_json(
        {
            "error": {
                "message": "Billing hard limit has been reached",
                "type": "invalid_request_error",
                "param": None,
                "code": "billing_hard_limit_reached",
            }
        },
        status=400,
    )

    with use_model(OpenAIProvider()), pytest.raises(RefusedForMoney, match="hard limit"):
        draw_picture(job=None, purpose="draw_person", prompt="A potter.")

    assert len(httpserver.log) == 1


def test_a_picture_azure_is_too_busy_for_is_asked_again_when_azure_says(
    httpserver: HTTPServer, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.OPENAI_PICTURES_KEY = "sk-openai"
    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = httpserver.url_for("/openai/v1/")
    settings.RETRY_DELAYS_SECONDS = [2, 8]
    slept: list[float] = []
    monkeypatch.setattr(retry, "_sleep", slept.append)
    portrait = picture(720, 1280, (180, 150, 120))
    httpserver.expect_ordered_request("/openai/v1/images/generations").respond_with_json(
        {"error": {"message": "Rate limit reached.", "code": "429"}},
        status=429,
        headers={"Retry-After": "31"},
    )
    httpserver.expect_ordered_request("/openai/v1/images/generations").respond_with_json(
        {"created": 1, "data": [{"b64_json": base64.b64encode(portrait).decode()}]}
    )

    drawn = retry.with_retries(
        lambda: OpenAIProvider().draw(model="gpt-image-2.5-sunburst", prompt="A.", on_azure=True)
    )

    assert drawn.data == portrait
    # Azure's own word on when to ask again, not the usual 2 seconds.
    assert slept == [31.0]


def test_with_no_deployment_named_azure_is_asked_for_the_catalogs_model(
    httpserver: HTTPServer, settings: Settings
) -> None:
    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = httpserver.url_for("/openai/v1/")
    settings.AZURE_PICTURES_DEPLOYMENT = ""
    portrait = picture(720, 1280, (180, 150, 120))
    httpserver.expect_oneshot_request(
        "/openai/v1/images/generations",
        json={"model": "some-picture-model", "prompt": "A.", "size": "720x1280", "quality": "high"},
    ).respond_with_json({"created": 1, "data": [{"b64_json": base64.b64encode(portrait).decode()}]})

    drawn = OpenAIProvider().draw(model="some-picture-model", prompt="A.", on_azure=True)

    assert drawn.data == portrait


# Each way our code asks an outside service something, turned away busy with a wait said
# (spec round-7-other-reds 2b): every one hands the wait on to the retries.
BUSY_ASKS: dict[str, Callable[[str], object]] = {
    "fal": lambda base: FalProvider()._post("/busy", {}),
    "fal's music link": lambda base: fal_adapter._download(f"{base}busy"),
    "Creatify": lambda base: creatify_adapter._unkeyed("GET", f"{base}busy", "Creatify"),
    "a shop": lambda base: page.download(f"{base}busy", max_bytes=1_000, what="page"),
}


# --- Out of money ----------------------------------------------------------------------------
# A paid service whose account is out of money is never asked again: asking again gets the
# same answer, and each try can cost (regression-4, 2026-11-17: fal's storage answered
# "Exhausted balance" and the ads kept redrawing pictures at about $5 a minute).

# What fal answered every call with once its balance ran out (regression-4, 2026-11-17).
FAL_EXHAUSTED = {"detail": "User is locked. Reason: Exhausted balance"}


def test_fal_storage_out_of_money_fails_the_clip_at_once_and_says_so(
    httpserver: HTTPServer, creatify: CreatifyProvider, slept: list[float]
) -> None:
    httpserver.expect_request(TOKEN, method="POST", headers=AUTHORISED).respond_with_json(
        FAL_EXHAUSTED, status=403
    )

    with use_model(creatify), pytest.raises(RefusedForMoney, match="Exhausted balance"):
        asking_creatify()

    assert len(httpserver.log) == 1
    assert slept == []
    call = ModelCall.objects.get()
    assert call.error.startswith("RefusedForMoney: fal")


def test_creatify_out_of_credits_fails_the_clip_as_out_of_money(
    httpserver: HTTPServer, creatify: CreatifyProvider, stored: list[dict[str, Any]]
) -> None:
    httpserver.expect_request(TASKS, method="POST").respond_with_json(
        {"detail": "Insufficient credits. Please top up your account."}, status=400
    )

    with use_model(creatify), pytest.raises(RefusedForMoney, match="Creatify"):
        asking_creatify()

    assert [request.path for request, _ in httpserver.log].count(TASKS) == 1


def test_music_fal_refuses_for_money_is_not_asked_again_and_the_developer_is_told(
    httpserver: HTTPServer, fal: FalProvider, slept: list[float]
) -> None:
    job = Job.start(Session.objects.create(owner=shop_owner()))
    httpserver.expect_request("/fal-ai/lyria3/pro").respond_with_json(FAL_EXHAUSTED, status=403)

    with use_model(fal), pytest.raises(RefusedForMoney):
        make_music(job=job, purpose="make_music", prompt="Calm.", seconds=5)
    with use_model(fal), pytest.raises(RefusedForMoney):
        make_music(job=job, purpose="make_music", prompt="Calm.", seconds=5)

    assert len(httpserver.log) == 2
    assert slept == []
    job.refresh_from_db()
    told = [
        warning for warning in warnings_for_ad(job) if warning["kind"] == "service_out_of_money"
    ]
    assert len(told) == 1
    assert "fal" in told[0]["text"]


def test_openai_text_out_of_money_is_not_waited_out_like_a_rate_limit(
    httpserver: HTTPServer, settings: Settings, slept: list[float]
) -> None:
    settings.OPENAI_API_KEY = "sk-test"
    settings.OPENAI_BASE_URL = httpserver.url_for("/v1")
    httpserver.expect_request("/v1/responses").respond_with_json(OUT_OF_MONEY, status=429)

    with use_model(OpenAIProvider()), pytest.raises(RefusedForMoney, match="quota"):
        take_turn(
            session=Session.objects.create(owner=shop_owner()),
            purpose="produce",
            instructions="You are the producer.",
            conversation=[Said(by="user", text="Hi")],
            tools=[],
        )

    assert len(httpserver.log) == 1
    assert slept == []


def test_elevenlabs_out_of_quota_is_out_of_money(
    httpserver: HTTPServer, settings: Settings, slept: list[float]
) -> None:
    settings.ELEVENLABS_API_KEY = "eleven-test"
    settings.ELEVENLABS_BASE_URL = httpserver.url_for("")
    httpserver.expect_request("/v1/speech-to-text").respond_with_json(
        {"detail": {"status": "quota_exceeded", "message": "This request exceeds your quota."}},
        status=401,
    )

    with use_model(ElevenLabsProvider()), pytest.raises(RefusedForMoney, match="ElevenLabs"):
        transcribe(job=None, purpose="transcribe_line", audio_key=file_store.save("a.wav", wav(1)))

    assert len(httpserver.log) == 1


def test_an_ordinary_refusal_is_not_taken_for_money(
    httpserver: HTTPServer, fal: FalProvider
) -> None:
    httpserver.expect_request("/fal-ai/lyria3/pro").respond_with_json(
        {"detail": "prompt is not allowed"}, status=422
    )

    with use_model(fal), pytest.raises(httpx.HTTPStatusError):
        make_music(job=None, purpose="make_music", prompt="Calm.", seconds=5)


def test_the_agent_and_owner_are_told_which_work_a_service_out_of_money_stopped() -> None:
    from agents.loop import OUT_OF_MONEY as NO_PICTURE_MONEY
    from agents.loop import why_it_failed, why_it_failed_plainly

    refused = RefusedForMoney("fal refused it for money (403): Exhausted balance", service="fal")

    told = why_it_failed(refused, "the tool")
    assert "fal" in told
    assert "Exhausted balance" in told
    assert "draw" not in why_it_failed_plainly(refused)
    # A picture OpenAI refused, with no other account to draw it, keeps its own words.
    assert why_it_failed_plainly(RefusedForMoney("quota")) == f"{NO_PICTURE_MONEY}."


def test_another_service_out_of_money_never_moves_pictures_to_azure(
    fake_model: Any, settings: Settings
) -> None:
    settings.AZURE_PICTURES_KEY = "azure-key"
    settings.AZURE_PICTURES_BASE_URL = "https://ours.openai.azure.com/openai/v1/"
    job = Job.start(Session.objects.create(owner=shop_owner()))
    ModelCall.objects.create(
        session=job.session,
        job=job,
        purpose="make_music",
        provider="fal",
        model="sonilo/v1.1/text-to-music",
        attempt=1,
        handoff={},
        duration_ms=1,
        outcome=ModelCall.Outcome.FAILED,
        error="RefusedForMoney: fal refused it for money (403): Exhausted balance",
    )

    draw_picture(job=job, purpose="draw_person", prompt="A potter.")

    assert fake_model.pictures_drawn_on == ["openai"]
