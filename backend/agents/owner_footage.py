"""Place a stretch of a video the shop owner sent as a scene's clip, as it was filmed (spec
#1608): only when the owner asks, at the seconds and part of the picture asked for, muted
under the music unless the owner asked for its sound. No model is called."""

from django.db import transaction
from django.utils import timezone
from pydantic import Field, NonNegativeFloat

from adforge import file_store
from chat import messages
from chat.models import Attachment, Message, Session
from jobs import notices, owner_footage, work
from jobs.library import OWNER_FOOTAGE
from jobs.models import ProducedItem, Scene, SceneStep
from jobs.owner_footage import CannotPlay, Part
from jobs.watcher import owner_video_attachment, owner_video_name

from . import cut, loop, one_agent_note, one_agent_scenes, owner_quotes, see
from .loop import Refused, ToolResult
from .models import ToolCall
from .producer_common import AdTool, _a_checked_scene, owner_file_names
from .scene_agent import lifecycle
from .scene_agent.keep_clip import _keep

PAGE_VIDEO = (
    "page video {number} is the shop's own footage and is for watching only: only a video the "
    "owner sent in this chat can play in the ad, when the owner asks for it."
)


class UseOwnerFootage(AdTool):
    """Play a stretch of a video the shop owner sent in this chat as a scene's clip, exactly
    as it was filmed, when the owner asks for their footage in the ad. The video model is not
    involved and nothing is checked or judged. Code cuts the seconds, fills the ad's tall
    frame from the part of the picture chosen, and keeps the clip with the music over it. A
    second call for the scene makes a new version."""

    name = "use_owner_footage"

    scene: int = Field(description="The scene that plays the footage.")
    video: int = Field(description='The owner video\'s number in the chat: "owner video 2" is 2.')
    start: NonNegativeFloat = Field(description="Where the stretch starts, in the video's seconds.")
    end: NonNegativeFloat = Field(
        description="Where it ends, in the video's seconds. Seconds the owner named are used as "
        "they named them; otherwise pick them from the moments you watched and tell the owner."
    )
    part: Part = Field(
        default="middle",
        description="The part of the picture kept when it is cut to the tall frame: the middle, "
        "unless the owner asked for another part.",
    )
    sound: bool = Field(
        default=False,
        description="True plays the video's own sound under the music, only when the owner "
        "asked for it.",
    )
    owner_request: str = Field(
        description="The shop owner's own sentence asking for this footage in the ad, quoted "
        "exactly."
    )

    def run(self, call: ToolCall) -> ToolResult:
        placed = ProducedItem.objects.filter(
            step__tool_call=call, kind=ProducedItem.Kind.CLIP
        ).first()
        notes: list[str] = []
        if placed is None:
            placed = self._place(call, notes)
        assert placed.scene_id is not None
        scene = Scene.objects.get(pk=placed.scene_id)
        kept = (placed.sent or {})[OWNER_FOOTAGE]
        answer = (
            f"Kept clip {placed.pk} for scene {scene.number}: owner video {kept['video']}, "
            f"seconds {kept['start']:g} to {kept['end']:g} as filmed, the {kept['part']} of the "
            f"picture, its own sound {'on' if kept['sound'] else 'off'}."
        )
        answer += "".join(f" {note}" for note in notes)
        answer += f"\nScene {scene.number} now: {one_agent_note.scene_now(scene)}"
        return ToolResult(
            answer, see.clip_frames(placed, f"Scene {scene.number}, clip {placed.pk}")
        )

    def _place(self, call: ToolCall, notes: list[str]) -> ProducedItem:
        quote = self.owner_request.strip()
        if not quote:
            raise Refused("owner_request is blank: quote the owner's sentence asking for this.")
        if call.read_up_to is None or not owner_quotes.is_owner_sentence(
            call.session, quote, through=call.read_up_to
        ):
            raise Refused(
                "owner_request must be the owner's own sentence asking for this footage, "
                "quoted exactly as they wrote it."
            )
        scene = _a_checked_scene(call, self.scene, ad=self.ad)
        attachment = self._owner_video(call, scene)
        if scene.line:
            raise Refused(
                f"scene {scene.number} has a spoken line, and owner footage has no line of its "
                "own. Clear the line with edit_scene first, or use another scene."
            )
        video = file_store.path_of(attachment.file)
        try:
            kept = owner_footage.stretch(video, self.start, self.end)
            fitted = []
            if kept.end < self.end:
                fitted.append(
                    f"The video is {kept.video_seconds:g} s long, so the stretch ends at "
                    f"{kept.end:g} s."
                )
            if not owner_footage.has_room(video, self.part):
                fitted.append(
                    f"The video has no room to move toward the {self.part} in the tall frame, "
                    "so it shows the same as the middle."
                )
            # Sound on a video that has none would tell the owner something untrue.
            sound = self.sound and owner_footage.has_own_sound(video)
            if self.sound and not sound:
                fitted.append("The video has no sound of its own, so the footage plays silent.")
            file = owner_footage.cut(
                video, kept, self.part, sound=sound, name=f"owner-footage-{scene.pk}.mp4"
            )
        except CannotPlay as error:
            if isinstance(error, owner_footage.CutFailed):
                notices.post_notice(
                    scene.job,
                    notices.OWNER_FOOTAGE_CUT_FAILED,
                    f"Scene {scene.number}: owner video {self.video}, {self.start:g} to "
                    f"{self.end:g} s: {error}",
                    Message.Level.PROBLEM,
                    scene=scene.number,
                )
            raise Refused(f"that stretch can't play: {error}") from error
        for note in fitted:
            notices.post_notice(
                scene.job,
                notices.OWNER_FOOTAGE_FITTED,
                f"Scene {scene.number}: {note}",
                Message.Level.INFO,
                scene=scene.number,
            )
        notes.extend(fitted)
        with transaction.atomic():
            if Session.objects.select_for_update().get(pk=call.session_id).paused_at:
                raise Refused(loop.PAUSED)
            if cut.call_is_cut(call):
                raise Refused(cut.not_started(call.session_id))
            scene = one_agent_scenes.locked_scene(call, self.scene, ad=self.ad)
            one_agent_scenes.require_idle_scene(scene)
            number = messages.owner_video_number(attachment)
            if scene.owner_video != number:
                # The scene plays this video now, so a stretch of another is no longer its clip.
                scene.owner_video = number
                scene.save(update_fields=["owner_video"])
            step = SceneStep.objects.create(
                scene=scene,
                tool_call=call,
                kind=SceneStep.Kind.CLIP,
                status=SceneStep.Status.FINISHED,
                finished_at=timezone.now(),
                **SceneStep.snapshot(scene),
            )
            clip = ProducedItem.objects.create(
                job=scene.job,
                scene=scene,
                step=step,
                kind=ProducedItem.Kind.CLIP,
                version=work._next_version(scene, ProducedItem.Kind.CLIP),
                file=file,
                seconds=kept.seconds,
                change=f"Owner video {number}, seconds {kept.start:g} to {kept.end:g}",
                sent={
                    OWNER_FOOTAGE: {
                        "video": number,
                        "start": kept.start,
                        "end": kept.end,
                        "part": self.part,
                        "sound": sound,
                    }
                },
            )
            run = one_agent_scenes.open_run(scene)
            if run is not None:
                _keep(run.agent_fix, run, clip, snapshot=lifecycle._row(scene), still_wrong="")
            elif not work.finish_with_clip(scene, clip):
                raise Refused(work.stale_clip_reason(scene, clip))
            if scene.pk == scene.job.key_moment_id:
                # The owner's seconds are the moment: nothing trims or moves them.
                Scene.objects.filter(pk=scene.pk).update(
                    key_moment_seconds={"clip": clip.pk, "start": 0.0, "end": kept.seconds}
                )
            if scene.job.session is not None:
                messages.add(
                    scene.job.session,
                    role=Message.Role.AGENT,
                    ad=scene.job.number,
                    text=footage_line(attachment, kept.start, kept.end, self.part, sound),
                    carrying=[
                        messages.AttachedFile(
                            Attachment.Kind.VIDEO,
                            clip.file,
                            scene.number,
                            work.version_label(clip),
                            clip=clip,
                        )
                    ],
                )
        return clip

    def _owner_video(self, call: ToolCall, scene: Scene) -> Attachment:
        videos = messages.owner_videos(call.session, through=call.read_up_to)
        if (attachment := videos.get(self.video)) is not None:
            return attachment
        page = scene.job.product.videos.filter(position=self.video).first()
        if page is not None and not _from_the_chat(scene, page.file):
            raise Refused(PAGE_VIDEO.format(number=self.video))
        raise Refused(f"the chat has {owner_file_names('video', videos)}.")


def _from_the_chat(scene: Scene, file: str) -> bool:
    return bool(file) and owner_video_attachment(scene.job, file) is not None


def footage_line(attachment: Attachment, start: float, end: float, part: str, sound: bool) -> str:
    """The clip's words in the chat: "Your first video, 0:12 to 0:14, middle of the
    picture, sound off"."""
    name = owner_video_name(attachment, with_scene=False)
    clock = owner_footage.clock
    return (
        f"{name}, {clock(start)} to {clock(end)}, {part} of the picture, "
        f"sound {'on' if sound else 'off'}"
    )
