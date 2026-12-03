"""Validate and save one owner message about specific moments of a saved video."""

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.validators import ProhibitNullCharactersValidator
from rest_framework import serializers
from rest_framework.validators import ProhibitSurrogateCharactersValidator

from adforge import file_store
from jobs import assembly, work
from jobs.models import ProducedItem, Scene

from .models import Attachment, MarkedFix, MarkedVideo, Message, Session

MAX_FIXES = 10
MAX_WORDS = 800
MAX_BOXES = 3
MAX_PHOTOS = 3
# The browser can report a slightly longer duration than the saved video metadata.
END_TOLERANCE_SECONDS = 0.05
_NOT_A_VIDEO = "Choose a finished ad or scene clip video in this chat."
_CHECK_WORDS = (ProhibitNullCharactersValidator(), ProhibitSurrogateCharactersValidator())


@dataclass(frozen=True)
class AttachmentRef:
    message: int
    position: int


@dataclass(frozen=True)
class ClipRef:
    clip: int


@dataclass(frozen=True)
class FixInput:
    at: float
    words: str
    boxes: list[dict[str, float]]


@dataclass(frozen=True)
class FixesInput:
    source: AttachmentRef | ClipRef
    fixes: list[FixInput]


def read_input(value: object) -> FixesInput:
    if not isinstance(value, dict):
        raise serializers.ValidationError("Send one video and a list of its fixes.")
    video, fixes = value.get("video"), value.get("fixes")
    if not isinstance(video, dict):
        raise serializers.ValidationError(_NOT_A_VIDEO)
    if set(video) == {"clip"} and type(video["clip"]) is int and video["clip"] > 0:
        source: AttachmentRef | ClipRef = ClipRef(video["clip"])
    elif (
        set(video) == {"message", "position"}
        and type(video["message"]) is int
        and type(video["position"]) is int
        and video["message"] > 0
        and video["position"] >= 0
    ):
        source = AttachmentRef(video["message"], video["position"])
    else:
        raise serializers.ValidationError(_NOT_A_VIDEO)
    if not isinstance(fixes, list) or not 1 <= len(fixes) <= MAX_FIXES:
        raise serializers.ValidationError(f"Send 1 to {MAX_FIXES} fixes at a time.")
    return FixesInput(source, [_read_fix(number, fix) for number, fix in enumerate(fixes, 1)])


def _read_fix(number: int, value: object) -> FixInput:
    if not isinstance(value, dict):
        raise serializers.ValidationError(f"Send the second and words for fix {number}.")
    at = _finite_number(value.get("at"))
    if at is None or at < 0:
        raise serializers.ValidationError(
            f"Choose a second at or after the start of the video for fix {number}."
        )
    words = value.get("words")
    if not isinstance(words, str) or not words.strip():
        raise serializers.ValidationError(f"Say what should change in fix {number}.")
    if len(words) > MAX_WORDS:
        raise serializers.ValidationError(f"Keep fix {number} to {MAX_WORDS} characters.")
    for validate in _CHECK_WORDS:
        validate(words)
    boxes = value.get("boxes", [])
    if not isinstance(boxes, list) or len(boxes) > MAX_BOXES:
        raise serializers.ValidationError(f"Draw up to {MAX_BOXES} boxes in fix {number}.")
    return FixInput(at, words, [_read_box(number, box) for box in boxes])


def _finite_number(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _read_box(number: int, value: object) -> dict[str, float]:
    if not isinstance(value, dict):
        raise serializers.ValidationError(
            f"Give each box's x, y, width and height in fix {number}."
        )
    x, y, w, h = (_finite_number(value.get(field)) for field in ("x", "y", "w", "h"))
    if (
        x is None
        or y is None
        or w is None
        or h is None
        or min(x, y, w, h) < 0
        or x + w > 1
        or y + h > 1
    ):
        raise serializers.ValidationError(
            f"Keep every box inside the video picture in fix {number}."
        )
    if min(w, h) < 0.02:
        raise serializers.ValidationError(
            f"Each box in fix {number} must be at least 0.02 wide and tall."
        )
    return {"x": x, "y": y, "w": w, "h": h}


def check_photos(fixes: FixesInput, photos: int, numbers: list[int]) -> None:
    if len(numbers) != photos:
        raise serializers.ValidationError({"photo_fixes": "Say which fix each photo belongs to."})
    for number, count in Counter(numbers).items():
        if number > len(fixes.fixes):
            raise serializers.ValidationError(
                {"photo_fixes": f"There is no fix {number} in this send."}
            )
        if count > MAX_PHOTOS:
            raise serializers.ValidationError(
                {"photo_fixes": f"Attach up to {MAX_PHOTOS} photos to fix {number}."}
            )


@dataclass
class PreparedFixes:
    video: MarkedVideo
    fixes: list[MarkedFix]
    photo_fixes: list[MarkedFix]

    def text(self) -> str:
        kind = " (the finished video)" if self.video.finished_ad else ""
        lines = [f"Fixes on {self.video.label}{kind}:"]
        for fix in self.fixes:
            minutes, seconds = divmod(int(fix.at), 60)
            scene = f", scene {fix.scene}" if fix.scene is not None else ""
            lines.append(f"{fix.number}. {minutes}:{seconds:02d}{scene}: {fix.words}")
        return "\n".join(lines)

    def save(self, message: Message) -> None:
        """Keep the marks and their photo links in the transaction saving the message."""
        self.video.message = message
        self.video.save()
        for fix in self.fixes:
            fix.video = self.video
        MarkedFix.objects.bulk_create(self.fixes)
        if self.photo_fixes:
            photos = list(message.attachments.all())
            for photo, fix in zip(photos, self.photo_fixes, strict=True):
                photo.marked_fix = fix
                photo.note_scene = fix.scene
            Attachment.objects.bulk_update(photos, ["marked_fix", "note_scene"])


def prepare(session: Session, request: FixesInput, photo_numbers: list[int]) -> PreparedFixes:
    produced, source = _resolve_video(session, request.source)
    file = source.file if source else produced.file
    length = _length(produced, file)
    finished_ad = produced.kind == ProducedItem.Kind.FINISHED_AD
    versions = produced.job.produced.filter(kind=produced.kind).exclude(file="")
    if produced.scene_id is None:
        versions = versions.filter(scene__isnull=True)
    else:
        versions = versions.filter(scene_id=produced.scene_id)
    latest = versions.order_by("version", "pk").last()
    assert latest is not None
    multi_ad = session.jobs.count() > 1
    label = _label(produced, multi_ad=multi_ad, from_attachment=source is not None)
    newest = latest.pk == produced.pk
    newest_label = _label(latest, multi_ad=multi_ad, from_attachment=source is not None)
    if not newest and newest_label == label:
        newest_label = f"{newest_label}, version {latest.version}"
    video = MarkedVideo(
        source_video=produced,
        source_attachment=source,
        job=produced.job,
        video_file=file,
        label=label,
        finished_ad=finished_ad,
        ad=produced.job.number,
        scene=source.scene if source and source.scene is not None else _scene_number(produced),
        length=length,
        newest=newest,
        newest_label=newest_label,
    )
    cut_scenes = _cut_scenes(produced) if finished_ad else {}
    by_input = []
    for number, requested in enumerate(request.fixes, 1):
        if requested.at > length + END_TOLERANCE_SECONDS:
            raise serializers.ValidationError(
                {"fixes": f"Fix {number} is past the video's length of {length:g} seconds."}
            )
        fix = MarkedFix(at=min(requested.at, length), words=requested.words, boxes=requested.boxes)
        if finished_ad:
            _place_in_cut(fix, produced, cut_scenes)
        else:
            fix.scene, fix.scene_ref = video.scene, produced.scene
            fix.scene_seconds = fix.clip_seconds = fix.at
        by_input.append(fix)
    ordered = sorted(by_input, key=lambda fix: fix.at)
    for number, fix in enumerate(ordered, 1):
        fix.number = number
    return PreparedFixes(video, ordered, [by_input[number - 1] for number in photo_numbers])


def _resolve_video(
    session: Session, ref: AttachmentRef | ClipRef
) -> tuple[ProducedItem, Attachment | None]:
    clips = ProducedItem.objects.filter(job__session=session).exclude(file="")
    clips = clips.select_related("job", "scene")
    if isinstance(ref, ClipRef):
        clip = clips.filter(pk=ref.clip, kind=ProducedItem.Kind.CLIP, scene__isnull=False).first()
        if clip is not None:
            return clip, None
    else:
        attachment = (
            Attachment.objects.filter(
                message__session=session,
                message__seq=ref.message,
                position=ref.position,
                kind=Attachment.Kind.VIDEO,
            )
            .exclude(message__role=Message.Role.WITHDRAWN)
            .first()
        )
        if attachment is not None:
            same_file = clips.filter(file=attachment.file)
            if attachment.ad is not None:
                same_file = same_file.filter(job__number=attachment.ad)
            if attachment.clip_id is not None:
                same_file = same_file.filter(pk=attachment.clip_id, kind=ProducedItem.Kind.CLIP)
            elif attachment.scene is not None:
                same_file = same_file.filter(kind=ProducedItem.Kind.CLIP, scene__isnull=False)
            else:
                same_file = same_file.filter(kind=ProducedItem.Kind.FINISHED_AD)
            if (video := same_file.order_by("version", "pk").last()) is not None:
                return video, attachment
    raise serializers.ValidationError({"fixes": _NOT_A_VIDEO})


def _length(produced: ProducedItem, file: str) -> float:
    length = produced.seconds
    if length is None:
        # Older videos can be shown even though their produced row predates saved lengths.
        try:
            with TemporaryDirectory() as folder:
                local = Path(folder) / "video"
                file_store.copy_to(file, local)
                length = assembly.seconds_of(local)
        except OSError, ValueError, KeyError, assembly.AssemblyFailed:
            length = None
    if length is None or not math.isfinite(length) or length <= 0:
        raise serializers.ValidationError({"fixes": "The video's length could not be read."})
    return length


def _scene_number(video: ProducedItem) -> int | None:
    return video.scene.number if video.scene is not None else None


def _label(video: ProducedItem, *, multi_ad: bool, from_attachment: bool) -> str:
    ad = f"Ad {video.job.number}"
    if video.kind == ProducedItem.Kind.FINISHED_AD:
        return ad if multi_ad else "Your ad"
    scene = f"Scene {_scene_number(video)}"
    if video.remake and not from_attachment:
        scene = f"{scene} · {work.try_name(video).capitalize()}"
    else:
        scene += " clip"
    return f"{ad} · {scene}" if multi_ad else scene


def _cut_scenes(video: ProducedItem) -> dict[int, Scene]:
    cut_clips = {cut["clip"] for cut in video.cuts if cut.get("clip") is not None}
    clips = ProducedItem.objects.filter(
        pk__in=cut_clips, job=video.job, kind=ProducedItem.Kind.CLIP
    )
    return {clip.pk: clip.scene for clip in clips.select_related("scene") if clip.scene is not None}


def _place_in_cut(fix: MarkedFix, video: ProducedItem, scenes: dict[int, Scene]) -> None:
    for cut in video.cuts:
        clip = cut.get("clip")
        start, end = float(cut["start"]), float(cut["end"])
        if clip is None or not start <= fix.at < end:
            continue
        fix.scene = int(cut["scene"])
        fix.scene_ref = scenes.get(clip)
        fix.cut_start, fix.cut_end = start, end
        fix.scene_seconds = round(fix.at - start, 6)
        source_at = float(cut.get("clip_start", 0)) + fix.scene_seconds
        fix.clip_seconds = min(source_at, float(cut.get("clip_end", source_at)))
        return


def shown(message: Message) -> dict[str, object] | None:
    video = getattr(message, "marked_video", None)
    if video is None:
        return None
    photos: dict[int, list[int]] = defaultdict(list)
    for attachment in message.attachments.all():
        if attachment.marked_fix_id is not None:
            photos[attachment.marked_fix_id].append(attachment.position)
    return {
        "video": {
            "label": video.label,
            "finished_ad": video.finished_ad,
            "ad": video.ad,
            "scene": video.scene,
            "length": video.length,
            "newest": video.newest,
        },
        "fixes": [
            {
                "number": fix.number,
                "at": fix.at,
                "scene": fix.scene,
                "words": fix.words,
                "boxes": fix.boxes,
                "picture": file_store.url(fix.picture) if fix.picture else None,
                "photos": photos[fix.pk],
            }
            for fix in video.fixes.all()
        ],
    }
