# Spec: story ads prototype, round 4 (free boxes and cutting)

This file and its prototype branch always match. Every change to the branch edits this file in the same commit. A proper test-first build happens later, from this file and the branch, only on Julian's word.

Prototype branch: `claude/project-thread-c92gsv`, cut from `producer-pack` at `6844615` (Dec 6 2026). That branch holds the rebuilt changes of the earlier prototype (spec #1253, tickets #1254 to #1273). It is not yet in `main` (`11070f3`). Every `file:function` below was read on `6844615`.

## Problem Statement

Julian (the owner of AdForge) watched the six round 3 ads of Dec 5 2026 (a bird necklace page and a pearl necklace page, three ads each). The product-only ads were much better. The two story ads (a gift from a granddaughter to her grandmother, a gift between two friends) were weaker than the ad Creatify's agent makes from the same job. Tracing every call of those two ads showed:

- **The form limits the story.** The Producer (the one chat agent that makes the ads) decides the ad by filling short boxes: one shot line of about 12 words, a feeling, a reason. It can only answer what a box asks. Both gift ads came out as the same three shots of one table and one box: the box slides 4.4 s, the lid lifts and is held 5 s, she holds the box and smiles 4.8 s. Who the receiver is appears only as one line of on-screen words. Nothing in what the Producer reads says "slide"; 4 of 4 gift ads in rounds 2 and 3 still opened with the gift slid across a table.
- **Hands have no job.** Of 28 picture and film requests with people in round 3, 19 hide or rest the hands and 0 have a hand touching the necklace or the other person. Rewording the hand tips earlier did not move this. It is a side effect of the story: the plan gives the hands nothing to do.
- **Two friends read as a couple.** The plan said one friend "leans against" the other, the starting picture "just before leaning her shoulder into" her, the film request "tilts her head and settles her shoulder against her friend... hold the moment".
- **Shots play too long.** In bird ad 1 the lid is open at about 1.5 s and the box is then held for 3.5 s. In all six ads every trim (19 scenes) was for a defect or to hit the planned length; none was because the action was over. Clips were asked at 5 seconds in 26 of 29 film requests. All six ideas had exactly three shots of 3 to 6 seconds.
- **Two checks do nothing.** The fact check raised 3 problems in 24 plans over four runs, all three about the colour of the giver's wrapping paper, a false alarm; in bird ad 1, 4 of 6 fix steps went to it. The plan's self-check boxes `added` and `cut` were answered "added a text line, cut nothing" in 6 of 6 ads and never changed a shot.

Julian's root cause, Dec 6 2026: "We are limiting the agent with the questions by making it fill up the form, and the agent can only answer what is on the form." His fix: keep the questions, and add a free box to every form where the agent writes in as much detail as it wants; the last box is where it handles the cases we cannot foresee.

Julian's rule for this round, Dec 6 2026: nothing tells the Producer how to stage, frame or film a gift scene or any other moment. No script, no recipe. A script is followed line by line and makes every ad the same (29 of 30 gift ads followed the old gift script).

## Solution

Nine changes, all in one prototype, then six real ads from the same two pages as round 3.

1. A free box comes first on the forms where the Producer decides the ad: it tells the whole story in its own words before the short boxes.
2. A free box comes last on every form: what this ad needs that the form did not ask.
3. One tip about a "third hand" is deleted.
4. The fact check is removed. The two length checks stay.
5. One tip, written as a reason, about how two adults read as friends or as a couple.
6. The plan's two self-check boxes are deleted.
7. Each clip is asked at about its action's length, down to 3 seconds, instead of at least 5.
8. A kept clip is cut about half a second after its action ends.
9. The advice "usually four to eight seconds" for a shot is replaced by the fact behind it.

Nothing else changes. In particular: no tip on how to do a hand-over, no advice page moved or deleted, no looser product check for shots with people, and the ad is never allowed to come out shorter than the owner asked.

## Implementation Decisions

Each entry: **What** changes for the Producer, **Why** (the evidence), **Where** in the code, **Shown by ads** (what to count or look at in the six ads), **Done when**. Box names and exact wording are the builder's choice unless a meaning is quoted as Julian's. Follow `AGENTS.md`, "What the Producer is told or refused": none of these entries adds a refusal; a required box may refuse a blank but never judges what is written.

### 1. A free "story first" box on the deciding forms

- **What.** Three forms get a new free-text box that the Producer writes before any other box of that form (after boxes that only name the ad, scene or try):
  - **Ideas card**, once per idea: the whole ad told in the Producer's own words, as long as it needs: who is in it, where, what happens moment by moment, what each person does, what the viewer understands and feels, and why this product belongs in it. The short boxes after it (reason, feeling, shots) sum up what it just wrote. The shop owner does not see this box.
  - **Plan** (`write_plan`): the whole ad again, now second by second, in its own words, before `message` and the scenes: what is seen in each stretch, what every person and every hand in frame is doing, what the viewer understands at that point.
  - **Keeping a clip** (`keep_clip`): what happens in the clip second by second as seen in its frames: when the action starts, when it is over, what looks wrong. The other boxes of the form follow from it (entry 8 reads the second the action ends).
- The chosen idea's story text is saved with the chosen idea and shown back to the Producer when it writes the plan, so the plan starts from the full story and not from the short shot lines.
- The box descriptions say what the box is for and why it comes first ("write this before the short boxes; they sum it up"). They give no example story, no list of moments and no word about how to stage anything.
- **Why.** Julian's root cause above. A model writes a form's boxes in order and cannot go back, so the first box is where the ad is decided; a free box at the end can only explain boxes already filled. Not yet tested on ads.
- **Where.** `backend/agents/plan_card.py`: `_ReasonFirst` (the base that puts boxes first in an idea), `OneAgentIdea`, `OneAgentShowPlanCard`, and the card view (`_shots_shown` and its callers decide what the owner sees). `backend/agents/plan_tools.py`: `_PlanMessage` (today `message` says "Write this first") and `OneAgentWritePlan`. `backend/agents/one_agent_filming.py`: `KeepSceneClip`; its base `backend/agents/scene_agent/keep_clip.py`: `KeepClip` is shared with the scene agent, so add the box only to the Producer's form.
- **Shown by ads.** Julian looks at the two gift ads: is the hand-over different between them, and does the gift reach the receiver. Count: picture and film requests with people where a hand touches the product or the other person (round 3: 0 of 28). Count: gift ads that open with the gift slid across a table (rounds 2 and 3: 4 of 4).
- **Done when.** In a real chat the three forms carry the new box first, filled, the owner's Ideas card looks as before, and the plan step shows the chosen idea's story back.
- **Built as.** Boxes `story` (Ideas card idea, `write_plan`) and `seen_in_frames` (Producer's `keep_clip`, base `_SeenFirst`). On `write_plan` the `story` box comes before every other box, the ad's number too. The idea's story is shown back in the owner's go line (`plan_card.py:_idea_detail`). The owner's card hides it (`_NOT_SHOWN`); an idea with a blank story is refused like the other blank boxes.

### 2. A free last box on every form

- **What.** Every Producer form gets one more box, the last one, after `why`. Its meaning, Julian's words: what does this ad need that this form did not ask. The Producer writes as much as it needs: an unusual case, a worry, something a later step must know. "nothing" is a fine answer. The box is required like `why`; nothing judges what is in it.
- Notes other than "nothing" are saved on the ad with the form they came from and shown back to the Producer at later steps as "Notes you left for later steps", so a note written on the Ideas card is still in view when it plans, draws, films and cuts. Old tool calls are folded to one line (`Agent.folds`), so the note must be carried by code, not left in the old call.
- `why` stays as it is.
- **Why.** Julian, Dec 6 2026: "we cannot cover all the edge cases because in the future a lot of unexpected things will happen as well. And that last one is what the agent will handle the edge cases."
- **Where.** `backend/agents/loop.py`: `WHY` and `_with_why` add `why` to every tool of an agent with `asks_why`; add the new box the same way, after it, for the Producer (`backend/agents/producer.py`: `PRODUCER`). Saving and showing back: `backend/agents/snapshot.py`: `ad_as_it_stands` is the picture of each ad the Producer is given; add the saved notes per ad there.
- **Shown by ads.** Count how many calls wrote something other than "nothing", and read them: are they real needs of the ad, and did a later step act on one.
- **Done when.** Every Producer tool's form ends with the new box, and a note written at the Ideas card is in the Producer's view at the film step of the same ad.
- **Built as.** Box `not_asked`, added after `why` by `loop.py:_with_why`, kept apart from the tool's arguments on the call's new `ToolCall.left_for_later` (migration `agents/0028`) and put back when the call is replayed. `snapshot.py:_notes_left` shows the chat's last 30 notes other than "nothing" in one list, oldest first, each with its ad number and tool (a note from the Ideas card has no ad yet). A blank box is not refused.

### 3. Delete the "third hand" tip

- **What.** Delete this one sentence: "Passing a product between hands can add a third hand, so name each hand and what it does at each moment of the pass." The rest of its paragraph stays.
- **Why.** Julian, Dec 6 2026: "I don't think this problem is real." It was the only line about a hand-over the Producer read, and it is a warning.
- **Where.** `docs/playbooks/setting-the-scene.md`, the paragraph that now starts "A large turn can hide parts the model will guess at" (its old opening sentence was deleted by entry 14).
- **Done when.** The sentence is gone and the paragraph still reads well.

### 4. Remove the fact check

- **What.** The Producer's flow no longer asks the fact-check model anything: not for the script, not for the words page. `run_planning_checks` keeps its two length findings (a spoken line fits its clip; the ad's length) and reports only those. Code that waits for a fact review treats it as passed. Tool descriptions and guidance that promise a fact check are reworded to match.
- **Why.** 3 findings in 24 plans, all a false alarm about the giver's wrapping colour, 0 real catches, and 4 of bird ad 1's 6 fix steps spent on it. Julian, Dec 6 2026: "remove it."
- **Where.** `backend/agents/producer_scenes.py`: `RunPlanningChecks` and `_check_words_page`; `backend/jobs/work.py`: `run_checks`, `fact_findings`, `_ask_fact_check`; `backend/jobs/checks.py`: `fact_check_for`; `backend/agents/one_agent_guidance.py`: the `run_planning_checks` entry; `backend/agents/producer_words.py` ("Run run_planning_checks with words_page set to true to check the page's facts").
- **Shown by ads.** After the run, read every spoken line and every on-screen word of the six ads against the two pages and list any claim, price or review the page does not give.
- **Done when.** A full ad makes no fact-check model call, and the length findings still arrive.
- **Built as.** `work.py:fact_findings` marks every scene checked and asks no model; `run_planning_checks` keeps its `words_page` box but reads the plan either way; the edit answer no longer asks to check claims; the passed line says "Every spoken line fits its clip."

### 5. A tip, as a reason, on friends and couples

- **What.** One new tip in the people advice, where two people share a picture. It states a fact and its reason and leaves the action to the Producer: viewers (and the picture and video models) read two adults of about the same age who lean on each other and hold it, or hold a long look, as a couple. So when the two are friends or relatives, say who they are to each other in the starting picture request and in the film request, and choose what they do with that in mind. No list of approved actions and no staging.
- **Why.** The pearl gift ad's requests quoted in the Problem Statement. Julian: the cause is the action we asked for, not a missing label.
- **Where.** `docs/playbooks/people.md`, section "Two people in one picture".
- **Shown by ads.** Julian looks at the friends gift ad: do the two read as friends. Read its picture and film requests: do they say who the two are to each other.
- **Done when.** The tip is on the page, once.

### 6. Delete the plan's self-check boxes

- **What.** Remove the `added` and `cut` boxes from the plan form and the sentences of the form's description that ask for that check.
- **Why.** 6 of 6 ads answered "added a text line, cut nothing" and no shot ever changed. Julian: "delete it."
- **Where.** `backend/agents/plan_tools.py`: `OneAgentWritePlan` (`added`, `cut`, and its docstring from "After the scenes, check the plan once" on), plus anything that reads the two boxes.
- **Done when.** The plan form has neither box and saving a plan works.

### 7. Ask each clip at about its action's length, down to 3 seconds

- **What.** For a scene with no spoken line, the clip is asked at the smallest whole number of seconds that is at least half a second more than the scene's planned seconds, at least 3 and at most the longest clip. Planned 2.5 asks 3, planned 3.5 asks 4, planned 4 asks 5, planned 5 asks 6. A number the Producer gives itself on the film form is kept down to 3. Scenes with a spoken line keep today's lengths.
- The film form's seconds box and the planning tips tell the fact with its reason instead of the old floor: the video model stretches an action to fill the time it is given, so a short action asked long comes back slow or held; ask a little more than the action takes and trim.
- **Why.** Today the floor is 5 seconds, our own setting. Tested Dec 6 2026: the video model (Boreal-H3) accepts 4 and 3 seconds and returned clips of exactly 4.0 and 3.0 seconds. 2 seconds was not tried. Creatify's agent asks each clip half a second to a second longer than it plays (asked 5, 4, 3, 6 for shots playing 4, 3.5, 2.5, 5; its real gift ad asked 4, 4, 6 and played 3.9, 3.4, 5.1), "and never a lot more, because extra time gets filled with slow motion". Julian said yes, Dec 6 2026.
- **Where.** `backend/jobs/pace.py`: `SHORTEST_CLIP_SECONDS` and `h3_planned_clip_seconds` (`h3_clip_seconds`, for spoken lines, stays); `backend/gateway/types.py`: `LEAST_BROLL_SECONDS`; `backend/agents/one_agent_filming.py`: `FilmScene.seconds_and_note` and the seconds box help ("Source clip length, 5 to 15 whole seconds"); `backend/jobs/plan_form.py` (uses the floor); `docs/playbooks/planning.md` ("Cut a shot under five seconds from a five-second source clip and choose which part plays"); `docs/playbooks/product-shot.md` ("A shot that plays four seconds or less from a five-second clip already has spare footage"); `docs/h3-limits.md` (record that 3 and 4 seconds are accepted and 2 is untested).
- **Shown by ads.** Count film requests by seconds asked (round 3: 5 s in 26 of 29). Julian looks for slow or held shots.
- **Done when.** A silent scene planned at 3 seconds is filmed from a 4-second clip, and a clip asked at 3 seconds is accepted.
- **Built as.** `pace.SHORTEST_CLIP_SECONDS` = 3, new `pace.SPOKEN_SHORTEST_CLIP_SECONDS` = 5 for lines (`h3_clip_seconds`, `plan_form.speech_budget`), `pace.SECONDS_PAST_THE_ACTION` = 0.5 used by `h3_planned_clip_seconds`; `LEAST_BROLL_SECONDS` = 3.

### 8. Cut a kept clip when its action ends

- **What.** The keep-clip form gets a box for the second, in the source clip, at which the shot's action is over (null when the action runs to the end of the clip). The Producer fills it from what it wrote in the story-first box of the same form. Code then ends the scene's playing stretch about half a second after that second, inside the clean seconds when those are given, and the answer says what plays. This is a fit by code, not a refusal.
- When that leaves the scene shorter than planned, the answer offers, in this order: a neighbouring scene whose own action is still going can play longer; or a short new shot the story is still missing. It does not offer to film the same scene again, because the take is fine and its action is simply short. The owner's own length is still kept within half a second, as today.
- **Why.** 0 of 19 trims in round 3 were because the action was over; bird ad 1 held an open box for 3.5 seconds. Creatify's agent cuts half a second to a second after the action, makes up lost time from a neighbour with more real action and, rarely, a new shot of 2 to 3 seconds, and never lets the ad come out short. Julian: "add it."
- **Where.** `backend/agents/one_agent_filming.py`: `KeepSceneClip` (boxes, `_clean_note`, `_key_moment_mark`) and `shortfall_note` (today: "let a neighbouring scene with spare clean footage play longer with set_cut_windows, or film again"); `backend/agents/scene_agent/keep_clip.py`: `CLEAN_SECONDS_HELP`; the cut itself: `backend/agents/producer_cuts.py`: `SetCutWindows` and `backend/jobs/beats.py`: `on_the_beat`, which must still be free to move a cut onto a beat.
- **Shown by ads.** Count kept clips with the box filled, and scenes that play to about half a second after it. Count scenes added after filming began and the minutes from plan to finished ad (round 3: one ad added a fourth scene late and took 13 minutes instead of about 8). Julian looks for shots that sit after their action.
- **Done when.** Keeping a 5-second clip whose action is over at 2 seconds makes that scene play to about 2.5 seconds and the answer says how to make up the rest.
- **Built as.** Box `action_over_at`; `one_agent_filming.py:_cut_at_action_end` ends the clean seconds at that second + 0.5 (inside the clip and any clean seconds given), so the cut and the beat stay inside it. Not applied to a scene whose clip keeps its spoken line's sound (the words would be cut); the answer says so. `shortfall_note(action_cut=True)` offers a neighbour with action still going, then a short new shot with `add_scene`, and no refilm.

### 9. Replace "usually four to eight seconds" with the fact

- **What.** The two places that tell the Producer a shot is "usually four to eight seconds" say instead: a shot plays as long as its action takes at real speed, and the video model fills extra time with slow motion or a held frame; a small action (a lift, a look, a reaction) takes two to three seconds, a walk or a camera travel takes longer. The readable minimums already there stay (a first shot under 1.5 seconds or a later one under 2 is hard to read). No number of shots is given: the story decides.
- **Why.** In a 15-second ad with an end card, shots of four seconds or more leave room for three, and all six round 3 ideas had exactly three. It is the likely reason a lid that opens in 1.5 seconds was planned at 5. With this line gone, what the Producer is already told points one way: an idea usually runs 15 to 30 seconds, "a story with more to show gets more beats rather than slower shots", and a plan under 15 seconds is answered "Add a shot the story needs, not a slower one" (`backend/jobs/pace.py`: `length_problem`, advice, not a refusal). So a story of short actions gets its extra moment when the ideas are written, before filming, and not as a late extra clip. This is a bet, not a guarantee.
- **Where.** `backend/agents/plan_card.py`: `Shot.seconds` ("usually 4 to 8"); `docs/playbooks/planning.md` ("A shot plays as long as its action takes at real speed, usually four to eight seconds").
- **Shown by ads.** Count shots per idea and seconds per shot (round 3: 3 shots in 6 of 6, each 3 to 6 s).
- **Done when.** Neither place names four to eight seconds.

### 10. Take the gift box and wrapping lines out of what the agent reads before the story

- **What.** The gift-season note keeps its season line, "one of the three ideas a gift idea", "what happens in it is yours to choose" and the recommend and leave-out lines, plus one short truth sentence: a delivery-before-the-holiday date only when the page states it. Its two box and wrap sentences come out. Also out: the planning tip "A gift in the story is wrapped by the giver..."; the Ideas card's `shows_gift_box` box, its ask to the owner for a photo of their own gift box, the card box `own_gift_box_photo` and the gift-box direction added to the chosen idea; "a gift box" as an example object in `Shot.shows`; "or lying in a parcel the giver wrapped" in the side-of-the-product fact. One truth fact stays, told only where a picture is drawn or changed (draw a scene picture, edit a scene picture, make_picture): the picture model prints made-up names and logos on packaging, so any box, wrap, bag, card or tag drawn carries no shop name, logo or printing unless drawn from a library photo of the shop's own packaging. Nothing about what a gift looks like, who wrapped it or how it is handed over.
- **Why.** Rounds 2 to 4: 6 of 6 gift ads tell one story (wrapped box passed across a table, lid lifted, necklace seen, smile). Before it wrote the Ideas card the agent read five lines about a gift; four were about the box and wrap, none about what happens between the people. In round 4 both gift story boxes name the wrapped parcel, and 15 of 29 calls of one gift ad (8 of 35 in the other) mention wrap, parcel or packaging. Julian (Dec 6): the gift rules restrict the agent and sabotage the ads; delete them. Not proven that this changes the story; the next ads show it.
- **Where.** `backend/agents/gift_season.py`: `note_for`; `docs/playbooks/planning.md` (the giver-wrapped bullet; the general "never invent the shop's packaging" bullet stays); `backend/agents/plan_card.py`: `OneAgentIdea.shows_gift_box`, `OneAgentPlanCard.own_gift_box_photo` and `_card`, the card view's `gift_box_ask`, `_detail` (`gift_box_direction` gone), `Shot.shows`; `backend/jobs/picture_rules.py`: `SIDE_RULE` and the new `PACKAGING_FACT`; `docs/playbooks/product-shot.md`; the fact is added to `backend/agents/one_agent_scenes.py`: `DrawScenePicture`, `backend/agents/one_agent_pictures.py`: `ChangeScenePicture.change` (edit and end picture), `backend/agents/producer_pictures.py`: `MakePicture.prompt`. Stored cards stay readable (the gift box upload endpoint and frontend code are left, unused). `docs/playbooks/choosing-the-person.md` (giver and receiver) and the "Gift moment" row of `docs/playbooks/ad-types.md` stay.
- **Shown by ads** (round 4 beside each). Gift ads whose first shot is a gift slid across a table (2 of 2); gift story boxes that name a box, parcel or wrap (2 of 2); calls in each gift ad that mention wrap, parcel or packaging (15 of 29 and 8 of 35); pictures with an invented shop name or logo on packaging (0).
- **Done when.** `git grep -n -i -E "wrapped by the giver|parcel the giver|shows_gift_box"` over `backend/agents`, `backend/jobs` (not migrations or tests) and `docs/playbooks` finds only the `_NOT_SHOWN` key in `plan_card.py` that hides the box on stored cards (the agent never reads it); in season, `note_for` has no box, wrap or packaging word; the three picture forms hold the one fact.

### 11. The end card always shows the best photo of the product

- **What.** Where the agent builds the end card it is told: the end card always shows a photo of the product, the best-looking library picture of this product, in the ad's option, among those listed under "may be shown". What the idea says about people, hands or faces is about the filmed shots and does not apply to the end card; a worn photo can be cropped to the product. Only when no library photo of the product may be shown, it makes one with make_picture from the shop's photos and shows that. A made picture is checked against its reference photos before it is kept in the library (`backend/jobs/made_pictures.py`: `make_picture` calls `backend/jobs/cut_out.py`: `check_made_picture`), so no new check. The words-page finding for an end card without a product picture stays advice and now names the fact. No refusal. How the example ranks photos is unchanged.
- **Why.** Round 4: 5 of 6 end cards showed a shop photo; the "no people" product-only ad ended on a text-only card. The app's example offered a worn photo (no face); on its second words page the agent removed it ("keep even the end card free of people") and joined anyway after the finding. Julian (Dec 6): pick the best photo of that product from the page and show it; only if no photo is good enough, make one.
- **Where.** `backend/agents/producer_words.py`: `WORDS_PAGE_RULES`; `backend/jobs/end_card_example.py`: `working_card` (docstring and the no-photo comment); `backend/jobs/ad_words.py`: `findings_for`.
- **Shown by ads** (round 4 beside each). End cards with a product photo (5 of 6); text-only end cards (1 of 6).
- **Done when.** The words-page rules and the example state the fact; a product-only "no people" ad's end card shows a product photo in the next run.

### 12. Ask what happens on screen when the feeling lands, not only whose face

- **What.** Each idea on the Ideas card gets a free box, `key_moment`: what happens on screen at the moment the feeling lands, and who does it. The plan gets the same free box for the chosen key-moment scene, `key_moment_action` (left out, it keeps the saved words, else takes the chosen idea's box). Any answer is fine, a smile or a look included; nothing judges it and no example shows how to stage it. The idea's `face_on_screen` keeps its three choices but now says who is in view at that moment, not that a face carries the feeling. The plan's `key_moment_face` stays as the Dec 3 protection, reworded: when a person carries the feeling, whose face stays in view then. The new words are carried wherever the key moment is told back: the chosen idea's detail, the saved plan's answer ("What happens: ..."), the agent's note line for the key scene, the key scene's picture request, and the key-moment seconds on keep_clip and set_cut_windows (the seconds where that happens). Older saved cards and plans still load (the box is read with a fallback; the new job field is blank by default).
- **Why.** In every two-person plan of the last 4 saved runs (9 of 9) the key moment is "she looks up and smiles", and no hand touches the necklace or the other person. The forms asked for a face in three places and never asked what people do at that moment. Julian (Dec 6): the feeling "should land on a general action, not on a smile... it could be the smile in some of the cases, but shouldn't restrict it to the smiles". The face boxes came from #1162 (Dec 3: people ads showed only hands when the idea needed the person's reaction); that protection stays.
- **Where.** `backend/agents/plan_card.py`: `OneAgentIdea.key_moment`, `face_on_screen`, `FACE_KINDS`, `_NOT_SHOWN`, `_idea_detail`; `backend/agents/plan_tools.py`: `key_moment_action`, `key_moment_face`, `_key_moment_action`, `save_plan`/`_save`; `backend/jobs/models.py`: `Job.key_moment_action` (migration 0151); `backend/jobs/plan_edits.py`: `take_out`; `backend/agents/one_agent_note.py`: `_scene_line`; `backend/agents/scene_agent/draw_starting_picture.py`: `KEY_MOMENT_ACTION_LINE`; `backend/agents/one_agent_filming.py`: `KEY_MOMENT_HELP`; `backend/agents/producer_cuts.py`: `key_moment_seconds`.
- **Shown by ads.** Not yet run. Count in the next run: two-person key moments that are only a look or smile (round 4: 9 of 9); key moments where a hand touches the product or the other person (round 4: 0); people key moments with the face hidden (should stay 0).
- **Done when.** The Ideas card and plan forms hold the new box; the key scene's note, picture request and keep-clip help name it; a plan without the box still saves.

### 13. Write each clip request in the video model's own labeled format

- **What.** Four things, and only these. (1) Code builds every clip request from the film form's boxes as three labeled parts: `integrated_multimodal_description: [Shot 1] ...`, `overall_soundscape: ...`, `non_diegetic_music: N/A`. Part 1, in this order: the `description` box (now: "Live-action", shot size, place and light, who and what is in frame), the camera move, the pinned camera pace (pinned moves only), "One continuous shot, no cuts.", the new `actions` box (what happens, in time order), the spoken line in `<d>[English] ...</d>` with the lip-sync line or the off-camera voice, what must not change (product stays still and the light or background movement for product shots, the Video 1 line), the reference start/end line, "Do not alter the product design.", and the ad's clip look last. Part 2 is the `sounds` box as a short list, ending with "no speech, murmurs, or vocal sounds." when nobody speaks, or naming the speaker's or presenter's voice when someone does. Part 3 is always N/A because our music is added in the join; "Sound:" and "No music." are gone. (2) A `camera` box on the film form for every kind of shot: a term from Creatify's list (Push In, Pull Out, Pan Left, Pan Right, Tilt Up, Tilt Down, Arc Shot, Tracking Shot, Crane Up, Handheld, Shake Slightly, Static Shot), start framing, end framing, and small, medium or large. Code writes it as `[Push In] from medium close-up to close-up of the clasp, small amplitude.` A pinned push in or pull back is written the same way as `[Push In]` or `[Pull Out]` (the agent's framings and size if given, else the old wording and medium). The old pinned camera sentence is gone. (3) Code adds "One continuous shot, no cuts." to every request. (4) A new plan box `clip_look` (next to `look`, which stays for drawn pictures only): one sentence on camera, light, colour and texture; code adds it word for word as the last sentence of part 1 of every clip of that ad. It is saved in the plan detail; a replan with it blank keeps the saved one.
- **Why.** Creatify's agent uses the same video model (H3) and wrote 77 of 77 real clip requests as these three labeled parts opening with `[Shot 1]`, with camera moves as fixed Title Case terms, newer chats with from-to framing and a size, and one look sentence repeated in every clip of an ad ("what makes separate clips cut together", its words). Public prompt guides for the model use the same labels. Ours sent one plain paragraph. Julian (Dec 6): "build only these 4 and update the spec. do only these 4".
- **Not built (his "only these 4").** No number of actions per clip, no list of wordings that break a clip, no `[Shot 2]` cut inside a clip, no necklace fact, no change to checks, picture requests or tips. The film form's old `move` box and its refusal for a pinned move with foreground motion are unchanged.
- **Where.** `backend/agents/scene_prompts.py`: `prose_video_prompt`, `camera_sentence`, `pinned_camera`, `CameraTerm`, `CameraSize`, `ONE_SHOT`, `product_clip_direction`; `backend/agents/one_agent_filming.py`: `ClipCamera`, `FilmScene.camera`, `FilmScene.actions`, `film`; `backend/agents/plan_tools.py`: `_PlanMessage.clip_look`, `_plan_detail`. No migration. The Claude-agent test branch `claude/project-thread-899ksh` does not have entries 12 and 13 yet.
- **Shown by ads.** Not yet run. Nothing was filmed for this entry.
- **Done when.** Every clip request (talking, off-camera voice, end picture, pinned, product-only, example pictures) is the three labeled parts; a call with no camera box, no actions box or a plan with no clip look still builds a valid request.

### 14. Delete two advice lines that make the agent avoid hands on the product

- **What.** Delete two lines and add nothing in their place. (1) In `docs/playbooks/planning.md`, the bullet "Hold a small, detailed product still and move the camera. A moving hand can blur the detail." (2) In `docs/playbooks/setting-the-scene.md`, the sentence "Examples that can break include a big hand turn near a tiny product, fast or fine finger work, real tears and walking filmed at foot level." The next sentence stays, starting "A large turn can hide parts the model will guess at" (only "also" dropped). The `product-shot.md` line about sides or parts no photo shows stays word for word; it has graded fails behind it (13 of 14 hidden-part fails, #706).
- **Why.** In round 4 the Producer wrote, in its own words, "already wearing... with no fiddly clasp handling" and "nobody touches the necklace"; 0 of about 43 picture and clip requests with people had a hand touch the necklace or the other person. The story is fixed at the Ideas card, before any picture fails, so the caution comes from what it reads before the story. Both lines came from another company's agent's advice, not from a graded ad of ours (planning bullet #1126, Dec 3; examples sentence #1122, Dec 2); no graded or measured failure of ours is tied to either. That company's own gift ads land the feeling on hands (3 of 3). Julian, Dec 6 2026: "delete the rule so that the agent don't even know that it has to afraid", then "delete advice one and advice two completely". If a later ad breaks on real tears, foot-level walking or fine finger work, that fact comes back with that ad as its proof.
- **Where.** `docs/playbooks/planning.md` ("From the idea to the script"); `docs/playbooks/setting-the-scene.md` (the paragraph after "Examples to try at real-time speed"). No code or test names either line.
- **Shown by ads.** Not yet run. Not proven that this alone changes the stories. Count in the next run: people key moments where a hand touches the product or the other person (round 4: 0).
- **Done when.** Both lines are gone, nothing replaces them, and the kept sentence reads well alone.

### 15. Photos from a customer review section never enter the photo library

- **What.** (1) The photo picker's instructions (`PICK_INSTRUCTIONS`) no longer say "keep every selling picture, wherever it sits". They now tell it to leave out every picture in a reviews, customer photos, buyer, creator, "shop the look", social or shoppable section, even when it shows the product, as they already did for videos there. (2) The picker says where each kept picture sits, in a new `place` field: gallery, description, reviews or elsewhere. Code drops any picture it placed in reviews. (3) Code also drops links known to be buyers' review photos, whatever the picker says: Etsy review photos (`/iap/` links) and photos served by review apps (Vitals, Judge.me, Loox, Stamped, Okendo, Yotpo, Reviews.io, Trustpilot, Junip, Opinew, Air Reviews, Ali Reviews, Rivyo). This check runs both on the picker's links and when photos are saved, so the page's declared photos are covered too.
- **Why.** In round 6 (runs/cleanup-proto-dec5/round-6-astra/round6-full.json), pearl page photos 3 and 4 and bird page photos 2 and 3 were Etsy `/iap/` review photos. The picker put them in the library as ordinary page photos. Pearl photo 4 reached ad 3's opening and two end cards. The only guard was the looks check guessing who took a photo, and it flipped between runs (round 5 no, round 6 yes). Julian, Dec 6 2026: "why is a buyer's review photo in the library? There is a logic bug there." He approved this fix on Dec 6.
- **Where.** `backend/jobs/photos.py`: `PICK_INSTRUCTIONS`, `Place`, `PickedPicture.place`, `picked_links`. `backend/jobs/photo_urls.py`: `REVIEW_PHOTO_HOSTS`, `from_reviews`. `backend/jobs/work.py`: `save_photos`.
- **Shown by ads.** Not yet run. Count in the next run: library photos with an `/iap/` or review-app link (round 6: pearl 2, bird 2).
- **Done when.** No review-section photo is in the library of either test product, and the shop's own photos are all still there.

### 16. Always fetch the shop's biggest copy of a photo, Etsy included

- **What.** `full_size` now turns Etsy's sized links (`il_794xN.`, `il_340x270.` and the like) into `il_fullxfull.`, the photo at the size the shop uploaded, and turns a cropped copy's link (`/c/<x>/<y>/<w>/<h>/il/`) into the photo's own link (`/r/il/`). If the bigger link can't be fetched, the photo is fetched from the page's own link, as for every other shop (`jobs.work._photo_at`).
- **Why.** `full_size` knew Shopify, Amazon, BigCommerce and WordPress, but not Etsy, so Etsy photos were kept at the page's display size. The bird gallery photo was saved at 794 x 1059 while Etsy serves it at 2250 x 3000 (checked on the public links, Dec 6). Julian approved this fix on Dec 6.
- **Where.** `backend/jobs/photo_urls.py`: `full_size`, `ETSY_SIZE`.
- **Shown by ads.** Not yet run. Count in the next run: pixel size of each kept Etsy photo (round 6: bird photo 1 at 794 x 1059).
- **Done when.** Every kept Etsy gallery photo is the `il_fullxfull` copy.

### 17. Keep one photo when the library would hold it twice at two sizes

- **What.** When photos are saved, each downloaded picture is compared with every photo already kept, by the pictures themselves and not by the picker's copy groups: the smaller one's fingerprint is compared with the bigger one's, whole or cut to the smaller one's shape at nine places (a thumbnail is often a crop), and their average colours must also be close (the fingerprint ignores colour). When two are the same photo, one is kept, at the bigger size. If the photo being kept in this read is the smaller one, it takes the bigger one's file and link, and the small link stays among its copies. A photo kept in an earlier read is never changed. Two links that lead to the same full-size file after entry 16 are kept once as well.
- **Why.** In round 6, pearl photo 2 was a 340 x 270 thumbnail of photo 1 (same Etsy picture id 5113769584). The picker's copy groups missed it, and the looks check called it "sharp" because it is never told a photo's pixel size. Before, files were compared only for photos the picker saw small. Checked on the round 6 Etsy photos: all 20 thumbnails were matched to their own full photo, with 0 wrong matches among 400 thumbnail pairs and 190 pairs of different full photos. Julian approved this fix on Dec 6.
- **Where.** `backend/jobs/photos.py`: `Look`, `look_of`, `same_photo`, `bigger`. `backend/jobs/work.py`: `save_photos`, `_same_photo_kept`, `_take_bigger_copy` (replaces `_alike_kept`).
- **Shown by ads.** Not yet run. Count in the next run: photos in each library that are another photo's smaller copy (round 6: pearl 1).
- **Done when.** No library holds the same photo twice, and the copy it keeps is the biggest one fetched.

## Testing Decisions

This is a prototype: no new tests, existing tests may break. The proof is one real run:

- The same two chats as round 3 (the bird necklace page and the pearl necklace page), each from a first message with only the product link, `QUALITY_CHECKS` on, three ads each, nothing faked.
- Estimate about $40. Stop and tell Julian before spending passes $60.
- Save every tool call with its arguments and answers, the six ads, and a report with the counts named under "Shown by ads", each beside its round 3 number.
- Only Julian judges the ads.

## Out of Scope

- Any tip, script or box about how to stage, frame or film a gift, a hand-over or any other moment.
- Moving or deleting advice pages; deleting any rule not named above.
- A looser product check for shots with people.
- Letting an ad come out shorter than the owner asked.
- The music beat: the app already cuts on beats when it finds them (`backend/jobs/beats.py`: `music_beats`); in both round 3 gift ads it found none. The cause is not known and nothing changes here.
- Clips shorter than 3 seconds, and the length of clips with a spoken line.
- Merging `producer-pack` or this prototype into `main`.

## Further Notes

- How to add an entry: one more numbered entry here, in the same commit as its code, with What, Why, Where, Shown by ads and Done when. A change goes in only with the bad ad or the measured number behind it.
- After the run, each entry's "Shown by ads" gets its result written under it. An entry comes out only when a bad ad traces to it, on Julian's word.
- The repository is public: no shop or lead names, keys or host names in this file.
