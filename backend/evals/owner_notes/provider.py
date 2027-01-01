"""The model provider for the owner-notes run: every call the app makes goes through it.

First, the Producer's plan gets the saved round 4 scenes. Its pictures and clips come from
the same archive, so the shop owner's notes land on the ad that was graded. While the
notes are processed, the Producer and picture checks use real text models. Pictures also
use real models, at most one at a time and PICTURE_GAP_SECONDS apart.

Video is never paid for: every clip is made by the test fake, a plain clip as long as asked,
and the clip judge, which can't judge a fake clip, passes it. Voices, transcripts and music
are the fake's too: they cost money and the notes don't test them."""

import fcntl
import json
import os
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from gateway import gateway
from gateway.fake import FakeModel
from gateway.openai_adapter import OpenAIProvider
from gateway.types import (
    EDITING_FOR,
    ClipStatus,
    LoadedPiece,
    ModelReply,
    ModelRequest,
    Picture,
    PictureModeration,
    PictureQuality,
    Transcription,
    TurnReply,
    TurnRequest,
)
from jobs.key_moment import replay_archived_clip
from jobs.plan_form import EARLIER_PRESENTER, restore_archived_plan

from .saved_ads import SavedAd, as_plan_scene

type Phase = Literal["first", "notes"]

# The picture model allows 20 pictures a minute on OpenAI (reference/rate-limits.md), for
# every run on the machine at once.
PICTURE_GAP_SECONDS = 3.1
PICTURE_LOCK = Path(os.environ.get("OWNER_NOTES_PICTURE_LOCK", "/tmp/owner-notes-pictures.lock"))

# What the starting picture judge answers for round 4's own pictures, already judged then.
PICTURE_OK: dict[str, Any] = {
    "objects": [
        {
            "name": "the product",
            "side_facing_camera": "the front",
            "parts_seen": "(round 4's picture, replayed)",
            "a_real_one_could_look_like_this": True,
            "why": "(round 4's picture, replayed)",
        }
    ],
    "verdict": "pass",
    "problem": None,
}
# What the cut-out check answers in the replay: round 4 had no cut-outs to judge.
CUT_OUT_OK: dict[str, Any] = {
    "photo_shows": "(round 4's photo, replayed)",
    "cut_out_shows": "(round 4's photo, replayed)",
    "verdict": "pass",
    "problem": None,
}


class OwnerNotesProvider:
    name = "owner-notes"

    def __init__(
        self,
        ad: SavedAd,
        *,
        real: Any = None,
        fake: FakeModel | None = None,
        real_clip: bool = False,
    ) -> None:
        self.ad = ad
        # The notes' first B-roll clip is made by
        # Creatify for real and judged for real; a second one is refused, so a case pays for
        # one clip at most.
        self.real_clip = real_clip
        self._real_videos: set[str] = set()
        self._creatify: Any = None
        self.phase: Phase = "first"
        # The real models; a test passes its fake.
        self.real = real if real is not None else OpenAIProvider()
        self.fake = fake or FakeModel()
        # While the first version is made: faster than the app's real voices (3.6 since #9's
        # lengthened scene 4 line ran 0.1 s over its clip at 3.2), so a
        # line's audio fits the round 4 clip made for its real audio (one longer than its clip
        # can't be made into a scene). The notes get round 4's real speed (start_notes).
        self.fake.words_per_second = 3.6
        self._saved_clips: dict[str, bytes] = {}

    def start_notes(self, words_per_second: float) -> None:
        """Work on the shop owner's notes from now on, with the voice speaking at
        `words_per_second`, as round 4's real voice did."""
        self.phase = "notes"
        self.fake.words_per_second = words_per_second

    @contextmanager
    def replay_first_version(self) -> Iterator[None]:
        """Use the saved plan and media while rebuilding the ad the owner saw."""
        with gateway.use_model(self), restore_archived_plan(), replay_archived_clip():
            yield

    # Text.

    def complete[Out: BaseModel](
        self, request: ModelRequest[Out], *, on_openai: bool = False
    ) -> ModelReply[Out]:
        faked = self._faked(request)
        if faked is not None:
            return ModelReply(
                output=request.output.model_validate(faked), input_tokens=0, output_tokens=0
            )
        return self.real.complete(request, on_openai=on_openai)

    def _faked(self, request: ModelRequest[Any]) -> dict[str, Any] | None:
        if self.real_clip and self._real_videos and request.purpose.startswith("check_clip"):
            return None
        if request.purpose == "check_clip_pass_through":
            return {"answer": "no", "seconds": [], "what": "(video faked: not judged)"}
        if request.purpose == "check_clip_turn":
            return {
                "faces_in_the_pictures": "(video faked: not judged)",
                "faces_in_the_clip": "(video faked: not judged)",
                "answer": "no",
                "second": None,
                "what": "(video faked: not judged)",
            }
        if request.purpose == "check_clip_references":
            return {
                "references_show": "Recorded replay references.",
                "clip_shows": "Recorded replay or a synthetic clip.",
                "verdict": "enough",
                "references_never_show": None,
            }
        if request.purpose == "check_clip_product":
            return {
                "product_from_references": "Recorded replay references.",
                "frames": [],
                "verdict": "pass",
                "compared_against": None,
                "clip_shows": None,
                "real_product_shows": None,
                "fault_frame_times": [],
                "fault": None,
                "references_never_show": None,
            }
        if self.phase == "first" and request.purpose == "check_starting_picture":
            return PICTURE_OK
        if self.phase == "first" and request.purpose == "check_scene_picture":
            answer = {"passes": True, "says": "The saved starting picture is replayed."}
            return dict.fromkeys(
                ("product_same", "physics", "product_ready", "only_seen_parts"), answer
            )
        if self.phase == "first" and request.purpose == "check_cut_out":
            return CUT_OUT_OK
        if self.phase == "first" and request.purpose == "fact_check":
            # Round 4's lines passed the fact check then; today's would change the ad the
            # notes are about, as when it made a B-roll scene a talking one.
            lines = request.handoff.model_dump()["lines"]
            return {
                "decision": "checked",
                "reason": "(round 4's lines, checked when round 4 was made)",
                "question": None,
                "lines": [
                    {
                        "scene": line["scene"],
                        "verdict": "ok",
                        "wrong": None,
                        "problem": None,
                        "page_says": None,
                    }
                    for line in lines
                ],
            }
        return None

    def take_turn(self, request: TurnRequest, *, on_openai: bool = False) -> TurnReply:
        reply: TurnReply = self.real.take_turn(request, on_openai=on_openai)
        if self.phase != "first" or request.purpose != "produce":
            return reply
        calls = tuple(
            replace(call, arguments=self._replay_plan(call.arguments))
            if call.tool == "write_plan"
            else call
            for call in reply.turn.calls
        )
        return replace(reply, turn=replace(reply.turn, calls=calls))

    def _replay_plan(self, proposed: dict[str, Any]) -> dict[str, Any]:
        person = next(iter(proposed.get("cast") or ()), None) or proposed.get("person") or {}
        presenter = person.get("name") or EARLIER_PRESENTER
        narrator = "off-camera narrator" if presenter.casefold() == "narrator" else "narrator"
        scenes = [
            as_plan_scene(scene, presenter=presenter, narrator=narrator) for scene in self.ad.scenes
        ]
        visible = {name for scene in scenes for name in scene["people"]}
        speakers = {scene["speaker"] for scene in scenes if scene["speaker"]}
        looks = person.get("looks") or "The presenter shown in the archived ad."
        voice = person.get("voice") or proposed.get("voice") or "The voice in the archived ad."
        return {
            **proposed,
            "scenes": scenes,
            "cast": [
                {
                    "name": name,
                    "gender": person.get("gender", "woman"),
                    # Archived replays use their stored pictures and clips for appearance.
                    "age": person.get("age") or "mid thirties",
                    "looks": looks if name in visible else "",
                    "voice": voice if name in speakers else "",
                }
                for name in (presenter, narrator)
                if name in visible or name in speakers
            ],
        }

    # Pictures.

    def draw(
        self,
        *,
        model: str,
        prompt: str,
        quality: PictureQuality = "high",
        on_azure: bool = False,
    ) -> Picture:
        if self.phase == "first":
            if _running_tool() == "draw_scene_picture":
                return Picture(
                    data=self.ad.scene(_running_scene()).picture,
                    input_tokens=0,
                    output_tokens=0,
                )
            # The portrait: round 4's first talking scene's picture shows the person. The
            # before-picture: its first B-roll scene's shows the place.
            portrait = _running_tool() == "create_person"
            scenes = [scene for scene in self.ad.scenes if scene.talking == portrait]
            return Picture(
                data=(scenes or self.ad.scenes)[0].picture, input_tokens=0, output_tokens=0
            )
        with _one_picture_at_a_time():
            picture: Picture = self.real.draw(
                model=model, prompt=prompt, quality=quality, on_azure=on_azure
            )
            return picture

    def edit(
        self,
        *,
        model: str,
        prompt: str,
        pictures: Sequence[bytes],
        size: str,
        quality: PictureQuality = "high",
        on_azure: bool = False,
        moderation: PictureModeration | None = None,
    ) -> Picture:
        if self.phase == "first":
            call = gateway.running_tool()
            if EDITING_FOR.get() == "draw_scene_picture":
                return Picture(
                    data=self.ad.scene(_running_scene()).picture,
                    input_tokens=0,
                    output_tokens=0,
                )
            if call is None or "scene" not in call.arguments:
                # A cut-out made while the page is read (a library photo's product-only
                # version): the photo itself, as round 4 had none.
                return Picture(data=pictures[0], input_tokens=0, output_tokens=0)
            number = _running_scene()
            return Picture(data=self.ad.scene(number).picture, input_tokens=0, output_tokens=0)
        with _one_picture_at_a_time():
            picture: Picture = self.real.edit(
                model=model,
                prompt=prompt,
                pictures=pictures,
                size=size,
                quality=quality,
                on_azure=on_azure,
                moderation=moderation,
            )
            return picture

    # Voices, transcripts and music: the fake's.

    def transcribe(self, *, model: str, audio: bytes) -> Transcription:
        if (
            self.phase == "first"
            and _running_tool() == "film"
            and not self.fake.left("transcribe_line")
        ):
            self.fake.respond("transcribe_line", {"text": self.ad.scene(_running_scene()).line})
        return self.fake.transcribe(model=model, audio=audio)

    def compose(self, *, model: str, prompt: str, seconds: int) -> bytes:
        return self.fake.compose(model=model, prompt=prompt, seconds=seconds)

    # Clips: the fake's, but a first version's B-roll clip, which is round 4's.

    def submit_broll(
        self,
        *,
        starting_picture: bytes | None,
        end_picture: bytes | None = None,
        example_pictures: Sequence[bytes],
        seconds: int,
        prompt: str,
        reference_videos: Sequence[LoadedPiece] = (),
        prompt_enhancement: bool,
    ) -> str:
        if self.phase == "first":
            video_id = f"round4-{_running_scene()}"
            self._saved_clips[video_id] = self.ad.scene(_running_scene()).clip
            return video_id
        if self.real_clip:
            if self._real_videos:
                raise RuntimeError("test: this case pays for one real clip only")
            from gateway.creatify_adapter import CreatifyProvider

            self._creatify = CreatifyProvider()
            made_id: str = self._creatify.submit_broll(
                starting_picture=starting_picture,
                end_picture=end_picture,
                example_pictures=example_pictures,
                seconds=seconds,
                prompt=prompt,
                reference_videos=reference_videos,
                prompt_enhancement=prompt_enhancement,
            )
            self._real_videos.add(made_id)
            return made_id
        return self.fake.submit_broll(
            starting_picture=starting_picture,
            end_picture=end_picture,
            example_pictures=example_pictures,
            seconds=seconds,
            prompt=prompt,
            reference_videos=reference_videos,
            prompt_enhancement=prompt_enhancement,
        )

    def status(self, *, video_id: str) -> ClipStatus:
        if video_id in self._real_videos:
            status: ClipStatus = self._creatify.status(video_id=video_id)
            return status
        if video_id in self._saved_clips:
            return ClipStatus(state="completed", video_url=f"https://fake.fal/{video_id}.mp4")
        return self.fake.status(video_id=video_id)

    def download(self, *, url: str) -> bytes:
        if self._real_videos and not url.startswith("https://fake."):
            data: bytes = self._creatify.download(url=url)
            return data
        video_id = url.removeprefix("https://fake.fal/").removesuffix(".mp4")
        if video_id in self._saved_clips:
            return self._saved_clips[video_id]
        return self.fake.download(url=url)


def _running_tool() -> str:
    call = gateway.running_tool()
    return call.tool if call is not None else ""


def _running_scene() -> int:
    call = gateway.running_tool()
    assert call is not None, "a scene's step is running"
    if call.agent_fix is not None:
        return call.agent_fix.step.scene.number
    assert "scene" in call.arguments, "a scene's step is running"
    return int(call.arguments["scene"])


class _one_picture_at_a_time:
    """Holds the machine's picture lock, and waits until PICTURE_GAP_SECONDS have passed since
    the last picture asked for under it."""

    def __enter__(self) -> None:
        PICTURE_LOCK.touch()
        self.file = PICTURE_LOCK.open("r+")
        fcntl.flock(self.file, fcntl.LOCK_EX)
        text = self.file.read()
        last = json.loads(text)["at"] if text else 0.0
        wait = last + PICTURE_GAP_SECONDS - time.time()
        if wait > 0:
            time.sleep(wait)

    def __exit__(self, *_: object) -> None:
        self.file.seek(0)
        self.file.truncate()
        self.file.write(json.dumps({"at": time.time()}))
        self.file.flush()
        fcntl.flock(self.file, fcntl.LOCK_UN)
        self.file.close()
