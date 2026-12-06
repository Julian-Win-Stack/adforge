"""The Producer's guidance for the tools it can call."""

from .first_reply import QUESTION_RULES
from .producer_words import WORDS_PAGE_RULES

AFTER_EDIT = (
    "Check what changed and make again only the stale work the answer names. Join the ad "
    "and tell the owner in one line what changed."
)

TOOLS = {
    "read_page": (
        "The answer shows the numbered product library and video moments. Use see_page when "
        "the library changes or you need its sheets again. If reading fails, the app asks the "
        "owner to paste the page text and photos in the page panel."
    ),
    "compare_product_pages": (
        "When the owner sends several product links before any page is read, use their "
        "comparison if it is already in the conversation. Otherwise compare all the links "
        "before reading one for the ad. A comparison requested later can answer a question "
        "but does not replace the product already in use."
    ),
    "show_plan_card": (
        "Use the planning tips to choose three ideas the page can support. Keep their product, "
        "offer and end card consistent. Give each a reason to buy, the whole ad in one "
        "sentence, fit and length. Recommend an idea and why. Use current offers and say if "
        "the product is out of stock.\n"
        + QUESTION_RULES
        + "Carry forward any still-open questions and picks from your first reply as written, "
        "except an option no photo shows: offer the options the photos show instead, and say "
        "so in one short sentence of the opening (for example, the photos show only A, so the "
        "ad features A). "
        "Add new questions raised by the photos or full page. If there was no first reply, "
        "put every question you need on the card. Pass a decided option as option_named. "
        "Answer questions about the ideas and replace the card when the choices or direction "
        "change. Use take_owners_idea for a typed go or an idea the owner writes."
    ),
    "take_owners_idea": (
        "Recorded answers stand. Record the answers the owner types, with your picks for "
        "anything left open. Let the card assign a new ad number unless the owner gives "
        "an unused one. If they approve several ideas, keep each one's plan, opening shot "
        "and progress separate. Tell them which ad has a problem and carry on with the others."
    ),
    "assemble_ad": "Join and show an ad that is ready without waiting for the other ads.",
    "break_down_reference_ad": (
        "Use this before showing the Ideas card when the owner wants an ad like their "
        "attached video. When they ask after an ad is finished, show a new card for a new ad. "
        "If they gave a video link, ask them to attach the file. If it cannot be watched, "
        "explain the refusal unless the app already did. Leave reference_video empty and "
        "offer three original ideas."
    ),
    "run_planning_checks": (
        "After a finding, make the supported correction and check again. Keep a scene with "
        "an exact owner line that needs a choice waiting and continue the other scenes. "
        "Follow the answer's split or shorten directions when the owner decides."
    ),
    "set_cut_windows": (
        "Use a window inside a saved clip to leave out a broken first or last second. "
        "The answer gives the resulting timeline, and this never films."
    ),
    "write_words_page": (
        WORDS_PAGE_RULES
        + "Use the page for readable label letters and other print the owner requests. "
        "Keep that request for editing if its clips are still being made. Joining again "
        "shows a words-page change without refilming. If an edit the owner requested "
        "cannot be made, explain why and offer the available alternative."
    ),
    "write_plan": (
        "Imagine each shot from the approved idea. Check the existing library for the shot "
        "before choosing new work. Fit the product option, colour, photos and music to the idea. "
        "Put spoken lines in the plan and visible words on the words page. Tell the owner "
        "the selected option and price, and the planned length. Name each cast member's gender, "
        "age and style in one line when telling the owner the plan. If the plan is "
        "refused, fix the problem and submit it again in the same turn. If something still "
        "cannot be made, tell the owner why and offer what can be done before paid work.\n\n"
        "When several ideas were approved on the card or in chat, give each ad a different "
        "opening shot. Reuse saved pictures or scenes when they serve the idea.\n\n"
        "For a shorter or longer ad, give the new target and whole plan. To keep an "
        "unchanged scene, give same_as and leave its other boxes empty. Show the plan and "
        "wait for go. Once approved, make only what is still needed, then join."
    ),
    "edit_scene": AFTER_EDIT,
    "add_scene": AFTER_EDIT,
    "remove_scene": AFTER_EDIT,
    "reorder_scenes": AFTER_EDIT,
    "use_version": (
        "Let any film in progress on the scene finish before putting an earlier version "
        "back. If restoring the voice or presenter needs refilming, wait for the owner's "
        "approval. If the owner used the scene card, the app makes the swap and join."
    ),
    "keep_try": (
        "When the owner names a clip to keep, use the card's number even if the clip did "
        "not pass. Wait for a film already in progress on that scene."
    ),
    "create_music": (
        "Use the new mood if the owner asks to change the music. Join again to put the "
        "new track in the ad."
    ),
    "create_person": "Use the owner's photo number for the cast member when they supply one.",
    "remake_person": (
        "Ask for the required refilm approval and wait. Clear agreement to the request in "
        "the owner's own words counts. A no, question, unclear answer, silence or agreement "
        "to something else does not. Give the request number and their whole reply when "
        "they agree. Give their attachment number for a replacement photo. Tell them if a "
        "safety filter stops the photo replacement."
    ),
    "set_place": "Use this to give a scene a place or to edit the place it has.",
    "correct_product_card": (
        "Save the owner's correction to the product name, brand, real size or physical "
        "behaviour before starting work that uses it."
    ),
    "correct_owner_part": (
        "Use the corrected part in every shot that shows it. Film already approved shots "
        "with its checked picture. Ask only when the part's appearance must be settled "
        "before a shot can proceed."
    ),
    "see": (
        "Use the pictured evidence with the owner's words, saved scene and check findings. "
        "Ask to see it again if an older answer's pictures are no longer in view."
    ),
    "cant_use_owner_files": "Name the unusable file and say plainly why it cannot be used.",
    "file_scene_change": (
        "Use the owner's exact words for the affected scenes, including words that apply to "
        "several. A passage reply quotes your own words, so use the owner's comment as their "
        "request. Keep earlier corrections. A thanks, file or answer without a new desired "
        "result is not a separate change. If a clip is already being filmed, inspect it when it "
        "finishes. Draw or film for the filed change only if the clip still needs a remake."
    ),
    "drop_ad": (
        "Use this when the owner asks to stop, cancel, ignore, skip or not make one or more "
        "whole ads, quoting their words. Name only the ads they named. To take one scene out, "
        "use remove_scene. Never drop an ad on your own judgement: give up a hard scene with "
        "give_up_scene or tell the owner why it can't be made. After the drop, carry on with "
        "the ads left."
    ),
    "bring_back_ad": (
        "Use this when the owner asks for a dropped ad again, quoting their words, instead of "
        "starting a new ad. Then call again what the ad still needs."
    ),
    "film": "Clips play at real-time speed. A slower playback speed isn't available.",
    "set_references": (
        "Use existing library entries and name each once. An excluded entry cannot also be "
        "used. Wait until a clip finishes before changing its references."
    ),
}
