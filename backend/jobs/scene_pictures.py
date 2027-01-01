"""Current scene-picture inputs and the pictures the owner can name."""

from typing import TYPE_CHECKING, Literal

from django.db.models import Q, QuerySet

from . import cut_and_send, library_items
from .library import CustomerPhoto, PagePhoto
from .models import (
    HISTORICAL_SCENE_WORK,
    PICTURE_PLAN_CHOICES,
    PRODUCT_FRAME_CHOICES,
    ProducedItem,
    Scene,
    SceneStep,
)

if TYPE_CHECKING:
    from chat.models import Attachment

type PictureKind = Literal["starting_picture", "end_picture"]
DRAWING_STEPS = (
    HISTORICAL_SCENE_WORK,
    SceneStep.Kind.DRAW_SCENE_PICTURE,
    SceneStep.Kind.END_SCENE_PICTURE,
)
SAVED_PICTURE_STEP = Q(step__kind=HISTORICAL_SCENE_WORK) | Q(step__status=SceneStep.Status.FINISHED)


def numbered(scene: Scene, kind: PictureKind, number: int) -> ProducedItem | None:
    """Find a picture by its per-kind scene-card number."""
    return scene.produced.filter(kind=kind, version=number).exclude(file="").first()


def from_agent(picture: ProducedItem) -> bool:
    return picture.step is not None and picture.step.kind in DRAWING_STEPS


def current(scene: Scene) -> ProducedItem | None:
    picture = (
        scene.produced.filter(
            SAVED_PICTURE_STEP,
            kind=ProducedItem.Kind.STARTING_PICTURE,
            step__kind__in=DRAWING_STEPS,
        )
        .order_by("-created_at", "-pk")
        .first()
    )
    clip = (
        scene.produced.filter(
            kind=ProducedItem.Kind.CLIP,
            picture__step__kind__in=DRAWING_STEPS,
            step__status=SceneStep.Status.FINISHED,
        )
        .select_related("picture")
        .order_by("-created_at", "-pk")
        .first()
    )
    # An unfilmed redraw does not replace the picture of the clip kept in the ad.
    # The agent's film tool independently chooses its newest draw.
    if clip is not None and clip.picture is not None and matches(clip.picture, scene):
        return clip.picture
    if picture is None or not matches(picture, scene):
        return None
    return picture


def matches(picture: ProducedItem, scene: Scene) -> bool:
    return not mismatch(picture, scene)


def mismatch(picture: ProducedItem, scene: Scene) -> str:
    """Why `picture` is not made for `scene` as it stands, in plain words; blank when it is."""
    if scene.on_screen:
        if picture.step is None:
            return "it has no record of the plan it was made for"
        for field in PICTURE_PLAN_CHOICES:
            if picture.step.plan_choices.get(field) != getattr(scene, field):
                return f"the plan's {field} changed since it was made"
        drawn_choices = scene.drawn_frame_choices()
        for field in PRODUCT_FRAME_CHOICES:
            used = picture.step.plan_choices.get(field) or None
            if used is None and field not in drawn_choices:
                continue
            if used != (getattr(scene, field) or None):
                return f"the plan's {field} changed since it was made"
    record = picture.sent or {}
    if scene.people is not None:
        from .cast import recorded_portraits_fit

        if not recorded_portraits_fit(picture.step.plan_choices if picture.step else None, scene):
            return "a person's portrait in the scene changed since it was made"
    for field, value in record.get("scene", {}).items():
        if getattr(scene, field) != value:
            return f"the scene's {field} changed since it was made"
    if "planned_colour" in record and record["planned_colour"] != cut_and_send.planned_colour(
        scene
    ):
        return "the planned product colour changed since it was made"
    drawn_from = _place_inputs(picture)
    if drawn_from:
        from .work import place_inputs_now

        if drawn_from not in place_inputs_now(scene):
            return "the place picture it was drawn from changed"
    entries = library_items.drawing_photos(scene.job, include_retained=True)
    originals = {item.number: item.file for item in entries}
    page_photos = {
        (customer, position): file
        for customer, position, file in scene.job.product.photos.values_list(
            "from_customer", "position", "file"
        )
    }
    for item in entries:
        if isinstance(item.source, (CustomerPhoto, PagePhoto)):
            key = isinstance(item.source, CustomerPhoto), item.source.photo
            if page_photos.get(key) != item.file:
                originals.pop(item.number, None)
    if not _photos_match(picture, originals):
        return "a library photo it was made from changed or is no longer in the library"
    return ""


def _photos_match(picture: ProducedItem, originals: dict[int, str]) -> bool:
    """An edit inherits source photos, but its own row and colour replace the old snapshot."""
    assert picture.scene_id is not None
    seen: set[int] = set()
    while picture.pk not in seen:
        seen.add(picture.pk)
        record = picture.sent or {}
        if not all(
            originals.get(int(photo["library_number"])) == photo.get("original_file", photo["file"])
            for photo in record.get("photos", [])
            # A page view code added never makes a picture stale: it isn't the agent's pick
            # (agents.scene_agent.page_views), and each call adds the views afresh.
            if photo.get("library_number") and not photo.get("page_view")
        ):
            return False
        edited_from = record.get("edited_from")
        if not edited_from:
            return True
        previous = ProducedItem.objects.filter(pk=edited_from, scene_id=picture.scene_id).first()
        if previous is None:
            return False
        picture = previous
    return False


def _place_inputs(picture: ProducedItem) -> list[str]:
    """The produced pictures (no library photo) a starting picture was drawn from, in the order
    sent. An edit sends none of its own; it keeps those of the picture it edits."""
    seen: set[int] = set()
    while picture.pk not in seen:
        seen.add(picture.pk)
        record = picture.sent or {}
        files = [
            str(photo["file"])
            for photo in record.get("photos", [])
            if not photo.get("library_number") and not photo.get("scene_picture")
        ]
        if files:
            return files
        previous = ProducedItem.objects.filter(pk=record.get("edited_from") or 0).first()
        if previous is None:
            return []
        picture = previous
    return []


def visible(picture: ProducedItem) -> bool:
    # An owner-requested restore is shown even when its replacement clip costs money.
    if picture.back_to is not None:
        return True
    scene = picture.scene
    assert scene is not None
    clips = scene.produced.filter(
        kind=ProducedItem.Kind.CLIP, step__status=SceneStep.Status.FINISHED
    )
    if clips.filter(picture=picture).exists():
        return True
    if clips.exists():
        return False
    newest = (
        scene.produced.filter(
            SAVED_PICTURE_STEP,
            kind=ProducedItem.Kind.STARTING_PICTURE,
            step__kind__in=DRAWING_STEPS,
        )
        .order_by("-created_at", "-pk")
        .first()
    )
    # Not filmed yet: shown only once it is in the chat with its scene's label, posted by
    # the film call or by show_pictures, never as a try is drawn (spec #1970, Julian
    # Dec 19 2026: "Hide them too").
    return newest == picture and in_the_chat(picture.file, scene)


def in_the_chat(file: str, scene: Scene) -> bool:
    """Whether the chat shows `file` labelled as `scene`'s picture."""
    return _scene_files(scene).filter(file=file).exists()


def newest_in_the_chat(scene: Scene) -> str | None:
    """The file of the newest picture the chat shows labelled as `scene`'s: the one its scene
    card shows as the picture its next clip is filmed from."""
    return (
        _scene_files(scene)
        .order_by("-message__seq", "-position")
        .values_list("file", flat=True)
        .first()
    )


def _scene_files(scene: Scene) -> QuerySet[Attachment]:
    from chat.models import Attachment  # noqa: PLC0415 (chat imports jobs)

    number = scene.job.number
    session = scene.job.session_id
    if session is None:
        return Attachment.objects.none()
    ad = (Q(ad=number) | Q(ad__isnull=True)) if number == 1 else Q(ad=number)
    return Attachment.objects.filter(
        ad,
        message__session_id=session,
        kind=Attachment.Kind.PICTURE,
        scene=scene.number,
    )
