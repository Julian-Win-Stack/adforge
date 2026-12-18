import httpx
import pytest

from gateway import replicate_adapter
from gateway.types import FaceSwapFailed


def test_replicate_waits_out_busy_answers_and_uses_the_requested_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []
    pauses: list[float] = []
    states = iter((429, 429, 201))

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        status = next(states)
        if status == 429:
            return httpx.Response(status, headers={"retry-after": "2"})
        return httpx.Response(status, json={"status": "succeeded", "output": "https://out.test/a"})

    client = httpx.Client(
        base_url="https://replicate.test/v1/", transport=httpx.MockTransport(reply)
    )
    monkeypatch.setattr("gateway.replicate_adapter.time.sleep", pauses.append)
    monkeypatch.setattr(replicate_adapter, "_download", lambda url: url.encode())

    made = replicate_adapter.ReplicateProvider(client).swap_face(
        model="ideogram-ai/ideogram-character",
        face=b"\x89PNGface",
        picture=b"\x89PNGpicture",
        mask=b"\x89PNGmask",
        prompt="Use the saved portrait.",
    )

    assert made == b"https://out.test/a"
    assert pauses == [2, 2]
    assert len(requests) == 3
    assert all(
        request.url.path == "/v1/models/ideogram-ai/ideogram-character/predictions"
        for request in requests
    )
    assert b'"style_type":"Realistic"' in requests[-1].content
    assert b'"magic_prompt_option":"Off"' in requests[-1].content
    assert b'"character_reference_image":"data:image/png;base64,' in requests[-1].content
    assert b'"mask":"data:image/png;base64,' in requests[-1].content


def test_replicate_stops_after_six_busy_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    def busy(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(429)

    client = httpx.Client(
        base_url="https://replicate.test/v1/", transport=httpx.MockTransport(busy)
    )
    monkeypatch.setattr("gateway.replicate_adapter.time.sleep", lambda _: None)
    with pytest.raises(FaceSwapFailed, match="429"):
        replicate_adapter.ReplicateProvider(client).swap_face(
            model="ideogram-ai/ideogram-character",
            face=b"face",
            picture=b"photo",
            mask=b"mask",
            prompt="words",
        )
    assert attempts == 6
