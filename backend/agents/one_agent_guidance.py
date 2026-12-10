"""The Producer's guidance for the tools it can call."""

from .first_reply import QUESTION_RULES
from .producer_words import WORDS_PAGE_RULES

# The card's boxes already ask for only what's missing, a pick and exact option names: the
# Producer keeps only the first reply's sale-deadline and live-price lines.
_PRICE_AND_DEADLINE_RULES = "".join(
    line + "\n"
    for line in QUESTION_RULES.splitlines()
    if line.startswith(("Use a sale deadline", "If the page shows several prices"))
)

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
        "before reading one for the ad."
    ),
    "show_plan_card": (
        "Use the planning tips to choose three ideas the page can support. Keep their product, "
        "offer and end card consistent. Recommend an idea and why. Use current offers and say "
        "if the product is out of stock.\n"
        + _PRICE_AND_DEADLINE_RULES
        + "Carry forward any still-open questions and picks from your first reply as written. "
        "Add new questions raised by the photos or full page. If there was no first reply, "
        "put every question you need on the card. Pass a decided option as option_named. "
        "Answer questions about the ideas and replace the card when the choices or direction "
        "change. Use take_owners_idea for a typed go or an idea the owner writes."
    ),
    "change_ideas": (
        "Rewrite only the ideas the owner named, from their words, with the same care as on "
        "the first card. Keep your pick unless a rewrite makes another idea the better one."
    ),
    "take_owners_idea": (
        "Record the answers the owner types, with your picks for "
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
        "After a length finding, adjust the timing and check again. Keep a scene with "
        "an exact owner line that needs a choice waiting and continue the other scenes. "
        "Follow the answer's split or shorten directions when the owner decides."
    ),
    "set_cut_windows": (
        "Use a window inside a saved clip to leave out a broken first or last second."
    ),
    "write_words_page": (
        WORDS_PAGE_RULES
        + "Use the page for the ad's on-screen words: the lines you planned and any the "
        "owner asks for. It never stands in for words printed on the product, which are "
        "drawn into the starting picture. "
        "Put each line in the clear area of each shot, off the product and faces; it may sit "
        "on the product only when it fills almost the whole frame, and when the product or "
        "camera moves, use a place the product never reaches while the line is on, or show "
        "the line when that place is clear. "
        "Keep the words for editing if the clips are still being made."
    ),
    "write_plan": (
        "Imagine each shot from the approved idea. Check the existing library for the shot "
        "before choosing new work. Fit the product option, colour, photos and music to the idea. "
        "Tell the owner "
        "the selected option and price, and the planned length. Name each cast member's gender, "
        "age and style in one line when telling the owner the plan. If the plan is "
        "refused, fix the problem and submit it again in the same turn.\n\n"
        "When several ideas were approved on the card or in chat, give each ad a different "
        "opening shot. Reuse saved pictures or scenes when they serve the idea.\n\n"
        "For a shorter or longer ad, give the new target and whole plan. When the owner asked "
        "for it, tell them the new plan in a few lines and carry on: make only what is still "
        "needed, then join."
    ),
    "edit_scene": AFTER_EDIT,
    "add_scene": AFTER_EDIT,
    "remove_scene": AFTER_EDIT,
    "reorder_scenes": AFTER_EDIT,
    "use_version": (
        "Let any film in progress on the scene finish before putting an earlier version "
        "back. When the owner asked for that version, restore it even if it needs filming "
        "again with the current voice or presenter, and say in one line what is filmed "
        "again. If you can't tell which version they mean, ask one short question. If the "
        "owner used the scene card, the app makes the swap and join."
    ),
    "keep_try": ("Wait for a film already in progress on that scene."),
    "create_music": (
        "Use the new mood if the owner asks to change the music. Join again to put the "
        "new track in the ad."
    ),
    "create_person": "Use the owner's photo number for the cast member when they supply one.",
    "remake_person": (
        "When the owner asked for this change and you are sure what they want, make it: "
        "the call changes the person and marks the scenes to film again. Say in one line "
        "what is filmed again. If you can't tell which person or ad they mean, ask one "
        "short question first. Give their attachment number for a replacement photo. Tell "
        "them if a safety filter stops the photo replacement."
    ),
    "set_place": "Use this to give a scene a place or to edit the place it has.",
    "correct_product_card": (
        "Save the owner's correction to the product name, brand, real size or physical "
        "behaviour before starting work that uses it."
    ),
    "correct_owner_part": (
        "Film already approved shots "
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
        "result is not a separate change."
    ),
    "drop_ad": ("Name only the ads they named. After the drop, carry on with the ads left."),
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
