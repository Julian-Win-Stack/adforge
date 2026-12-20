"""Admission for the same shop-photo side check used when drawing a product shot."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from django.conf import settings

from . import (
    library_items,
    photo_polish,
    product_card,
    product_edges,
    real_pictures,
    side_check,
)
from .key_moment import replaying_archived_clip
from .library import LibraryEntry
from .models import Job, Scene
from .plan_checks import new_scene
from .plan_form import (
    ScenePlan,
    SceneWithPurpose,
    photo_showing_shot_saved,
    restoring_archived_plan,
)
from .scene_paths import free_scene_path

type _AnswerKey = tuple[str, str, str]


@dataclass(frozen=True)
class _Question:
    scene: int
    photo: LibraryEntry
    words: str
    owner_quote: str = ""

    def key(self, product: str) -> _AnswerKey:
        return product, self.photo.file, self.words


class _AwaitingAnswers(Exception):
    def __init__(self, job: Job, product: str, questions: list[_Question]) -> None:
        self.job = job
        self.product = product
        self.questions = questions


class SideReview:
    """Validate the current normalized inputs, asking only after the plan lock is released."""

    def __init__(self, *, through: int | None = None) -> None:
        self._through = through
        self._answers: dict[_AnswerKey, side_check.SideAnswer | None] = {}
        self._refusals: list[side_check.Finding] = []
        self._quote_notes: list[side_check.Finding] = []

    def run[Result](self, save: Callable[[], Result]) -> Result:
        while True:
            try:
                return save()
            except _AwaitingAnswers as pending:
                for question in pending.questions:
                    key = question.key(pending.product)
                    if key not in self._answers:
                        self._answers[key] = side_check.ask(
                            pending.job, question.photo.file, question.words, scene=question.scene
                        )

    def problems(
        self,
        job: Job,
        scenes: Iterable[tuple[int, ScenePlan]],
        originals: Sequence[LibraryEntry],
        *,
        current: Scene | None = None,
        previous: ScenePlan | None = None,
    ) -> list[str]:
        self._refusals = []
        self._quote_notes = []
        if (
            not settings.SIDE_CHECK_BEFORE_DRAW
            or restoring_archived_plan()
            or replaying_archived_clip()
        ):
            return []
        photos = {photo.number: photo for photo in originals}
        questions = [
            _Question(number, photo, scene.shows.strip(), _owner_quote(scene))
            for number, scene in scenes
            if (choice := _drawn_from(scene)) is not None
            and (photo := photos.get(choice)) is not None
            and library_items.is_original_shop_photo(photo.model_copy(update={"words": None}))
            and _needs_question(job, number, scene, photo, current=current, previous=previous)
        ]
        needs_vision: list[_Question] = []
        for question in questions:
            note = side_check.owner_request(
                job.session,
                question.owner_quote,
                through=self._through,
                scene=question.scene,
                photo=question.photo.number,
            )
            if note is not None:
                self._quote_notes.append(note)
                if note.owner_asked:
                    continue
            needs_vision.append(question)
        if not needs_vision:
            return []
        product = product_card.card_of(job).name
        pending = [q for q in needs_vision if q.key(product) not in self._answers]
        if pending:
            raise _AwaitingAnswers(job, product, pending)
        self._refusals = [
            note
            for q in needs_vision
            for note in side_check.refusals(q.scene, q.photo.number, self._answers[q.key(product)])
        ]
        if not self._refusals:
            return []
        return [
            *(note.line for note in self._refusals),
            side_check.refusal(job, [], inventory=originals),
        ]

    def feedback(self, job: Job, *, saved: bool) -> str:
        # Refusal notices belong outside the transaction that rejected a plan or edit.
        for finding in self._refusals:
            finding.record(job)
        notes = []
        for finding in self._quote_notes:
            if saved or not finding.owner_asked:
                finding.record(job)
                notes.append("\n" + finding.line)
        return "".join(notes)


def _owner_quote(plan: ScenePlan) -> str:
    return (plan.owner_asked_for or "").strip() if isinstance(plan, SceneWithPurpose) else ""


def _needs_question(
    job: Job,
    number: int,
    plan: ScenePlan,
    photo: LibraryEntry,
    *,
    current: Scene | None,
    previous: ScenePlan | None,
) -> bool:
    scene = new_scene(job, number, plan, free_scene_path(plan))
    if current is not None:
        scene.excluded = current.excluded
        scene.owner_part = current.owner_part
        scene.owner_part_picture_id = current.owner_part_picture_id
    if real_pictures.picture_reference_why(scene, photo) or _saved_keep(scene, photo):
        return False
    if current is None or previous is None or _owner_quote(plan) != _owner_quote(previous):
        return True
    saved = photo_showing_shot_saved(current.planned_product_photo)
    return not (
        saved == photo.number
        and previous.shows.strip() == plan.shows.strip()
        and _drawn_view(previous, current.owner_video)
        and not _saved_keep(current, photo)
    )


def _saved_keep(scene: Scene, photo: LibraryEntry) -> bool:
    """Recheck the keep decision from live, saved inputs on every locked pass."""
    from agents.one_agent_scenes import around_person

    if real_pictures.not_kept_why(scene, photo, polish=False):
        return False
    edge = product_edges.saved_mark(scene.job, photo)
    if edge is None or edge.cut_off:
        return False
    if photo_polish.failed(photo):
        pixels = photo_polish.product_pixels(scene.job, photo, prepared_only=True)
        if pixels is None or pixels < photo_polish.POLISH_MIN_PRODUCT_PIXELS:
            return False
    return not real_pictures.customer_face_why(scene, photo, around_person(scene, ()))


def _drawn_view(scene: ScenePlan, owner_video: int | None) -> bool:
    return (
        scene.on_screen != "text"
        and scene.product_motion != "not shown"
        and owner_video is None
        and scene.starts_from == "drawn"
        and scene.start_photo is None
        and bool(scene.shows.strip())
    )


def _drawn_from(scene: ScenePlan) -> int | None:
    if (
        isinstance(scene, SceneWithPurpose)
        and _drawn_view(scene, scene.owner_video)
        and isinstance(scene.photo_this_way, int)
    ):
        return scene.photo_this_way
    return None
