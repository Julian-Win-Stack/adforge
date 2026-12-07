"""Keep Claude's file ids by picture, shared across sessions and workers."""

import anthropic

from jobs.job_locks import CLAUDE_FILE_LOCK, one_at_a_time

from .models import ClaudeFile
from .types import Image, LoadedImage, TurnRequest


def file_ids_for(
    client: anthropic.Anthropic, request: TurnRequest, *, replacing: frozenset[str] = frozenset()
) -> dict[str, str]:
    """Find the file id for every picture, uploading missing or rejected files."""
    if not request.images:
        return {}
    pictures = {image.key: image for image in request.images}
    ids = dict(ClaudeFile.objects.filter(key__in=pictures).values_list("key", "file_id"))
    for key, picture in pictures.items():
        saved = ids.get(key)
        if saved is None or saved in replacing:
            ids[key] = _upload_once(client, request, picture, replacing=replacing)
    return ids


def _upload_once(
    client: anthropic.Anthropic, request: TurnRequest, picture: Image, *, replacing: frozenset[str]
) -> str:
    with one_at_a_time(CLAUDE_FILE_LOCK, picture.key):
        uploaded = ClaudeFile.objects.filter(pk=picture.key).first()
        if uploaded is not None and uploaded.file_id not in replacing:
            return uploaded.file_id
        if isinstance(picture, LoadedImage):
            image = picture
        else:
            assert request.load_image is not None
            image = request.load_image(picture)
        extension = image.media_type.split("/", 1)[1]
        result = client.files.upload(file=(f"picture.{extension}", image.data, image.media_type))
        if uploaded is None:
            ClaudeFile.objects.create(key=picture.key, file_id=result.id)
        else:
            uploaded.file_id = result.id
            uploaded.save(update_fields=["file_id"])
        return result.id
