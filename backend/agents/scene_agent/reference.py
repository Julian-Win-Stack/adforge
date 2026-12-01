"""The planned page-video moment used as a movement reference."""

from jobs import cut_and_send
from jobs.library import SentPiece
from jobs.models import Scene
from jobs.scene_details import ScenePiece


def pieces_for(scene: Scene) -> list[SentPiece]:
    if scene.piece is None:
        return []
    piece = ScenePiece.model_validate(scene.piece)
    pieces, _, _, _ = cut_and_send._pieces(scene, [piece])
    return pieces
