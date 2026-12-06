"""Create and change the presenter and the places where scenes are filmed."""

from typing import Literal, Self

from django.db import transaction
from pydantic import AliasChoices, Field, StrictInt

from chat import messages
from chat.models import Attachment, Message, Session
from jobs import cast as ad_cast
from jobs import (
    library,
    library_items,
    stale,
)
from jobs.models import (
    Job,
    ProducedItem,
    Scene,
    SceneStep,
)
from jobs.pace import LONGEST_BROLL_LINE_SECONDS
from jobs.plan_form import EARLIER_PRESENTER, CastMember, CastName
from jobs.scene_details import PersonGender
from jobs.scene_paths import legacy_silent_plan
from jobs.work import (
    NoPlaceYet,
    NoPresenterYet,
    create_person,
    edit_scene_place,
    keep_cast_portrait,
    latest,
    new_scene_place,
    remade_portrait_file,
    remake_person,
    show_once,
)

from . import (
    voice_changes,
)
from .loop import Refused
from .models import ToolCall
from .producer_common import (
    AdTool,
    _a_planned_scene,
    _owner_photos,
    _require_footage,
    _scenes,
    _the_ad,
)
from .scene_agent.lifecycle import PLACE_NAMES


def _presenter_photo(call: ToolCall, number: int) -> str:
    attached = messages.owner_photos(call.session, through=call.read_up_to)
    if (photo := attached.get(number)) is None:
        raise Refused(f"the chat has {_owner_photos(attached)}.")
    return photo.file


class CreatePerson(AdTool):
    """Set the ad's first presenter picture. Give an owner photo number to keep that photo
    as the portrait, or draw from the plan. The voice is heard in the clips."""

    name = "create_person"

    photo: int | None = Field(
        default=None,
        description="The owner chat photo number to use as the portrait. Null draws from the plan. "
        "If they already have a portrait, use remake_person to replace it.",
    )

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None or (self.photo is None and not job.scenes.exists()):
            raise Refused("the ad hasn't been planned yet, and the person is made from the plan.")
        if (
            job.scenes.filter(kind=Scene.Kind.TEXT).exists()
            and not job.scenes.exclude(kind=Scene.Kind.TEXT).exists()
        ):
            raise Refused("every scene is text only. Make the music and write the words page.")
        planned = job.scenes.exclude(on_screen="")
        if planned.exists():
            if not planned.filter(saved_person_in_shot=True).exists():
                raise Refused("the plan has no scene that shows a saved person.")
        elif legacy_silent_plan(job):
            raise Refused(
                "this legacy silent plan has no presenter. Run the "
                "planning checks, make the music, then start every scene."
            )
        photo = _presenter_photo(call, self.photo) if self.photo is not None else None
        portrait = create_person(job, photo=photo)
        if photo is not None and portrait.file != photo:
            raise Refused("the ad already has a portrait. Use remake_person to replace it.")
        if not _shown_before(call.session, portrait.file):
            messages.add(
                call.session,
                role=Message.Role.AGENT,
                ad=job.number,
                carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, portrait.file)],
            )
        if photo is not None:
            return "The owner's photo is the ad's presenter picture."
        return (
            "The person is made and their portrait is shown. "
            "Their voice will be heard in the clips."
        )


class RemakePerson(AdTool):
    """Make the presenter again: their look, voice words, or both. New descriptions replace
    the plan's description. For a drawn portrait the instruction goes on top of its standard
    prompt. A voice change first asks to refilm the scenes that use the voice. Judge whether the
    owner's later reply clearly agrees. A no, question or unclear reply is not consent. After
    agreement, give the approval request number and their exact full reply as confirmation.
    No advance voice sample is made. To use an owner chat photo as the portrait, give its photo
    number with look or both. Ask whether to refilm the scenes showing the presenter before
    calling their scene agents. Look at a newly drawn portrait."""

    name = "remake_person"

    remake: Literal["look", "voice", "both"] = Field(
        description='What to make again: "look" for a new portrait, "voice" for new voice words, '
        '"both" for both.'
    )
    gender: PersonGender | None = Field(
        default=None,
        description="What the person presents as, when it changes; it goes into both the "
        "portrait and the voice, so remake both. Null keeps it.",
    )
    looks: str | None = Field(
        default=None,
        description="How the person looks, in full, replacing the plan's description, when the "
        "look is made again. Null keeps it.",
    )
    voice: str | None = Field(
        default=None,
        description="How the person's voice sounds, in full, replacing the plan's description, "
        "when the voice is made again. Null keeps it.",
    )
    instruction: str | None = Field(
        default=None,
        description="Your detailed instruction for the portrait or the new voice words, "
        "on top of the standard prompt, such as what the shop owner asked for. Null for none.",
    )

    photo: int | None = Field(
        default=None,
        description="The owner chat photo number to use as the portrait, "
        'with "look" or "both". Null draws from words alone.',
    )

    approval: int | None = Field(
        default=None,
        validation_alias=AliasChoices("approval", "cost_quote"),
        description="The earlier remake_person approval request. Null asks for approval.",
    )
    confirmation: str | None = Field(
        default=None,
        description="The owner's full later confirmation message, exactly as written; "
        "never an extracted yes. With several ads or offers open, the owner's reply must say "
        "which ad it agrees to.",
    )

    def _fit_remake(self, current_gender: str) -> tuple[Self, list[str]]:
        """Use both for a gender change, otherwise leave out boxes for the other kind."""
        if self.gender is not None and self.gender != current_gender and self.remake != "both":
            return self.model_copy(update={"remake": "both"}), [
                'A new gender is seen and heard, so the remake is "both".'
            ]
        if self.remake == "voice":
            unused = [
                name
                for name in ("looks", "photo", "age", "wears_product", "worn_photo")
                if getattr(self, name, None) is not None
            ]
            if unused:
                return self.model_copy(update=dict.fromkeys(unused)), [
                    f"Only the voice is remade, so {', '.join(unused)} were left out."
                ]
        if self.remake == "look" and self.voice is not None:
            return self.model_copy(update={"voice": None}), [
                "Only the look is remade, so the voice description was left out."
            ]
        return self, []

    def run(self, call: ToolCall) -> str:
        if completed := voice_changes.completed(call):
            return completed
        job = _the_ad(call, self.ad)
        if job is None:
            raise Refused("the person hasn't been made yet: create the person first.")
        fitted, notes = self._fit_remake(job.person_gender)
        if (fitted.photo is None or legacy_silent_plan(job)) and latest(
            job, ProducedItem.Kind.PORTRAIT
        ) is None:
            raise Refused("the person hasn't been made yet: create the person first.")
        return fitted._remake_presenter(job, call, notes)

    def _remake_presenter(self, job: Job, call: ToolCall, notes: list[str]) -> str:
        look = self.remake in ("look", "both")
        voice = self.remake in ("voice", "both")
        photo = _presenter_photo(call, self.photo) if self.photo is not None else None
        instruction = (self.instruction or "").strip()
        changed: dict[str, str] = {
            field: value.strip()
            for field, value in (
                ("person_gender", self.gender),
                ("person_looks", self.looks),
                ("person_voice", self.voice),
            )
            if value is not None
        }
        if voice and (
            not instruction
            and changed.get("person_voice", job.person_voice) == job.person_voice
            and changed.get("person_gender", job.person_gender) == job.person_gender
        ):
            if not look:
                return "\n".join(
                    [
                        *notes,
                        "The voice description and gender are the same as before: nothing changed.",
                    ]
                )
            voice = False
            changed.pop("person_voice", None)
            notes.append("The voice and gender are the same as before, so only the look is remade.")

        refilm = voice_changes.affected_scenes(job, look=look, voice=voice) if voice else []
        if refilm:
            proposal = self.model_dump(
                exclude={"ad", "approval", "confirmation", "age", "wears_product", "worn_photo"}
            )
            quote = voice_changes.consent(
                job,
                call,
                proposal,
                refilm,
                request_id=self.approval,
                confirmation=self.confirmation,
            )
            if quote is not None:
                return "\n".join([quote, *notes])
        if voice and instruction:
            changed["person_voice"] = (
                f"{changed.get('person_voice', job.person_voice)}. {instruction}"
            )
        # Made from the person as described now; the plan keeps the new description only once
        # they are made, so a failed remake leaves it describing the person the ad shows.
        for field, value in changed.items():
            setattr(job, field, value)
        portrait = remake_person(
            job, look=look, instruction=self.instruction or "", call=call, photo=photo
        )
        shown = (
            [messages.AttachedFile(Attachment.Kind.PICTURE, portrait.file)]
            if portrait is not None and not _shown_before(call.session, portrait.file)
            else []
        )
        with transaction.atomic():
            if changed:
                Job.with_dropped.filter(pk=job.pk).update(**changed)
            if shown:
                messages.add(call.session, role=Message.Role.AGENT, ad=job.number, carrying=shown)
            voice_changes.checkpoint(call, voice_changed=voice, text="")
            if voice:
                job.scenes.exclude(kind=Scene.Kind.TEXT).exclude(sound="music").update(
                    status=Scene.Status.PLANNED
                )
            portrait_line = (
                "The owner's photo is the ad's presenter picture. "
                if photo is not None and portrait is not None and portrait.file == photo
                else "The new portrait is made. "
            )
            result = (
                "Changed the H3 person. "
                + (portrait_line if look else "")
                + (
                    "The voice words are kept; no voice sample is made. "
                    f"Refilm {voice_changes.refilm_scope(job, refilm)} with draw_scene_picture "
                    "and film, "
                    "then assemble the ad. "
                    if refilm
                    else "The voice words are saved; no spoken scene needs refilming. "
                    if voice
                    else ""
                )
                + " ".join(_person_stale(job, look))
            )
            # Description, owner attachments and recovery result commit together,
            # after provider calls have already kept their paid checkpoints.
            return voice_changes.checkpoint(
                call, voice_changed=voice, text="\n".join([result, *notes])
            )


def _cast_member(job: Job, name: str | None) -> CastMember:
    cast = ad_cast.members(job)
    if name is None and len(cast) == 1:
        return cast[0]
    for member in cast:
        if member.name == name:
            return member
    names = ", ".join(member.name for member in cast)
    if not names:
        raise Refused("the plan has no named cast. Save the cast with write_plan first.")
    raise Refused(f"choose a cast member from the plan: {names}.")


def _show_cast_portrait(call: ToolCall, job: Job, member: CastMember, picture: ProducedItem) -> int:
    label = ad_cast.portrait_label(member.name)
    number = (
        job.product.library.filter(file=picture.file, label=label)
        .values_list("number", flat=True)
        .first()
    )
    if number is None:
        number = library.add_to_library(
            job,
            picture.file,
            library.PictureLabel(kind="side", side="none", alone="no", colour="none", label=label),
            library.Made(references=[]),
        ).number
    if not _shown_before(call.session, picture.file):
        messages.add(
            call.session,
            role=Message.Role.AGENT,
            ad=job.number,
            carrying=[messages.AttachedFile(Attachment.Kind.PICTURE, picture.file)],
        )
    return number


class CreateCastPerson(CreatePerson):
    """Draw the named cast member's saved picture from the plan, or use an owner photo.
    The picture is shown in the chat and saved in the library. Needs the person's look in the
    plan or an owner photo."""

    person_name: CastName | None = Field(default=None, alias="name")

    def run(self, call: ToolCall) -> str:
        job = _the_ad(call, self.ad)
        if job is None:
            raise Refused("save the cast in the ad's plan before making its portraits.")
        if job.cast is None and self.person_name in (None, EARLIER_PRESENTER):
            return super().run(call)
        member = _cast_member(job, self.person_name)
        photo = _presenter_photo(call, self.photo) if self.photo is not None else None
        portrait = ad_cast.portrait(job, member.name)
        if portrait is not None and photo is not None and portrait.file != photo:
            raise Refused(
                f'"{member.name}" already has a portrait. Use remake_person to replace it.'
            )
        if portrait is None and not member.looks and photo is None:
            raise Refused(f'Describe how "{member.name}" looks in the plan or give a photo.')
        file = (
            portrait.file
            if portrait is not None
            else remade_portrait_file(
                job,
                call,
                instruction="",
                photo=photo,
                member=member,
            )
        )
        with transaction.atomic():
            locked = Job.with_dropped.select_for_update().get(pk=job.pk)
            portrait = ad_cast.portrait(locked, member.name)
            if portrait is None:
                portrait = keep_cast_portrait(locked, member.name, file)
            number = _show_cast_portrait(call, locked, member, portrait)
        return (
            f'Showed the portrait of "{member.name}" in the chat and saved library item {number}.'
        )


class RemakeCastPerson(RemakePerson):
    __doc__ = (
        "Change one named cast member's look, voice or both. Wait until the person's scenes are "
        "no longer being made. "
        f"A line over {LONGEST_BROLL_LINE_SECONDS} seconds can't be refilmed with a new voice; "
        "shorten it first."
    )

    person_name: CastName | None = Field(default=None, alias="name")
    age: str | None = Field(
        default=None,
        description="The new age in words as part of a decade. Null keeps it.",
    )
    wears_product: bool | None = Field(
        default=None,
        description="Whether the person now wears or carries the product on their body. "
        "False clears any worn photo. Null keeps the current choice.",
    )
    worn_photo: StrictInt | Literal["clear"] | None = Field(
        default=None,
        description="An original shop photo of someone wearing this ad's product option. "
        'Use the library number, "clear" to remove the reference, or null to keep it.',
    )

    def run(self, call: ToolCall) -> str:
        if completed := voice_changes.completed(call):
            return completed
        job = _the_ad(call, self.ad)
        if job is None:
            raise Refused("save the cast in the ad's plan first.")
        if job.cast is None and self.person_name in (None, EARLIER_PRESENTER):
            return super().run(call)
        member = _cast_member(job, self.person_name)
        fitted, notes = self._fit_remake(member.gender)
        wears_product = (
            member.wears_product if fitted.wears_product is None else fitted.wears_product
        )
        if isinstance(fitted.worn_photo, int) and not wears_product:
            fitted = fitted.model_copy(update={"wears_product": True})
            notes.append(
                f'"{member.name}" is marked as wearing the product, to use the worn photo.'
            )
        return fitted._remake_cast_member(job, member, call, notes)

    def _remake_cast_member(
        self, job: Job, member: CastMember, call: ToolCall, notes: list[str]
    ) -> str:
        look = self.remake in ("look", "both")
        voice = self.remake in ("voice", "both")
        if look and ad_cast.portrait(job, member.name) is None:
            raise Refused(f'Use create_person to make the portrait of "{member.name}" first.')
        age = member.age if self.age is None else self.age.strip()
        proposed_voice = member.voice if self.voice is None else self.voice.strip()
        if voice and self.instruction:
            proposed_voice = " ".join(
                words for words in (proposed_voice, self.instruction.strip()) if words
            )
        wears_product = member.wears_product if self.wears_product is None else self.wears_product
        worn_photo = self.worn_photo if self.worn_photo is not None else member.worn_photo
        if self.worn_photo == "clear" or self.wears_product is False:
            worn_photo = None
        if (
            look
            and isinstance(worn_photo, int)
            and library_items.worn_shop_photo(worn_photo, library_items.originals(job)) is None
        ):
            raise Refused(
                f'Worn photo {worn_photo} for "{member.name}" must be an original shop photo '
                "showing someone wearing this ad's product option, or clear the reference."
            )
        updated = CastMember.model_validate(
            member.model_dump()
            | {
                "gender": self.gender or member.gender,
                "looks": self.looks if self.looks is not None else member.looks,
                "voice": proposed_voice,
                "age": age,
                "wears_product": wears_product,
                "worn_photo": worn_photo,
            }
        )
        if voice and not look and updated == member:
            return "\n".join(
                [*notes, f'The voice of "{member.name}" is the same as before: nothing changed.']
            )
        remake = self.remake
        if look and voice and updated.voice == member.voice and updated.gender == member.gender:
            remake = "look"
            voice = False
            notes.append("The voice and gender are the same as before, so only the look is remade.")
        affected = ad_cast.affected_scenes(job, member.name, look=look, voice=voice)
        refilm = []
        for scene in affected:
            if scene.steps.filter(status=SceneStep.Status.RUNNING).exists():
                raise Refused(f"Wait for scene {scene.number} to finish before changing its cast.")
            if scene.produced.filter(kind=ProducedItem.Kind.CLIP).exists():
                refilm.append(scene)
        photo = _presenter_photo(call, self.photo) if self.photo is not None else None
        if refilm:
            change = "look and voice" if remake == "both" else remake
            excluded = {"ad", "approval", "confirmation", "person_name"}
            excluded.update(
                name
                for name in ("age", "wears_product", "worn_photo")
                if getattr(self, name) is None
            )
            proposal = self.model_dump(exclude=excluded) | {
                "remake": remake,
                "voice": self.voice if voice else None,
                "name": member.name,
                "photo_file": photo,
            }
            quote = voice_changes.consent(
                job,
                call,
                proposal,
                refilm,
                request_id=self.approval,
                confirmation=self.confirmation,
                description=f'Changing the {change} of "{member.name}"',
            )
            if quote is not None:
                return "\n".join([quote, *notes])
        file = (
            remade_portrait_file(
                job,
                call,
                instruction=self.instruction or "",
                photo=photo,
                member=updated,
            )
            if look
            else None
        )
        with transaction.atomic():
            locked = Job.with_dropped.select_for_update().get(pk=job.pk)
            locked.cast = [
                (updated if earlier.name == member.name else earlier).model_dump(
                    exclude_defaults=True
                )
                for earlier in ad_cast.members(locked)
            ]
            fields = ["cast"]
            if (
                member.name == EARLIER_PRESENTER
                and locked.scenes.filter(people__isnull=True).exists()
            ):
                locked.person_gender = updated.gender
                locked.person_looks = updated.looks
                locked.person_voice = updated.voice
                fields.extend(("person_gender", "person_looks", "person_voice"))
            locked.save(update_fields=fields)
            result = f'Updated "{member.name}" in the cast.'
            if file is not None:
                portrait = keep_cast_portrait(locked, member.name, file)
                number = _show_cast_portrait(call, locked, updated, portrait)
                result += f" The new portrait is in library item {number}."
            if refilm:
                Scene.objects.filter(pk__in=[scene.pk for scene in refilm]).update(
                    status=Scene.Status.PLANNED
                )
                result += " Refilm " + _scenes([scene.number for scene in refilm]) + "."
            return voice_changes.checkpoint(
                call, voice_changed=voice, text="\n".join([result, *notes])
            )


def _shown_before(session: Session, file: str) -> bool:
    """Whether the chat already shows `file`, as after a restart."""
    return Attachment.objects.filter(message__session=session, file=file).exists()


def _person_stale(job: Job, new_look: bool) -> list[str]:
    """What a new person made stale, scene by scene, for remake_person's answer: each scene's
    stale steps, and the scenes whose picture of the presenter in their place shows the
    person as they were."""
    said = [
        line
        for scene in job.scenes.exclude(kind=Scene.Kind.TEXT).order_by("number")
        if (line := stale.after_edit(scene))
    ]
    faces = [
        scene.number
        for scene in job.scenes.order_by("number")
        if scene.shows
        and (
            scene.saved_person_in_shot
            if scene.saved_person_in_shot is not None
            else scene.person_shown == Scene.PersonShown.HAS_FACE
        )
    ]
    if new_look and faces:
        said.append(
            f"The picture of the presenter in the place of {_scenes(faces)} shows the person "
            "as they were: it is drawn again for the new person when the scene's clip is next "
            "made."
        )
    said.append(
        "Make again what you decide the change needs with the scene tools, then assemble the ad."
        if len(said) > 0
        else "Nothing made for the ad is stale."
    )
    return said


class SetPlace(AdTool):
    """Give a scene that shows the product a place of its own, for that scene only: a new
    place drawn fresh from your words (new_place), or a small edit of the picture of the place
    it has now (edit), which is cheaper and keeps the look already seen. If the scene uses the
    saved person, they are drawn in the new place. Other scenes use the room alone.
    That picture is what its clips are sent of where it happens. Hands back the
    picture made and which steps it made stale: nothing is filmed until you make the scene's
    clip again. Use see (what "place") before you do. A scene that shows a person needs their
    portrait first."""

    name = "set_place"

    scene: int = Field(description="The number of the scene.")
    new_place: str | None = Field(
        default=None,
        description="The new place, described in full, to be drawn fresh. Null for an edit.",
    )
    edit: str | None = Field(
        default=None,
        description="A small change to the picture of the scene's place as it is now, such as "
        "the light or what to clear away. Null for a new place. Only when the scene already has "
        "a place picture; otherwise give a new place.",
    )

    def run(self, call: ToolCall) -> str:
        scene = _a_planned_scene(call, self.scene, ad=self.ad)
        _require_footage(scene)
        words = [each for each in (self.new_place, self.edit) if each is not None]
        if len(words) != 1:
            raise Refused("give a new place or an edit, one of the two.")
        if not words[0].strip():
            raise Refused("the words are blank: write the new place or the edit.")
        try:
            made = (
                new_scene_place(scene, "room", words[0])
                if self.new_place is not None
                else [edit_scene_place(scene, "room", words[0])]
            )
        except NoPlaceYet as missing:
            raise Refused(
                f"the ad has no {PLACE_NAMES['room']} yet to edit: it is drawn with the first "
                "scene that shows the product. Give a new place instead."
            ) from missing
        except NoPresenterYet as missing:
            raise Refused(
                "the person hasn't been made yet, and the scene shows them: create the person "
                "first."
            ) from missing
        picture = made[-1]
        show_once(scene.job, made)
        stale_line = stale.after_edit(scene)
        return (
            f"Made and showed scene {scene.number}'s own place (version {picture.version}). "
            f"Choose reference picture {picture.pk} to use this place in a new draw. "
            + (stale_line or "")
        )
