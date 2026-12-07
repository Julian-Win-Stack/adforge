"""The planned video moment used as a movement reference: only from a video the owner sent,
never from the shop's own page videos. The video model copies the footage it is sent, so a
page video's moment would put the shop's own video in the ad; page videos are for watching."""

from agents.loop import Refused
from chat.models import Message
from jobs import cut_and_send, notices
from jobs.library import SentPiece
from jobs.models import Scene
from jobs.scene_details import ScenePiece
from jobs.watcher import owner_video_attachment


def pieces_for(scene: Scene) -> list[SentPiece]:
    """The scene's planned moment, cut for filming; none when it is a page video's, which a
    scene planned before page videos were barred may still hold."""
    if scene.piece is None:
        return []
    piece = ScenePiece.model_validate(scene.piece)
    if _is_page_video(scene, piece):
        notices.post_notice(
            scene.job,
            notices.PAGE_VIDEO_LEFT_OUT,
            f"Scene {scene.number}'s moment of page video {piece.video} wasn't sent to "
            "filming: the shop's own footage never goes in the ad.",
            Message.Level.INFO,
            scene=scene.number,
        )
        return []
    pieces, _, _, _ = cut_and_send._pieces(scene, [piece])
    return pieces


def refuse_page_video(scene: Scene, piece: ScenePiece | None) -> None:
    """Refuse a moment of the shop's own page video."""
    if piece is not None and _is_page_video(scene, piece):
        raise Refused(
            f"page video {piece.video} is the shop's own footage and is never sent to "
            "filming: watch its moments for ideas only. Only a video the owner sent can give "
            "a scene a video moment. Remove it with set_references no_piece and film "
            "from a starting picture or example pictures."
        )


def holds_page_video(scene: Scene) -> bool:
    """Whether the scene's saved moment is from a shop page video, which filming leaves out."""
    return scene.piece is not None and _is_page_video(scene, ScenePiece.model_validate(scene.piece))


def _is_page_video(scene: Scene, piece: ScenePiece) -> bool:
    video = scene.job.product.videos.filter(position=piece.video).first()
    return video is not None and owner_video_attachment(scene.job, video.file) is None
