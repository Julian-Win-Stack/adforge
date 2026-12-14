"""The sharpener asks Recraft's crisp upscale first, through the gateway, and brings its answer to
exactly twice the photo's size; when Recraft fails, today's model makes the copy as before and
the caller is told why (spec #1688 part 2). With no fal key Recraft is never asked."""

import io
from decimal import Decimal

import httpx
import PIL.Image
import pytest
from pytest_django import Settings

from adforge import file_store
from adforge.retry import OutsideServiceDown
from agents.pause import StoppedByPause
from gateway import catalog
from gateway.fake import FakeModel
from gateway.gateway import checked_before_paid_work
from gateway.models import ModelCall
from jobs import sharpen

from .conftest import StandInSharpening, picture

PURPOSE = "sharpen_shop_photo"
PHOTO_COLOUR = (90, 110, 130)
RECRAFT_COLOUR = (20, 200, 40)


@pytest.fixture
def recraft(fake_model: FakeModel, db: None, settings: Settings) -> FakeModel:
    settings.FAL_KEY = "fal-test-key"
    return fake_model


def _photo(width: int = 300, height: int = 200) -> str:
    return file_store.save("shop-photo.png", picture(width, height, PHOTO_COLOUR))


def _opened(key: str) -> PIL.Image.Image:
    with PIL.Image.open(io.BytesIO(file_store.read(key))) as opened:
        return opened.convert("RGB")


def _answer(width: int, height: int) -> bytes:
    out = io.BytesIO()
    PIL.Image.new("RGB", (width, height), RECRAFT_COLOUR).save(out, format="PNG")
    return out.getvalue()


def test_recrafts_answer_of_another_size_comes_back_exactly_twice_the_photo(
    recraft: FakeModel, sharpening: StandInSharpening
) -> None:
    recraft.draws(PURPOSE, lambda _: _answer(1213, 790))
    told: list[str] = []

    key = sharpen.doubled(_photo(300, 200), told.append)

    made = _opened(key)
    assert made.size == (600, 400)
    assert made.getpixel((300, 200)) == RECRAFT_COLOUR
    assert key.startswith("sharpened-recraft-x2/")
    assert sharpening.enlarged == []
    assert told == []


def test_recraft_is_sent_the_upright_photo_as_an_rgb_png(recraft: FakeModel) -> None:
    sharpen.doubled(_photo(300, 200))

    (sent,) = recraft.upscales_sent
    with PIL.Image.open(io.BytesIO(sent)) as opened:
        assert (opened.format, opened.mode, opened.size) == ("PNG", "RGB", (300, 200))


def test_the_call_is_recorded_under_its_purpose_with_its_price(recraft: FakeModel) -> None:
    sharpen.doubled(_photo())

    (call,) = ModelCall.objects.filter(purpose=PURPOSE)
    assert call.model == "fal-ai/recraft/upscale/crisp"
    assert call.outcome == ModelCall.Outcome.SUCCEEDED
    assert call.cost_usd == Decimal("0.004")


def test_a_second_call_makes_no_second_request(
    recraft: FakeModel, sharpening: StandInSharpening
) -> None:
    photo = _photo()

    first = sharpen.doubled(photo)
    second = sharpen.doubled(photo)

    assert first == second
    assert len(recraft.upscales_sent) == 1
    assert ModelCall.objects.filter(purpose=PURPOSE).count() == 1
    assert sharpening.enlarged == []


def test_a_failed_recraft_tells_why_once_and_todays_model_makes_the_copy(
    recraft: FakeModel, sharpening: StandInSharpening
) -> None:
    recraft.respond(PURPOSE, OutsideServiceDown("fal answered 503"))
    told: list[str] = []

    key = sharpen.doubled(_photo(300, 200), told.append)

    assert key.startswith("sharpened-x2/")
    assert _opened(key).size == (600, 400)
    assert sharpening.enlarged == [(300, 200)]
    (why,) = told
    assert "fal answered 503" in why
    # Asked once: a failure falls back at once.
    assert ModelCall.objects.filter(purpose=PURPOSE).count() == 1


def test_recrafts_answer_that_cant_be_opened_falls_back(
    recraft: FakeModel, sharpening: StandInSharpening
) -> None:
    recraft.draws(PURPOSE, lambda _: b"not a picture")
    told: list[str] = []

    key = sharpen.doubled(_photo(), told.append)

    assert key.startswith("sharpened-x2/")
    assert len(told) == 1
    assert sharpening.enlarged == [(300, 200)]


def test_a_failed_recraft_without_a_listener_still_falls_back(
    recraft: FakeModel, sharpening: StandInSharpening
) -> None:
    recraft.respond(PURPOSE, httpx.HTTPError("bad gateway"))

    key = sharpen.doubled(_photo())

    assert key.startswith("sharpened-x2/")


def test_when_both_models_fail_sharpening_fails_as_today(
    recraft: FakeModel, sharpening: StandInSharpening
) -> None:
    recraft.respond(PURPOSE, OutsideServiceDown("fal answered 503"))
    sharpening.fails = True
    told: list[str] = []

    with pytest.raises(sharpen.SharpeningFailed, match="not enough memory"):
        sharpen.doubled(_photo(), told.append)

    assert len(told) == 1


def test_recraft_has_no_size_cap(
    recraft: FakeModel, sharpening: StandInSharpening, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sharpen, "MOST_PIXELS", 100)

    key = sharpen.doubled(_photo(300, 200))

    assert _opened(key).size == (600, 400)
    assert sharpening.enlarged == []


def test_with_no_fal_key_recraft_is_never_asked_and_nothing_is_told(
    fake_model: FakeModel, db: None, settings: Settings, sharpening: StandInSharpening
) -> None:
    settings.FAL_KEY = ""
    told: list[str] = []

    key = sharpen.doubled(_photo(), told.append)

    assert key.startswith("sharpened-x2/")
    assert fake_model.upscales_sent == []
    assert told == []
    assert sharpening.enlarged == [(300, 200)]


def test_a_photo_already_sharpened_by_todays_model_is_not_sent_to_recraft_again(
    recraft: FakeModel, sharpening: StandInSharpening
) -> None:
    photo = _photo()
    recraft.respond(PURPOSE, OutsideServiceDown("down"))
    told: list[str] = []

    first = sharpen.doubled(photo, told.append)
    second = sharpen.doubled(photo, told.append)

    assert first == second
    assert first.startswith("sharpened-x2/")
    assert len(recraft.upscales_sent) == 1
    assert len(told) == 1
    assert sharpening.enlarged == [(300, 200)]


def test_a_photo_sharpened_by_recraft_is_found_again_without_a_fal_key(
    recraft: FakeModel, sharpening: StandInSharpening, settings: Settings
) -> None:
    photo = _photo()
    first = sharpen.doubled(photo)
    settings.FAL_KEY = ""

    assert sharpen.doubled(photo) == first
    assert sharpening.enlarged == []


def test_a_fault_in_code_falls_back_and_is_logged(
    recraft: FakeModel, sharpening: StandInSharpening, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(_: object) -> bytes:
        raise KeyError("image")

    recraft.draws(PURPOSE, broken)
    told: list[str] = []

    key = sharpen.doubled(_photo(), told.append)

    assert key.startswith("sharpened-x2/")
    (why,) = told
    assert "KeyError" in why
    assert "Recraft's sharpening failed" in caplog.text


def test_a_photo_that_cant_be_opened_fails_without_asking_recraft_or_telling(
    recraft: FakeModel,
) -> None:
    told: list[str] = []
    broken = file_store.save("shop-photo.png", b"not a photo")

    with pytest.raises(sharpen.SharpeningFailed, match="can't be opened"):
        sharpen.doubled(broken, told.append)

    assert recraft.upscales_sent == []
    assert told == []


def test_a_pause_before_the_call_stops_the_step(recraft: FakeModel) -> None:
    def paused(purpose: str) -> None:
        raise StoppedByPause("It stopped before its next paid request.")

    with checked_before_paid_work(paused), pytest.raises(StoppedByPause):
        sharpen.doubled(_photo())

    assert recraft.upscales_sent == []


def test_the_purpose_has_its_model_price_and_answer_time() -> None:
    model = catalog.MODEL_FOR_PURPOSE[PURPOSE]
    assert model == "fal-ai/recraft/upscale/crisp"
    assert catalog.PRICE_PER_SHARPENED_PICTURE[model] == Decimal("0.004")
    assert catalog.SLOW_ANSWER_SECONDS[PURPOSE] == 300
