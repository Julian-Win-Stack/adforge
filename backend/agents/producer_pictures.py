"""Make pictures and manage pictures and clips from the shop owner's messages."""

from collections import Counter

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field

from chat import messages, picture_progress
from chat.models import Attachment, Message, Session
from jobs import (
    notices,
    owner_answers,
    owner_parts,
)
from jobs.library import LibraryEntry, available_library, library_of
from jobs.library_items import library_line
from jobs.made_pictures import PictureNotMade, make_picture
from jobs.models import (
    Job,
    ProducedItem,
    Scene,
)
from jobs.notices import post_notice
from jobs.picture_rules import PACKAGING_FACT
from jobs.reference_photos import ReferencePhotoUnusable

from . import (
    hard_list,
    owner_quotes,
)
from .loop import Failed, Refused, Tool, post_notice_or_record
from .models import ToolCall
from .producer_common import (
    AdTool,
    _a_checked_scene,
    _no_clip_being_made,
    _owner_photos,
    _page_checked,
    _product_job,
    _with_checked_page,
    _with_product_page,
    listed_numbers,
    normalised_note,
    owner_file_names,
)
from .scene_agent.photos import evidence_photos


class MakePicture(Tool):
    """Make a picture and post it in the chat, with or without an ad or product page.
    Name earlier chat pictures to combine them or make a change. Chat pictures are sent
    whole. When there is a product library, check and keep the new picture there too."""

    name = "make_picture"

    prompt: str = Field(
        description="What to draw, in full: the picture model reads only this and the "
        f"references, as pictures 1, 2, 3... in the order given. {PACKAGING_FACT}"
    )
    references: list[int] = Field(
        default_factory=list,
        description="Library picture numbers in order, before any chat pictures. Empty for none.",
    )
    chat_pictures: list[int] = Field(
        default_factory=list,
        description="Chat picture numbers shown by the app, in order, after the library pictures. "
        "Use for owner photos and pictures already posted in this chat. Empty for none.",
    )
    label: str = Field(description="One sentence saying what the picture shows, for its label.")
    standalone_request: str | None = Field(
        default=None,
        description="The owner's exact words in their latest message asking for only a picture. "
        "Null when making a picture for an ad.",
    )

    def run(self, call: ToolCall) -> str:
        if not self.prompt.strip() or not self.label.strip():
            raise Refused("a picture needs a prompt and a label.")
        job = _product_job(call)
        if self.standalone_request is not None:
            _check_standalone_request(call, self.standalone_request)
        standalone = job is None or self.standalone_request is not None
        library_job = (
            job
            if job is not None and (_page_checked(job) or available_library(job.product).exists())
            else None
        )
        library = {item.number: item for item in library_of(library_job)} if library_job else {}
        missing = [number for number in self.references if number not in library]
        if missing:
            held = (
                f"Its items are {listed_numbers(sorted(library))}." if library else "It is empty."
            )
            raise Refused(f"the ad's library has no item {listed_numbers(missing)}. {held}")
        attached = (
            messages.chat_pictures(call.session, through=call.read_up_to)
            if self.chat_pictures
            else {}
        )
        missing = [number for number in self.chat_pictures if number not in attached]
        if missing:
            raise Refused(f"the chat has no picture {listed_numbers(missing)}.")
        chat_references = [(number, attached[number].file) for number in self.chat_pictures]
        ancestry = []
        if library_job is not None and chat_references:
            ancestry = library_ancestry(library_job, library, {file for _, file in chat_references})
        if library_job is not None:
            hard_list.refuse_how_to_photo(library_job, [*self.references, *ancestry])
        try:
            made = make_picture(
                call.session,
                job=library_job,
                prompt=self.prompt,
                references=[library[number] for number in self.references],
                chat_pictures=chat_references,
                chat_ancestry=ancestry,
                label=self.label.strip(),
                paid_under=call.pk,
                quality="medium" if standalone else "high",
                on_drawing=lambda size: picture_progress.start(call, size),
            )
        except PictureNotMade as not_made:
            post_notice_or_record(
                call.session,
                job,
                notices.MADE_PICTURE_FAILED,
                f"The producer's make_picture made no picture ({not_made}). The producer was "
                "told and carries on.",
            )
            if standalone:
                _notice_picture_failed(call)
            raise Failed(
                f"the picture wasn't stored, as {not_made}. Change the prompt or the "
                "references and make it again, or go on without it."
            ) from not_made
        except Exception:
            if standalone:
                _notice_picture_failed(call)
            raise
        number = _show_made_picture(call, made.file)
        shown = f"Posted chat picture {number}: {self.label.strip()}"
        item = made.item
        if item is None:
            return shown
        return (
            f"Made library item {item.number}, checked once and passed: "
            f"{library_line(item)} Call see with what library_item and number {item.number} "
            f"before a scene's references name it.\n{shown}"
        )


def _check_standalone_request(call: ToolCall, quote: str) -> None:
    """A standalone request must come from the owner message the Producer is answering."""
    owner = call.session.messages.filter(role=Message.Role.USER, pasted_page=False)
    if call.read_up_to is not None:
        owner = owner.filter(seq__lte=call.read_up_to)
    latest = owner.order_by("-seq")[:1]
    try:
        owner_quotes.check_quotes(latest, [quote])
    except owner_quotes.QuoteNotFound as wrong:
        raise Refused("quote the owner's latest request for a picture exactly.") from wrong


def library_ancestry(
    job: Job,
    library: dict[int, LibraryEntry],
    files: set[str],
    *,
    include_page_views: bool = False,
) -> list[int]:
    """Find library inputs of reused scene pictures, including nested references."""
    found = {number for number, item in library.items() if item.file in files}
    produced = ProducedItem.objects.filter(
        job__product_id=job.product_id,
        scene__isnull=False,
        kind__in=(ProducedItem.Kind.STARTING_PICTURE, ProducedItem.Kind.END_PICTURE),
    ).select_related("made_from")
    pending = list(produced.filter(file__in=files))
    seen: set[int] = set()
    while pending:
        seen.update(picture.pk for picture in pending)
        earlier: set[int] = set()
        for picture in pending:
            inputs = evidence_photos(picture, include_page_views=include_page_views)
            if picture.kind == ProducedItem.Kind.END_PICTURE and picture.made_from is not None:
                inputs += evidence_photos(picture.made_from, include_page_views=include_page_views)
            found.update(
                photo.library_number
                for photo in inputs
                if photo.library_number is not None and photo.library_number in library
            )
            earlier.update(
                photo.scene_picture for photo in inputs if photo.scene_picture is not None
            )
        pending = list(produced.filter(pk__in=earlier - seen))
    return sorted(found)


def _notice_picture_failed(call: ToolCall) -> None:
    text = "I couldn't make that picture."
    if not call.session.messages.filter(
        role=Message.Role.NOTICE, text=text, created_at__gte=call.created_at
    ).exists():
        notices.record(call.session, notices.OWNER_PICTURE_FAILED, text, Message.Level.PROBLEM)


def _show_made_picture(call: ToolCall, file: str) -> int:
    """Post a paid picture once, including when a worker stopped before it saved the result."""
    with transaction.atomic():
        locked = Session.objects.select_for_update().get(pk=call.session_id)
        pictures = messages.chat_pictures(locked)
        for number, picture in pictures.items():
            if picture.file == file and picture.message.role == Message.Role.AGENT:
                return number
        posted = messages.add(
            locked,
            role=Message.Role.AGENT,
            carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, file)],
        )
        picture_progress.land(call, posted)
        return next(
            number
            for number, picture in messages.chat_pictures(locked).items()
            if picture.message_id == posted.pk
        )


class OwnerPhotoShows(BaseModel):
    """One of the shop owner's photos to add to the library, and what it shows."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    photo: int = Field(
        description='The photo\'s number, as the chat gives it: "owner photo 3" is 3.'
    )
    shows: str = Field(
        description="The one thing in it to keep, in a few words, from what the shop owner "
        "said of it: the photo goes in as a clean picture of only that thing, drawn from it."
    )


class AddToLibrary(Tool):
    """Add photos and videos the shop owner attached in this chat to the Product library,
    so a scene's references can name them like any other item: each photo
    as a clean picture of only the thing its `shows` names, drawn from it (never the photo as
    sent), and labelled; each video watched into moments, its look frames added. Hands back
    each new item's number and label, and each video's moments."""

    name = "add_to_library"

    photos: list[OwnerPhotoShows] = Field(
        description="The shop owner's photos to add, each once. Empty for none."
    )
    videos: list[int] = Field(
        description="The shop owner's videos to add, by their number as the chat gives it: "
        '"owner video 2" is 2. Empty for none.'
    )

    def run(self, call: ToolCall) -> str:
        page_needed = "their files go into its library"
        if not self.photos and not self.videos:
            # An empty call must not make an idle ad look like it has recent work.
            _with_checked_page(call.session.jobs.order_by("number").first(), page_needed)
            return "No photo or video was named, so nothing was added."
        job = _with_product_page(call, page_needed)
        photos = messages.owner_photos(call.session, through=call.read_up_to)
        videos = messages.owner_videos(call.session, through=call.read_up_to)
        supplied_photos = [each.photo for each in self.photos]
        chosen = {each.photo: each for each in self.photos}
        chosen_videos = list(dict.fromkeys(self.videos))
        wrong = [number for number in chosen if number not in photos]
        wrong_videos = [number for number in chosen_videos if number not in videos]
        if wrong or wrong_videos:
            raise Refused(f"the chat has {_owner_photos(photos)} and {_owner_videos(videos)}.")
        if any(not each.shows.strip() for each in chosen.values()):
            raise Refused("say what each photo shows.")
        taken: list[tuple[str, owner_answers.Taken]] = [
            (
                f"Owner photo {each.photo}: ",
                owner_answers.into_the_library(
                    job,
                    photos=[photos[each.photo].file],
                    videos=[],
                    shows=each.shows.strip(),
                    cleaned_of=each.shows.strip(),
                    without_it="the scene goes on without it",
                ),
            )
            for each in chosen.values()
        ]
        for number in chosen_videos:
            taken.append(
                (
                    f"Owner video {number}: ",
                    owner_answers.into_the_library(
                        job,
                        photos=[],
                        videos=[videos[number].file],
                        shows="",
                        cleaned_of="",
                        without_it="",
                    ),
                )
            )
        added = [item for _, each in taken for item in each.added]
        watched = [video for _, each in taken for video in each.watched]
        # A watched video's look frames can enter the library too, but aren't owner photos.
        photos_in = {
            number
            for number, (_, part) in zip(chosen, taken[: len(chosen)], strict=True)
            if part.added
        }
        videos_in = {
            number
            for number, (_, part) in zip(chosen_videos, taken[len(chosen) :], strict=True)
            if part.watched
        }
        with transaction.atomic():
            if photos_in or watched:
                post_notice(
                    job,
                    notices.REPLY,
                    _what_went_in(len(photos_in), len(watched)),
                    Message.Level.INFO,
                )
        said = "\n".join(
            named + line[:1].lower() + line[1:] for named, each in taken for line in each.said
        )
        changes = [
            *_duplicate_files("owner photo", supplied_photos, "went in once", photos_in),
            *_duplicate_files("owner video", self.videos, "went in once", videos_in),
        ]
        if not added and not watched:
            raise Failed("\n".join(["nothing was added to the library.", said, *changes]))
        handoff = (
            "Give scene-note pictures to draw_scene_picture by library number. "
            "Call see on a library_item by its number "
            "when you need to know what it shows. For a file you can't use, call "
            "cant_use_owner_files with a plain reason."
        )
        return "\n".join([said, handoff, *changes])


class CantUseOwnerFiles(Tool):
    """Tell the shop owner plainly why named photos or videos can't be used, and settle
    those files. A photo the owner sends with a scene note goes in that scene's picks, or
    this tool says why not. This runs while paused and leaves the turn open for other work."""

    name = "cant_use_owner_files"
    runs_while_paused = True

    photos: list[int] = Field(
        default=[], description="Owner photo numbers that can't be used. Empty for none."
    )
    videos: list[int] = Field(
        default=[], description="Owner video numbers that can't be used. Empty for none."
    )
    reason: str = Field(min_length=1, description="Why they can't be used, in plain owner words.")

    def run(self, call: ToolCall) -> str:
        reason = self.reason.strip()
        if not reason:
            raise Refused("say plainly why these files can't be used.")
        if not self.photos and not self.videos:
            return "No photo or video was named, so nothing was settled."
        named: list[str] = []
        files: list[Attachment] = []
        changes: list[str] = []
        for kind, numbers, owned in (
            ("photo", self.photos, messages.owner_photos(call.session, through=call.read_up_to)),
            ("video", self.videos, messages.owner_videos(call.session, through=call.read_up_to)),
        ):
            changes.extend(_duplicate_files(kind, numbers, "was settled once"))
            unique = list(dict.fromkeys(numbers))
            if any(number not in owned for number in unique):
                raise Refused(f"the chat has {owner_file_names(kind, owned)}: name one it has.")
            files.extend(owned[number] for number in unique)
            named.extend(f"{kind} {number}" for number in unique)
        job = _product_job(call)
        if job is None:
            raise Refused("the ad hasn't started yet.")
        text = f"I can't use your {' and '.join(named)}. {reason}"
        with transaction.atomic():
            # A restarted checkpoint must not post its explanation twice.
            if not call.session.messages.filter(
                role=Message.Role.NOTICE, text=text, created_at__gte=call.created_at
            ).exists():
                post_notice(job, notices.REPLY, text, Message.Level.INFO)
            Attachment.objects.filter(pk__in=[file.pk for file in files]).update(
                settled_at=timezone.now()
            )
        answer = (
            "Told the shop owner why those files can't be used and settled them. "
            "Carry on with the rest of the work."
        )
        return "\n".join([answer, *changes])


def _duplicate_files(
    kind: str, numbers: list[int], outcome: str, succeeded: set[int] | None = None
) -> list[str]:
    return [
        f"Code changed: {kind} {number} was named {'twice' if count == 2 else 'more than once'} "
        f"and {outcome if succeeded is None or number in succeeded else 'was tried once'}."
        for number, count in Counter(numbers).items()
        if count > 1
    ]


def _what_went_in(photos_in: int, videos_in: int) -> str:
    """The shop owner's reply for what they sent that went in: how many photos and videos."""
    photos = f"{photos_in} photo{'s' if photos_in != 1 else ''}" if photos_in else ""
    videos = f"{videos_in} video{'s' if videos_in != 1 else ''}" if videos_in else ""
    return f"Thanks, I have your {' and '.join(each for each in (photos, videos) if each)}."


def _owner_videos(numbers: dict[int, Attachment]) -> str:
    return owner_file_names("video", numbers)


class CorrectOwnerPart(AdTool):
    """Draw the picture of a part of the product a scene shows that no photo shows again,
    once the shop owner said what to change in it, or sent a photo of that part. The part
    is one thing for the whole ad: every scene showing it without a clip yet takes the
    change. The new picture is shown as information and can be filmed immediately. Wait until
    the scene's clip finishes before correcting it."""

    name = "correct_owner_part"

    scene: int = Field(
        description="The number of the scene. Only a scene that holds an owner part "
        "(set_owner_part) has a part to correct."
    )
    words: str | None = Field(
        description="How the part should look now, as one sentence in the shop owner's own "
        "words. When they only said what to change, the part's look as it was, with their "
        "change in it. Null when they only sent a photo."
    )
    photo: int | None = Field(
        description="The photo of the part they attached, by its number as the chat gives it: "
        '"owner photo 3" is 3. Null for none.'
    )

    def run(self, call: ToolCall) -> str:
        scene = _a_checked_scene(call, self.scene, ad=self.ad)
        part = owner_parts.owner_part(scene)
        if part is None:
            raise Refused(
                f"scene {scene.number} shows no part drawn without a photo, so there is nothing "
                "of it to correct. Make its clip again with a note instead."
            )
        words = normalised_note(self.words)
        if not words and self.photo is None:
            raise Refused(
                "say how the shop owner wants the part to look, in their words, or which photo "
                "of it they sent."
            )
        file = None
        if self.photo is not None:
            attached = messages.owner_photos(call.session, through=call.read_up_to)
            if self.photo not in attached:
                raise Refused(f"the chat has {_owner_photos(attached)}.")
            file = attached[self.photo].file
        _no_clip_being_made(scene)
        try:
            if file is not None:
                owner_parts.photo_correction(scene, file, words)
            else:
                owner_parts.words_correction(scene, words)
        except ReferencePhotoUnusable as unusable:
            raise Refused(str(unusable)) from unusable
        scene.refresh_from_db()
        call.asked_about = "the owner part"
        return _part_drawn(scene, part)


def _part_drawn(scene: Scene, part: owner_parts.OwnerPart) -> str:
    """Draw and show the part, returning its library picture or the reason it failed."""
    try:
        owner_parts.draw_part_picture(scene)
    except owner_parts.PartPictureFailed as failed:
        retry = "Use draw_scene_picture to try drawing the part again."
        return (
            f"Scene {scene.number}'s picture of {part.what} could not be drawn: {failed}. {retry}"
        )
    return (
        f"Scene {scene.number}'s picture of {part.what} was drawn "
        f"({_library_picture(scene)}) and shown in the chat."
    )


def _library_picture(scene: Scene) -> str:
    """The scene's owner part's picture, by its library number, such as "library picture 7"."""
    scene.refresh_from_db()
    item = owner_parts.part_picture(scene)
    assert item is not None, "the part has its picture"
    return f"library picture {item.number}"
