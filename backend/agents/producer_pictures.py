"""Make pictures and manage pictures and clips from the shop owner's messages."""

from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field

from chat import messages
from chat.models import Attachment, Message
from jobs import (
    notices,
    owner_answers,
    owner_parts,
)
from jobs.library import library_of
from jobs.library_items import library_line
from jobs.made_pictures import PictureNotMade, make_picture
from jobs.models import (
    Scene,
)
from jobs.notices import post_notice
from jobs.reference_photos import ReferencePhotoUnusable

from . import (
    hard_list,
)
from .loop import Failed, Refused, Tool
from .models import ToolCall
from .producer_common import (
    _a_checked_scene,
    _no_clip_being_made,
    _owner_photos,
    _the_job,
    _with_its_page,
    listed_numbers,
    normalised_note,
)


class MakePicture(Tool):
    """Make a picture with the picture model, from your own prompt and pictures from the
    ad's library as references, and store it in the library as a new item with your label,
    to send like any other. Combining several sides of the product into one picture is one
    use of it. The picture is checked once: the product must be unchanged from its
    references and the picture show what your label says. Hands back the new item's number,
    or why it couldn't be made."""

    name = "make_picture"
    waits_for_the_plan_card = True

    prompt: str = Field(
        description="What to draw, in full: the picture model reads only this and the "
        "references, as pictures 1, 2, 3... in the order given."
    )
    references: list[int] = Field(
        description="The library numbers of the pictures to make it from, in order. Empty "
        "to draw from the prompt alone."
    )
    label: str = Field(
        description="One sentence saying what the picture shows, as the library's labels "
        "do. It becomes the new item's label."
    )

    def run(self, call: ToolCall) -> str:
        job = _with_its_page(call, "a picture is made from its library")
        if not self.prompt.strip() or not self.label.strip():
            raise Refused("a picture needs a prompt and a label.")
        library = {item.number: item for item in library_of(job)}
        missing = [number for number in self.references if number not in library]
        if missing:
            held = (
                f"Its items are {listed_numbers(sorted(library))}." if library else "It is empty."
            )
            raise Refused(f"the ad's library has no item {listed_numbers(missing)}. {held}")
        hard_list.refuse_how_to_photo(job, self.references)
        try:
            made = make_picture(
                job,
                prompt=self.prompt,
                references=[library[number] for number in self.references],
                label=self.label.strip(),
                paid_under=call.pk,
            )
        except PictureNotMade as not_made:
            notices.post_notice(
                job,
                notices.MADE_PICTURE_FAILED,
                f"The producer's make_picture made no picture ({not_made}). The producer was "
                "told and carries on.",
                Message.Level.PROBLEM,
            )
            raise Failed(
                f"the picture wasn't stored, as {not_made}. Change the prompt or the "
                "references and make it again, or go on without it."
            ) from not_made
        return (
            f"Made library item {made.number}, checked once and passed: "
            f"{library_line(made)} Look at it (look, library_item {made.number}) before a "
            "scene's references name it."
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
    """Add photos and videos the shop owner attached in the chat, once the ad is planned, to
    the ad's library, so a scene's references can name them like any other item: each photo
    as a clean picture of only the thing its `shows` names, drawn from it (never the photo as
    sent), and labelled; each video watched into moments, its look frames added. Hands back
    each new item's number and label, and each video's moments. Before the plan, their
    product photos go in with use_photos."""

    name = "add_to_library"

    photos: list[OwnerPhotoShows] = Field(
        description="The shop owner's photos to add, each once. Empty for none."
    )
    videos: list[int] = Field(
        description="The shop owner's videos to add, by their number as the chat gives it: "
        '"owner video 2" is 2. Empty for none.'
    )

    def run(self, call: ToolCall) -> str:
        job = _with_its_page(call, "their files go into its library")
        if not job.scenes.exists():
            raise Refused(
                "the ad isn't planned yet: before the plan, the shop owner's product photos go "
                "in with use_photos."
            )
        photos, videos = messages.owner_photos(call.session), messages.owner_videos(call.session)
        numbers = [each.photo for each in self.photos]
        if not numbers and not self.videos:
            raise Refused("name at least one of the shop owner's photos or videos.")
        if len(set(numbers)) != len(numbers) or len(set(self.videos)) != len(self.videos):
            raise Refused("name each photo and video once.")
        wrong = [n for n in numbers if not 1 <= n <= len(photos)]
        wrong_videos = [n for n in self.videos if not 1 <= n <= len(videos)]
        if wrong or wrong_videos:
            raise Refused(
                f"the chat has {_owner_photos(len(photos))} and {_owner_videos(len(videos))}."
            )
        if any(not each.shows.strip() for each in self.photos):
            raise Refused("say what each photo shows.")
        taken: list[tuple[str, owner_answers.Taken]] = [
            (
                f"Owner photo {each.photo}: ",
                owner_answers.into_the_library(
                    job,
                    photos=[photos[each.photo - 1].file],
                    videos=[],
                    shows=each.shows.strip(),
                    cleaned_of=each.shows.strip(),
                    without_it="the scene goes on without it",
                ),
            )
            for each in self.photos
        ]
        for number in self.videos:
            taken.append(
                (
                    f"Owner video {number}: ",
                    owner_answers.into_the_library(
                        job,
                        photos=[],
                        videos=[videos[number - 1].file],
                        shows="",
                        cleaned_of="",
                        without_it="",
                    ),
                )
            )
        added = [item for _, each in taken for item in each.added]
        watched = [video for _, each in taken for video in each.watched]
        with transaction.atomic():
            # A photo in is one whose clean picture was kept; a video's look frames join the
            # library too, but are the video's, not photos of their own.
            photos_in = sum(1 for _, each in taken[: len(self.photos)] if each.added)
            if photos_in or watched:
                post_notice(
                    job, notices.REPLY, _what_went_in(photos_in, len(watched)), Message.Level.INFO
                )
        said = "\n".join(
            named + line[:1].lower() + line[1:] for named, each in taken for line in each.said
        )
        if not added and not watched:
            raise Failed(f"nothing was added to the library.\n{said}")
        return (
            f"{said}\nPass any scene its note with pass_note; its agent picks photos "
            "from the library, talking or B-roll. Look at one first (look, library_item N) "
            "when you need to know what it shows. For a file you can't use, call "
            "cant_use_owner_files with a plain reason. With a vague note, use the likeliest "
            "reading and say what you chose."
        )


class CantUseOwnerFiles(Tool):
    """Tell the shop owner plainly why named photos or videos can't be used, and settle
    those files. Use a vague note in its likeliest reading. This costs nothing, runs while
    paused, and leaves the turn open for other work.
    """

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
            raise Refused("name at least one of the shop owner's photos or videos.")
        named: list[str] = []
        files: list[Attachment] = []
        for kind, numbers, owned in (
            ("photo", self.photos, messages.owner_photos(call.session)),
            ("video", self.videos, messages.owner_videos(call.session)),
        ):
            if len(set(numbers)) != len(numbers):
                raise Refused(f"name each {kind} once.")
            if any(not 1 <= number <= len(owned) for number in numbers):
                raise Refused(f"the chat has {len(owned)} owner {kind}(s): name one it has.")
            files.extend(owned[number - 1] for number in numbers)
            named.extend(f"{kind} {number}" for number in numbers)
        job = _the_job(call)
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
        return (
            "Told the shop owner why those files can't be used and settled them. "
            "Nothing was made or paid for. Carry on with the rest of the work."
        )


def _what_went_in(photos_in: int, videos_in: int) -> str:
    """The shop owner's reply for what they sent that went in: how many photos and videos."""
    photos = f"{photos_in} photo{'s' if photos_in != 1 else ''}" if photos_in else ""
    videos = f"{videos_in} video{'s' if videos_in != 1 else ''}" if videos_in else ""
    return f"Thanks, I have your {' and '.join(each for each in (photos, videos) if each)}."


def _owner_videos(count: int) -> str:
    return (
        "no owner video"
        if count == 0
        else f"owner videos 1 to {count}"
        if count > 1
        else "owner video 1"
    )


class CorrectOwnerPart(Tool):
    """Draw the picture of a part of the product a scene shows that no photo shows again,
    once the shop owner said what to change in it, or sent a photo of that part. The part
    is one thing for the whole ad: every scene showing it without a clip yet takes the
    change. The new picture is shown as information and can be filmed immediately."""

    name = "correct_owner_part"

    scene: int = Field(description="The number of the scene.")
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
        scene = _a_checked_scene(call, self.scene)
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
            attached = messages.owner_photos(call.session)
            if not 1 <= self.photo <= len(attached):
                raise Refused(f"the chat has {_owner_photos(len(attached))}.")
            file = attached[self.photo - 1].file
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
    """Draw and show the part as information, without an approval gate."""
    try:
        owner_parts.draw_part_picture(scene)
    except owner_parts.PartPictureFailed as failed:
        return (
            f"Scene {scene.number}'s picture of {part.what} could not be drawn: {failed}. "
            "Start its scene agent; a missing part picture follows the normal give-up recovery."
        )
    return (
        f"Scene {scene.number}'s picture of {part.what} was drawn "
        f"({_library_picture(scene)}) and shown in the chat. Film it now without approval."
    )


def _library_picture(scene: Scene) -> str:
    """The scene's owner part's picture, by its library number, such as "library picture 7"."""
    scene.refresh_from_db()
    item = owner_parts.part_picture(scene)
    assert item is not None, "the part has its picture"
    return f"library picture {item.number}"
