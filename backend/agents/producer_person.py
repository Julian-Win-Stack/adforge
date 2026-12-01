"""Create and change the presenter and the places where scenes are filmed."""

from typing import Any, Literal

from django.db import transaction
from pydantic import Field

from chat import messages
from chat.models import Attachment, Message, Session
from jobs import (
    product_shots,
    stale,
)
from jobs.models import (
    Job,
    ProducedItem,
    Scene,
)
from jobs.planning import (
    PersonGender,
)
from jobs.work import (
    NoPlaceYet,
    NoPresenterYet,
    create_person,
    drawn_for,
    edit_scene_place,
    latest,
    new_scene_place,
    person_shown_in,
    remake_person,
    show_once,
)

from . import (
    voice_changes,
)
from .loop import Refused, Tool
from .models import ToolCall
from .money import dollars
from .producer_common import _a_planned_scene, _owner_photos, _scenes
from .scene_agent.lifecycle import PLACE_NAMES


class _PresenterTool(Tool):
    ad: int | None = Field(
        default=None,
        description="The number of the ad whose presenter is changed. May be left out for one ad.",
    )

    def _job(self, call: ToolCall) -> Job | None:
        if call.job is not None and call.job.session_id == call.session_id:
            return call.job
        # Until ad numbers are stored, number the session's jobs in the order they were made.
        ads = list(call.session.jobs.order_by("created_at", "pk"))
        if not ads:
            return None
        number = self.ad
        if number is None:
            if len(ads) > 1:
                raise Refused(f"this chat has {len(ads)} ads. Say which ad by number.")
            number = 1
        if not 1 <= number <= len(ads):
            raise Refused(f"there is no ad {number} in this chat. Its ads are 1 to {len(ads)}.")
        job = ads[number - 1]
        if call.job_id != job.pk:
            call.job = job
            call.save(update_fields=["job"])
        return job


def _presenter_photo(call: ToolCall, number: int) -> str:
    attached = messages.owner_photos(call.session, up_to=call.read_up_to)
    if not 1 <= number <= len(attached):
        raise Refused(f"the chat has {_owner_photos(len(attached))}.")
    return attached[number - 1].file


class CreatePerson(_PresenterTool):
    """Set the ad's first presenter picture. Give an owner photo number to keep that photo
    as the portrait, or draw from the plan. The voice is heard in the clips."""

    name = "create_person"

    photo: int | None = Field(
        default=None,
        description="The owner chat photo number to use as the portrait. Null draws from the plan.",
    )

    def run(self, call: ToolCall) -> str:
        job = self._job(call)
        if job is None or (self.photo is None and not job.scenes.exists()):
            raise Refused("the ad hasn't been planned yet, and the person is made from the plan.")
        planned = job.scenes.exclude(on_screen="")
        if planned.exists():
            if not planned.filter(saved_person_in_shot=True).exists():
                raise Refused("the plan has no scene that shows a saved person.")
        elif product_shots.is_product_shots(job):
            raise Refused(
                "a product-shots ad has no presenter, so no person is made for it. Run the "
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


class RemakePerson(_PresenterTool):
    """Make the presenter again: their look, voice words, or both. New descriptions replace
    the plan's description. For a drawn portrait the instruction goes on top of its standard
    prompt. A voice change first quotes what it costs to refilm the scenes that use the voice.
    Check whether the owner's later reply clearly agrees to the quoted cost. A no, question or
    unclear reply is not consent. After agreement in their own words, give
    cost_quote and their exact full reply as confirmation. No advance voice sample is made.
    To use an owner chat photo as the portrait, give its photo number with look or both.
    Tell the owner the cost of refilming the scenes showing the presenter before calling
    their scene agents. Nothing is filmed until you call them. Look at a newly drawn portrait."""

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

    cost_quote: int | None = Field(
        default=None,
        description="The earlier remake_person cost quote to approve; null requests a quote.",
    )
    confirmation: str | None = Field(
        default=None,
        description="The owner's full later confirmation message, exactly as written; "
        "never an extracted yes.",
    )

    def run(self, call: ToolCall) -> str:
        if completed := voice_changes.completed(call):
            return completed
        job = self._job(call)
        if job is None or (
            (self.photo is None or product_shots.is_product_shots(job))
            and latest(job, ProducedItem.Kind.PORTRAIT) is None
        ):
            raise Refused("the person hasn't been made yet: create the person first.")
        look = self.remake in ("look", "both")
        voice = self.remake in ("voice", "both")
        refilm = voice_changes.affected_scenes(job, look=look, voice=voice)
        if self.looks is not None and not look:
            raise Refused('new looks are drawn in a new portrait: remake "look" or "both".')
        if self.voice is not None and not voice:
            raise Refused('a new voice description needs a new voice: remake "voice" or "both".')
        if self.gender is not None and self.gender != job.person_gender and self.remake != "both":
            raise Refused(
                'a new gender is both seen and heard: remake "both", so the portrait and the '
                "voice match."
            )
        photo = None
        if self.photo is not None:
            if not look:
                raise Refused('a photo changes the presenter\'s look: remake "look" or "both".')
            photo = _presenter_photo(call, self.photo)
        changed: dict[str, Any] = {
            field: value.strip() if isinstance(value, str) else value
            for field, value in (
                ("person_gender", self.gender),
                ("person_looks", self.looks),
                ("person_voice", self.voice),
            )
            if value is not None
        }
        if voice:
            if not refilm:
                raise Refused("this ad has no spoken scenes to refilm with a new voice.")
            if (
                not self.instruction
                and changed.get("person_voice", job.person_voice) == job.person_voice
                and changed.get("person_gender", job.person_gender) == job.person_gender
            ):
                raise Refused(
                    "describe the new voice in full, or give the instruction that changes it."
                )
            proposal = self.model_dump(exclude={"ad", "cost_quote", "confirmation"})
            quote = voice_changes.consent(
                job,
                call,
                proposal,
                refilm,
                quote_id=self.cost_quote,
                confirmation=self.confirmation,
            )
            if quote is not None:
                return quote
            if self.instruction:
                changed["person_voice"] = (
                    f"{changed.get('person_voice', job.person_voice)}. {self.instruction.strip()}"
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
                Job.objects.filter(pk=job.pk).update(**changed)
            if shown:
                messages.add(call.session, role=Message.Role.AGENT, ad=job.number, carrying=shown)
            voice_changes.checkpoint(call, voice_changed=voice, text="")
            if voice:
                job.scenes.exclude(sound="music").update(status=Scene.Status.PLANNED)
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
                    f"Refilm {voice_changes.refilm_scope(job, refilm)} with start_scene_agent, "
                    "then assemble the ad. "
                    if voice
                    else ""
                )
                + " ".join(_person_stale(job, look))
            )
            from .scene_tools import forward_change

            for scene in refilm:
                direction = (
                    "use the current saved person"
                    if scene.sound == "music"
                    else "use the current presenter and voice words"
                )
                result += " " + forward_change(
                    call,
                    scene,
                    f"person changed: {direction}; draw a fresh starting picture and film again.",
                )
            # Description, owner attachments and recovery result commit together,
            # after provider calls have already kept their paid checkpoints.
            voice_changes.checkpoint(call, voice_changed=voice, text=result)
        return call.result


def _shown_before(session: Session, file: str) -> bool:
    """Whether the chat already shows `file`, as after a restart."""
    return Attachment.objects.filter(message__session=session, file=file).exists()


def _person_stale(job: Job, new_look: bool) -> list[str]:
    """What a new person made stale, scene by scene, for remake_person's answer: each scene's
    stale steps, and the scenes whose picture of the presenter in their place shows the
    person as they were."""
    said = [line for scene in job.scenes.order_by("number") if (line := stale.after_edit(scene))]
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


class SetPlace(Tool):
    """Give a scene that shows the product a place of its own, for that scene only: a new
    place drawn fresh from your words (new_place), or a small edit of the picture of the place
    it has now (edit), which is cheaper and keeps the look already seen. If the scene uses the
    saved person, they are drawn in the new place. Other scenes use the room alone.
    That picture is what its clips are sent of where it happens. Hands back the
    picture made and which steps it made stale: nothing is filmed until you make the scene's
    clip again. Use see (what "place") before you do."""

    name = "set_place"

    scene: int = Field(description="The number of the scene.")
    new_place: str | None = Field(
        default=None,
        description="The new place, described in full, to be drawn fresh. Null for an edit.",
    )
    edit: str | None = Field(
        default=None,
        description="A small change to the picture of the scene's place as it is now, such as "
        "the light or what to clear away. Null for a new place.",
    )

    def run(self, call: ToolCall) -> str:
        scene = _a_planned_scene(call, self.scene)
        words = [each for each in (self.new_place, self.edit) if each is not None]
        if len(words) != 1:
            raise Refused("give a new place or an edit, one of the two.")
        if not words[0].strip():
            raise Refused("the words are blank: write the new place or the edit.")
        drawn = drawn_for(person_shown_in(scene))
        try:
            made = (
                new_scene_place(scene, drawn, words[0])
                if self.new_place is not None
                else [edit_scene_place(scene, drawn, words[0])]
            )
        except NoPlaceYet as missing:
            raise Refused(
                f"the ad has no {PLACE_NAMES[drawn]} yet to edit: it is drawn with the first "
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
        from .scene_tools import forward_change

        forwarded = forward_change(
            call,
            scene,
            f"place changed: {words[0].strip()} Use its new place; "
            "draw a fresh starting picture and film again.",
        )
        return " ".join(
            [
                f"Made scene {scene.number}'s own {PLACE_NAMES[drawn]} (version "
                f"{picture.version}), for this scene only: the other scenes keep theirs, and "
                "it was shown to the shop owner in the chat. Its next clip is sent it. It cost "
                f"{dollars(call.cost_usd())}. Use see with scene {scene.number} and what "
                '"place" before its clip is made.',
                stale_line or "Nothing made for the scene is stale.",
                forwarded,
            ]
        )
