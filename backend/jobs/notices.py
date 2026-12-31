"""Notices: what code records when a step falls back to a worse source or fails, so nothing
fails quietly, and what code tells the shop owner in the chat. The producer may leave a
failure out of its reply or soften it; a notice is written by code and says exactly what
happened.

Every notice is of a kind, and its kind decides who it is for (spec #272): the shop owner
sees a notice only when they must do something or it answers something they just did; every
other kind is for the developer only. Notices belong to the shared product or one ad,
are readable through `warnings_for_ad`, and every failure is sent to Sentry,
grouped by its kind (adforge/monitoring.py)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from adforge import monitoring
from chat import messages
from chat.models import Message, Session

from .models import Job, ProducedItem, Product


@dataclass(frozen=True)
class Kind:
    """A kind of notice: its short `name`, which Sentry groups it by, whether the shop owner
    is shown it (`for_owner`), and whether it is a `failure`, sent to Sentry. A notice the
    owner isn't shown is only recorded."""

    name: str
    for_owner: bool
    failure: bool = True
    # Whether it asks the shop owner for something the ad waits on (a page, a photo, an
    # answer, a yes): the producer isn't nudged on while one stands unanswered.
    asks: bool = False
    product_wide: bool = False


def _owner(
    name: str, *, failure: bool = True, asks: bool = False, product_wide: bool = False
) -> Kind:
    return Kind(name, for_owner=True, failure=failure, asks=asks, product_wide=product_wide)


def _developer(name: str, *, failure: bool = True, product_wide: bool = False) -> Kind:
    return Kind(name, for_owner=False, failure=failure, product_wide=product_wide)


WITHDRAWN_FILE_NOT_REMOVED = _developer("withdrawn_file_not_removed")
# A video the shop owner sent couldn't be stored as a smaller copy (spec #1612): the original
# is kept as it was sent, and the owner isn't told.
OWNER_VIDEO_NOT_SHRUNK = _developer("owner_video_not_shrunk", product_wide=True)
# The clip judge kept a clip it couldn't fully check, for the owner to judge on its scene
# card. Never posted in the chat (Julian, Dec 8); its reasons are on the clip's ruling.
CLIP_LEFT_TO_OWNER = _developer("clip_left_to_owner")
LEFT_TO_OWNER = "left_to_owner"


# What the shop owner is shown: what they must act on, and replies to what they just did.
PAGE_UNREADABLE = _owner("page_unreadable", asks=True, product_wide=True)
NO_PRODUCT_PHOTO = _owner("no_product_photo", asks=True, product_wide=True)
PASTE_REFUSED = _owner("paste_refused", asks=True, product_wide=True)
PASTE_KEPT = _owner("paste_kept", failure=False, product_wide=True)
# The owner wrote while the Producer summarized its long chat: their reply waits on it.
SUMMARIZING_LONG_CHAT = _owner("summarizing_long_chat", failure=False)
# A pasted page kept with too few photos: the panel stays open for more.
PASTE_WANTS_PHOTOS = _owner("paste_wants_photos", failure=False, asks=True, product_wide=True)
# The shop owner chose a product option on the plan card that no product photo shows (#780).
PRODUCT_OPTION_WITHOUT_PHOTO = _owner("product_option_without_photo", asks=True)
# The free ad limit stopped an ad the owner asked for in words (spec #1535): the chat shows the
# stop box with its Ask for more ads button under it.
AD_LIMIT_REACHED = _owner("ad_limit_reached", failure=False)
RECOVERY_NEEDS_PRODUCT_PHOTO = _owner("recovery_needs_product_photo", asks=True)
PANEL_CLOSED = _owner("panel_closed", failure=False, product_wide=True)
PART_DRAWN = _owner("part_drawn", failure=False)
# The fixing agent's question: the ad never waits for its answer (round 7 spec section 4).
AGENT_ASKED = _owner("agent_asked", failure=False)
TRIES_TO_PICK = _owner("tries_to_pick")
CHECK_IT_YOURSELF = _owner("check_it_yourself")
OWNER_FILE_UNUSABLE = _owner("owner_file_unusable")
# The separate tool failure record has the developer details.
OWNER_PICTURE_FAILED = _owner("owner_picture_failed", failure=False)
SCENE_DRAW_INTERRUPTED = _owner("scene_draw_interrupted", failure=False, asks=True)
# A step of the retired scene-agent path reached a worker; the Producer is told to remake it.
RETIRED_STEP_REFUSED = _developer("retired_step_refused")
OWNER_VIDEO_FAILURE = _owner("owner_video_failure")
PRESENTER_PHOTO_REFUSED = _owner("presenter_photo_refused")
REPLY = _owner("reply", failure=False)
OWNER_LINE_CHANGED = _owner("owner_line_changed", failure=False)
# Its why is the developer's: PRODUCER_GAVE_UP.
PRODUCER_STOPPED = _owner("producer_stopped", failure=False)
# The chat is over Claude's input limit; its details are PRODUCER_GAVE_UP's.
CHAT_FULL = _owner("chat_full", failure=False)
# The service's filter exhausted required work; its details are PRODUCER_GAVE_UP's.
AD_BLOCKED_BY_FILTER = _owner("ad_blocked_by_filter", failure=False)
# A required step in one of several ads is waiting for the owner's next message.
AD_WAITING_AFTER_FILTER = _owner("ad_waiting_after_filter", failure=False, asks=True)

# #345: the owner must see when an original stranger's face can reach the ad.
FACE_SWAP_FAILED = _owner("face_swap_failed")
NO_PRESENTER_TO_SWAP = _owner("no_presenter_to_swap")

# What only the developer is shown: fallbacks, retries, refusals, setup and internal checks.
FACE_SWAP_INTERRUPTED = _developer("face_swap_interrupted")
FACE_SWAP_UNCHECKED = _developer("face_swap_unchecked")
CUSTOMER_FACE_NOT_SWAPPED = _developer("customer_face_not_swapped")
RECOLOUR_FAILED = _developer("recolour_failed")
# The shop owner pressed Make a copy while the session was still working (#566): the button
# tells them why, so it is only kept with the job.
COPY_REFUSED = _developer("copy_refused", failure=False, product_wide=True)
DELETE_REFUSED = _developer("delete_refused", failure=False, product_wide=True)
# A copy kept row ids inside JSON that named no row of the original, as rows deleted since.
COPY_KEPT_OLD_IDS = _developer("copy_kept_old_ids", product_wide=True)
# A moved chat's row ids inside JSON that named no row of it, cleared on import (#1394).
IMPORT_CLEARED_OLD_IDS = _developer("import_cleared_old_ids", product_wide=True)
# Saving what a page read has found so far, for the ideas wait (spec #1567), failed: the read
# carried on, and the wait shows fewer steps. Recorded once a read.
READ_PROGRESS_NOT_SAVED = _developer("read_progress_not_saved")
GRAPHIC_CUT_FAILED = _developer("graphic_cut_failed", product_wide=True)
GRAPHIC_CUTS_MADE = _developer("graphic_cuts_made", failure=False, product_wide=True)
NO_COLOUR_REFERENCE = _developer("no_colour_reference")
CUT_OUT_FAILED = _developer("cut_out_failed")
CUT_OUT_TRIED_AGAIN = _developer("cut_out_tried_again")
# The side picker failed or was refused: the ad's picks go as redrawn cut-outs (#524).
SIDE_PICKER_FAILED = _developer("side_picker_failed", product_wide=True)
# A scene agent's pick sent whole for want of a usable true crop (#524).
NO_TRUE_CROP = _developer("no_true_crop")
# A side the picker found whose first ranked photo couldn't be sent as a page view (crop too
# small, no box, excluded, file gone), so a later one went, or none (#525).
SIDE_PHOTO_PASSED_OVER = _developer("side_photo_passed_over")
# The side picker failed for the ad, so the page views are every photo of it alone (#525).
PAGE_VIEWS_EVERY_ALONE = _developer("page_views_every_alone")
# A scene's planned product photos held no real photo, so the ad's real photos went as the
# product instead (jobs.as_the_product, #1556).
UNPLANNED_REAL_PHOTOS = _developer("unplanned_real_photos")
PLAN_PHOTO_THIS_WAY_UNAVAILABLE = _developer("plan_photo_this_way_unavailable", failure=False)
CUSTOMER_PHOTO_DRAWN_FROM = _developer("customer_photo_drawn_from", failure=False)
CUSTOMER_PHOTO_BIGGER_SOURCE = _developer("customer_photo_bigger_source", failure=False)
CUSTOMER_PHOTO_SIDE_SOURCE = _developer("customer_photo_side_source", failure=False)
CUSTOMER_PHOTO_PART_SOURCE = _developer("customer_photo_part_source", failure=False)
CUSTOMER_PHOTO_SIZE_SOURCE = _developer(
    "customer_photo_size_source", failure=False, product_wide=True
)
CUSTOMER_PHOTO_FACE_FALLBACK = _developer("customer_photo_face_fallback")
CUSTOMER_PHOTO_KEEP_REFUSED = _developer("customer_photo_keep_refused", failure=False)
CUSTOMER_PHOTO_LEFT_OFF_PAGE = _developer("customer_photo_left_off_page", failure=False)
SHOT_PHOTO_CAPTIONS_UNAVAILABLE = _developer("shot_photo_captions_unavailable", failure=False)
SHOT_REDO_SOURCE_CHANGED = _developer("shot_redo_source_changed", failure=False)
SHOT_START_PHOTO_LEFT_OUT = _developer("shot_start_photo_left_out", failure=False)
SHOT_SOURCE_BOX_EMPTY = _developer("shot_source_box_empty", failure=False)
SHOT_SOURCE_SWAPPED = _developer("shot_source_swapped", failure=False)
SHOT_SOURCE_CUT = _developer("shot_source_cut", failure=False)
SHOT_SOURCE_PRINT_GUESSED = _developer("shot_source_print_guessed", failure=False)
SHOT_SOURCE_UNANSWERED = _developer("shot_source_unanswered")
SHOT_HIDDEN_STATE_NOT_IN_PHOTO = _developer("shot_hidden_state_not_in_photo", failure=False)
SHOT_DRAWN_ON_OWNER_REQUEST = _developer("shot_drawn_on_owner_request", failure=False)
SHOT_OWNER_QUOTE_NOT_FOUND = _developer("shot_owner_quote_not_found", failure=False)
SHOT_SIDE_NOT_IN_PHOTO = _developer("shot_side_not_in_photo", failure=False)
SHOT_SIDE_REDRAWN = _developer("shot_side_redrawn", failure=False)
SHOT_SIDE_NO_MATCH = _developer("shot_side_no_match", failure=False)
SHOT_SIDE_LOOKUP_FAILED = _developer("shot_side_lookup_failed")
SHOT_SIDE_AFTER_DRAW_UNANSWERED = _developer("shot_side_after_draw_unanswered")
SIDE_CHECK_UNANSWERED = _developer("side_check_unanswered")
SHOT_SIDE_SOURCE_CHANGED = _developer("shot_side_source_changed", failure=False)
# A real photo with a stranger's face went as the product whole: no crop around the product
# could be made (jobs.as_the_product, #1556).
REAL_PHOTO_WITH_A_FACE_WHOLE = _developer("real_photo_with_a_face_whole")
# A clean picture of an owner photo kept with its check giving no answer.
OWNER_PHOTO_UNCHECKED = _developer("owner_photo_unchecked")
PLACE_NOT_DRAWN = _developer("place_not_drawn")
# A starting picture that failed its check was filmed.
FAILED_STARTING_PICTURE_FILMED = _developer("failed_starting_picture_filmed")
STEP_NOT_MADE = _developer("step_not_made")
STEP_NOT_WRAPPED_UP = _developer("step_not_wrapped_up")
# The shop owner's pause stopped a running step before its next paid request (#1186).
STEP_STOPPED_BY_PAUSE = _developer("step_stopped_by_pause", failure=False)
# A result that finished on hold was not shown when the work carried on: its scene or the ad's
# chosen plan changed, or code could not tell (#1189). It stays saved and reusable.
HELD_RESULT_KEPT = _developer("held_result_kept", failure=False)
# A completion or restore had no clip made for the live scene, so it awaits filming.
SCENE_CLIP_NOT_CURRENT = _developer("scene_clip_not_current")
SCENE_WITHOUT_CLIP = _developer("scene_without_clip")
# The Producer asked to film a scene whose four clip tries are used (ticket #1130).
SCENE_CLIP_TRIES_USED = _developer("scene_clip_tries_used")
SCENE_REPLACED_AFTER_GIVE_UP = _owner("scene_replaced_after_give_up", failure=False)
SCENE_PLAYS_SHORT = _owner("scene_plays_short", failure=False)
CLIP_KEPT_WITH_FINDINGS = _developer("clip_kept_with_findings")
CLIP_KEPT_WITHOUT_CHOICE = _developer("clip_kept_without_choice")
SCENE_AGENT_GAVE_UP = _developer("scene_agent_gave_up")
SCENE_RECOVERY_BLOCKED = _developer("scene_recovery_blocked")
SCENE_RECOVERED_WITH_WORDS = _developer("scene_recovered_with_words")
PRODUCT_EDGES_NOT_MARKED = _developer("product_edges_not_marked")
# The real-picture checks could not be queued when the plan card was shown, so the owner's
# answer runs them before it is saved: nothing is lost but time.
REAL_PICTURES_NOT_PREPARED = _developer("real_pictures_not_prepared")
DRAWN_AROUND_NOT_LAID = _developer("drawn_around_not_laid", failure=False)
CUT_OFF_NOT_DRAWN_AROUND = _developer("cut_off_not_drawn_around", failure=False)
CUT_OFF_PAINT_REFUSED = _developer("cut_off_paint_refused", failure=False)
CUT_PHOTO_FILMED_PAST_EDGE = _developer("cut_photo_filmed_past_edge", failure=False)
REAL_PHOTO_NOT_FITTED = _developer("real_photo_not_fitted")
COLOUR_KEPT_UNSURE = _developer("colour_kept_unsure", failure=False)
DRAW_AROUND_PORTRAIT_UNAVAILABLE = _developer("draw_around_portrait_unavailable", failure=False)
DRAW_AROUND_NOT_IN_PLACE = _developer("draw_around_not_in_place", failure=False)
# The picture model's bands couldn't be lined up under the shop's photo along an edge, so a
# seam may show there (the starting picture's check still looks at it).
REAL_PHOTO_NOT_LINED_UP = _developer("real_photo_not_lined_up")
# The picture model's copy of a plain photo's product, drawn in a new place, couldn't be lined up
# with the photo, so its drawing was kept and the product in it is the model's copy (#1510).
NEW_PLACE_NOT_LINED_UP = _developer("new_place_not_lined_up")
# A step of pasting the real product over the picture model's copy (the loose paste, the
# stand-in, the size step or the relight) raised: the picture was kept as it was before it.
NEW_PLACE_STEP_FAILED = _developer("new_place_step_failed")
# The picture model's copy never lined up, so code covered it and pasted the real product over
# it as a stand-in (spec #1640 parts 4 and 7.11).
NEW_PLACE_STAND_IN = _developer("new_place_stand_in")
# An edit, end picture or closer cut of a picture holding the shop's real product couldn't get
# the real product pasted again, so it holds the picture model's copy (or an enlarged crop of
# the real product) instead (spec #1640 part 8, agents/scene_agent/real_product_again.py).
REAL_PRODUCT_NOT_PASTED_AGAIN = _developer("real_product_not_pasted_again")
# With real_product_in_scene: a photo couldn't be cut out (so it was refused as not fitting),
# or the product couldn't be found in a worn or held photo (so the whole photo was used).
IN_SCENE_PHOTO_FAILED = _developer("in_scene_photo_failed")
POSE_FIT_UNANSWERED = _developer("pose_fit_unanswered")
PASTE_POSE_DOES_NOT_FIT = _developer("paste_pose_does_not_fit", failure=False)
# The pasted product was relit to the picture's light (jobs/paste_relight.py), with the outline
# and tint tests' numbers; or the relight failed or was refused and the plain paste was kept.
NEW_PLACE_RELIT = _developer("new_place_relit", failure=False)
NEW_PLACE_RELIGHT_DROPPED = _developer("new_place_relight_dropped")
REAL_PHOTO_SAVED_PERSON_UNAVAILABLE = _developer("real_photo_saved_person_unavailable")
# The photo's own pixels couldn't be pasted back over its extended background (#772).
PIXELS_NOT_PASTED_BACK = _developer("pixels_not_pasted_back")
# Early scene hand-back for a hard limit the producer missed: the producer alone tells the owner.
SCENE_HANDED_BACK = _developer("scene_handed_back")
FIX_NOT_CARRIED_ON = _developer("fix_not_carried_on")
LEFT_OUT_BY_THE_FILTER = _developer("left_out_by_the_filter")
REFUSED_BY_THE_FILTER = _developer("refused_by_the_filter")
END_PICTURE_UNCHECKED = _developer("end_picture_unchecked")
END_PICTURE_CLIP_REFUSED = _developer("end_picture_clip_refused")
FAILED_END_PICTURE_FILMED = _developer("failed_end_picture_filmed")
FILM_ARGUMENTS_FITTED = _developer("film_arguments_fitted", failure=False)
FIRST_PRODUCT_FLAG = _developer("first_product_flag", failure=False)
THIRD_PRODUCT_DRAWING_REFUSED = _developer("third_product_drawing_refused", failure=False)
FLAGGED_PICTURE_PROOF_BLANK = _developer("flagged_picture_proof_blank", failure=False)
FLAGGED_PICTURE_FILMED_WITH_PROOF = _developer("flagged_picture_filmed_with_proof", failure=False)
CLIP_SELECTION_FITTED = _developer("clip_selection_fitted", failure=False)
CUT_WINDOWS_FITTED = _developer("cut_windows_fitted", failure=False)
# The clip judge could not answer its pass-through question.
CLIP_PASS_THROUGH_UNAVAILABLE = _developer("clip_pass_through_unavailable")
# A starting picture and end picture filmed again after the clip judge failed their clip:
# the scene agent is told not to, and code no longer refuses it (rules review, Nov 9 2026).
SAME_PICTURE_FILMED_AGAIN = _developer("same_picture_filmed_again")
PICTURE_EVIDENCE_INCOMPLETE = _developer("picture_evidence_incomplete")
REAL_PHOTO_DETAIL_FELL_BACK = _developer("real_photo_detail_fell_back")
# A small shop photo couldn't be enlarged by the sharpening model (jobs/sharpen.py), so the
# pinned zoom's close frame was cut from its own pixels and may be soft.
CLOSE_FRAME_NOT_SHARPENED = _developer("close_frame_not_sharpened")
PUSH_IN_WITHOUT_CLOSE_FRAME = _developer("push_in_without_close_frame", failure=False)
STARTING_PICTURE_LOGO = _developer("starting_picture_logo")
PAGE_PHOTOS_NOT_KEPT = _developer("page_photos_not_kept", product_wide=True)
CUSTOMER_PHOTO_UNREADABLE = _developer("customer_photo_unreadable", failure=False)
CUSTOMER_PHOTO_LOOK_UNANSWERED = _developer("customer_photo_look_unanswered")
CUSTOMER_PHOTO_SCREEN_DROPS = _developer("customer_photo_screen_drops", failure=False)
CUSTOMER_PHOTOS_READ = _developer("customer_photos_read", failure=False)
CUSTOMER_PHOTOS_OVER_LIMIT = _developer("customer_photos_over_limit", failure=False)
CUSTOMER_PHOTOS_NOT_QUEUED = _developer("customer_photos_not_queued")
CUSTOMER_PHOTOS_FAILED = _developer("customer_photos_failed")
CUSTOMER_PHOTOS_WAIT_EXPIRED = _developer("customer_photos_wait_expired", failure=False)
# A product photo the producer couldn't be shown once the page was read (#769): it plans
# without seeing that one.
PRODUCER_PHOTO_NOT_LOADED = _developer("producer_photo_not_loaded")
PRODUCER_LIBRARY_NOT_ALL_SHOWN = _developer("producer_library_not_all_shown")
PHOTO_PICKER = _developer("photo_picker", product_wide=True)
# A kept page photo still tiny after asking the shop for its full size.
TINY_PAGE_PHOTO = _developer("tiny_page_photo", product_wide=True)
# How-to photos fill a scene agent's library room (#477), or more than the planner is shown.
HOW_TO_FILL_THE_ROOM = _developer("how_to_fill_the_room")
HOW_TO_NOT_ALL_SHOWN = _developer("how_to_not_all_shown")
COMPARISON_PAGE_UNREADABLE = _developer("comparison_page_unreadable")
COMPARISON_PAGE_READ_INTERRUPTED = _developer("comparison_page_read_interrupted")
COMPARISON_PHOTOS_SKIPPED = _developer("comparison_photos_skipped")
PAGE_TEXT_FILTER_FAILED = _developer("page_text_filter_failed", product_wide=True)
FIRST_REPLY_FAILED = _developer("first_reply_failed", product_wide=True)
SAVED_DECLARED_DATA_UNREADABLE = _developer("saved_declared_data_unreadable", product_wide=True)
PAGE_REVIEWS_CAPPED = _developer("page_reviews_capped", failure=False, product_wide=True)
PRODUCT_CARD_FAILED = _developer("product_card_failed", product_wide=True)
# The look line couldn't be written (jobs.product_look): drawings of the product go without it.
PRODUCT_LOOK_FAILED = _developer("product_look_failed", product_wide=True)
LISTING_SIZE_FAILED = _developer("listing_size_failed", product_wide=True)
BESIDE_SIZE_FAILED = _developer("beside_size_failed", product_wide=True)
PRODUCT_SIZE_GUESS_FAILED = _developer("product_size_guess_failed", product_wide=True)
PRODUCT_SIZE_FAILED = _developer("product_size_failed", product_wide=True)
# A look line step fell back: its measuring pick failed, or it couldn't be queued.
PRODUCT_LOOK_FALLBACK = _developer("product_look_fallback", product_wide=True)
# No enlarged guide of a tiny product could be made: its main part was not found, or too
# small, in every real photo (jobs.product_guides). Drawing goes on without one.
PRODUCT_GUIDE_MISSING = _developer("product_guide_missing", product_wide=True)
# Finding the main part or making a tiny product's guides failed; drawing goes on without.
PRODUCT_GUIDE_FAILED = _developer("product_guide_failed")
# The vision call measuring the person who wears or holds the product failed
# (jobs/body_measure.py): the picture goes on without a measure, and the caller says why.
PERSON_MEASURE_FAILED = _developer("person_measure_failed")
# A picture flagged on the product was kept as drawn: its product redraw was skipped or failed
# (agents/scene_agent/product_redraw.py).
PRODUCT_REDRAW_SKIPPED = _developer("product_redraw_skipped")
PART_FIX_NOT_FOUND = _developer("part_fix_not_found")
PART_FIX_RAN = _developer("part_fix_ran", failure=False)
PART_FIX_NO_REFERENCE = _developer("part_fix_no_reference", failure=False)
PART_FIX_PHOTO_UNAVAILABLE = _developer("part_fix_photo_unavailable", failure=False)
PART_FIX_STILL_FLAGGED = _developer("part_fix_still_flagged", failure=False)
PART_FIX_BLANK = _developer("part_fix_blank", failure=False)
PART_FIX_INELIGIBLE = _developer("part_fix_ineligible", failure=False)
PART_FIX_STALE = _developer("part_fix_stale", failure=False)
PART_FIX_REFUSED = _developer("part_fix_refused")
PART_FIX_FAILED = _developer("part_fix_failed")
PART_FIX_IMAGE_RESCALED = _developer("part_fix_image_rescaled", failure=False)
PART_FIX_SIZE_UNMEASURED = _developer("part_fix_size_unmeasured")
PART_FIX_SIZE_REDRAWN = _developer("part_fix_size_redrawn", failure=False)
PART_FIX_SIZE_STILL_OFF = _developer("part_fix_size_still_off")
PART_FIX_ZOOM_TO_WHOLE = _developer("part_fix_zoom_to_whole", failure=False)
PART_FIX_ZOOM_STEP_REFUSED = _developer("part_fix_zoom_step_refused", failure=False)
PART_FIX_ZOOM_NO_SQUARE = _developer("part_fix_zoom_no_square", failure=False)
# A joined product's piece the finder did not see in a drawn picture (agents/scene_agent/pieces.py).
PIECE_NOT_IN_PICTURE = _developer("piece_not_in_picture", failure=False)
SMALL_PRODUCT_ZOOMED = _developer("small_product_zoomed", failure=False)
SMALL_PRODUCT_ZOOM_DROPPED = _developer("small_product_zoom_dropped", failure=False)
# A tiny product's picture check ran as before, unmeasured and without the enlarged cut: its
# main part was not found in the picture, or finding or cutting it failed
# (agents/scene_agent/picture_check.py).
ENLARGED_CHECK_SKIPPED = _developer("enlarged_check_skipped")
# A shop photo fitted to the frame couldn't be measured for the real product: the finder failed
# (agents/scene_agent/small_in_frame.py:measured_real_product, #1646). The tiny-product gate
# has no size measurement to apply to that picture.
REAL_PRODUCT_NOT_MEASURED = _developer("real_product_not_measured")
# A film call refused for a tiny product small in its starting picture with no pinned last frame
# (#1630, ADR 0033): a record of the rule working, so the shots it stopped can be listed.
TINY_FILM_BLOCKED = _developer("tiny_film_blocked", failure=False)
# The look line was written without the Product card's real size, still pending.
PRODUCT_LOOK_WITHOUT_CARD = _developer(
    "product_look_without_card", failure=False, product_wide=True
)
# The look line shown to the owner with the first plan card, once per chat, to correct.
PRODUCT_LOOK_SHOWN = _owner("product_look_shown", failure=False, product_wide=True)
# After check_product_look (agents.look_check), code couldn't start the scene's starting or
# end picture again: tries used up, the scene busy, a pause, or a picture it can't redraw.
LOOK_CHECK_REDO_NOT_STARTED = _developer("look_check_redo_not_started")
# A tiny product's starting picture couldn't be enlarged on the product for the look check
# (agents.look_check.enlarged): the look check goes on without that picture.
LOOK_CHECK_ZOOM_FAILED = _developer("look_check_zoom_failed")
# The look line couldn't be posted in the owner's chat.
PRODUCT_LOOK_NOT_SHOWN = _developer("product_look_not_shown", product_wide=True)
SHOP_LOGO_MISSING = _developer("shop_logo_missing", failure=False, product_wide=True)
PAGE_BRANDING_FAILED = _developer("page_branding_failed", product_wide=True)
PAGE_BRANDING_RECOVERED = _developer("page_branding_recovered", failure=False, product_wide=True)
PASTE_NOT_CHECKED = _developer("paste_not_checked", product_wide=True)
PAGE_VIDEO = _developer("page_video", product_wide=True)
FRAME_WORDS = _developer("frame_words", product_wide=True, failure=False)
FRAME_WORDS_CHECK_FAILED = _developer("frame_words_check_failed", product_wide=True)
PHOTO_WORDS_ERASE_FAILED = _developer("photo_words_erase_failed", product_wide=True)
# A scene still held a page video's moment at filming; it was left out of the clip.
PAGE_VIDEO_LEFT_OUT = _developer("page_video_left_out")
PRODUCT_VIDEO_TRANSCRIPT_FAILED = _developer("product_video_transcript_failed", product_wide=True)
REFERENCE_AD_TRANSCRIPT_FAILED = _developer("reference_ad_transcript_failed", product_wide=True)
REFERENCE_AD_FAILED = _owner("reference_ad_failed", product_wide=True)
# A page's YouTube player left as its link without the outside download service.
YOUTUBE_NOT_DOWNLOADED = Kind(
    "youtube_not_downloaded", for_owner=False, failure=False, product_wide=True
)
VIDEO_FALLBACK_USED = _developer("video_fallback_used", failure=False, product_wide=True)
VIDEO_FALLBACK_FAILED = _developer("video_fallback_failed", product_wide=True)
VIDEO_FALLBACK_LEFT_OUT = _developer("video_fallback_left_out", failure=False, product_wide=True)
TOO_MANY_PICTURES = _developer("too_many_pictures")
# A page view of the product (agents.scene_agent.page_views) left out of a scene's picture,
# as its file is gone or the image model had no room; and a photo the picture check was told
# of without the page's side or label.
PAGE_VIEW_LEFT_OUT = _developer("page_view_left_out")
PAGE_VIEW_UNLABELLED = _developer("page_view_unlabelled")
PIECE_NOT_SENT = _developer("piece_not_sent")
# A talking scene's packaging photo, for a box state, left out of its starting picture: the
# owner excluded it, the library no longer holds it (ticket #403), or the plan named none.
PACKAGING_PHOTO_NOT_SENT = _developer("packaging_photo_not_sent")
# A starting picture drawn without the plan's product photos: none of them can be picked.
NO_PRODUCT_PHOTO_TO_PICK = _developer("no_product_photo_to_pick")
# A cohesion finding on a saved scene change, or a check that gave no answer.
SCENE_COHESION_LET_THROUGH = _developer("scene_cohesion_let_through")
# A change to one scene after planning that newly breaks a whole-plan rule, let through
# instead of refused (jobs.plan_rules.STILL_REFUSE_A_SCENE_CHANGE says which still refuse).
PLAN_RULE_LET_THROUGH = _developer("plan_rule_let_through")
# A new plan kept though it breaks a rule the planner is only told, never sent back for
# while checking the saved words or end card.
PLAN_RULE_NOT_KEPT = _developer("plan_rule_not_kept")
NO_FRONT_PHOTO = _developer("no_front_photo")
SERVICE_LIMIT_WAIT = _developer("service_limit_wait")
NO_FIRECRAWL = _developer("no_firecrawl", product_wide=True)
FIRECRAWL_FAILED = _developer("firecrawl_failed", product_wide=True)
# An eval's frozen page is incomplete: never substitute the live shop or skip its file.
SAVED_PAGE_MISSING = _developer("saved_page_missing", product_wide=True)
REGRESSION_SCENARIO_FAILED = _developer("regression_scenario_failed")
EVAL_JUDGE_UNAVAILABLE = _developer("eval_judge_unavailable")
# A page read again, fresh, because its first read couldn't be used, as a shop's bot check.
PAGE_READ_AGAIN = _developer("page_read_again", product_wide=True)
PICTURES_ON_AZURE = _developer("pictures_on_azure")
# Azure's picture models stayed down or out of credits, and a staff picture has nowhere else.
AZURE_PICTURES_STOPPED = _developer("azure_pictures_stopped")
TEXT_ON_OPENAI = _developer("text_on_openai")
AZURE_OPENAI_DOWN = _developer("azure_openai_down")
REASONING_DROPPED = _developer("reasoning_dropped")
CLAUDE_SERVICE_DOWN = _developer("claude_service_down")
CLAUDE_REPLY_UNUSABLE = _developer("claude_reply_unusable")
CLAUDE_REQUEST_FAILED = _developer("claude_request_failed")
# A drawing's copy as Bedrock requests carry it couldn't be made when it was saved: the first
# Claude turn that shows it makes it instead.
SENT_COPY_NOT_MADE = _developer("sent_copy_not_made")
CLAUDE_FILE_REJECTED = _developer("claude_file_rejected")
# Bedrock was too busy (overloaded) for a Claude call, so it went to the direct API, and the
# chat stays there until its work is done.
CLAUDE_BEDROCK_BUSY = _developer("claude_bedrock_busy", failure=False)
# Bedrock failed a user's Claude call in another way (refused it, unreachable, a broken
# stream), so it went to the direct API, and the chat stays there until its work is done.
CLAUDE_BEDROCK_FAILED = _developer("claude_bedrock_failed")
# A staff chat's Claude turn waited out an overloaded Bedrock: how long, and whether Bedrock
# answered. When it didn't, the turn stops as before and that stop is the failure.
CLAUDE_BEDROCK_WAITED = _developer("claude_bedrock_waited", failure=False)
# Bedrock's first door was too busy for a Claude call, which another Bedrock door answered.
CLAUDE_BEDROCK_OTHER_DOOR = _developer("claude_bedrock_other_door", failure=False)
CLAUDE_CACHE_MISS = _developer("claude_cache_miss")
GPT_CACHE_MISS = _developer("gpt_cache_miss")
CLAUDE_SUMMARY_FAILED = _developer("claude_summary_failed")
GPT_SUMMARY_FAILED = _developer("gpt_summary_failed")
GPT_SUMMARY_REBUILT = _developer("gpt_summary_rebuilt", failure=False)
# Old pictures left the Producer's conversation to keep its request under the size limit
# (spec #1745): how many, and the picture megabytes before and after.
PICTURES_LEFT_FOR_ROOM = _developer("pictures_left_for_room", failure=False)
# The whole request would still pass the model's size limit after that step: more pictures,
# even ones the Producer was about to read, left at the last net (spec #1745).
PICTURES_LEFT_AT_THE_NET = _developer("pictures_left_at_the_net")
# A picture in the Producer's conversation whose file was deleted (old clip snapshots go
# every night, #1751) left it, saying how to see it again.
PICTURE_FILE_MISSING = _developer("picture_file_missing", failure=False)
JUDGE_FIRST_QUESTION = _developer("judge_first_question")
CLIP_DESCRIPTION_UNAVAILABLE = _developer("clip_description_unavailable")
PART_CHECK_UNCHECKED = _developer("part_check_unchecked")
PART_TRIED_AGAIN = _developer("part_tried_again")
PHOTO_NOT_LABELLED = _developer("photo_not_labelled", product_wide=True)
CUSTOMER_PHOTO_PAGE_REPLACED = _developer("customer_photo_page_replaced", failure=False)
SHOP_PERSON_KEPT = _developer("shop_person_kept", failure=False)
PHOTO_PERSON_UNANSWERED = _developer("photo_person_unanswered", failure=False)
PHOTO_PERSON_CHECK_FAILED = _developer("photo_person_check_failed", product_wide=True)
PHOTO_NOT_MEASURED = _developer("photo_not_measured", product_wide=True)
SHOP_PHOTO_TOO_LITTLE_DETAIL = _developer("shop_photo_too_little_detail")
SHOP_PHOTO_DETAIL_OWNER_OVERRIDE = _developer("shop_photo_detail_owner_override", failure=False)
PICTURE_REDRAW_WITHOUT_FILING = _developer("picture_redraw_without_filing", failure=False)
# The on-screen check (jobs.on_screen_check) and where a picture that failed it was used.
ON_SCREEN_CHECK_FAILED = _developer("on_screen_check_failed", product_wide=True)
ON_SCREEN_FAILED_SHOWN = _developer("on_screen_failed_shown", failure=False)
PHOTO_POLISHED = _developer("photo_polished", failure=False)
POLISH_NOT_MADE = _developer("polish_not_made")
POLISH_SIDE_NOT_LOOKED = _developer("polish_side_not_looked")
POLISH_PRODUCT_NOT_MEASURED = _developer("polish_product_not_measured")
POLISH_TOO_FEW_PIXELS_REFUSED = _developer("polish_too_few_pixels_refused", failure=False)
PART_PHOTO_NOT_FOUND = _developer("part_photo_not_found", failure=False)
PART_PHOTO_PICK_FAILED = _developer("part_photo_pick_failed")
ON_SCREEN_FAILED_STARTS_SHOT = _developer("on_screen_failed_starts_shot", failure=False)
WORDS_PAGE_FIXED = _developer("words_page_fixed", failure=False)
# The Producer changed a part of the app's end card on an ad: its photo by its own choice, or any
# part with the owner's words.
END_CARD_CHANGED = _developer("end_card_changed", failure=False)
LABELLED_FOR_THE_PICKER = _developer("labelled_for_the_picker", product_wide=True)
# Page photos the picker saw only small, labelled again from their own files; and one whose
# labelling failed, so the picker's guess stands.
LABELLED_FROM_FILE = _developer("labelled_from_file", failure=False, product_wide=True)
PICKER_LABEL_KEPT = _developer("picker_label_kept", product_wide=True)
PLANNER_NOT_SHOWN = _developer("planner_not_shown")
NO_PHOTO_FOR_A_PICTURE = _developer("no_photo_for_a_picture")
CARD_PICTURE = _developer("card_picture")
LINE_TO_CAMERA = _developer("line_to_camera")
PLANNING_CHECK_HANDED_BACK = _developer("planning_check_handed_back")
TOOL_WITHOUT_A_WHY = _developer("tool_without_a_why")
# An agent's tool raised: an outside service failed (a refused H3 render, say) or code broke.
TOOL_FAILED = _developer("tool_failed")
STEP_LINE_FAILED = _developer("step_line_failed")
PICTURE_PROGRESS_FAILED = _developer("picture_progress_failed")
REQUIRED_AD_STEP_BLOCKED = _developer("required_ad_step_blocked")
# Starting a late note failed after its completed scene was safely committed.
PENDING_NOTE_FAILED = _developer("pending_note_failed")
# The producer's make_picture made no picture: it failed its check, or couldn't be checked.
MADE_PICTURE_FAILED = _developer("made_picture_failed")
# ffmpeg couldn't join the clips and music into the ad: the producer is told it failed.
ASSEMBLY_FAILED = _developer("assembly_failed")
MUSIC_MIX_FITTED = _developer("music_mix_fitted", failure=False)
TOO_FEW_FILMED_SCENES = _developer("too_few_filmed_scenes", failure=False)
AD_LOUDNESS_NOT_MEASURED = _developer("ad_loudness_not_measured")
# A product-shots clip shorter than its scene's planned length, so the ad is shorter.
CLIP_SHORTER_THAN_PLANNED = _developer("clip_shorter_than_planned")
# Code fitted an owner footage shot (spec #1608): its end to the video's length, or a part of
# the picture the video has no room to move toward back to the middle.
OWNER_FOOTAGE_FITTED = _developer("owner_footage_fitted", failure=False)
# ffmpeg couldn't cut the stretch of the owner's video asked for.
OWNER_FOOTAGE_CUT_FAILED = _developer("owner_footage_cut_failed")
# The beats of a clothes ad's music couldn't be looked for. Older ones: a product-shots ad's
# music had no clear beat, so it was cut at the planned lengths (#773).
BEATS_NOT_FOUND = _developer("beats_not_found")
# An earlier track was too short for a music-only ad's full timeline.
MUSIC_REPEATED_FOR_AD = _developer("music_repeated_for_ad")
MUSIC_REFUSED = _developer("music_refused")
ANSWER_BROKE_A_RULE = _developer("answer_broke_a_rule")
FACE_NOT_NOTED = _developer("face_not_noted")
# No product photo could go on the end card (spec #401): it is drawn without one.
END_CARD_WITHOUT_PHOTO = _developer("end_card_without_photo")
END_CARD_EXAMPLE_FALLBACK = _developer("end_card_example_fallback", failure=False)
FINISHED_AD_FRAMES_UNAVAILABLE = _developer("finished_ad_frames_unavailable")
# A finished ad has no copy with "AdForge preview" across it (jobs/preview_copy.py): the clean
# ad is untouched.
PREVIEW_COPY_NOT_MADE = _developer("preview_copy_not_made")
MARKED_FIX_PICTURES_UNAVAILABLE = _developer("marked_fix_pictures_unavailable")
MARKED_FIX_OWNER_PHOTO_UNREADABLE = _developer("marked_fix_owner_photo_unreadable")
WORDS_PAGE_MISSING = _developer("words_page_missing")
WORDS_PAGE_LAYER_MISSING = _developer("words_page_layer_missing")
WORDS_PAGE_DRAW_FAILED = _developer("words_page_draw_failed")
WORDS_PAGE_PREVIEW_FAILED = _developer("words_page_preview_failed")
WORDS_PAGE_CHECK_FAILED = _developer("words_page_check_failed")
WORDS_PAGE_FINDINGS = _developer("words_page_findings")
WORDS_PAGE_PRODUCT_COLOURS_UNAVAILABLE = _developer("words_page_product_colours_unavailable")
# Every product photo shows a stranger's face, so the end card shows a page photo cropped to
# the product, its face left out (#789). Not a failure: the card has its photo.
END_CARD_PHOTO_CROPPED = _developer("end_card_photo_cropped", failure=False)
# A clip's transcript has words but no usable time for its last one, so the clip plays to its
# end, any silence after the line kept (#442).
CLOSING_SILENCE_NOT_CUT = _developer("closing_silence_not_cut")
PRODUCER_NUDGED = _developer("producer_nudged")
# The Producer asked the owner for a go right after a first plan, which the Ideas card's go
# already covers, so code removed that sentence from its reply (#1181).
SECOND_GO_REMOVED = _developer("second_go_removed", failure=False)
PRODUCER_RETRIED = _developer("producer_retried")
# The shop owner pressed Pause while the producer's turn was out: what it said and asked for
# was thrown away, kept here for a developer (spec #1183).
TURN_CUT = _developer("turn_cut", failure=False)
PRODUCER_GAVE_UP = _developer("producer_gave_up")
# A second copy of a producer or scene step task, sent while another copy works, quit as it
# started, so nothing ran or was paid for twice. Expected while the queue is backed up, so
# recorded, never a failure.
SECOND_COPY_QUIT = Kind("second_copy_quit", for_owner=False, failure=False)
# A paid service refused a call because our account there is out of money: nothing that needs
# it can be made until it is topped up, so it is never asked again (regression-4, 2026-11-17).
SERVICE_OUT_OF_MONEY = _developer("service_out_of_money")
# The voice account was full, so an idle ad's voices were deleted (spec round-7-other-reds 2a).
VOICE_FREED = _developer("voice_freed")

# The producer's show_plan_card call couldn't make a card that can be shown (#777).
PLAN_CARD_INVALID = _developer("plan_card_invalid")
PLAN_CARD_ADJUSTED = _developer("plan_card_adjusted", failure=False)
# The first Ideas card's words couldn't be saved for the page as the Producer wrote them
# (spec #1567): the page waits for the whole card. Once per turn.
CARD_WORDS_NOT_SAVED = _developer("card_words_not_saved")
# An answer came for a plan card a newer one replaced, as from a stale tab (#781).
PLAN_CARD_REPLACED = _owner("plan_card_replaced", failure=False)
# The plan of scenes couldn't keep what the owner picked on the plan card (#778).
PLAN_NOT_KEPT = _developer("plan_not_kept")

# A run with nobody watching (an eval or an ad-run script) got no plan card to answer (#782).
NO_PLAN_CARD = _developer("no_plan_card")
# The email telling the shop owner their picked ads are ready couldn't be sent
# (activity/ready_mail.py, spec #1787). It is not tried again for that round.
READY_EMAIL_FAILED = _developer("ready_email_failed")

KINDS = tuple(kind for kind in globals().values() if isinstance(kind, Kind))


def product_for(session: Session) -> Product:
    """The shared record that can keep a notice even before the chat has an ad."""
    product, _ = Product.objects.get_or_create(session=session)
    return product


def post_once(source: Job | Product, kind: Kind, text: str, *, scene: int | None = None) -> None:
    """Post `text` in red unless the ad or Product was told exactly that."""
    fields = ["ad_warnings", "product"] if isinstance(source, Job) else ["warnings"]
    source.refresh_from_db(fields=fields)
    warnings = warnings_for_ad(source) if isinstance(source, Job) else source.warnings
    if all(warning["text"] != text for warning in warnings):
        post_notice(source, kind, text, Message.Level.PROBLEM, scene=scene)


def post_notice(
    source: Job | Product,
    kind: Kind,
    text: str,
    level: Message.Level,
    carrying: Sequence[messages.AttachedFile] = (),
    step: messages.StepSignal | None = None,
    suggested: messages.SuggestedNote | None = None,
    tries_of: int | None = None,
    watch_clip: ProducedItem | None = None,
    owner_question: int | None = None,
    pasted_page_result: str = "",
    wants_pasted_page: bool | None = None,
    wants_more_photos: bool = False,
    wants_more_ads: bool = False,
    other_product: int | None = None,
    scene: int | None = None,
    shown_as: Message.Level | None = None,
    photo_source: str | None = None,
    scene_playback: tuple[int, float] | None = None,
) -> Message | None:
    """Record that something fell back or failed, or tell the shop owner what they can act
    on, as the notice's `kind` says. `text` says what happened: for the developer, what
    failed, what was used instead, and what that means for the ad; for the owner, in plain
    words, what we need and what happens next. Every notice is kept on its ad or shared
    Product, and a failure is sent to Sentry, tagged with its `scene` (or
    its `step`'s). No model is ever given a notice: the producer learns of a failure from
    the tool's result. A page photo's `photo_source` lets a restarted read reuse its recorded
    fallback before the photo itself was saved. `scene_playback` records the stable scene ID
    and its shown length so a reordered ad can recognize a notice already posted.

    Only a notice for the owner is posted in the chat, with what it carries: a notice about a
    scene's starting picture or clip carries its `step`, and one may suggest a note on a
    scene; one showing every try of a clip the judge failed names its clip step, `tries_of`;
    one saying the fixing agent asked the shop owner a question names it, `owner_question`;
    one about the product page says whether it wants the page panel, `wants_pasted_page`;
    one asking the owner to watch a clip names `watch_clip`;
    one answering the page panel's message carries its `pasted_page_result`, and one keeping
    a pasted page with too few photos `wants_more_photos`, and one saying the free ad limit
    stopped an ad `wants_more_ads`, which shows the stop box under it, and one about another
    product names it, `other_product`, which shows its button. A failure the owner is
    only asked to look at is shown grey, `shown_as` info, while its warning keeps `level`, so
    the run scripts still count it red. Gives the message posted, or None for a notice only recorded
    or a job with no chat."""
    shows = carrying or suggested or tries_of or watch_clip or owner_question or pasted_page_result
    assert kind.for_owner or not (
        shows or wants_pasted_page is not None or wants_more_photos or wants_more_ads
    ), "only a notice the shop owner is shown carries anything for the chat"
    warning = {"level": level, "text": text, "at": timezone.now().isoformat(), "kind": kind.name}
    if photo_source is not None:
        warning["photo_source"] = photo_source
    if scene_playback is not None:
        scene_id, seconds = scene_playback
        warning["scene_id"] = str(scene_id)
        warning["played_seconds"] = f"{seconds:g}"
    # Lock the row the warning belongs to so another worker's notice is kept too.
    session = source.session
    job = source if isinstance(source, Job) else None
    shared = (
        source if isinstance(source, Product) else source.product if kind.product_wide else None
    )
    # A dropped ad's notices are kept on it and posted nowhere: its work ends without a sound.
    dropped = False
    with transaction.atomic():
        if shared is not None:
            product = Product.objects.select_for_update().only("warnings").get(pk=shared.pk)
            product.warnings.append(warning)
            product.save(update_fields=["warnings"])
            shared.warnings = product.warnings
        else:
            assert job is not None
            locked = Job.with_dropped.select_for_update().get(pk=job.pk)
            locked.ad_warnings.append(warning)
            locked.save(update_fields=["ad_warnings"])
            job.ad_warnings = locked.ad_warnings
            dropped = locked.dropped_at is not None
        # A job started before sessions existed has no chat to post in.
        posted = None
        if kind.for_owner and session is not None and not dropped:
            posted = messages.add(
                session,
                role=Message.Role.NOTICE,
                text=text,
                level=shown_as or level,
                carrying=carrying,
                ad=job.number if job is not None and shared is None else None,
                step=step,
                suggested=suggested,
                tries_of=tries_of,
                watch_clip=watch_clip,
                owner_question=owner_question,
                pasted_page_result=pasted_page_result,
                wants_pasted_page=wants_pasted_page,
                wants_more_photos=wants_more_photos,
                wants_more_ads=wants_more_ads,
                other_product=other_product,
            )
    if kind.failure:
        monitoring.failed(
            kind.name,
            text,
            session=str(session.pk) if session else None,
            ad=session.name if session else None,
            job=str(job.pk) if job is not None else None,
            scene=scene if scene is not None else step.scene if step else None,
        )
    return posted


def record(
    session: Session,
    kind: Kind,
    text: str,
    level: Message.Level,
    scene: int | None = None,
    *,
    job: Job | None = None,
) -> None:
    """Record a notice for one ad or the shared Product, sending it as its kind requires."""
    post_notice(job if job is not None else product_for(session), kind, text, level, scene=scene)


def warnings_for_ad(job: Job) -> list[dict[str, Any]]:
    """Read the shared warnings and this ad's own warnings in chronological order."""
    return sorted(
        [*job.product.warnings, *job.ad_warnings], key=lambda warning: warning.get("at", "")
    )


def warnings_for(session: Session) -> list[dict[str, str]]:
    """The shared Product's warnings and each ad's own warnings, once each."""
    shared = (
        Product.objects.filter(session=session).values_list("warnings", flat=True).first() or []
    )
    by_ad = session.jobs.order_by("number").values_list("ad_warnings", flat=True)
    return [*shared, *(warning for own in by_ad for warning in own)]


def asked_since(warnings: Sequence[dict[str, str]], since: datetime) -> bool:
    """Whether these notices have an unanswered request for the shop owner."""
    asking = {kind.name for kind in KINDS if kind.asks}
    return any(
        warning.get("kind") in asking and datetime.fromisoformat(warning["at"]) > since
        for warning in warnings
    )


def left_out_by_the_filter(pictures: Sequence[str], done: str) -> str:
    """The notice for work a model's safety filter refused until `pictures` were left out
    of it (requirement 22): which it went without, and why. `done` says what was done
    without them, such as "the ad was planned"."""
    named = pictures[0] if len(pictures) == 1 else f"{', '.join(pictures[:-1])} and {pictures[-1]}"
    return (
        f"The AI model's safety filter refused to look at {named}, so {done} without "
        f"{'it' if len(pictures) == 1 else 'them'}."
    )


def post_left_out_by_the_filter(job: Job, pictures: Sequence[str], done: str) -> None:
    """Record, with its warning line, that a model's safety filter refused
    work until `pictures` were left out of it (see left_out_by_the_filter). Told once: the
    same work made again past the same refusal, as on a redraw or a run again after a
    worker stopped, adds nothing."""
    text = left_out_by_the_filter(pictures, done)
    if all(warning["text"] != text for warning in warnings_for_ad(job)):
        post_notice(job, LEFT_OUT_BY_THE_FILTER, text, Message.Level.PROBLEM)


def refused_by_the_filter(what: str, then: str) -> str:
    """The notice for work a model's safety filter refused over `what` itself, which can't be
    left out of it (requirement 22): `then` says what happened instead, such as "it is kept
    unchecked"."""
    return f"The AI model's safety filter refused to look at {what}, so {then}."


def post_refused_by_the_filter(job: Job, what: str, then: str) -> None:
    """Record, with its warning line, that a model's safety filter refused to
    look at `what` (see refused_by_the_filter). Told once, as post_left_out_by_the_filter."""
    text = refused_by_the_filter(what, then)
    if all(warning["text"] != text for warning in warnings_for_ad(job)):
        post_notice(job, REFUSED_BY_THE_FILTER, text, Message.Level.PROBLEM)


def pictures_wait_for_azure() -> str:
    """The notice for a user's session whose pictures no longer go on to OpenAI when Azure has
    no room, because OpenAI refused one for money."""
    return (
        "OpenAI refused to draw a picture because our OpenAI account is out of money (its "
        "spend limit or quota is reached), so this session's pictures wait for room on our "
        "Azure picture models from now on. Each draws at most "
        f"{settings.AZURE_PICTURES_PER_MINUTE} a minute, so pictures may take longer."
    )


def post_pictures_wait_for_azure(source: Job | Product) -> None:
    """Record, with its warning line, that the session's pictures wait for Azure
    from now on (see pictures_wait_for_azure). Told once."""
    post_once(source, PICTURES_ON_AZURE, pictures_wait_for_azure())


def post_out_of_money(source: Job | Product, service: str) -> None:
    """Record, once per ad and service, that `service` refuses our calls for money."""
    post_once(
        source,
        SERVICE_OUT_OF_MONEY,
        f"Our {service} account is out of money: {service} refuses every call until it is "
        f"topped up, so nothing that needs {service} can be made meanwhile.",
    )


def ask_to_watch(clip: ProducedItem, text: str) -> None:
    """Keep, once per clip and reason, that the clip judge left `clip` for the shop owner to
    judge, saying why in `text`. It is recorded, never posted in the chat (Julian, Dec 8:
    "don't show these messages in the chats anymore"); the scene card still offers the
    owner's check (owner_checks.asked_to_watch). The reason is kept on the clip's ruling in
    place, so a ruling its judge returns keeps it too."""
    scene = clip.scene
    assert scene is not None, "a watch notice names a scene's clip"
    if clip.ruling is None:
        clip.ruling = {}
    left: list[str] = clip.ruling.setdefault(LEFT_TO_OWNER, [])
    if text in left or clip.watch_notices.filter(text=text).exists():
        return
    left.append(text)
    clip.save(update_fields=["ruling"])
    post_notice(scene.job, CLIP_LEFT_TO_OWNER, text, Message.Level.INFO, scene=scene.number)
