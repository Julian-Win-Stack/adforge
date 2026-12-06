# Spec: everything the prototype branch has that main does not

This file and the prototype branch always match. Every change to the branch edits this file in the same commit. The real build into main is done later, from this file and the branch.

Prototype branch `claude/project-thread-wcrv0z`. Entries 1 to 33 describe commit `e69e022` compared with `origin/main` at `11070f32` (Dec 6 2026). Entry 34 is commit `e3a3d24`. Entries 43 to 51 (round 3 changes, each on trial) are one commit after `c5df783`.

## Problem Statement

The Producer (the one chat agent that turns a shop's product page into short video ads) was told too many rules and refused too many calls. In two real runs of the same two Etsy chats (a bird necklace and a pearl necklace, three ads each) it was refused 18 times in 185 calls and 16 times in 170. Most refusals were about story, taste or harmless slips, not about a false or broken ad. Rules were said two to five times in different places, some pairs of rules pulled against each other, and some facts reached the Producer only after the choice they should have guided (people tips after the Ideas card, sound tips after the music was planned, its own private thinking thrown away after every call).

For the shop owner this showed up as ads built on a reason to buy the page never gives, a gift hand-off cut down to its spoken words, shots stretched to hit a length nobody asked for, and paid refilms forced by a refusal. Julian (the owner of AdForge) graded the Dec 5 2026 ads "not worse, but still a lot worse than Creatify ads, starting from the idea".

Julian's rule from Dec 5 2026 (2:14 PM PT, written into `AGENTS.md` by this work): no absolute rule and no refusal in code unless it is necessary. Truth may refuse, model facts are told with their reason at the step where they matter, story and taste get no rule.

All of the changes below were made in a throwaway prototype with no new tests. They now need to be built properly into main.

## Solution

Rebuild every change listed under Implementation Decisions into main, test-first, one behaviour at a time. In plain words, after the rebuild:

- The Producer reads each rule once, where it acts on it.
- The rule pairs that clashed are settled the way Julian picked.
- About 140 refusals are gone: a harmless slip in a free step is fixed by code and the tool answer says what code changed; a story or taste choice becomes advice in the box description. Refusals that stop a false or broken ad stay, and the Producer is told each one in the box where it writes, before it writes.
- Facts arrive before the choice they guide: the Ideas card shows the whole ad, the spoken-line box says how many words fit, people and talking tips come with the page read, sound tips come with the owner's go, and the model's private thinking is carried from call to call.

The shop owner sees an Ideas card that tells the whole ad in short lines, fewer stalls while the Producer retries refused calls, and ads whose ideas stand on what the page says.

## User Stories

1. As a shop owner, I want each idea on the Ideas card told as the whole ad in one short sentence with its feeling and numbered shots, so that I can pick an idea without imagining it from its first seconds.
2. As a shop owner, I want the three ideas to stand on what my page really says, so that no ad sells my product with a reason I never gave.
3. As a shop owner, I want a spoken gift hand-off to keep the giving, so that the moment the idea is built on is in the ad.
4. As a shop owner who gave no length, I want each shot to end when its action lands, so that shots are not stretched to hit a length nobody asked for.
5. As a shop owner who named a length, I want the ad to finish at that length, so that my own words are kept.
6. As a shop owner, I want the Producer to keep a clip whose clean part is a little short when the edit can make up the time, so that I don't pay for a refilm the ad doesn't need.
7. As a shop owner, I want my answer on the Ideas card (for example Sterling Silver) to hold through the plan, so that the ad shows the option I chose.
8. As a shop owner, I want the Producer to carry on after a harmless slip and tell me only what matters, so that my ad is not held up by retries.
9. As a shop owner, I want a gift in the story wrapped the way a giver would wrap it, and my own box shown only from my photo of it, so that the ad never shows packaging my shop doesn't use.
10. As a shop owner, I want the Producer to still refuse what would make my ad false or unplayable, so that the ad stays true and plays.
11. As the agent's maintainer, I want each rule told once, at the step where the Producer acts on it, so that the prompt is shorter and has no copies that drift apart.
12. As the agent's maintainer, I want every refusal to pass the "truth, model fact, or story" test in `AGENTS.md`, so that a refusal never blocks a taste choice.
13. As the agent's maintainer, I want every fix code makes to a call written in that call's answer, so that the Producer and the run logs know what changed.
14. As the agent's maintainer, I want the people and talking-scene tips in front of the Producer before it writes the Ideas card, and the sound tips before it plans the music, so that tips guide the choice instead of arriving after it.
15. As the agent's maintainer, I want the model's reasoning items given back between its tool calls, so that each call does not start its thinking from zero.
16. As the agent's maintainer, I want a reasoning item the service refuses to be dropped for that call and logged, so that a chat never stops on it.
17. As the agent's maintainer, I want this file updated in the same commit as every prototype change, so that the rebuild never misses a change.
18. As a shop owner, I want every idea to show what makes my product special, so that the ad sells my product and not just any product.
19. As a shop owner in a gift season, I want a gift ad offered as one of the three ideas and recommended only when it shows my product best, so that my shop does not get the same ad as every other shop.

## Implementation Decisions

Words used here, once each:
- **Box**: one field of a tool call's form, with its description. The Producer reads every box description on every model call.
- **Tool text**: a tool's description plus its guidance lines (`one_agent_guidance.TOOLS`), sent on every call.
- **Playbook** (also called a tip page): one of the 11 advice files the Producer is handed once per chat at a step (`agents.producer_tips`). Its first lines are **reminders**, also shown in the note at some steps.
- **The note** (also "the ad as it stands", the snapshot): the state block the Producer reads last before every step (`agents.snapshot`, `agents.one_agent_note`).
- **Refusal**: code rejects the call and the Producer must call again.
- **Code fixes it and says so**: code changes the call to a usable one, runs it, and the tool answer names the change ("Code changed: ...").
- **Tell first**: one plain line in the box or tool text where the Producer writes, stating a refusal that stays.
- Row ids such as `#81`, `F33`, `C2` are the rows of the clean-up's refusal lists (`refusals-planning.md`, `refusals-filming-edit.md` in the rules clean-up notes, outside the repo). The branch diff of the named module is the full list inside the repo.

Evidence from ads, used in every **Shown by ads** line:
- **Run A**: six ads on `e69e022` (bird and pearl necklaces, Dec 5 2026; first message the product link plus "Make me 3 ads: one emotional ad with people, one with only product shots, and one you think works best.", card answered with all three). 6 refusals in 147 Producer steps, against 16 in 170 and 18 in 185 on earlier runs; 4 of the 6 were the music service or an empty fal account. The people and talking-scene playbooks arrived with the page read, before the first Ideas card, and the sound playbook with the card's answer, before the first plan, in both chats. The model returned thinking to carry on in only 8 of 145 calls; Azure refused none. No ad had a spoken line. Whether the photo-option, ad-library and on-screen facts show in the Producer's note was not checked. Julian has not graded these ads in any source read for this spec.
- **Run B**: 30 real products run to a plan on `e69e022`. 30 of 30 reached a plan, 2 refusals in 132 steps, both about product options on the Ideas card; all 30 recommended the Christmas gift idea.

### Duplicate tips removed

#### 1. Duplicate lines in the playbooks removed
- **What**: About 200 repeated copies of a rule were cut from the 11 playbooks, keeping one copy where the Producer acts on it (about 3,850 words fewer). Examples: about 29 model facts that `people` repeated word for word from `product-shot` (sides no photo shows, the contents rule, label checks) now live only in `product-shot`; the music brief lives only in the music box, so the ad-types "music request" paragraph is reduced to "No music means no music."; "keep at least two clean seconds" lives only in the keep-clip box; the words-page numbers (safe area, end-card seconds) live only in the words-page tool text. Kept copies of proven B-roll rules keep their wording.
- **Why**: Step 2 of Julian's 5-step clean-up plan (Dec 5 2026, 4:38 to 4:47 PM PT); duplicates needed no question. Copies drift apart and two of them had already turned into clashes.
- **Where**: the playbooks (ad-types, checking, choosing-the-person, edit, people, planning, product-shot, setting-the-scene, sound, starting-guide, talking-scene). Full list: `duplicates.md` in the clean-up notes, or the branch diff of `docs/playbooks`.
- **Shown by ads**: not tested (no measure of the effect of removed copies).
- **Done when**: a test that collects every playbook line, box description and tool text finds no rule from the duplicates list in two places, and the proven B-roll rules keep their exact wording.

#### 2. Playbook reminders: one to five, header says code-checked lines are marked
- **What**: A playbook may now open with one to five reminders under "## Reminders" (was exactly five under "## Five reminders"), so removing a duplicate reminder no longer forces a made-up one. Every playbook's first line now reads "This playbook gives advice. A line that code checks says so." instead of "Code enforces none of it. The shop owner's ask wins."
- **Why**: The exactly-five check blocked duplicate removal (`duplicates.md`, "Limits on the clean-up"); "The shop owner's ask wins" was one of 14 copies (duplicate group 11), and "code enforces none of it" stopped being true once truth rules were marked.
- **Where**: the playbook reader (`agents.playbooks.reminders`) and every playbook header.
- **Shown by ads**: not tested.
- **Done when**: a playbook with one to five reminders loads, one with zero or six fails to load with a clear error, and the reminders shown in the note match the file.

#### 3. Duplicate lines in the system instructions, tool texts and boxes removed
- **What**: Lines the boxes already say were cut from the every-call text. Examples: the system instructions lose "With several ads, give the ad number in every call about an ad..." and the owner-facts rule's last sentence (the fact check keeps it); `show_plan_card` guidance keeps only the sale-deadline and live-price lines of the first-reply question rules; `write_plan` guidance loses "Put spoken lines in the plan...", the same_as line and "If something still cannot be made..."; `drop_ad` guidance is cut to two lines; `keep_try`, `correct_owner_part`, `set_cut_windows`, `write_words_page`, `compare_product_pages`, `run_planning_checks`, `break_down_reference_ad`, `set_references` and `add_to_library` texts lose repeated sentences; the on-hold line in the note and the loop says the work is on hold once; "Not for on-screen use: ... Use it only as a reference" loses its repeated tail; the option rule is told once, in the question's `product_options` box, and the note's photo-option line ends at "No photo shows X."; the Ideas card's "leave out clothes, colours, light and camera words" is said once, in the shot box.
- **Why**: Same as entry 1 (duplicate groups 2, 10, 15, 20, 23, 26 to 28 and the copies the #1230 PRs added).
- **Where**: the Producer's instructions (`agents.producer`), tool guidance (`agents.one_agent_guidance`), the Ideas card (`agents.plan_card`), the note (`agents.snapshot`, `agents.loop` on-hold line), on-screen wording (`jobs.on_screen_check`, `jobs.ad_words`), photo options (`jobs.product_options`), the words-page rules (`agents.producer_words`), and the tools named above.
- **Shown by ads**: not tested.
- **Done when**: the instructions and tool specs the model receives contain each listed rule once; existing chat tests that check a rule is told still pass against its one kept copy.

#### 4. The gift season note drops its own copy of "the shop owner's ask wins"
- **What**: The gift season note (the line that asks for a gift-moment idea from Nov 1 to Dec 24) no longer ends with "The shop owner's ask wins."
- **Why**: Duplicate group 11 (the owner-words rule is in the system instructions every call).
- **Where**: the gift season note (`agents.gift_season`).
- **Shown by ads**: not tested.
- **Done when**: the gift season note does not contain the sentence, and a chat in season still offers a gift idea unless the owner asked for other ideas.

### Story and taste rules told as facts

#### 5. The "told or refused" test written into the repo rules
- **What**: `AGENTS.md` gains the section "What the Producer is told or refused" (truth may refuse after the Producer was told; model facts are told with their reason at the step; story and taste get no rule, advice only; a required box may refuse a blank but never judge its words; a harmless slip in a free step is fixed by code and said). `CODING_STANDARDS.md` points prompt reviewers to it. The proven B-roll rules doc records that absolute tips were reworded as facts on Dec 5 2026.
- **Why**: Julian, Dec 5 2026 (his rule since 2:14 PM PT; ticket #1244 of spec #1243, PR 1251).
- **Where**: repo rules (`AGENTS.md`, `CODING_STANDARDS.md`, the proven B-roll rules doc).
- **Shown by ads**: not tested (documentation).
- **Done when**: the three documents carry the text; no test needed.

#### 6. Playbooks state model facts with their reason, and story rules become advice
- **What**: Absolute story and taste lines in the playbooks became advice with a reason or were removed; model facts are told as "the model does Y, so Z helps". Examples: "Give each idea a different reason to buy" and "Open each ad with a different shot" are gone from ad-types; the ad-types example table (nine shot recipes) is gone and its five truth lines moved to a new "What makes an ad false" list; length is "advice, not a limit: usually between 15 and 30 seconds", with why; talking-scene lines are "These have worked; none is a rule"; showing the product to the lens is kept for the first or last scene "because ads where most talking scenes only held the product were graded bad"; edit and planning say a hook line about the people or moment "may be your own" and only product facts must come from the page or owner; the contents rule starts "The video model makes up how contents behave while they change, so".
- **Why**: Julian's rule (Dec 5 2026, ticket #1244, PR 1251). The Dec 5 cut run showed story recipes taking over the idea (taste findings behind spec #1243).
- **Where**: the playbooks, mainly ad-types, planning, edit, talking-scene, product-shot, starting-guide.
- **Shown by ads**: not tested on its own (Run A had all changes together).
- **Done when**: the frozen-rules tests that pin playbook wording match the new wording, and no playbook line outside the truth list says "never", "always" or "must" about story, shots, counts, order or length.

#### 7. The "side no photo shows" rule told as a model fact; the giver wraps the gift; the shop's packaging only from its photo
- **What**: The picture and filming boxes now say "The model invents any side or part of the product that no photo shows (a back, an inside, a clasp, an open state), so keep a photographed side to the camera. The product as photographed can be shown in a new situation, such as in a hand, on a table or lying in a parcel the giver wrapped." The gift season note, planning and product-shot playbooks say a gift in the story is wrapped by the giver (a plain parcel or gift box in seasonal wrap with no shop name, logo or printing, needing no photo), while the shop's own box, pouch, card or note is shown only from a photo of it.
- **Why**: Julian's OK on Dec 5 2026 to reword this proven rule as a fact (ticket #1244). The old "Never show a side or part no photo shows" read as banning a product in a hand or a gift box at all; generated shop packaging is a false claim.
- **Where**: the shared picture rules (`jobs.picture_rules.SIDE_RULE`), the gift season note (`agents.gift_season`), the planning and product-shot playbooks, the h3-limits and proven B-roll docs.
- **Shown by ads**: not tested (whether packaging appeared was not checked; only Julian judges the videos).
- **Done when**: the draw and film tool texts carry the new sentence; a gift-season chat's note says the giver wraps the gift; the frozen-rules and gift season tests pin the new wording.

### Clashing rules settled

Julian's picks, Dec 5 2026, 5:24 PM PT: "I go with all of the things that you recommended" (`clashes.md`).

#### 8. Ideas may share one true reason to buy; a card with other than three ideas is shown
- **What**: The `ideas` box and its guidance now say "Three ideas. They may share one true reason to buy, told with different people or moments; never invent a reason." The guidance "Give each a reason to buy, opening, fit and length" is gone. Code no longer refuses a card with fewer or more than three ideas (only a card with no ideas is refused).
- **Why**: Clash 1. Both Dec 5 runs made up a "fresh start" reason for a bird idea (replay call 7, cut run call 4) because every idea needed a different reason; a whole paid ad stood on a reason the page doesn't give.
- **Where**: the Ideas card form (`agents.plan_card`, `ShowPlanCard`, `OneAgentShowPlanCard`), the ad-types playbook.
- **Shown by ads**: partly. Run B: 30 of 30 reached a plan with no refusal about the number of ideas. Whether ideas stayed on page facts was not checked.
- **Done when**: a chat test whose Producer sends two ideas gets the card shown; the box text has no "different reason".

#### 9. write_plan no longer checks the product option a second way
- **What**: Saving a plan no longer refuses "No usable shop photo shows X" when the option the owner chose on the Ideas card has no page or owner photo. The Ideas card's check (which counts any library picture labelled with the option, video stills included) is the one truth net. Saving still says "The library has no usable shop photo of this product" when the library has no shop photo at all.
- **Why**: Clash 2. In the Dec 5 cut run the card accepted Sterling Silver, then write_plan refused it three times, the Producer put a chain length in the option box, and seven draws in a row were refused (10 refusals, 8 extra calls).
- **Where**: plan checks (`jobs.plan_checks.check_plan`), write_plan (`agents.plan_tools`).
- **Shown by ads**: partly. Run B: the only 2 refusals in 132 steps were product options on the Ideas card (the kept net), none at write_plan.
- **Done when**: a chat whose card answer picks an option shown only by a page-video still saves its plan with that option. The how-it-works doc still describes the removed refusal and must be corrected in the rebuild.

#### 10. The opening cut to the first word removed
- **What**: The join no longer cuts the first clip's start to 0.05 seconds before its first spoken word (the shot keeps its planned action before the line). The cut 0.5 seconds after a clip's last word stays.
- **Why**: Clash 3. The gift hand-off in the replay's bird Ad 1 went from 4.6 to 2.7 seconds and lost the giving; bird Ad 2 went from 4.6 to 2.5 seconds.
- **Where**: the join (`jobs.assembly`, `jobs.work.ad_timeline`), the h3-limits doc.
- **Shown by ads**: not tested (no ad in Run A had a spoken line).
- **Done when**: joining an ad whose first clip has its first word at 2.2 seconds plays that clip from second 0, and the join answer has no "cut starts just before its first word" line.

#### 11. The planned length is pushed only when the owner named it; the end card is clamped
- **What**: "Finish at the planned length", "If the edit is short, let shots play longer" and "Keep the finished ad within half a second of the target" now apply only when the owner named the length. A plan or edit outside 15 to 30 seconds without an owner length is saved, with the length line as advice in the answer. An end card length outside its range is set to the nearest allowed length and the answer says so.
- **Why**: Clash 4. In both Dec 5 runs every target was the Producer's own, and it stretched shots "toward the 16-second target"; one call was refused.
- **Where**: the edit and planning playbooks, the words-page rules and tool (`agents.producer_words`), write_plan (`agents.plan_tools`), plan edits (`jobs.plan_edits`).
- **Shown by ads**: not tested.
- **Done when**: an ad without an owner length whose plan adds up to 32 seconds is saved with an advice line; `write_words_page` with a 6-second end card on a short ad stores 2.5 seconds and says so.

#### 12. The wearer pick is added by code
- **What**: When a scene's drawing leaves out a cast member who wears the product, code adds them with the take "Use their saved whole-person picture." and the answer says so, instead of refusing.
- **Why**: Clash 5 (row F33). "Wears the product" is set once per ad, so the refusal fired for scenes where she does not wear it yet (the gift-box lid scene); 9 refusals across the Dec 5 runs.
- **Where**: draw_scene_picture (`agents.one_agent_scenes.DrawScenePicture`).
- **Shown by ads**: partly. Run A refusals fell to 6 in 147, none of them this one; which removed refusals would have fired was not counted.
- **Done when**: a draw for a scene listing a wearing cast member without a cast pick starts, and its answer names the added pick.

### Refusals removed and told first

About 140 refusals were removed (63 at the Ideas and planning stage, 78 at pictures, filming, words, edit and changes). Julian's go: Dec 5 2026, 5:24 PM PT ("go"), on the rule "every code refusal goes except those that stop a false or broken ad". Refusals that stop a false or broken ad stay. Each entry below groups one kind.

#### 13. The Ideas card fixes its own slips
- **What**: About 12 card refusals became code fixes with a "Code changed: ..." line in the answer. Examples: a pick out of range picks idea 1 or choice 1; a blank opening, buy or pick_why line is left off the card; a blank idea title shows as "Idea N"; a question with one choice becomes a decided answer; blank choices are dropped; a card that sets the product option twice keeps the first option question; a shot with no words is dropped; a shot shorter than its spoken words need is raised to words / 2.8 + 0.6 seconds; negative word counts read as 0. Missing `who_is_on_screen`, `feeling` or `length_reason`, fewer than two shots, short or long shots and a length outside 15 to 30 seconds are advice in the boxes. A card with no ideas, or no shot at all in an idea, is still refused.
- **Why**: Rows #2 to #9, #13 to #18, #20, #25. Row #10 (option set twice) fired twice in the Dec 5 runs.
- **Where**: the Ideas card tool (`agents.plan_card.ShowPlanCard._tidied`, `OneAgentShowPlanCard._tidied_idea`). Full list: branch diff of `agents.plan_card`.
- **Shown by ads**: partly. Run B: 30 of 30 cards led to a plan; the 2 card refusals left were product options (kept).
- **Done when**: a chat test sends a card with a blank title, a pick of 5 and a one-choice question; the card is shown with "Idea 1", pick 1 and no question, and the answer lists each change.

#### 14. The owner's typed idea and card answer are taken without refusals
- **What**: `take_owners_idea` no longer refuses when the named ad already has work (code starts a fresh ad and says which number), when several fresh drafts exist (it uses the lowest) or when `idea_numbers` repeat (repeats are dropped; an empty list means the card's pick). The owner's own typed idea is kept whole, with no 2000-character limit.
- **Why**: Rows #29, #30, #37, #39.
- **Where**: the Ideas card answer tool (`agents.plan_card.TakeOwnersIdea`, `_typed_draft`).
- **Shown by ads**: not tested.
- **Done when**: a chat test where the owner types "make ideas 1, 1 and 3" starts two ads; one where the named ad has work starts a fresh ad and says its number.

#### 15. write_plan, edit_scene and add_scene fix slips and keep taste as advice
- **What**: About 25 plan refusals became fixes or advice. Fixes: a new scene with no purpose takes its `shows` words; a blank idea is taken from the chosen card idea; a numeric cast age such as "28" becomes "late twenties"; a worn photo marks the person as wearing the product; a first plan with no key moment makes the last filmed scene the key moment; a key-moment face that isn't a cast member, or on a text-only scene, is left out; a same_as scene that can't be kept is saved as new; `add_scene` at a position outside the plan goes first or last. Advice: product_motion on a filmed scene, distance, product setting, plain-photo reason, two product shots with the same photo and distance, the length outside 15 to 30 seconds, the key-moment face for a person idea. Number boxes accept number-like values. A same_as scene with nothing readable to keep still needs its seconds.
- **Why**: Rows #45 to #47, #50, #66, #67, #71 to #75, #78, #82 to #87, #94, #96. Rows #81, #46, #86, #71, #73 fired in the Dec 5 runs (#81 three times).
- **Where**: write_plan (`agents.plan_tools`), the scene form (`jobs.plan_form`), plan checks and edits (`jobs.plan_checks`, `jobs.plan_edits`), edit and add scene (`agents.producer_scenes`).
- **Shown by ads**: partly. Run B: 30 of 30 reached a plan with no plan-stage refusal.
- **Done when**: a chat test saves a person-idea plan with no key moment, no key-moment face, no purpose and age "28"; the plan is saved and the answer lists each fix; a plan with a scene longer than the video model allows is still refused.

#### 16. The owner-quote boxes for text-only scenes, hidden faces and product shots leave the plan form
- **What**: The boxes `owner_text_only_quote`, `owner_no_face_quote` and the plan form's `owner_shot_quote` are gone, with the refusals they unlocked: a text-only scene no longer needs the owner's quoted ask (the `text_only` box keeps the advice), and a person idea no longer needs a face at the key moment. `film` keeps its own `owner_shot_quote` box for the still-shot check. Kept scenes keep the permissions they already had.
- **Why**: Rows #51 to #53, #70, #79 to #84, #89, #91; the three boxes had no job once those refusals went (`refusals-planning.md`, "Boxes left with no job"). Julian picked the text-only removal on Dec 3 2026 and approved it again on Dec 5 2026. Rows #80, #81 and #84 fired 5 times in the Dec 5 runs.
- **Where**: the scene form (`jobs.plan_form`), write_plan and its face rule (`agents.plan_tools`), edit and add scene (`agents.producer_scenes`), the old text-only check (`agents.producer_common`). The hidden-face module (`agents.owner_face_requests`) is left unused on the branch.
- **Shown by ads**: not tested.
- **Done when**: a chat test adds a text-only scene with no owner quote and it is saved; the write_plan schema has none of the three boxes; the unused module is deleted in the rebuild.

#### 17. Remaking a cast member fits the call instead of refusing
- **What**: `remake_person` (named cast and older presenter ads) no longer refuses boxes its remake kind doesn't use: they are left out and the answer says so. A new gender widens the remake to "both" (the owner's refilm consent still applies). A worn photo marks the person as wearing the product. A voice remake that changes nothing answers "nothing changed". A voice remake with no spoken scene saves the voice words and says no scene needs refilming. An age not in decade form is kept as written.
- **Why**: Rows #114 to #118, #120, #128 to #133.
- **Where**: the cast tools (`agents.producer_person.RemakePerson`, `RemakeCastPerson`).
- **Shown by ads**: not tested.
- **Done when**: a chat test sends a voice remake with a looks box; it runs and the answer says looks were left out; a gender change with remake "look" asks for the refilm consent as "both".

#### 18. Pictures: draw, shop photo and close frame fix their own slips
- **What**: `draw_scene_picture` clears `whole_shop_model` on a photo that can't carry it, uses the take "Match this picture." for a pick with none, and (in the background step) leaves out the packaging photo code adds when there is no room, instead of refusing. `use_shop_photo` fits a photo under 600 real pixels across ("it may look soft"), a plain product-alone photo for a shot planned with a setting, and a photo that failed the on-screen check, saying so each time. Crop centres and closeness outside their range are clamped and said.
- **Why**: Rows F1, F2, F27, F31, F40, F41, F42, F55, F56. F41 and F42 were close calls Julian approved on Dec 5 2026 (the on-screen check judges looks, not truth).
- **Where**: draw_scene_picture (`agents.one_agent_scenes`), the background draw (`agents.scene_agent.draw_starting_picture`), use_shop_photo (`agents.one_agent_pictures`, `agents.scene_agent.silent.PhotoFit`), show_close_frame (`agents.scene_agent.close_frame`).
- **Shown by ads**: partly. Run A refusals fell to 6 in 147; which removed refusals would have fired was not counted.
- **Done when**: a chat test fits a 400-pixel shop photo and the answer gives the pixels and "Code fitted it anyway"; a draw with a blank take starts and says the default take.

#### 19. Filming fixes its own slips
- **What**: `film` no longer refuses: a blank product_movement on a product-only shot (code fills "Soft light drifts slowly across the background." and saves it on the call); clip seconds missing, outside 5 to 15 or too short for the line (code sets them and says so); a scene holding a shop page-video moment (filmed without it); an end picture with no reason; a repeated example picture; nine examples with no room for the owner part's picture (the last example is left out). A line too long for any clip is still refused.
- **Why**: Rows F8, F64, F68 to F74, F82, F86.
- **Where**: the film tool (`agents.one_agent_filming.FilmScene`), page-video moments (`agents.scene_agent.reference.holds_page_video`).
- **Shown by ads**: partly. Run A refusals fell to 6 in 147; which removed refusals would have fired was not counted.
- **Done when**: a chat test films with no seconds and no planned seconds and the answer says "Code set the clip to N seconds"; a product-only film with blank movement starts with the default line saved on the call.

#### 20. A clip with a short clean stretch can be kept
- **What**: `keep_clip` keeps a clean stretch more than half a second shorter than planned while tries are left. The answer says how long the scene will play and how to make up the time: a neighbouring scene with spare clean footage plays longer, or a new try while tries remain. For a scene whose line is in the clip's sound it says the words after the stretch are cut and only a new try keeps them. Keeping the earlier take of an owner-asked remake offers no new try.
- **Why**: Ticket #1247 (PR 1252, row F96). The eval `keep-a-short-clean-stretch`: main refused that keep in 3 of 3 chats and the Producer filmed again (a paid refilm); with the change all 3 keeps were accepted with no new film (evals README, Dec 6 2026).
- **Where**: keep_clip (`agents.one_agent_filming.KeepSceneClip`, `shortfall_note`), the keep-clip box (`agents.scene_agent.keep_clip`), the one-agent eval cases (`evals.one_agent.cases`), how-it-works.
- **Shown by ads**: not tested (not counted in Run A).
- **Done when**: a chat test keeps a 3.8-second clean stretch of a 5-second planned scene with tries left; the keep is accepted and the answer names 3.8 of 5 seconds and the set_cut_windows way out.

#### 21. keep_clip and give_up: the other refusals removed
- **What**: `give_up` with tries left is no longer refused for not trying a different shot first; its box now advises a different shot first ("an ad with a scene missing is the costly outcome"). `keep_clip` accepts clean seconds outside the clip (clamped), a clean stretch under 2 seconds (the answer says how long the scene plays), clean seconds with no flaw named, and key-moment seconds for a scene that isn't the key moment (ignored, said). A key-moment mark outside the clip or clean seconds, or under 0.5 seconds, is moved and widened by code and said.
- **Why**: Rows F95 (Julian's Dec 3 pick, removed on his Dec 5 go), F101, F103 to F105, F107 to F109.
- **Where**: keep_clip and give_up (`agents.one_agent_filming`), the keep-clip mixin (`agents.scene_agent.keep_clip`), key-moment marks (`jobs.key_moment.fixed_mark`).
- **Shown by ads**: not tested.
- **Done when**: a chat test gives up a scene on try 2 with tries left and it is accepted; a keep with a mark of 0.2 seconds is accepted and the answer names the widened mark. The how-it-works doc still says giving up requires a different shot and must be corrected.

#### 22. Cut windows and the music mix are fitted by code
- **What**: `set_cut_windows` no longer refuses a scene named twice (its last window plays), a window for a scene with no clip (skipped), key-moment seconds for another scene (ignored), a missing start or length (filled from the clean stretch), a window outside the clip or its clean seconds (fitted) or under 2 seconds (1.5 for the opening; widened inside the clean stretch when there is room). Each change is a line in the answer. A music level outside 0 to 1 is clamped; a music moment outside the ad or reversed is put in order and clamped, said in the join answer. The key moment kept in the cut stays a refusal, now told in the set_cut_windows and assemble_ad boxes.
- **Why**: Rows D2, D4, D5, D12, D14 to D16, E9, A12c, A12d. D14 fired once in the replay (5.21 seconds of a 5.207-second clip).
- **Where**: set_cut_windows (`agents.producer_cuts`), the music mix (`jobs.music_mix`), the join (`agents.producer_versions`).
- **Shown by ads**: not tested.
- **Done when**: a chat test sets a window ending past the clip's length; it is saved fitted to the clip and the answer names the fitted seconds.

#### 23. The join goes ahead with fewer than half the planned scenes filmed
- **What**: `assemble_ad` joins when fewer than half the planned video scenes are filmed. The answer says "X of Y planned scenes are filmed. Tell the owner which idea could not be filmed and why, and offer the closest idea that can be filmed." and the developer notice stays. A join with any planned scene not made is still refused.
- **Why**: Row E2 (Julian's Dec 3 pick, removed on his Dec 5 go): a missing scene leaves a true, playable ad.
- **Where**: the join (`agents.producer_versions._filmed_scene_floor_note`).
- **Shown by ads**: not tested.
- **Done when**: a chat test joins an ad with 1 of 3 planned scenes filmed (the others removed); the join succeeds and the answer carries the line.

#### 24. The words page draws past fixable slips
- **What**: `write_words_page` draws a page that shows a library picture that failed the on-screen check ("Drawn, though these pictures failed the on-screen check: ..."); the `owner_picture_quote` box is gone. It removes scripts, event handlers, unsupported elements, link and base tags, and the page's own @font-face or @counter-style rules; draws an unshipped font with the fallback font; puts element times in order inside the ad; shows an animated picture's first frame; and says each change. Words in CSS content must still be plain strings or attr(), now told in the rules.
- **Why**: Rows C2 (close call Julian approved Dec 5 2026; fired 3 times in the Dec 5 runs), C3a to C3n.
- **Where**: the words-page tool (`agents.producer_words`), the on-screen gate (`agents.on_screen_gate`), the words-page renderer (`jobs.words_page`).
- **Shown by ads**: not tested.
- **Done when**: a chat test writes a page with a script tag, an unshipped font and a failed picture; it is stored and the answer lists all three changes.

#### 25. Calls that change nothing answer "nothing changed"
- **What**: These calls now answer instead of refusing: `drop_ad` on an ad already dropped, `bring_back_ad` on an ad not dropped, `resume` when not on hold, `add_to_library` or `cant_use_owner_files` with nothing named (a file named twice counts once), `shorten_owner_line` on a line that already fits, `edit_scene` with neither scene_plan nor overlay, `run_planning_checks` with words_page on an ad with no words page (it checks the script and says so), `see` and `see_page` with boxes that don't apply or a library start under 1 (ignored, start at 1), `set_references` with exclude on a said-to-camera scene (ignored), a picture named twice (kept once), a picture both sent and excluded (the exclusion wins), or a shop page-video moment (dropped), `create_music` with an empty mood (the plan's brief is used), and number boxes sent as number-like values.
- **Why**: Rows L4, L6, L7, F139, F140, F144, F145, F121, #87, F119, I1, I3, I6, I7, I13, #154, F127, F129, F130, F73, A12a, A12b, #50.
- **Where**: dropped ads (`agents.dropped_ads`), resume (`agents.resume_tool`), owner files (`agents.producer_pictures`), scene tools (`agents.producer_scenes`), see (`agents.see`), the page view (`agents.producer_page`), music (`agents.producer_versions`), the shared ad box (`agents.producer_common`).
- **Shown by ads**: not tested.
- **Done when**: one chat test per tool calls it in the no-op case and gets a plain answer, not a refusal, with nothing changed in the database.

#### 26. A call without a `why` runs
- **What**: A call that leaves out its `why` box runs; its answer ends "This call had no `why`: give one sentence saying why you make each call next time." The developer warning stays. It used to be refused once per tool.
- **Why**: Row A3.
- **Where**: the agent loop (`agents.loop.settle`).
- **Shown by ads**: not tested.
- **Done when**: a chat test whose Producer calls read_page without a why gets the page read and the line in the answer.

#### 27. A repeated asked change is filed at once
- **What**: Filing an earlier asked change again from a new owner message files it at once; the answer adds the try history once per scene and message, as advice ("A clearly different kind of action from every earlier try works best"). It used to be refused, forcing the Producer to send the same filing twice.
- **Why**: Row J8.
- **Where**: file_scene_change (`agents.one_agent_changes`), asked changes (`agents.asked_changes.repeat_history`).
- **Shown by ads**: not tested.
- **Done when**: a chat test files asked change #1 again after a new owner message; it is filed on the first call and the answer holds the try history.

#### 28. Refusals that stay are told first
- **What**: Kept refusals that the Producer was never told now have one line where it writes. Examples: the system instructions give the tool-call limit per owner message; the note says when an ad waits for the owner after a safety-filter stop; approval and confirmation boxes say a reply must name the ad when several are open and that a changed offer needs a new ask; the reference video box says at most 180 seconds; the draw box says the picture model takes at most 16 references and that how-to photos, owner-part pictures and excluded photos can't be used; film, reuse_clip, keep_clip and assemble_ad say a clip made before the line, voice, person or place changed can't be kept; write_plan says a replan waits until no scene is being made; edit_scene, remove_scene, remake and correct_owner_part say to wait while a scene is being made; set_place says a person needs a portrait first; the product card box gives its length limits; the scene form says a filmed scene is at most 15 seconds and a scene with people and a line needs a speaker.
- **Why**: The "tell first" half of Julian's step 4 (Dec 5 2026): 22 planning and 35 filming-and-edit KEEP rows marked "not told". Tool answers about a choice already made worked 3 times in 16; facts must come before the choice.
- **Where**: the box and tool descriptions of the tools named, the Producer's instructions (`agents.producer`), the note (`agents.one_agent_note`).
- **Shown by ads**: not tested.
- **Done when**: for each kept refusal on the lists, a test finds its line in the box or tool text the model receives; the safety-filter line appears in the note only after a filter stop newer than the owner's last message.

### Facts shown before the choice

#### 29. The Ideas card shows the whole ad in short lines
- **What**: Each idea's `opens` box is now the whole ad in one sentence (about 15 words); each shot's `shows` is one short line (about 12 words, no clothes, colours, light or camera words). The owner's card shows the sentence, the feeling and the shots as a numbered list in playing order; who appears, spoken lines and shot timings stay private. A card saved before this keeps its first-seconds line with no feeling or shots (marked by a flag on the saved card). After the go, the chat confirms each idea with its sentence under the title, and the Producer reads the approved shots in order with the go. Nothing counts words; a new eval, `short-ideas-card-lines`, measures them.
- **Why**: Ticket #1235 (spec #1230, PR 1250; Julian's go Dec 5 2026, 2:15 PM PT, "fix it, test it. If it works, ship it"). The eval: main passed 1 of 3 chats (shot lines up to 19 words), the branch 3 of 3.
- **Where**: the Ideas card form and view (`agents.plan_card`), the card frontend (Ideas card row and its styles, the card API type), the one-agent eval cases. PR 1250 carries screenshots.
- **Shown by ads**: not tested (the cards of Run A and Run B were not looked at for this).
- **Done when**: a chat test answers a new card and the owner's view has the sentence, feeling and shots without timings; an old saved card shows unchanged; the frontend test finds the numbered shot list.

#### 30. The spoken-line box says how much speech fits
- **What**: The `line` box of the plan's scene form and the edit and add scene forms now says, built from the pace constants: speech is planned at 2.8 words a second; a filmed clip runs the line plus 0.6 seconds, at least 5 and at most 15 seconds, so a line takes under 14 seconds (about 39 words); saying the line must take no longer than the scene's planned seconds (about 14 words in a 5-second scene).
- **Why**: Timing fix 3, approved by Julian on a decision card Dec 5 2026, 6:10 PM PT. The "line does not fit" findings came after the plan and were acted on 1 time in 6.
- **Where**: the scene form (`jobs.plan_form`, from `jobs.pace`).
- **Shown by ads**: not tested (no ad in Run A had a spoken line).
- **Done when**: the write_plan, edit_scene and add_scene schemas the model receives carry the sentence, and changing a pace constant changes it.

### Tip pages arrive earlier

#### 31. People and talking-scene tips with the page read; sound tips with the card's answer
- **What**: The people and talking-scene playbooks are handed with the page read, before the Producer writes the Ideas card (they used to come after the card). The sound playbook is handed with the Ideas card's answer, so the Producer has it at the owner's go, before write_plan sets the music mood (it used to come when the first ad's scenes were settled). Each page is still handed once per chat, and the sound page is kept whole (not folded) while planning or scenes run. The edit playbook stays where it was.
- **Why**: Timing fix 2, approved Dec 5 2026, 6:10 PM PT. The timing study (`follow.md`) found people and talking tips arrived after the card and sound after create_music.
- **Where**: tip timing and fold protection (`agents.producer_tips`).
- **Shown by ads**: yes. In both chats of Run A, the people and talking-scene playbooks arrived with the page read before the first Ideas card, and the sound playbook with the card's answer before the first plan.
- **Done when**: a chat test reads a page and finds people and talking-scene in that tool answer; after the card's answer, sound is in the answer before the first write_plan; a fold during planning keeps the sound page.

### The agent's thinking is kept

#### 32. The Producer's reasoning is given back between its tool calls
- **What**: Each Producer model call is made with server storage off and the reasoning's encrypted content included. A turn that calls tools saves its reasoning items (type, id, summary, encrypted content) on its first tool call row. Later calls put them back right before that call, for every turn since the owner's last message; older ones are left out. If the service refuses the items, the call is made again without them and a `REASONING_DROPPED` warning is logged. Replaying a paid turn after a worker restart matches and records the conversation without them.
- **Why**: Timing fix 1, approved Dec 5 2026, 6:10 PM PT, with the extra model cost approved at 6:08 PM ("don't measure it. i approve"). The model thinks privately inside each call, and that thinking was thrown away after every call; OpenAI and Azure guidance is to pass reasoning items back with function outputs.
- **Where**: the gateway and its OpenAI adapter (`gateway.gateway`, `gateway.openai_adapter`, `gateway.types`), the agent loop (`agents.loop`), the tool call record (`agents.models.ToolCall`, a new JSON field and migration).
- **Shown by ads**: partly. In Run A the model returned thinking to carry on in only 8 of 145 calls; Azure refused none. Why the other calls carried none was not found.
- **Done when**: a gateway test with a faked provider sees saved reasoning items placed before their call in the next request, none from before the owner's last message, and a retry without them after a faked "encrypted content" refusal.

### Other

#### 33. On-screen pictures: told as a look, not a ban
- **What**: The note and library lines say "Failed the on-screen check" with its reason, without "references only" or "Use it only as a reference"; the words-page rules say a failing picture "looks poor on screen: show it only when nothing else fits". This goes with entries 18 and 24.
- **Why**: Rows C2 and F42 (Julian's Dec 5 2026 go on the close calls); duplicate group 28.
- **Where**: on-screen wording (`jobs.on_screen_check`, `jobs.ad_words`), the words-page rules (`agents.producer_words`).
- **Shown by ads**: not tested.
- **Done when**: the note for a library with one failing picture lists it with its reason and no "reference only" words.

#### 34. What's special first; the gift idea is an option
- **What**: Before it writes any idea, the Producer fills three required boxes on the Ideas card form, placed before the ideas: what is special about this item (`special`), who buys it and for whom (`buyers`), and what makes them buy it, in the page's own reasons (`buy_reasons`). Each idea has one more required box: the shot in which the viewer sees, reads or hears what is special (`special_shot`). Code refuses only a blank and never judges the content. The four boxes are saved with the card and are not shown to the shop owner. In a gift season the note still asks for a gift idea as one of the three when people give this kind of product as a present, but it no longer tells the Producer to make that idea its pick. The pick goes to the idea that shows what is special best: `pick_why` asks for that, and the ad types playbook says to lean to product shots only when what is special is how the item looks, and to a demonstration when it is what the item does, with a people idea kept as one of the three. After the owner's go, the Producer is told the item's special thing and the chosen idea's `special_shot` with the rest of the idea, so the plan keeps that shot (`plan_card._idea_detail`).
- **Why**: Run B. All 30 real products got the same recommended ad, a Christmas gift opened at a table, and every pick reason named the gift or Christmas. The gift season note (spec #1176, Dec 4 2026) told the Producer to make the gift idea its pick for anything people give as presents, and the ad types playbook pointed the recommendation at a moment between people, with a gift as its example. In 6 of the 30 the gift story pushed out what makes the product special: a locket with a hidden message stayed closed, a hat the page sells for weddings became a Christmas try-on at home, a ring built on a joke never showed the joke. Julian's decision, Dec 5 2026, 7:31 PM PT: "The agent reads the product page, think what is special about this item, how to sell it, what makes buyers buy it", and the gift idea "should stay as one of the options, not the only option". The lean by kind of product is his decision of Dec 5 2026, 6:19 PM PT.
- **Where**: the Ideas card form (`agents.plan_card`), the gift season note (`agents.gift_season`), the ad types playbook.
- **Shown by ads**: partly. One chat (bird necklace) reached its Ideas card on `e3a3d24` with every new box filled from the page and no refusal. It recommended a demonstration and kept a gift idea as one of the three. The 30 products were not run again.
- **Done when**: a chat test in a gift season shows a card whose saved form holds the three boxes and a `special_shot` on every idea; a card with one of them blank is refused with the box named; the in-season note asks for a gift idea and holds no line that tells the Producer to pick it; out of season the model input is unchanged; the go message the Producer reads names the special thing and the chosen idea's `special_shot`.

#### 35. No rule pins the on-screen words to the first shot
- **What**: The edit tips no longer tell the Producer to put a short hook on the first shot in the first 3 seconds: the reminder "Put a short hook on the first shot.", the line that pinned one hook to the first shot within 3 seconds (its sentence that a line about the people or the moment may be the Producer's own stays, alone), and the Hook row's timing in the entrance table ("the first word appearing 0.1 to 0.3 into the ad", "until the next text") are gone. The other word advice stays (3 to 8 words, 2.5 to 4 s to read, clear of faces). Nothing replaces it yet: Julian wants Creatify asked first how it decides which shot a line goes on.
- **Why**: All six ads on `e69e022` had exactly one line of on-screen words, on shot 1 from about 0.2 s to 3.5 s, and none later; in one ad the words promising two looks were gone 4.5 s before the second look appeared. The Producer obeyed the tip 6 of 6. Julian, Dec 5 2026, 7:51 PM PT: "This is so absolute. I think we should delete this."
- **Where**: the edit playbook (`docs/playbooks/edit.md`).
- **Shown by ads**: not tested.
- **Done when**: the edit playbook, its reminders and the words-page tool texts hold no line that puts the on-screen words on the first shot or in the first seconds of the ad.

#### 36. The Ideas card asks for the shop's own gift box
- **What**: Each idea on the Ideas card form has a required yes/no box, `shows_gift_box` (does this idea show a gift box or a wrapped gift?), and the card has `own_gift_box_photo`, the library number of a photo of the shop's own box or packaging, or null. When an idea shows a gift box and no photo of the shop's box is known, code attaches an ask inside that idea's row, under its shots: "This idea shows a gift box. Do you send it in your own box? Add a photo and the ad will show it. Without one, I'll show a plain wrapped gift.", with "Add a photo". It never blocks: "Make ads" works either way, and with no photo the gift is the plain giver-wrapped one as before. A photo added there goes into the ad's library as the owner's photo (the usual labelling call) and the piece shows its thumbnail, "Your gift box is added. This idea will show your box.", Change and Remove (Remove takes it off the card; the library keeps the picture). After the go, the Producer reads with a gift idea: "The shop's own gift box is library photo N: draw the gift box from that photo", from the added photo or from `own_gift_box_photo`. The row of an idea with the ask is a div with the button role, since the ask holds its own buttons.
- **Why**: In a gift ad the Producer always showed a plain made-up box and never asked for the shop's real one (one of the six ads on `e69e022`; 3 of the 30 products of Run B). Julian, Dec 5 2026, 7:46 PM PT: "i approve the logic", and asked for a colour the owner notices; 7:52 PM PT he approved the drawing ("ok. this is good enough").
- **Where**: the Ideas card form and its owner view (`agents.plan_card`), a new card endpoint `sessions/<id>/plan-cards/<id>/gift-box/` (`chat.api.plan_card_gift_box`, POST a photo or DELETE), the card frontend (`PlanCard.tsx` `GiftBoxAsk`, `ChatMessage.tsx`, `api.ts` `setCardGiftBox`, styles `.plan-card-gift-box*`).
- **Shown by ads**: partly. One pearl chat on this commit reached its card with a gift idea; the Producer named the buyer photo of the shop's branded packaging as `own_gift_box_photo`, so no ask appeared and the go names that photo for the gift box. With that box set to null by hand, the ask showed under the gift idea, and adding a photo turned it into the added state (screenshots in the project files, runs/cleanup-proto-dec5/gift-box-ask/). No ad was made.
- **Done when**: a chat test shows the ask under each idea with `shows_gift_box` and no known box photo, and none when `own_gift_box_photo` is set; adding a photo saves it to the library and shows the added state, Remove takes it off; "Make ads" works with and without a photo; the go names the box photo for gift ideas; a frontend test covers the ask, the added state, and the row still picking the idea.

#### 37. Hand warnings point at naming each hand, not hiding hands
- **What**: The hand warnings keep their model facts but now say what helps is naming each hand in the frame, whose it is and what it is doing, not taking hands out of the frame. The people reminder becomes "Say what each hand in the frame is doing and whose it is."; the picture-model line about added arms or hands gives an example request ("Exactly two hands: her left hand holds the left edge of the box, her right hand enters from the right with one fingertip approaching the top."); the two-people section adds that each person's hands are named and that touching is fine and can carry the feeling (a hand on a shoulder, hand over hand, a fingertip on the product); the line that passing a product can add a third hand now says to name each hand at each moment of the pass. The example picture request in setting-the-scene no longer ends "All other hands and arms are out of frame." (the phrase the bad requests copied); it keeps "Exactly two hands and two connected forearms are visible." Checking still redoes extra or melting hands. No "must touch" rule, no refusal.
- **Why**: In the six ads on `e69e022`, 15 of 26 picture and film requests with people hid or restricted hands ("hands out of frame", "hands below the table edge", "one visible hand"); all four people ads did it at the key moment and the people never touched. Every line the Producer read about hands was a warning. Julian, Dec 5 2026, 7:59 PM PT: "I think this is a problem. We should fix or loosen things here."
- **Where**: the people and setting-the-scene playbooks.
- **Shown by ads**: not tested.
- **Done when**: the people and setting-the-scene playbooks hold no hand warning without its "name each hand" help, the two-people section says touching is fine, and the checking playbook still redoes extra or melting hands.

#### 38. The music plays one unbroken stretch and fades under the end card
- **What**: The ad's music is one unbroken stretch of the song from its first sound (the silent intro is still skipped). The song's opening is no longer joined to its own ending (`jobs.music_ending`, `beats.music_join` are no longer called when the ad is timed). A song longer than the ad fades out from the moment the end card lands to the ad's end (about 2.5 s), instead of over the last 1.2 s; a song shorter than the ad still repeats or fades over its own end as before. The stretch is always the song's opening: choosing a stretch whose loudness settles as the end card starts was left out (not cheap here). Beat fitting of the cuts is unchanged.
- **Why**: The join played the song's opening, then jumped to its ending at a quiet matching moment; in pearl ads 1 and 2 on `e69e022` it jumped at 7.74 s and 7.8 s, mid-ad and off the beat, the two ads Julian flagged ("the music shifts and changes"). Julian approved one unbroken stretch, Dec 5 2026, 8:07 PM PT.
- **Where**: the ad timeline (`jobs.work`, where the timeline is built) and the music filters (`jobs.assembly.music_filters`, `assemble`).
- **Shown by ads**: not tested.
- **Done when**: a joined ad with a song longer than the ad plays one stretch with no seam; its music fades from the end card's start to the ad's end; the silent intro is skipped; the cuts still land on the same beats as before.

#### 39. A detailed plan after the go, checked once against its message
- **What**: The plan form the Producer fills after the owner's go (`write_plan`) now opens with three boxes, before the look and the scenes: `message`, the one sentence a stranger should understand and feel after watching with the sound off (built on what is special about the item, saying what the viewer takes away rather than repeating the card's special box); `place`, the one place and light of the whole ad, which code adds to the saved look ("Place: …") so every drawn picture request reuses it; and `riskiest_shot`, the scene the picture or video model is most likely to get wrong and what is filmed instead if it fails twice, or "none". Each scene adds `hands` (what each person's hands do, or "no people"), `words_on_screen` (the words shown during this scene, or "none") and `carries` (which part of the message the scene carries, or "nothing"); on a kept scene a blank keeps what it said. After the scenes come the check, once, in the same call: `added` (what was added because a part of the message had no action or words) and `cut` (what was cut because a scene carried nothing), each may say "nothing". All of them are required: a blank is refused with the box named; what is written is never judged. They are saved with the chosen plan (`plan_detail`). The four self-questions ("Does the first second stop the scroll?" and the rest) are gone from the plan's answer. On the first look at the finished ad, the Producer is shown the message and each scene's "carries" line and asked first, with the sound off, whether each part is on screen, before the technical list. The Ideas card is not touched.
- **Why**: On `e69e022`, after the go all three plans of a chat were written in the same second and each was the card copied (3 shots in, 3 scenes out, nothing added or cut, 6 of 6). The self-questions arrived after the plan was saved, with no box, and changed 0 of 6 plans. The first look checked only technical faults; nothing changed after it in 6 of 6. Creatify's agent fixed the feeling in one sentence, the beats, the people, the on-screen lines and a fallback for the risky shot before its first picture, and said it never checked the plan against the message. Julian, Dec 5 2026, 8:07 PM PT, approved.
- **Where**: the plan form and its save (`agents.plan_tools.OneAgentWritePlan`, `OneAgentReplannedScene`, `_PlanMessage`), the first look at the finished ad (`agents.producer_versions._first_review`, `_message_check`).
- **Shown by ads**: not tested.
- **Done when**: a chat test's first plan holds the message, place, riskiest shot, per-scene hands, words and carries, and the added and cut lines in the saved chosen plan, and the look ends with the place; a blank box is refused with its name; a kept scene keeps its earlier boxes; the plan's answer holds no self-questions; the first-look answer lists the message and each scene's carries line before the technical checks.

#### 40. The on-screen words come from the plan, each tied to its scene
- **What**: The on-screen words are the ones the plan wrote per scene (`words_on_screen`, entry 39). When the scenes are ready and the Producer is handed the edit tips and the example end card, the same answer lists the planned lines back, one per scene, each with the anchors that tie it to its scene: `data-start="cut:N:start"` (or a little after when a face has to be seen first) and `data-end="cut:N:end-0.2"`, so it never picks seconds; scenes with no words say so. Cut anchors now accept a minus offset (`cut:2:end-0.2`) as well as a plus one. The words-page answer tells back, for each timed text on the page, when it plays and which scenes (or the end card) it plays over, and names any planned line the page does not show. That is told, never refused. One fact from Creatify's answers sits beside the words box and the listed lines, as advice: words say what the picture cannot (who it is for, what it means); when the action explains itself, a scene needs none. The first-shot hook tip stays deleted (entry 35); the other word advice stays.
- **Why**: All six ads on `e69e022` had exactly one line of on-screen words, on scene 1 from about 0.2 s to 3.5 s, and none on scenes 2 and 3; in pearl ad 3 "One pearl. Two looks." was gone 4.5 s before the second look appeared. The words were written last, apart from the plan, and the `cut:N:start` anchors were never used. Julian, Dec 5 2026, 8:07 PM PT, approved.
- **Where**: a new module for the plan's words (`agents.plan_words`: `planned_lines`, `lines_over_scenes`, `missing_planned`), the edit-step answer (`agents.producer_tips.append_to`), the words-page answer and rules (`agents.producer_words`), the cut anchor parser (`jobs.words_page._TIMING`).
- **Shown by ads**: not tested.
- **Done when**: a chat test whose plan has words on scenes 1 and 3 shows, at the edit step, both lines with their `cut:N` anchors and scene 2 with no words; a page using `cut:3:end-0.2` draws; the words-page answer says each line's scene and names a planned line the page left out, without refusing.

#### 41. Each idea writes its reason, feeling and how a stranger gets the reason before its shots
- **What**: On the Ideas card form, each idea's boxes now come in this order: the reason (`built_on`), the feeling, a new required box `reason_seen`, entry 34's `special_shot`, then the kind, title, `opens`, the shots and the rest. Tools are strict, so the model writes the boxes in this order. `reason_seen` asks how a stranger watching with the sound off will see, read or hear the idea's reason, whatever it is about: the item, or the person it is for (who or what is on screen and what happens, or a line of on-screen words when a camera cannot show it); a reason about a person is shown through that person, not a close-up of the item. Its examples, on invented products: a scarf picked for a dad who cycles (he is wheeling his bike in, still in his helmet, when she hands it over), and a tee's printed joke (readable when he turns around). `special_shot` stays as it was (the shot where the item's special thing is seen) and sits right after it: the two are kept apart because a reason about a person must not be answered with the item's close-up. Both blanks are refused with the box named; what is written is never judged. The owner's card shows the same things as before; `reason_seen` is not told back with the go (not approved yet). Done by listing a small base model with these four boxes as the idea's last base, so its fields come first. For checking the order the model writes in, the OpenAI adapter appends each tool call's raw arguments string to the file named by `ADFORGE_RAW_ARGUMENTS_LOG` when that is set.
- **Why**: In bird ad 3 on `e69e022` the idea held the reason ("a personal gift for someone who loves birds") and the feeling, and the three shots (slide the gift, lift the lid, smile) showed neither; every later step copied the shots. The form had the feeling as the last box, written after the shots. In the 30-product run the gift ideas showed the item's special thing, and 29 of 30 never showed who the present is for. Julian, Dec 5 2026, 8:17 PM PT: "Yes" to "How will a stranger see why this gift fits this person?". A first version merged this into `special_shot`; corrected because that wording let a person's reason be answered with a product close-up.
- **Where**: the Ideas card form (`agents.plan_card._ReasonFirst`, `OneAgentIdea`, `_problem`), the raw arguments log (`gateway.openai_adapter`).
- **Shown by ads**: not tested.
- **Done when**: the strict schema the model receives lists `built_on`, `feeling`, `reason_seen`, `special_shot` before `opens` and `shots`; a blank `reason_seen` or `special_shot` is refused with its name; the owner's card view is unchanged.

#### 42. The gift-season note offers a gift idea without scripting it
- **What**: The gift-season note no longer says what happens in the gift idea ("someone gives the product to a person they love, and that person opens, wears or uses it"). It says what a gift idea is, "the product is a present from one person to another", and that what happens in it is the Producer's to choose. It still offers a gift idea as one option among the three, keeps the recommendation line (the idea that shows what is special about this item best), the leave-out line and the packaging facts. The ad types table's Gift moment row changes the same way: "The product as a present from one person to another" instead of "The product being given or received". The planning playbook's giver-wrapped gift line is a packaging fact and stays.
- **Why**: In the 30-product run on `e69e022`, all 30 gift ideas were give, open, smile or wear, 29 started with a gift sliding across a table, and 1 showed who the recipient is; the note's scripted beats filled all three shots. The same agent's meaning or identity ideas showed the reason in about 15 of 23. Julian, Dec 5 2026, 8:25 PM PT: "I approve".
- **Where**: the gift season note (`agents.gift_season.note_for`), the ad types playbook.
- **Shown by ads**: not tested.
- **Done when**: in a gift season the note asks for one gift idea among three and holds no line saying who gives, opens, wears or uses the product; the ad types table holds no "given or received".

#### 43. Each shot on the Ideas card says where the product is
- **What**: Each shot of an idea has a new required box `product_where`, hidden from the owner and written right after the shot's line: worn (on whom, where), held (by whose hand), in its box, on a surface, or "not in this shot" with why the shot is worth its seconds without it. The Producer reads each shot's answer back with the owner's go, next to the approved shot. A blank box is refused with its name; what is written is never judged.
- **Why**: Round 2 on `c5df783` (Dec 5 2026): 5 of 18 scenes had no product (both gift ads 2 of 3, one other ad 1 of 3). The first wrong step was the Ideas card: shots were written with the product in 1 of 3 and nothing asked. Julian, Dec 5 2026, 9:54 PM PT: "apply all of them".
- **Where**: the Ideas card form (`agents.plan_card.Shot`, `ShowOneAgentPlanCard._problem`), the idea told with the go (`agents.plan_card._idea_detail`).
- **Shown by ads**: partly: round 3 (7f01a2b, Dec 5 2026) 0 of 19 scenes planned without the product (round 2: 5 of 18); both gift openings have it closed inside the wrapped gift. On trial: kept only if round 3 has fewer than 5 of 18 scenes whose plan shows no product.
- **Done when**: the strict schema lists `product_where` in each shot; a blank one is refused with the shot named; the owner's card shows only each shot's line; the go text carries each shot's product line.

#### 44. A person's reason is shown with the item in the same moment
- **What**: The `reason_seen` box (entry 41) no longer says "not a close-up of the item". It says a reason about a person is shown through that person with the item in the same moment: the person and the item share the shot. It stays a separate box from `special_shot`.
- **Why**: After entry 41 both gift ads in round 2 ended on a face with the product and all hands out of frame; the Producer's own words: "keeps the gift offscreen and lets [her] smile carry the key moment". Julian, Dec 5 2026, 9:54 PM PT, approved.
- **Where**: `agents.plan_card._ReasonFirst.reason_seen`.
- **Shown by ads**: yes: round 3, 0 of 2 gift ads end without the product (round 2: 2 of 2). On trial: kept only if round 3 has fewer than 2 of 2 gift ads whose last scene shows no product.
- **Done when**: the box description holds no "not a close-up" and says the person and the item share the moment.

#### 45. The plan's per-scene "carries" box asks what is literally seen
- **What**: Each scene's `carries` box (entry 39) now asks "What does the viewer see or read in this shot that tells them its part of the message?": a thing in the frame or the words on screen, named concretely enough to go into the picture request, or "nothing". A blank is still refused.
- **Why**: Round 2's people ad for a bird necklace: `reason_seen` said she watches birds, `carries` was a label ("a grandmother who loves watching birds"), the picture request said "watches the garden". No bird or bird thing was ever requested, and the line about birds came at 9.9 s. Julian, Dec 5 2026, 9:36 PM PT: it needn't be literal, but something on screen must show it; 9:54 PM PT approved.
- **Where**: `agents.plan_tools.OneAgentReplannedScene.carries`.
- **Shown by ads**: no: round 3's bird people ad still names no bird thing in scene 1's picture request; its carries pointed to the on-screen words. On trial: kept only if, in the people ad, the thing named in scene 1's `carries` appears in scene 1's picture request (no in round 2).
- **Done when**: the box description asks what the viewer sees or reads.

#### 46. "Only product shots" means no face and no talking
- **What**: The Ideas card's ideas box tells the Producer: when the owner asks for only product shots, that means no face and no talking; a hand holding the product, or the product worn with no face in view, still fits unless the owner says no people at all. An idea for that ask that shows a hand or a neck says so in its `opens` line, so the owner can say no.
- **Why**: Both product-only cards in round 2 wrote "No people or hands appear", which left three shots of the product lying still. A product ad company's agent asked its owner once and its product-only ad used a hand and a worn shot. Julian, Dec 5 2026, 9:54 PM PT, approved.
- **Where**: `agents.plan_card.IDEAS_GUIDANCE`.
- **Shown by ads**: no: round 3, both product-only ideas still wrote "No people or hands" and all their shots lie on a tray (2 of 2, same as round 2). On trial: kept only if round 3 has fewer than 2 of 2 product-only ads whose three scenes all show the product lying on a surface.
- **Done when**: the ideas box description holds the meaning and the opens-line ask.

#### 47. Each shot says what is different from the shot before
- **What**: Each shot on the Ideas card has a second new required box, `differs_from_before`, hidden from the owner: what a viewer sees change from the shot before (view, distance, setting, something entering the frame), or "first shot". On every shot (the form cannot be conditional on the face box). Blank refused; never judged.
- **Why**: All six product-only shots in round 2 were written as "product still, light moves", and Julian saw "the same clip filmed three times". Approved Dec 5 2026, 9:54 PM PT.
- **Where**: `agents.plan_card.Shot`, `ShowOneAgentPlanCard._problem`.
- **Shown by ads**: no: same number as entry 46; the box was filled (detail, wide overhead, low front angle). On trial: same number as entry 46.
- **Done when**: the strict schema lists `differs_from_before` in each shot; a blank one is refused.

#### 48. A product-only ad may change setting per shot
- **What**: The plan's `place` box says a story keeps one place so it reads as continuous; an ad with no story to keep continuous, such as product shots only, may write `per shot:` followed by the colours and warmth of light every shot keeps. Then each scene's `product_setting` names its own setting, and the app adds "Every shot keeps: ..." to the look instead of one place. The `look` box says to leave the place out in that case.
- **Why**: Entry 39's "the one place and light the whole ad happens in" put all three product shots in round 2 on one table. Julian: "different angles and different backgrounds"; approved Dec 5 2026, 9:54 PM PT.
- **Where**: `agents.plan_tools._PlanMessage.place`, `OneAgentWritePlan.look`, `OneAgentWritePlan.run` (`PER_SHOT_PLACE`).
- **Shown by ads**: no: round 3, 0 of 2 product-only ads changed setting; the worn ad (pearl ad 3) used `per shot:`. On trial: kept only if round 3 has a product-only ad with more than one setting (0 of 2 in round 2).
- **Done when**: a plan whose place starts with `per shot:` saves a look without a "Place:" line and with the kept colours and light; any other place is added as before.

#### 49. Model fact: a close view comes from the real photo
- **What**: A model fact, told with its reason where the plan sets a shot's distance (the `distance` box) and in the answer after a scene's second failed starting picture (entry 50): the picture model tends to redraw small fine detail wrong when asked for a new close view, so a close view is best a crop of the shop photo's real pixels used as the end of a pinned push-in (`show_close_frame`); wide plus close is one shot, not two.
- **Why**: Round 2: 5 failed close-up drawings (a charm close view drawn twice, a chain close-up three times, all heavier than the real one); then two scenes were filmed from one picture. The product ad company's agent's own drawn close-ups were wrong too and it used crops. Approved Dec 5 2026, 9:54 PM PT.
- **Where**: `jobs.plan_form.CLOSE_VIEW_FACT` in `ProductShotChoices.distance`, and `agents.scene_agent.draw_starting_picture.unused_starts`.
- **Shown by ads**: no: round 3, 7 failed close-up drawings (round 2: 5), 1 of 7 product-only scenes from a shop photo (round 2: 0 of 6). On trial: kept only if round 3 has fewer than 5 failed close-up drawings, or more than 0 of 6 product-only scenes starting from a shop photo.
- **Done when**: the distance box and the second-failure answer carry the fact.

#### 50. After a second failed picture, the answer lists the shop photos no scene starts from
- **What**: When a scene's starting picture result arrives and the scene has now failed twice (each picture drawn again counts as failed, and this one too when its check failed), the result also says which other scenes already own their starting pictures (filmed again here, two scenes would look the same), entry 49's fact, and lists the shop photos no other scene of this ad starts from (by library line), for `use_shop_photo` or the end of a pinned push-in. It arrives before the Producer picks its way out. Never a refusal.
- **Why**: Round 2: two ads each filmed two scenes from one picture ("reuses the checked overhead starting frame instead of redrawing the charm a third time"). Facts told after a choice were acted on 3 of 16 times, so this comes with the second failure, before the reuse. Approved Dec 5 2026, 9:54 PM PT.
- **Where**: `agents.scene_agent.draw_starting_picture.result`, `unused_starts`.
- **Shown by ads**: yes: round 3, 0 ads filmed two scenes from one picture (round 2: 2); after a second failure the agent switched to a shop photo, then dropped it because it showed a neck. On trial: kept only if round 3 has fewer than 2 ads where two scenes start from the same picture.
- **Done when**: a scene's second failed starting picture result lists the unused shop photos; a first failure adds nothing.

#### 51. The product-shot tips say which camera move fits which situation
- **What**: The product-shot playbook's "what moves" line no longer gives one recipe (light travelling over the product). A table "What Creatify did in each situation, and why" follows it: product alone from the shop photo (slow push-in to the best detail, both ends on real pixels, about 2 times closer, a light band, a little sway with its risk), held with light behind (arc plus small push-in, the hand turns it), worn with no face (push-in from where it sits to the detail), worn with a face (pull out and tilt down), hands doing one small thing (slow push-in), a problem moment (handheld, slight shake); and three things it did every time (the camera moves from the first frame with parallax, something alive besides light, a different move per shot). Advice to pick from, no rule. No "still photo with a zoom" row (no still scenes unless the owner asks).
- **Why**: All 6 product-only scenes in round 2 were the product lying flat seen from above with only light moving (4 loose glides, 2 pull-backs); the page listed moves but never which fits which situation. Julian, Dec 5 2026, 9:53 PM PT: "yes" to the table.
- **Where**: `docs/playbooks/product-shot.md`.
- **Shown by ads**: barely: round 3, 3 kinds of move in product-only scenes by the agent's words (round 2: 2), still no push-in from a shop photo. On trial: kept only if round 3's six product-only scenes use more than 2 kinds of camera move.
- **Done when**: the playbook holds the table and the every-time lines.

#### 52. A soft or failed shop photo is refused as a starting picture again
- **What**: `use_shop_photo` refuses, as on main, a shop photo that failed the on-screen check (#1203) or gives fewer real pixels across the frame than a sharp starting picture needs (#1166, 600), unless the shop owner asked for that photo as the shot. The refusal says why and that the photo can still be a reference in `draw_scene_picture` (the on-screen gate names a photo that passed). The Producer is told first by the library line ("not for on-screen use"). Entry 18's "Code fitted it anyway" notes for these two cases are gone. Entry 50's list of unused shop photos leaves out photos that failed the check. The words page drawing a failed picture (entry 24) is unchanged.
- **Why**: Round 3 pearl ad 3 opened on a buyer's 600 x 600 try-on photo the check had failed ("uneven light and tight chin crop"); code fitted it anyway and Julian saw a blurred first shot. His Dec 3 2026 rule: a blurred picture may be a reference, never the starting picture. Julian, Dec 5 2026, 10:50 PM PT: "yes. put it back".
- **Where**: `agents.one_agent_pictures.UseShopPhoto._run`, `_check_detail`; `agents.scene_agent.draw_starting_picture.unused_starts`.
- **Shown by ads**: not tested (no ads run after it).
- **Done when**: `use_shop_photo` with a photo that failed the check, or under 600 real pixels, is refused with the reason and the reference hint; the same call with the owner's quote asking for that photo fits it with its notice.

## Testing Decisions

- Test external behaviour through the chat: a Producer turn faked with a scripted model, real tool code, outside services (OpenAI pictures, Creatify/H3, ElevenLabs, fal, Firecrawl) faked. Assert what the owner sees, what is saved, and the tool answer's text (the "Code changed" lines and tell-first lines), never private helpers.
- One integration test per main case of each entry, as its **Done when** says. Unit tests only for pure logic: the age-to-decade words, the window and mark fitting, the music-mix fitting, the shot-seconds raise, the pace sentence, the reminders count.
- Rebuild the removals test-first by changing the existing refusal tests into "accepted and says so" tests. The prototype changed no tests after the merged PRs, so many existing tests assert refusals it removed; expect them to fail on the branch (not run for this spec).
- Use `recorded()` from the test conftest to read developer notices (on-screen, too-few-filmed, low-detail photo).
- ffmpeg runs are replayed; only the opening-cut entry (10) may need a `real_ffmpeg` join test if replay can't show the first clip's start.
- Prior art by group:
  - Ideas card (8, 13, 14, 29): `test_plan_card.py`, `test_ideas_card_look.py`, `test_ideas_ads.py`, `test_idea_feeling.py`, `test_second_go.py`, frontend `PlanCard.test.tsx`.
  - Plan and scene form (9, 11, 15, 16, 30): `test_one_plan_flow.py`, `test_replan.py`, `test_free_scene_plan.py`, `test_plan_checks.py`, `test_key_moment_face.py`, `test_product_shot_plan.py`, `test_product_options.py`, `test_owner_quotes.py`.
  - Cast (17): `test_one_agent_cast.py`, `test_voice_words.py`.
  - Pictures (12, 18, 33): `test_one_agent_scene_pictures.py`, `test_true_crops.py`, `test_on_screen_check.py`, `test_ad_library_told.py`.
  - Filming and keeping (19 to 21): `test_one_agent_film.py`, `test_scene_clip_choice.py`, `test_key_moment.py`.
  - Cuts and join (10, 22, 23): `test_cut_windows.py`, `test_key_moment_join.py`, `test_music_mix.py`, `test_assembly.py`, `test_one_agent_filmed_scene_floor.py`.
  - Words page (24): `test_words_page.py`.
  - No-op tools, why, asked changes (25 to 27): `test_dropped_ads.py`, `test_on_hold.py`, `test_pause.py`, `test_see_finished_ad.py`, `test_note_photos.py`, `test_one_agent_asked_changes.py`, `test_asked_changes.py`, `test_one_agent.py`.
  - Told-first lines and instructions (3, 28): `test_one_agent_instructions.py`, `test_one_agent_note.py`.
  - Playbooks and tip timing (1, 2, 4 to 7, 31): `test_playbooks.py`, `test_one_agent_tips.py`, `test_producer_fold.py`, `test_gift_season.py`, `test_frozen_rules.py`.
  - Reasoning (32): `test_gateway.py`, `test_traces.py`, the fake provider in the gateway package.
  - Evals (20, 29): `test_one_agent_eval.py` with `one_agent_eval_play.py`; read `backend/evals/README.md` first.
- A real run after the rebuild starts from the first chat message with `QUALITY_CHECKS` on and fakes only the paid step not under test. Only Julian grades the ads.

## Out of Scope

- Not done in the prototype (known, small): 3 refusals still in the cut code (C5 and D10, a saved cut window that gives no video frame; F118, the same in the words-page check); unknown boxes still refused (#49, they were to be dropped and named); a remake age is kept as written rather than turned into decade words (#117); the key-moment mark is moved silently in `set_cut_windows` (D6 to D8: the fix happens, but the answer does not say it, unlike keep_clip); old notice wording (the words page still records a picture it drew as `ON_SCREEN_REFUSED`); unused files (the hidden-face module).
- Not built on purpose (Julian, Dec 5 2026): any "why this gift for this person" work; the one-option-label-per-photo gap in photo labelling (the root of the option clash); re-sorting the ad-kinds count with a "worn" kind.
- The gift story itself reading the same for every product (a wrapped box slid across a table, opened, a smile), seen in Run B. Entry 34 changes which idea is recommended, not how the gift idea is told.
- The shop's own gift box: entry 36 asks for a photo and tells the Producer which photo to draw it from, but whether the drawn gift shots really follow that photo is not tested (no ad was made), and a box photo the Producer does not recognise as packaging still gets the plain giver-wrapped box.
- Prompt wording beyond what each entry states, and any new rule, tip, box, check or refusal: the prototype brief allowed none.

## Further Notes

- **Branch and commit.** `claude/project-thread-wcrv0z`. `e69e022` = clean-up prototype `c8a0467` plus the three timing fixes (`034bc4d`, `d85231a`); `e3a3d24` adds entry 34. It merges PR branches 1242, 1240, 1238, 1239 (now on main), and 1250, 1251, 1252 (open or paused, only in the prototype).
- **On main, not in the prototype.** Three commits: `4d561e1c` (#1240, an idea says whether a face shows the feeling), `1bee2012` (#1238, which options the photos show before the card), `11070f32` (#1239, this ad's library and what may be shown). They are the squash merges of PR branches the prototype merged, so their content is in the prototype too (and later trimmed by entries 3, 15, 16 and 33). Nothing to rebuild from them; build on main, which has them.
- **This is a prototype.** It has no new tests, had no code review and is never merged. The real build is done from scratch, test-first, from this file and the branch diff, through the `implement`, `implement-spec` or `ship-tickets` skill. Size tickets to fit 150k context and make as many as possible buildable in parallel (entries in different modules can go in parallel; entries 13 and 29 both touch the Ideas card, entries 15 and 16 both touch write_plan).
- **How to add an entry.** Every change to the prototype branch adds or edits one entry here in the same commit as the code change. Put it under the right heading (or "Other"), number it next, and keep the five labelled lines: **What**, **Why** (with date), **Where** (module names), **Shown by ads** (yes / partly / not tested, with the fact), **Done when**. New entries go after the last one.
- **Risks seen in the diff.**
  - The how-it-works doc contradicts the branch in two places: it says giving up while tries remain requires a different shot (entry 21 removed that refusal) and that saving a plan requires a shop photo of the selected option (entry 9 removed it).
  - The on-screen gate's module docstring says a failing picture as a clip's starting picture "is refused unless the shop owner asked", but `use_shop_photo` now fits it anyway. Together with entry 24 this reverses main's #1203 ("Never show a bad-looking picture on screen in an ad") for both the words page and starting pictures; Julian approved F42 and C2 as close calls, but the rebuild should state the reversal plainly.
  - The new migration for the reasoning field is agents `0027`; main's next agents migration may take the same number (merge migration needed). The encrypted reasoning is stored forever on tool call rows and again in each model-call record.
  - Reasoning came back in only 8 of 145 calls in Run A, cause not found. A folded tool call is given back with its reasoning but with its arguments shortened to the `why`, which may not match what the model produced.
  - `write_plan` guidance still says "give each ad a different opening shot" every call, while the matching ad-types reminder was removed as a story rule (duplicate H2): a story rule is left in the every-call text.
  - The owner's typed idea has no length limit any more (entry 14); a very long message is saved and sent with every later go.
  - `film` writes a fixed sentence ("Soft light drifts slowly across the background.") into the paid film prompt when product_movement is blank (entry 19): a code-chosen default in a paid step.
  - The keep-clip box still says "At least two seconds" while code now keeps a shorter clean stretch (entry 21); the advice and the behaviour should agree in the rebuild.
  - The background draw drops the packaging photo when there is no room for it (entry 18) without a line in any answer the Producer reads.
