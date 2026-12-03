"""The planned video moment used as a movement reference: only from a video the owner sent,
never from the shop's own page videos."""

from agents.loop import Refused
from jobs import cut_and_send
from jobs.library import SentPiece
from jobs.models import Scene
from jobs.scene_details import ScenePiece
from jobs.watcher import owner_video_attachment


def pieces_for(scene: Scene) -> list[SentPiece]:
    if scene.piece is None:
        return []
    piece = ScenePiece.model_validate(scene.piece)
    pieces, _, _, _ = cut_and_send._pieces(scene, [piece])
    return pieces


def refuse_page_video(scene: Scene, piece: ScenePiece | None) -> None:
    """Refuse a moment of the shop's own page video: the video model copies the footage it is
    sent, so the shop's video would end up in the ad. Page videos are for watching only."""
    if piece is None:
        return
    video = scene.job.product.videos.filter(position=piece.video).first()
    if video is None or owner_video_attachment(scene.job, video.file) is not None:
        return
    raise Refused(
        f"page video {piece.video} is the shop's own footage and is never sent to "
        "filming: watch its moments for ideas only. Only a video the owner sent can give a "
        "scene a video moment. Remove it with set_references no_piece and film "
        "from a starting picture or example pictures."
    )
