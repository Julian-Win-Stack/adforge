"""The Producer: what the agent is told and which tools it may call."""

# Explicit aliases keep the names callers could import before the tools were split.
from collections.abc import Sequence
from decimal import Decimal as Decimal
from typing import Any as Any
from typing import Literal as Literal

from django.core.exceptions import ValidationError as ValidationError
from django.core.validators import URLValidator as URLValidator
from django.db import IntegrityError as IntegrityError
from django.db import transaction as transaction
from django.db.models import Max as Max
from django.db.models import Q as Q
from django.db.models import QuerySet as QuerySet
from django.db.models import Sum as Sum
from django.utils import timezone as timezone
from pydantic import BaseModel as BaseModel
from pydantic import ConfigDict as ConfigDict
from pydantic import Field as Field
from pydantic import StrictInt as StrictInt
from pydantic import field_validator as field_validator

from adforge.retry import OutsideServiceDown as OutsideServiceDown
from chat import messages as messages
from chat.models import Attachment as Attachment
from chat.models import Message as Message
from chat.models import Session as Session
from gateway.models import ModelCall as ModelCall
from gateway.types import BlockedBySafetyFilter as BlockedBySafetyFilter
from gateway.types import MusicHandoff as MusicHandoff
from gateway.types import UnusableReply as UnusableReply
from jobs import assembly as assembly
from jobs import notices as notices
from jobs import owner_answers as owner_answers
from jobs import owner_parts as owner_parts
from jobs import page as page
from jobs import plan_edits as plan_edits
from jobs import product_options as product_options
from jobs import scene_references as scene_references
from jobs import stale as stale
from jobs import work as work
from jobs.assembly import AssemblyFailed as AssemblyFailed
from jobs.assembly import AssemblyTimedOut as AssemblyTimedOut
from jobs.library import ScenePicture as ScenePicture
from jobs.library import library_of as library_of
from jobs.library_items import add_kept_photos as add_kept_photos
from jobs.library_items import library_line as library_line
from jobs.made_pictures import PictureNotMade as PictureNotMade
from jobs.made_pictures import make_picture as make_picture
from jobs.models import Job as Job
from jobs.models import OwnerQuestion as OwnerQuestion
from jobs.models import ProducedItem as ProducedItem
from jobs.models import ProductPhoto as ProductPhoto
from jobs.models import ReferencePhoto as ReferencePhoto
from jobs.models import Scene as Scene
from jobs.models import SceneStep as SceneStep
from jobs.notices import post_notice as post_notice
from jobs.owner_direction import OWNER_CHANGE_QUESTION, OWNER_WORDS_RULE, WHOLE_AD_NOTE
from jobs.page_source import SavedPageMissing as SavedPageMissing
from jobs.product_videos import save_videos as save_videos
from jobs.reference_photos import ReferencePhotoUnusable as ReferencePhotoUnusable
from jobs.scene_details import BrollKind as BrollKind
from jobs.scene_details import Part as Part
from jobs.scene_details import PersonGender as PersonGender
from jobs.scene_details import PersonShown as PersonShown
from jobs.scene_details import ProductState as ProductState
from jobs.scene_details import ScenePiece as ScenePiece
from jobs.scene_details import TalkingStyle as TalkingStyle
from jobs.scene_details import packaging_photo_number as packaging_photo_number
from jobs.scene_details import pictures_missing as pictures_missing
from jobs.scene_details import piece_missing as piece_missing
from jobs.watcher import watch_videos as watch_videos
from jobs.work import DECLARED_INSTEAD as DECLARED_INSTEAD
from jobs.work import NoPlaceYet as NoPlaceYet
from jobs.work import NoPresenterYet as NoPresenterYet
from jobs.work import NoSuchVersion as NoSuchVersion
from jobs.work import SceneBusy as SceneBusy
from jobs.work import SkippedPhoto as SkippedPhoto
from jobs.work import TryNotOnOffer as TryNotOnOffer
from jobs.work import assemble_ad as assemble_ad
from jobs.work import create_music as create_music
from jobs.work import create_person as create_person
from jobs.work import drawn_for as drawn_for
from jobs.work import edit_scene_place as edit_scene_place
from jobs.work import end_card_parts as end_card_parts
from jobs.work import go_back as go_back
from jobs.work import go_back_is_free as go_back_is_free
from jobs.work import keep_page as keep_page
from jobs.work import keep_the_clip_before_it_failed as keep_the_clip_before_it_failed
from jobs.work import kept_before_it_failed as kept_before_it_failed
from jobs.work import latest as latest
from jobs.work import moments_by_video as moments_by_video
from jobs.work import music_mood as music_mood
from jobs.work import music_prompt as music_prompt
from jobs.work import music_seconds as music_seconds
from jobs.work import new_scene_place as new_scene_place
from jobs.work import note_face as note_face
from jobs.work import person_shown_for as person_shown_for
from jobs.work import read_and_check_page as read_and_check_page
from jobs.work import remake_person as remake_person
from jobs.work import run_checks as run_checks
from jobs.work import save_photos as save_photos
from jobs.work import show_once as show_once
from jobs.work import stale_clip_reason as stale_clip_reason
from jobs.work import tries_shown as tries_shown
from jobs.work import try_name as try_name
from jobs.work import use_music_again as use_music_again
from jobs.work import use_try as use_try
from jobs.work import versions as versions
from jobs.work import why_the_checks_havent_passed as why_the_checks_havent_passed
from jobs.work import why_the_checks_passed as why_the_checks_passed

from . import hard_list as hard_list
from . import loop as loop
from . import note_photos, one_agent_guidance, playbooks, second_go
from . import page_for_producer as page_for_producer
from . import step_signals as step_signals
from . import voice_changes as voice_changes
from .current_limits import current_limits
from .dropped_ads import BringBackAd, DropAd
from .end_card_tool import ChangeEndCard
from .hard_limits import hard_limits
from .join_product_page import JoinProductPage
from .look_check import CheckProductLook, FixProductPart
from .loop import Agent
from .loop import Failed as Failed
from .loop import Refused as Refused
from .loop import Tool as Tool
from .loop import ToolResult as ToolResult
from .models import AskedChangeFiling as AskedChangeFiling
from .models import ToolCall as ToolCall
from .money import dollars as dollars
from .one_agent_changes import FileSceneChange
from .one_agent_filming import FilmScene, GiveUpScene, KeepSceneClip, ReuseSceneClip
from .one_agent_pictures import (
    EditScenePicture,
    MakeSceneEndPicture,
    ShowSceneCloseFrame,
    UseShopPhoto,
)
from .one_agent_scenes import DrawScenePicture, SetOwnerPart
from .other_products import FindProduct, LookAtLinks, OpenProductChat
from .owner_footage import UseOwnerFootage
from .plan_card import ChangeIdeas, OneAgentShowPlanCard, TakeOwnersIdea
from .plan_tools import OneAgentWritePlan
from .producer_common import ReadEarlierCall as ReadEarlierCall
from .producer_common import _a_checked_scene as _a_checked_scene
from .producer_common import _a_planned_job as _a_planned_job
from .producer_common import _a_planned_scene as _a_planned_scene
from .producer_common import _listed as _listed
from .producer_common import _no_clip_being_made as _no_clip_being_made
from .producer_common import _owner_photos as _owner_photos
from .producer_common import _page_checked as _page_checked
from .producer_common import _page_read as _page_read
from .producer_common import _photos_in_use as _photos_in_use
from .producer_common import _scenes as _scenes
from .producer_common import _with_its_page as _with_its_page
from .producer_common import listed_numbers as listed_numbers
from .producer_common import normalised_note as normalised_note
from .producer_comparison import OneAgentCompareProductPages
from .producer_cuts import SetCutWindows
from .producer_page import FEWEST_SURE_PHOTOS as FEWEST_SURE_PHOTOS
from .producer_page import PAGE_NOT_OPENED as PAGE_NOT_OPENED
from .producer_page import PAGE_TEXT_UNUSABLE as PAGE_TEXT_UNUSABLE
from .producer_page import PANEL_NOT_NEEDED as PANEL_NOT_NEEDED
from .producer_page import PASTE_IN_THE_PANEL as PASTE_IN_THE_PANEL
from .producer_page import PASTE_OR_LINK as PASTE_OR_LINK
from .producer_page import CorrectProductCard
from .producer_page import PhotoShows as PhotoShows
from .producer_page import ReadPage as ReadPage
from .producer_page import SeePage as SeePage
from .producer_page import UsePhotos as UsePhotos
from .producer_page import _doubtful as _doubtful
from .producer_page import _none_kept as _none_kept
from .producer_page import _not_downloaded as _not_downloaded
from .producer_page import _photos as _photos
from .producer_person import CreateCastPerson, RemakeCastPerson
from .producer_person import CreatePerson as CreatePerson
from .producer_person import RemakePerson as RemakePerson
from .producer_person import SetPlace as SetPlace
from .producer_person import _person_stale as _person_stale
from .producer_person import _shown_before as _shown_before
from .producer_pictures import AddToLibrary as AddToLibrary
from .producer_pictures import CantUseOwnerFiles as CantUseOwnerFiles
from .producer_pictures import CorrectOwnerPart as CorrectOwnerPart
from .producer_pictures import MakePicture as MakePicture
from .producer_pictures import OwnerPhotoShows as OwnerPhotoShows
from .producer_pictures import _library_picture as _library_picture
from .producer_pictures import _owner_videos as _owner_videos
from .producer_pictures import _part_drawn as _part_drawn
from .producer_pictures import _what_went_in as _what_went_in
from .producer_reference_ads import BreakDownReferenceAd
from .producer_scenes import NO_STARTING_PICTURE as NO_STARTING_PICTURE
from .producer_scenes import STEP_NAMES as STEP_NAMES
from .producer_scenes import OneAgentAddScene, OneAgentEditScene, SetOneAgentReferences
from .producer_scenes import ReadAd as ReadAd
from .producer_scenes import RemoveScene as RemoveScene
from .producer_scenes import ReorderScenes as ReorderScenes
from .producer_scenes import RunPlanningChecks as RunPlanningChecks
from .producer_scenes import SetReferences as SetReferences
from .producer_scenes import ShortenOwnerLine as ShortenOwnerLine
from .producer_scenes import _current_audio as _current_audio
from .producer_scenes import _heard_otherwise as _heard_otherwise
from .producer_scenes import _kind_said as _kind_said
from .producer_scenes import _letters_and_digits as _letters_and_digits
from .producer_scenes import _made_for_the_plan as _made_for_the_plan
from .producer_scenes import _overlays as _overlays
from .producer_scenes import _OwnerChange as _OwnerChange
from .producer_scenes import _plan_edited as _plan_edited
from .producer_scenes import _references_words as _references_words
from .producer_scenes import _refuse_unknown_references as _refuse_unknown_references
from .producer_scenes import _script as _script
from .producer_scenes import _start_step as _start_step
from .producer_scenes import _the_plan as _the_plan
from .producer_versions import AssembleAd as AssembleAd
from .producer_versions import CreateMusic as CreateMusic
from .producer_versions import KeepTry as KeepTry
from .producer_versions import OneAgentCreateMusic
from .producer_versions import UseVersion as UseVersion
from .producer_versions import _assembled_again as _assembled_again
from .producer_versions import _clip_and_transcript as _clip_and_transcript
from .producer_versions import _clip_with_the_photos_in_use as _clip_with_the_photos_in_use
from .producer_versions import _current_clip_in_use as _current_clip_in_use
from .producer_versions import _last_line as _last_line
from .producer_versions import _latest_clip as _latest_clip
from .producer_versions import _photos_of as _photos_of
from .producer_versions import _show as _show
from .producer_versions import assemble_the_ad as assemble_the_ad
from .producer_versions import assembled_again as assembled_again
from .producer_words import WriteWordsPage
from .product_shots import DrawProductShots
from .resume_tool import Resume
from .scene_agent.lifecycle import PLACE_NAMES as PLACE_NAMES
from .see import OneAgentSee
from .show_pictures import ShowPictures

PRODUCTION_AMOUNTS_RULE = (
    "Discuss the ad, including the price of the product. Keep amounts for making or changing "
    "the ad out of the chat."
)


INSTRUCTIONS = (
    "You are the Producer at AdForge. Make short vertical video ads for a shop owner's "
    "product in one chat. Make a creative ad that sells, so they don't have to think "
    "through the work themselves.\n\n"
    + OWNER_WORDS_RULE
    + "\n"
    + OWNER_CHANGE_QUESTION
    + "\n"
    + WHOLE_AD_NOTE
    + "\nEvery product fact comes from the page or the shop owner. Leave out anything "
    "neither gives.\n\n"
    "Make nothing for the ad before the owner gives the go. The go can be in any of their "
    "messages, before or after the Ideas card: 'your picks' or 'just make them' is a go for "
    "your picks. After that, decide the rest "
    "yourself. Ask again only if the work cannot continue at all. Report remaining problems "
    "with the finished videos.\n\n"
    "Start work that does not depend on other work at the same time. Making tools start in "
    "the background and answer at once. The app hands you each result, so never call a tool "
    "again to see whether the work finished.\n\n"
    "Answer the owner's questions right away while work continues. When they ask for a change "
    "or correct something during work and you are sure what they want, make the change and "
    "carry on, with a line saying what changed; ask one short question only when you can't "
    "tell what they want. During work, tell them "
    "only what they can act on.\n\n" + PRODUCTION_AMOUNTS_RULE
)


class ReadTips(Tool):
    """Read a named advice file for your current step again."""

    name = "read_tips"
    runs_while_paused = True
    book: str = Field(
        alias="name", description="The advice file name from " + ", ".join(playbooks.names()) + "."
    )

    def run(self, call: ToolCall) -> str:
        names = playbooks.names()
        for name in names:
            if name == self.book:
                return playbooks.read(name)
        raise Refused("choose a tip file from " + ", ".join(names) + ".")


def _edited_reply(session: Session, says: str, tools: Sequence[str]) -> str:
    """What the owner sees of the Producer's words. None when the turn hands them to the app
    about another product: the app shows it or says its one line, so there is one answer."""
    if {OpenProductChat.name, FindProduct.name} & set(tools):
        return ""
    return second_go.drop_second_go(session, says, tools)


PRODUCER = Agent(
    name="producer",
    purpose="produce",
    instructions=f"{INSTRUCTIONS}\n{hard_limits()}\n{current_limits()}",
    tools=[
        ReadPage,
        LookAtLinks,
        OpenProductChat,
        FindProduct,
        OneAgentCompareProductPages,
        JoinProductPage,
        UsePhotos,
        SeePage,
        CorrectProductCard,
        AddToLibrary,
        BreakDownReferenceAd,
        CantUseOwnerFiles,
        OneAgentShowPlanCard,
        ChangeIdeas,
        TakeOwnersIdea,
        OneAgentWritePlan,
        CreateCastPerson,
        RemakeCastPerson,
        RunPlanningChecks,
        OneAgentCreateMusic,
        OneAgentEditScene,
        ShortenOwnerLine,
        OneAgentAddScene,
        RemoveScene,
        ReorderScenes,
        SetPlace,
        MakePicture,
        KeepTry,
        UseVersion,
        SetOneAgentReferences,
        CorrectOwnerPart,
        SetCutWindows,
        WriteWordsPage,
        ChangeEndCard,
        AssembleAd,
        OneAgentSee,
        ReadAd,
        ReadEarlierCall,
        FileSceneChange,
        CheckProductLook,
        FixProductPart,
        SetOwnerPart,
        DrawScenePicture,
        DrawProductShots,
        UseShopPhoto,
        EditScenePicture,
        MakeSceneEndPicture,
        ShowSceneCloseFrame,
        ShowPictures,
        FilmScene,
        KeepSceneClip,
        ReuseSceneClip,
        UseOwnerFootage,
        GiveUpScene,
        DropAd,
        BringBackAd,
        ReadTips,
        Resume,
    ],
    reads_system_notes=True,
    keeps_read_mark=True,
    asks_why=True,
    asks_for_later_note=True,
    pausable=True,
    asks_again=True,
    holds_the_turn=note_photos.hold_the_turn,
    edits_the_reply=_edited_reply,
    tool_guidance=one_agent_guidance.TOOLS,
)
