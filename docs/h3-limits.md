# H3 limits and how we work around them

Boreal-H3 (Creatify's video model, "H3") films every clip, with its own speech and sound. This is every habit of it that broke our ads, how we get around it, the proof, and where each one stands now.

**Keep it up to date.** When a grade shows a new failure, or a fix lands or is dropped, edit the entry in the same PR. Entries: **What H3 does**, **How we get around it** (`file:function`), **Proof** (rounds and clip ids from Julian's grades), **Status**.

The [proven B-roll rules](agents/proven-broll-rules.md) record the original grades and rule
wording. The Producer receives those lessons as [playbook](playbooks/) tips for the step.

Paths below are under `backend/`.

## Clip request format

The `film` form gives the opening frame, optional camera term with start and end
framing and amplitude, actions in time order, and sounds. A pinned move always uses
`Push In` or `Pull Out` and runs at an even pace from the first frame. H3 receives
three labeled parts from `agents/scene_prompts.py:prose_video_prompt`.

- `integrated_multimodal_description` starts with `[Shot 1]` and describes a continuous
  shot with no cuts. It includes any planned speech, the picture or video references
  and product details to preserve, and ends with the ad's saved clip look when present.
- `overall_soundscape` lists the scene's sounds and identifies the voice or asks for
  silence from people.
- `non_diegetic_music` is `N/A`. The join adds the ad's music.

Creatify's own agent used the three labels for all 77 observed requests in [#1301].

[#1301]: https://github.com/Julian-Win-Stack/adforge/issues/1301

## Hard limits

The producer reads the `Hard limit` bullets below. The remaining entries describe habits and
workarounds.

- **Hard limit:** H3 writes no words by itself: words that are not already in the starting picture come out garbled. Words added on screen go on the words page (`write_words_page`).
- **Hard limit:** H3 redraws the picture in every frame. Words printed on the product hold when they are right in the starting picture, the product stays still and the last frame is pinned with the same words. They drift when the product moves, and small letters drift when the camera zooms far.
- **Hard limit:** The product is never changed to suit the video model: draw it as the shop's photos show it, printed words included, and change the shot instead (closer, product still, last frame pinned). When no shot can hold a detail that matters, tell the shop owner before filming.
- **Hard limit:** Labels added to a shop graphic (callouts, captions, arrows with words around the product) don't survive filming: a camera move carries labels near the edges out of the frame, and H3 redraws their small letters in every frame. Before filming from such a graphic, erase the labels from the starting picture and write those words on the words page (`write_words_page`), which draws them sharp over the moving clip. Words printed on the real product are not labels: the rule above keeps them.
- **Hard limit:** H3 cannot film a clasp being fastened: the fingers hooking it shut come out wrong. What works is starting the shot just after it is fastened: the piece is already on, the hands are letting go and the piece settles, so the viewer reads that it was just put on and the putting-on moment stays in the story. If the shop owner asks to see the fastening, tell them this and offer the just-fastened shot; their answer decides.

The producer reads these limits through `agents/hard_limits.py:hard_limits`. Words printed on
the product are drawn into the starting picture and kept by the shot (section 9). For a checked
plan, use `write_words_page` to add on-screen words the Producer plans or the owner asks for
(a headline, a price) during the edit; it never stands in for words printed on the product. A
words-page change needs a new join and no refilm. Saved legacy ads can still use their scene
overlays. At the finish, the first join gives the Producer a look at the saved ad. It can change
cuts or words using the saved H3 clips. The shop owner gets the result when the review ends
(`agents/producer_versions.py:publish_first_joins`). The edit playbook also gives tips on
lettering. The Producer can `give_up` when no clip serves the scene's purpose. It decides
whether to use another scene, carry the purpose elsewhere, or use a shop photo with a camera
move. The owner hears what changed after the join. [One-agent flow](how-it-works.md#one-agent-from-product-link-to-finished-ad)

The words page uses the band from 285 to 1540 pixels for animated text and end-card
parts. The app draws spoken captions separately. The Producer can fix missing text,
entrances, a product photo or a known price before joining. The join records any
remaining words-page findings (`agents/producer_words.py:WriteWordsPage`).

Planning checks tell the Producer when an app-written line leaves a long pause. A short
line can still be filmed in a five-second clip. The spoken maximum remains 14 seconds.

The Producer can plan a 20- to 30-second creator ad by spreading the hook, product
demonstration and call to action across several shots. Each clip still follows H3's length
limits.

## 1. It copies whatever is in the pictures

- **What H3 does:** It copies more than the product's look: a leg, the background, props, another product, a stranger's face. Prompt words didn't stop it.
- **How we get around it:**
  - When filming from a start picture, the Producer draws and checks it or fits an original shop photo. A watched reference video uses example pictures (`agents/one_agent_scenes.py:DrawScenePicture`, `agents/one_agent_pictures.py:UseShopPhoto`, `agents/one_agent_filming.py:FilmScene`).
  - A shop photo can start a scene if its crop or extension gives at least 400 real pixels across the frame, counted before sharpening; under 768 the fit is made from a sharpened copy (`agents/scene_agent/silent.py:PhotoFit.fit_photo`). Photos below the line can still guide a drawing. The owner can explicitly ask to use one as the shot (`jobs/photo_quality.py`, `agents/one_agent_pictures.py:UseShopPhoto`).
  - When a scene calls for a saved person, eligible picture references can be prepared with that person. Using an original shop photo as the starting picture keeps its pixels (`jobs/face_swap.py`, `agents/one_agent_pictures.py:fit_photo`).
  - Only the target product is sent, cut out (`jobs/cut_out.py`).
  - For product references that need a cutout, one AI call per ad boxes the product in every page photo. The image model, the picture check and the clip judge get a crop from the photo's real pixels (`jobs/side_photos.py:for_a_pick`, #524). The video model's reference pictures and the Producer's made pictures get the redrawn cutout (`jobs/product_only.py`), as do the scene picks when the crop call fails. A planned redraw of the shop's model uses the original whole photo for the person, clothes, setting and product. If the image model refuses that reference, the Producer can draw the action with a hand or a faceless person using other product references and report the substitution (#945).
  - A page's how-to photo is never sent to the picture model, so its posed hands aren't copied; the agent follows its steps in words (`agents/hard_list.py:refuse_how_to_photo`, round 13 hair retest: Revlon's drape was copied and the brush bent). Not proven by a graded round yet.
- **Proof:** R7 chipolo s3, R7 beautyblender s4, hand round 2 garject-B.
- **Status:** In code. Proven rule: "Photos are for looks only".

## 2. It invents parts and sides it has never seen

- **What H3 does:** It adds a third handle, an extra button, a second screen or brush, bristles on both sides, or a cable that doesn't exist.
- **How we get around it:**
  - The start picture pins the product's look in frame 1.
  - When a plan names a library photo showing the product used that way, `draw_product_shots` starts its picture from that photo. The image model can see the pose, the product's placement and scale, and which parts it must keep hidden. It draws the people, room, light and product colour for the new shot, with what touches the product in the same request. The finished picture records the source photo. (#1783, `agents/product_shots.py:draw_shot`.)
  - When an owner's change would redraw a product shot from the same library photo as its newest starting picture, `draw_product_shots` asks why the result would differ. Choosing another photo or filling `same_picture_reason` lets the draw start. The whole request waits for the answer, with no picture try used. (#1786.)
  - For each side of the product the side picker found, its chosen page photo goes to the image model and the picture check beside the Producer's picks, as its true crop, labelled with only the picker's line on what the crop shows (the fallback views keep the page label and side), so a side the agent never picked isn't guessed, even one only shown with a person (`agents/scene_agent/page_views.py:added`, round 13 root cause 1, #516, #525). A side whose first ranked photo can't go takes its next one; a side the agent's picks already cover gets none. When the picker fails, every page photo of the product on its own goes instead, with a developer notice. Short of room, views of sides the picks don't show go first; one left out posts a developer notice. The clip judge gets the same views its starting picture was drawn and checked with, read from the picture's sent record, and judges colour only against the starting picture and the agent's picks (`page_views.drawn_with`, #520).
  - Code adds the fixed product instruction before the sound instructions (`agents/scene_prompts.py:prose_video_prompt`).
  - Only the product is locked; she is never told to hold still or freeze (item 17).
  - A one-sided hair brush is held the way it works, bristles into the hair and its back to the camera, with her face in the shot; with no page photo of its back, the scene films the finished hair instead (`jobs/picture_rules.py:HAIR_TOOL_RULE`, round 13 Wet Brush filmed bristles to the lens). Not proven by a graded round yet.
  - The clip judge's PRODUCT check looks at 10 frames a second and fails a clip whose product changed (`jobs/clip_judge.py:judge_clip`).
- **Proof:** Hand round 1 wetbrush v3/v4, hand round 2 garject-A/A2, R5 cocolab s2, R7 c4.
- **Status:** In code (start frames, ADR 0011).

## 3. It flips the product to a side it never saw (phones)

- **What H3 does:** A phone turns and shows cameras on both sides, or two fronts.
- **How we get around it:**
  - The draw and film tools tell the Producer that the model invents sides or parts it has not seen, so keeping a photographed side to the camera helps. It can still show the photographed side in a hand, on a table or in a parcel the giver wrapped (`jobs/picture_rules.py:SIDE_RULE`). The picture check uses the shop's photos and page description to catch mismatches. It accepts a plausible part when the shop's evidence leaves its appearance unknown, and follows the owner's correction when they describe the part.
  - The planner never plans a hand turning, flipping or spinning the product (`jobs/planning.py`).
  - The talking-scene playbook suggests a small move tied to a sentence, with the photographed side facing the camera.
  - The clip judge's PRODUCT check catches a flip.
- **Proof:** R3: 3 of 3 phone clips flipped. New phone-pocket wording: 3 of 3 passed.
- **Status:** In code. The proven rule was reworded as a model fact on Dec 5, 2026. Drops and tumbles still flip; we don't film them.

## 4. It makes up how the product is used, or adds steps

- **What H3 does:** It pours from a second bottle, uses floss like a stick, adds a twist. The most common fail.
- **How we get around it:**
  - One product action per clip (face, head, free-hand and camera moves don't count); the voice carries other steps. A two-state claim is two clips with a cut.
  - Show the action as the page shows it. A piece of a video the owner sent goes as a movement reference; a page video's moment never does, because H3 copies the footage and the shop's own video ended up in the ad (Julian, Dec 3 2026). `set_references` refuses one. Filming a scene that already holds one leaves it out, says so in the answer, and records a `page_video_left_out` notice (`agents/scene_agent/reference.py:pieces_for`, `refuse_page_video`). An owner video sent with words is watched for that purpose, keeping its moments and look frames even when no product is shown (`jobs/watcher.py:_watch`, `_keep`, #554). Each moment stays within H3's longest piece; owner uploads over the watch limit get a notice asking for a shorter video.
  - When the owner asks for their own footage in the ad, it doesn't go to H3 at all: `use_owner_footage` plays a stretch of the owner's video as it was filmed, so nothing is made up (spec #1608, Dec 11 2026). The Producer is told this beside the movement-reference fact when the video arrives (`jobs/watcher.py:as_filmed`). The page-video rule above is unchanged: a page video's footage never plays in the ad.
  - `see` opens a watched video moment. Select it with `set_references` and give `film` up to nine example library pictures for the product's look. An attached reference ad's breakdown makes its measured moments available the same way. To use an exact starting picture with an optional end frame, remove the video moment first (`backend/agents/one_agent_filming.py:FilmScene`).
  - A video sent with a scene note must supply a watched moment to that scene, or the Producer must explain why it cannot use it or ask about a vague note. Unused videos get two reminders and then an owner notice (`backend/agents/note_photos.py`).
  - Don't film actions H3 can't do.
- **Proof:** R4 #8 s2/s3, hand round 1 cocofloss-s4-v2, R7 n01 s3, R7 n08 s3, R9 clip 3936.
- **Status:** Prompt rules plus proven rules. Some fails start in our planner or prompt.

## 5. Its physics are wrong, and results appear where nothing touched

- **What H3 does:** Gel thickens on its own, a stain vanishes where nothing touched it, a scoop refills, a toilet flushes before the button. It makes up what contents look like and how they change (melting, softening, soaking in or dissolving) whenever a movement works them, even with starting and end pictures. Baseline-2 Jones Road Miracle Balm scene 2 showed fingers massaging balm until it softened and melted; Julian passed the ad but said only a real owner could tell whether that behaviour was real (#653).
- **How we get around it:**
  - Rule: a result shows only where the product touched.
  - A clip starts from one picture by default. The end-picture box explains that the clip lands on the exact picture, so everything that moves must end as shown. The Producer can give a reason for the exact frame. To hold the product still, preview a close crop at the chosen centre and 1.5 to 2.5 times closer, then film a pinned move. Its request starts the camera moving in the first frame and spreads the move across the clip until the last frame. The preview reports native crop pixels and flags soft detail. If a clip with a last frame comes back with a finding, the Producer gets advice for a jump, hold or bend. If H3 refuses a clip with its end picture, a developer notice is posted (`END_PICTURE_CLIP_REFUSED`).
  - Starting and end pictures each get six tries per run, stored on the run (`SceneAgentRun`). The picture check reports its findings to the Producer. If it films a picture that failed its check, the clip is recorded in a developer notice (`FAILED_STARTING_PICTURE_FILMED` or `FAILED_END_PICTURE_FILMED`).
  - The Producer has up to four filmed tries in one run (`agents/one_agent_filming.py:FilmScene`). An owner's remake starts a new run with its own picture and clip budgets.
  - The scene playbooks suggest describing the result as a finished state backed by a short "no X".
  - Contents are shown coming out or already finished, never changing, in talking and B-roll scenes, even when a page photo or video shows the change (`jobs/planning.py:CONTENTS_RULE`, #653; Julian's OK, Nov 14 2026 20:58 UTC). Starting and end pictures show the same state; if both are needed, each gets a B-roll scene joined by a cut. For contents used on the body, the order is the finished spot as a page photo shows it, visibly different and clearly framed with no pointing or rubbing; then contents coming out onto a fingertip, palm or applicator; then talking, still never applying. Finished scenes move the product, glass or spoon, never the contents. Cleaners wiping or scrubbing marks and drink or sauce pours stay allowed. This replaces the old page-photo/video applying exception (round 13 root cause 4; applying never passed: Glow Recipe R6, Krave R8-R10, Bondi R12-R13; Julian passed the Nov 10 2026 result/fingertip test). The rule is told to the planner and every scene kind, never checked.
  - The people playbook suggests describing how a moving hand or product interacts with its surroundings to keep the action from freezing.
- **Proof:** R3 N5 s2, R5 blueland s2, R5 olipop s3, R8 n02 s4, R9 clip 3839, R10 clip 4137; end-picture test mostly passed. The B-roll hold-still ban (after R12 p08 s2) is untested.
- **Status:** In code. Rewording the same shot never fixed physics.

## 6. It rushes, crams steps, and moves like AI

- **What H3 does:** It packs steps into a few seconds, speeds up, shakes, and adds zooms when told timings or "slowly".
- **How we get around it:**
  - One product movement per clip.
  - The scene playbooks suggest opening with "Film this in real-time speed." and "Movement starts from the very first frame, never a still opening."
  - They recommend leaving clock times and "slowly" or "gently" out of the opening.
- **Proof:** Steve Madden bag (too many actions in 6 s), R6 beautyblender s2, R4 #12 s2, R3/R4/R6 hair tools.
- **Status:** Scene playbook advice. The existing silent product-shot prompt still adds those opening lines.

## 7. It follows orders, not bans

- **What H3 does:** Ban-list prompts failed every time (round 5). Clashing orders ("upright" with "nozzle down") bent the product.
- **How we get around it:** Describe what should happen, backed by a short "no X" at most. No contradictions. The start picture is checked before paying.
- **Proof:** Round 5 root cause (`docs/lessons.md`).
- **Status:** Advice in the scene playbooks.

## 8. Colours drift when pictures disagree

- **What H3 does:** Mixed red and black pictures made it invent the product.
- **How we get around it:** Every picture sent is one colour. The page video's colour wins; other photos are recoloured (`jobs/recolour.py:recolour`). The one exception: a page view added for its shape (section 2) reaches the image model in its own colour, labelled as showing the shape only with the ad's colour named, and the picture check judges colour only against the agent's picks (`agents/scene_agent/page_views.py`). H3 still gets only the one-colour start picture.
- **Proof:** Hand round 2 garject-A3 passed 4 of 4; the black-recolour control mostly failed.
- **Status:** In code. In R7 all 24 recolours fell back to the original photo; the redesign (#273) is not yet run on real pictures.

## 9. Text and logos come out garbled

- **What H3 does:** It writes no words by itself: words not already in the starting picture come out garbled. It redraws the picture in every frame, so words printed on the product drift when the product moves, and small letters drift when the camera zooms far. Words that are right in the starting picture hold when the product stays still and the last frame is pinned with the same words.
- **How we get around it:**
  - The Producer is told the rule (Julian, Dec 8 2026, spec #1435): the product is never changed to suit the video model. It is drawn as the shop's photos show it, printed words included, and the shot changes instead (closer, product still, last frame pinned). When no shot can hold a detail that matters, the Producer tells the shop owner before filming. This is told in the hard limits above, with no code refusal.
  - `draw_scene_picture` gets a `product_words` box (coming with #1437): the product's printed words in this shot, one entry per item in view, or "none in view". Code adds them to the picture request.
  - `film` gets a `product_words_shot` box (coming with #1438), asked only when the picture's drawing request listed words: "words must be read" (product still, last frame pinned with the same words) or "action shot" (the product moves freely; its words are read in another shot).
  - On-screen words the Producer plans or the owner asks for (a headline, a price) go on the words page (`write_words_page`) without refilming. It never stands in for words printed on the product.
  - Scene descriptions can include quoted details. Code supplies the spoken line (`agents/scene_prompts.py:prose_video_prompt`).
  - In a clothes ad, a print or another part is shown in a close shot while worn: the camera is close, the part fills the frame and the body under it stays in place (item 29). In its other shots a print stays flat and toward the camera. Hands never pull or stretch the fabric, because H3 redraws fabric that is pulled (`jobs/clothes_ad_notes.py`, spec #2160).
  - In a try-on, which only older chats hold, a print, lace or a logo is shown close while worn: the camera moves in, the fabric stays still, and at most fingers run lightly along it. Hands never pull the fabric, because H3 redraws pulled fabric (`jobs/try_on_notes.py`, spec #2148).
  - The scene playbooks advise describing the product's printed words in the drawing prompt and warn about props with garbled writing.
  - A new start picture can have a hand cover a badly placed logo (R9 n10 clip 3943).
  - The planner and talking-scene playbook suggest bringing the label closer for a show-only shot (`jobs/picture_rules.py:LABEL_RULE`).
  - A plan that moves a product whose photos show small print gets a warning before filming (`jobs/plan_checks.py:product_motion_warning`): small print can waver when the product moves. If a viewer must read the words in that shot, keep the product still and pin the last frame with the same words; or keep the action and let the words be read in another shot, if the plan has one.
  - Open-state rule: the product is shown opened only if a page photo shows it open; otherwise the action mustn't need opening (`jobs/picture_rules.py:PLAN_OPEN_RULE`). The picture check fails a product not ready for its action, or an open part no photo shows.
- **Proof:** R8 n12 clip 3506, R11 p08 clips 4198 and 4250. A live chat on Dec 7 2026 (a card-making kit whose twelve cards each carry a printed greeting) where the Producer, told "H3 cannot write readable words", drew blank cards; the picture check failed 11 of 12 first pictures for the missing words. The same chat showed what keeps words right:

  | What the Producer did | Result |
  | --- | --- |
  | Named the exact words in a picture request | Words correct in 5 of 5 pictures |
  | Product still, last frame pinned (an end picture with the same words, or a pinned push-in) | Words held through the clip in 3 of 3 shots |
  | End picture, but a hand swung the card during the clip | Letters slipped mid-clip ("MOVENTS") |
  | Twelve cards in one frame with a camera zoom of 1.5 to 2.5 times | Letters garbled in 3 of 3 clips |
  | A real shop photo fitted as the starting picture, then a pinned push-in | Words exact |
  - Labels added to a shop graphic (callouts, captions, arrows with words) are not printed product words, and filming can't hold them (Julian, Dec 21 2026, #2001). A live ad filmed a square graphic with 4 small callouts in a pinned push-in: the outer labels left the frame, and the Producer then hid the whole clip under the original graphic on the words page, so the scene played as a still for 3.5 seconds. What worked: the labels erased from the starting picture, then a pinned push-in with a light sweep. The Producer is told this in the hard limits above, and a fitted starting picture that keeps a shop photo's added words says so in the fit answer (`backend/jobs/frame_words.py:FILMED_WORDS`).
  - Backstop: when the words page covers a filmed scene's whole frame for its whole time with something that does not move, `write_words_page`'s answer and the join's findings say the scene will play as a still from X to Y seconds and name the ways out (`backend/jobs/still_cover.py`, measured on the drawn frames: at least 95% of a frame opaque in at least 90% of the cut's measured frames, and no more than 5% of the cover's detail away from words changing; flat bars around a picture are left out, so a slow zoom counts as moving). Nothing is refused; the owner's own ask for a still is the Producer's call.
- **Status:** Hard limits corrected (#1436). The `product_words` and `product_words_shot` boxes come with #1437 and #1438. The picture check still asks whether a photo shows the product open.

## 10. Clip length is fixed, it fills spare time, and it stretches her speech over it

- **What H3 does:** A clip is 3 to 15 whole seconds and has to fit any spoken line. Spare time gets an invented action, and she speaks slower to fill it (round 11: 1.93 to 2.10 words a second). Slow voice words slow her more. A clip can open on silence.
- **How we get around it:**
  - Lines are planned at 2.8 words a second wherever length is counted (`jobs/pace.py:FIXED_WORDS_PER_SECOND`).
  - Length is words ÷ 2.8 + 0.6 s, rounded up, 5 to 15 s (`jobs/pace.py:h3_clip_seconds`). A line over 14 s is refused before filming, never cut (`agents/one_agent_filming.py:FilmScene.clip_seconds`).
  - H3 accepted 3- and 4-second requests on Dec 6 2026 and returned clips of exactly 3.0 and 4.0 s. Requests for 2 s are untested. A silent clip is asked at the smallest whole number at least 0.5 s longer than its planned shot, within 3 to 15 s (`jobs/pace.py:h3_planned_clip_seconds`). The action fills the whole clip, so the join plays that extra time: the clip runs to the end the Producer kept, not to the planned seconds (ADR 0028). Clips with a spoken line still have a 5-second minimum.
  - The clothes ad plays a look for 2 to 3 seconds and a close shot or a proof for 1.5 to 2, so its shots are planned at 1.5 to 2.5 seconds, filmed at 3 and cut down (`jobs/pace.py:h3_planned_clip_seconds`). The Producer is told that no shot plays under 1.5 seconds; the app's own floor is 1 (`jobs/clothes_ad_notes.py`, `jobs/assembly.py:minimum_film_seconds`). Its film request asks for one even movement from the first frame to the last, because any second of the clip may be the one kept.
  - A kept clip can end 0.5 s after its action ends, within the stretch kept. When the clip carries the scene's spoken line, the action cut is skipped so the words can play (`agents/one_agent_filming.py:KeepSceneClip`). Assembly mutes clips for music-only scenes (`jobs/work.py:assemble_ad`).
  - Planning checks report short lines and plans over the owner's target. They leave the words and scene order alone. A checked exact line from the owner can stay short and film at the same 5-second minimum (`jobs/owner_direction.py:keeps_exact_line`, `jobs/work.py:run_checks`, #550). This exception is covered by mocked chat tests.
  - Voice words never ask for a slow pace (`jobs/planning.py:NEVER_SLOW`).
  - Real pace is measured per clip and posted as a `pace` developer notice; it never fails a clip (`jobs/clip_words.py:record_pace`).
  - Assembly keeps at most 0.5 s after each clip's last word (`jobs/assembly.py:closing_silence_end`). Since Dec 5, 2026, the first clip plays from its start or the start of its saved window. This keeps planned action before the first word, such as a gift handoff.
  - The Producer describes the action from the first frame through the last, including what happens after the spoken line. Code adds the chosen frame cues (`agents/scene_prompts.py:prose_video_prompt`).
- **Proof:** `docs/lessons.md` #1; round 11 pace measures.
- **Status:** In code. Whether 2.8 is enough is read from the next round's pace measures.

## 11. Speech and voice drift

- **What H3 does:** It speaks any quoted text, can say the line wrong or add a false start, drifts in voice between clips, and picks a gender at random if not told.
- **How we get around it:**
  - Code puts the checked line in `<d>` tags and takes the delivery from the scene's saved speaker (`agents/scene_prompts.py:prose_video_prompt`).
  - Extra leading words are trimmed (`jobs/clip_words.py:trim_leading_words`). Every clip is transcribed for timing, and captions show its script line even if H3 says a word differently (`jobs/work.py:timed_caption_words`, ADR 0014).
  - The same voice words go into every clip, gender first (`jobs/work.py:voice_words`). Some drift is accepted (ADR 0012).
  - Plans ask for a warm, chatty, never-slow voice (`jobs/planning.py:NATURAL_VOICE`, `NEVER_SLOW`). B-roll uses the same voice words.
  - Talking prompts add "Her mouth moves in sync with every word." after the line.
- **Status:** In code. Delivery and sound: item 17.

## 12. What H3 accepts

- **What H3 does:** One start picture or up to 9 example pictures, never both (a 400 error). An end picture needs a start picture. Reference videos only go with example pictures. No seed.
- **How we get around it:** `film` describes the allowed combination in its refusal before submitting. The handoff validator also refuses a bad mix (`agents/one_agent_filming.py:FilmScene`, `gateway/types.py:BrollClipHandoff`).
- **Status:** In code.

## 13. Creatify's hidden prompt rewrite

- **What H3 does:** `prompt_enhancement: auto` rewrites every prompt where we can't see it.
- **How we get around it:** Every clip turns it off (`jobs/work.py:sent_handoff` passes `prompt_enhancement=False`; `gateway/creatify_adapter.py` sends `none`).
- **Downside:** Retakes of one prompt come out nearly identical (0.98 likeness). A retry needs a real change.
- **Status:** In code.

## 14. Failed renders

- **What H3 does:** A render can fail or be refused. Creatify sends back the reason.
- **How we get around it:** A direct run allows two tries as written and two of a different scene with the same purpose (`agents/one_agent_filming.py:FilmScene`). If Creatify's reply is lost after a paid request, we can't tell if it was charged, so it isn't asked for again, and a clip already paid for is collected after a restart. The one exception: when every earlier request for that film was refused for money or never submitted, with nothing billed, a restarted worker may ask again, using that proof once (`agents/one_agent_filming.py:_claim_unbilled_film_retry`) (`gateway/creatify_adapter.py`, `jobs/work.py:_clip_asked_for`). A 429 is retried (`docs/rate-limits.md`).
- The Producer looks at what failed and changes the action or picture when that helps. It can keep a take with a finding and its clean seconds, or give up with a reason and another way to serve the idea. While tries remain, the `give_up` description advises trying a different shot first. Giving up is still accepted.
- **Status:** In code.

## 15. It copies a presenter who looks pasted onto the room

- **What H3 does:** If the start picture shows her pasted onto the background, H3 films her that way. The fault starts in our picture.
- **How we get around it:**
  - The Producer draws the scene from portrait references and can name a previously made picture to keep a room consistent (`agents/one_agent_scenes.py:DrawScenePicture`).
  - The B-roll room is that picture with her taken out (`ROOM_FROM_PERSON_PROMPT`); a scene's own place likewise (`new_scene_place`, `presenter_in_place`).
  - A talking start picture is drawn from her portrait and the room alone, since the picture model copied the shared picture's camera (`agents/scene_agent/draw_starting_picture.py:make_picture`; 4 of 4 better in Julian's test).
- **Proof:** R11 p01 and p10 clip 4252. Not graded in a full round since the fix.
- **Status:** In code. An ad with no presenter draws its room from the before-picture.

## 16. It gets mirrors wrong

- **What H3 does:** A mirror's reflection comes out wrong, and the judge flags mirrors.
- **How we get around it:** The Producer chooses a camera setup that can show the action directly. A selfie, propped camera or talking while using the product gives a clear view without relying on a reflection. The old plan stores these setups in `jobs/plan_rules.py`.
- **Proof:** Julian: avoid mirrors: "the judge will flag it, and it's really hard for the video generation API to get it right".
- **Status:** In code (ADR 0013).

## 17. Talking scenes sound like an announcer and move like a mannequin

- **What H3 does:** Page-copy lines, "ad pace" voice words and hold-still beats give an ad read with a frozen face and body (round 12: no acted feelings in 25 talking scenes).
- **How we get around it:**
  - Lines use everyday words from her side, a setup then a payoff, facts and names unchanged; her own opinion needs no source (`jobs/planning.py:SPOKEN_LINE_RULE`, `NOT_A_CLAIM`, `jobs/work.py:_rewrite_scene`). The hook (about 20 words, at most 26) is her problem, then the product as her answer (`HOOK_RULE`, `HOOK_WORDS`). The last line recommends it casually, with price and brand as planned (`PLAN_INSTRUCTIONS`).
  - The closing scene may be talking or B-roll, in the first plan and later scene changes; a product-shot ending is allowed (`jobs/plan_rules.py`, #556).
  - The Producer gets the shop's option names beside their declared prices when the page provides different prices. Firecrawl's product record takes precedence when it has prices (`jobs/page_text.py:prices`, #952).
  - The talking-scene playbook suggests conversational delivery, a small relaxed cue in the hook, natural movement while speaking and a few concrete sounds. The Producer describes the delivery, expression, product movement and sounds for its clip.
  - `video_prompt` sets the order (delivery, line, lip sync, product move, feeling, after-last-word, references, lock line, sound) and ends the sound on "her clear close voice. No music."
- **Proof:** Prototype grades only: 8 of 8 re-filmed talking scenes felt real; 5 of 5 calm hooks passed (round 13's acted hooks looked fake).
- **Status:** In code. A full-ad run must still check whether dropping hold-still bends products; if so, try a smaller product move first, not hold still.

## 18. A selfie camera sways and shakes

- **What H3 does:** A handheld selfie with sway makes the phone shake.
- **How we get around it:** The talking-scene playbook suggests "filmed on a steady phone" and "no sway, no shake". The Producer describes the camera in the filming request.
- **Proof:** Julian graded four steady-camera selfie retakes 4 of 4 (prototype).
- **Status:** Scene playbook advice.

## 19. Left with nothing to move, it moves something by itself

- **What H3 does:** A planned still shot (a showcase with no hand) is 5 to 7 seconds of nothing, while code's lines ask for "movement from the very first frame" and the B-roll opener said "handheld". H3 fills the clip by moving the product itself: a drawer slides open (R13 Dash s2), a sprayer moves (R12 Bissell).
- **How we get around it:**
  - For a still product scene, the Producer previews a crop with `show_close_frame` and pins the start and end in the order of the camera move (`agents/one_agent_pictures.py:ShowSceneCloseFrame`, `agents/one_agent_filming.py:FilmScene.frames`).
  - The picture model tends to redraw small details incorrectly in a new close view. The plan's `distance` box and the answer to a second failed starting picture suggest cropping the real shop photo for the end of a pinned push-in.
  - Pasting the real product into a new place keeps the pose in the shop photo. Before an explicit `real_product_in_scene` paste, a vision check compares that pose with the planned picture. If it cannot fit, the Producer can draw from the same photo or choose a photo in the pose it needs. If the check goes unanswered, the paste can go ahead (#1893).
  - For a shop photo, crop when everything the shot needs stays in frame. If a crop would cut it off, extend a background that can continue cleanly, describing each band above and below. The pasted photo fades into those bands over about 4% of its height at each edge. If the background is too busy or two fits fail the picture check in the same run, the Producer gets the reason and can plan a drawn shot or use a different photo (`agents/one_agent_pictures.py:UseShopPhoto`, `jobs/real_photo.py:fit`).
  - A product shot starts from one picture by default. A pinned product zoom moves between that picture and the close crop the Producer already previewed. The close shot uses the shop photo's original pixels wherever they cover the crop, with the fitted frame supplying the extended background, and `show_close_frame` counts those original pixels. When the crop holds fewer of them across than the clip is wide (768), code first enlarges the photo to twice its size with a sharpening model, Real-ESRGAN `RealESRGAN_x2plus` (BSD 3-Clause, run on CPU), and cuts the close shot from that copy; the answer says so and that sharpening can lose some of the product's details. A crop under 400 of the photo's own pixels across is brought back to the closest closeness that keeps 400, or not shown when none does. If sharpening fails, the photo's own pixels are used and a `close_frame_not_sharpened` notice is recorded (`agents/scene_agent/close_frame.py:close_frame_images`, `jobs/sharpen.py`). The prompt describes the camera's travel, light travelling over the product, natural movement in the background and the product's fixed position and shape. Slow light or background motion is allowed in this prompt. For a drawn scene with an action, the video model receives only its starting frame and the action from the plan. When the plan calls for voice-over, the same product-shot prompt gives H3 the exact line and an off-camera voice. The render follows the regular spoken clip pace and the finished ad times its script captions from the transcript (`agents/one_agent_filming.py:film`).
  - Code adds the required product, reference, voice and sound lines to the filming description (`agents/scene_prompts.py:prose_video_prompt`).
- **Proof:** Physics try (Nov 9): 5 of 5 still shots used the camera move; Julian passed R13 Dash s2 2 of 2.
- **Status:** In code.

## 20. It films moves that can't happen

- **What H3 does:** Given a planned move where a part must pass through something solid, it films it anyway: a clog's heel strap, fixed at both ends, swings through the wearer's ankle (R12 Crocs s3 and s4, R13 Crocs s3). Nothing before filming looked at the move's path; the picture check judges one frame.
- **How we get around it:** The clip judge asks PASS_THROUGH once on every judged clip, using the scene's order and MOTION's 5-frames-a-second pictures, without references or the video prompt. A yes fails the clip and sends the sentence and seconds to its remake. A refused or unusable answer leaves the check unsure; PRODUCT and PASS_THROUGH must both pass (`jobs/clip_judge.py:judge_clip`, `judged`, `still_failing`; #651).
- **Proof:** Nov 14 prototype: the final question caught baseline-2 Crocs s3 in 5 of 5 asks, with no false alarms on Julian's 56 passing clips. The Sides paragraph makes it follow a whole loop even when the crossing happens behind a hand or between frames. These are prototype results, not grades of newly made ads.
- **Status:** In code; no new graded round yet.

## 21. It invents any product part the starting picture doesn't show

- **What H3 does:** In start-picture mode it gets the starting picture, not the product photos. It guesses parts cut off by the frame, hidden under a hand or turned away when they come into view. It also moves on its own despite prompt instructions to keep a part hidden.
- **How we get around it:** The scene playbooks suggest keeping a small product in frame and keeping hidden parts out of view during movement. A large item can extend past the frame when the clip stays within the visible area. Shrinking a large product to fit stretched the arms (#716). The Producer describes framing and grip and uses a photographed side. The picture check also compares visible parts with the photos (#707). In an ad whose plan says a container (gift box, bag, wrapping) holds the product, the plan's reply tells the Producer to start each shot that shows the container with it already in the starting picture, and to give its size from the product's real size; no check (#1446). A small product drawn from one shop photo is redrawn once from an enlarged cut before its check (`agents/scene_agent/zoom_after_draw.py`). A product joined from two or more pages gets that redraw for each small item in turn, in scene pictures and their edits too (`agents/scene_agent/pieces.py`, ADR 0059).
  - Where the Producer fits a shop photo that is not plain to the tall frame (`use_shop_photo`'s `method`), it is told this limit: a crop that cuts the product leaves the cut part to be made up, so it chooses crop only when the whole product stays in the frame and extends the background otherwise. A pendant lost a third of itself to a crop in two picture rounds on Dec 14.
  - The real-picture list explains which parts of a cut-off photo can be widened. Before filming, the Producer is told which edges cut through the product. Widening past those edges, moving to reveal them or drawing a wider end picture lets the model invent the missing part. The old move refusal fired seven times on a person moving, with no requests to pull back or pan past the cut edge (#1876). Filming follows the usual frame rules, and a pull back or an end picture from the cut-off photo is recorded for developers. Painting beside a cut edge is still refused.
  - The picture model does the same to a person. When `use_shop_photo` widens a photo cut off at the neck (`draw_around`), it fills the space above the photo with more neck: on a real ad, a photo laid 151 px below the top of the 1920 px frame came back with a neck more than twice as long, and the same photo laid 2 px from the top did not. The Producer is told this and can lay the photo against the top of the frame with `photo_against`, so nothing is drawn above it. The answer says what percent of the frame's height is new picture above and below the photo (`jobs/draw_around.py:laid_box`, #2105). No check, no refusal. One picture was remade with it on Dec 25 2026, and Julian answered "yes" to "is the long neck gone?"; not yet used in a finished ad.
  - When `show_close_frame` cannot keep 400 of the shop photo's own pixels across even at 1.5 times closer, it offers a small, slow push in from that starting picture with no last frame. `film` can run that push in after the preview answers for that picture and records `push_in_without_close_frame` (#1877).
  - For a draw or edit of the starting picture, a vision call describes the printed logo on the side the camera sees. The image model gets that description and, when there is room, a close-up cut from the exact product photo sent for the draw. The starting picture records the description, source photo and crop or the reason the step fell back (`agents/scene_agent/product_logo.py:describe`, #717).
  - Each product shot drawn with `draw_product_shots` comes from one original shop photo. A model given several photos can mix the product's parts, so the shot's check also uses the photo that drew it. Edits, end pictures and the owner's product check carry that same source forward (#1891). In the three-quarter tee test, a straight-on front photo kept the strips 5 of 5 times. A three-quarter or side photo lost the far-side strips 10 of 10 times. The model also copied a stand's mid-swing bend 5 of 5 times. Pick the photo that shows the most of the product the camera sees, in the shot's state (spec #1875, section 9.6).
  - When a planned photo shows the shop's person and the ad has its own cast, `draw_product_shots` draws from that photo with the ad's cast portrait. The draw uses the checked copy with burned-in captions erased. The Producer can deliberately keep the shop's person with `use_shop_photo`, and the app points out the cast difference when the fit is kept (#1898).
  - When the plan is saved or a scene is edited or added, the app checks whether the planned camera would see a side absent from the shot's one shop photo. The draw reuses the answer when the same photo and words reach it. A partial turn is allowed, and a shot that keeps the shop photo skips the check. [Ticket #1895](https://github.com/Julian-Win-Stack/adforge/issues/1895)
  - In a clothes ad nobody turns within a shot, because H3 invents any side the starting picture doesn't show. The camera sees only a side a shop photo shows (`jobs/clothes_ad_notes.py`, spec #2160). In its close shot of a detail the body under the detail stays in place too: item 29.
  - The one-photo product draw is refused before drawing when its camera needs a side that the reference photo does not show at all. A partial turn from the side shown passes. The side question answered correctly 44 of 45 by hand. See [ADR 0047](adr/0047-check-the-side-before-drawing-a-product-shot.md).
  - Every new starting picture for a product scene ends its answer with this fact, before the Producer writes the film request. It can write actions the picture can carry or make a different starting picture from a photo showing the part or state it needs (`jobs/picture_rules.py:BEFORE_FILM_FACT`, #1779).
- **Proof:** Julian's graded hidden-part fails: 3 of 14 were parts cut off by the frame, 10 were covered or turned-away parts revealed later (#706). The before-filming move check above also shows that H3 invents motion despite both pictures keeping a part hidden. Hands (#716, Nov 18, picture-only tests on the same saved plans for 17 products): with the size split and no hand covers, Julian passed 63 of 65 starting pictures on hands, including the 5 scenes whose old pictures led to failed clips; hand covers in fix steps fell from 33 to 4. The 2 fails were bulky products balanced on a flat palm; with the wrapped-fingers grip added, he passed all ([side tests](test-rounds/side-tests.md#starting-picture-hands)).
- **Status:** Playbook advice, the picture check for unseen product parts, and a reminder with each new starting picture.

## 22. It treats editing instructions as part of the shot

- **What H3 does:** H3 can render lettering, introduce cuts or change locations based on words anywhere in a clip request, including an ad-wide style sentence.
- **How we get around it:** Film requests describe the individual shot. The app sends the saved ad look only to drawn picture requests and shows it in the words-page answer. The Producer writes on-screen text on the words page. Code overlays it at the join.
- **Status:** In code (#1139).

## 23. It can't film a clasp being fastened

- **What H3 does:** Fingers hooking a necklace or bracelet clasp shut come out wrong, and the owner sees a broken moment in the middle of the ad. The clip check passes these clips, so the plan's `riskiest_shot` backup never runs.
- **How we get around it:** A `Hard limit` bullet above tells the Producer, from its first turn, to start the shot just after it is fastened: the piece already on, the hands letting go, the piece settling (`agents/hard_limits.py:hard_limits`). The product-shot playbook no longer gives a clasp as a small hand action to film. If the owner asks for the fastening, the Producer advises and the owner's answer decides.
- **Proof:** Julian's report, Dec 8 2026: "we cannot show exactly how the clasping happen because video gen api cannot make it". In the 9 saved Opus test ads of Dec 6, 5 shots showed a clasp being fastened (`runs/cleanup-proto-dec5/` round 5: bird 1 s3, bird 3 s2, pearl 1 s3, pearl 3 s1; round-7-three-models: opus ad 1 s4), and all 5 passed the clip check and were kept on the first try (#1427).
- **Status:** Told to the Producer as a hard limit; no check, no refusal; no graded round yet.

## 24. It plays face and feeling words bigger than they are written

- **What H3 does:** A face or feeling word in the clip request comes out bigger than written: a written smile becomes a wide grin, "her eyes fill" becomes crying. Shown emotion (an acted face, or a gesture only there to show feeling: a hug, tears, a hand to the chest, a stroked cheek, a big smile) is where its people look most fake, and an ad that asks for it in several shots looks staged. A change of look plays as a turn of the head, so a look written at each beat comes out as someone looking left and right. A person asked to notice, hesitate or search plays it as mime: a stop, a look around.
- **How we get around it:** The `actions` box of the `film` form tells the Producer this fact with its reason: write what the person does, with their eyes on what their hands are doing, and leave face and feeling words out, so the feeling shows through the action (Dec 17 2026, replacing "one small move and a relaxed face", which the Producer turned into a posed small smile in 40 of 182 people shots); the shop owner's words decide when they ask for a bigger reaction or a specific gesture (`agents/one_agent_filming.py:FILM_ACTIONS_HELP`). A people shot is also told, with each starting picture, how to fill the clip with small real movements, that the eyes rest on what the hands do and go somewhere new only when the body does, and to write the thing that gets done in place of a stop, a hesitation or a look around (`jobs/picture_rules.py:PEOPLE_BEFORE_FILM`). Before the plan it is told that each action gets done within the shot's seconds (`PEOPLE_BEFORE_PLAN`). Where the story changes, and in its last shot, both notes ask for the next real thing the change makes possible, written step by step so it fills the seconds, with the eyes on a thing inside the frame: a mirror the camera faces, and a path the camera backs away along, film as a look at the lens (Dec 25 2026, spec #2121). `film` is the only tool that sends a film request with a what-happens box. A request that still asks for big acting is sent as written, with no notice. The talking-scene playbook keeps its own tip on small hook cues (limit 17).
- **Proof:** Julian's grades of emotional ads (gift and story ads with people), Dec 6 to 8 2026: 11 notes over 8 chats, such as "looks so ai like", "hand on his hand, kinda cingy" and "man's expression is cringy"; an outside viewer on one gift ad, Dec 9: "we're dipping into the uncanny valley in terms of facial expressions". On the live app's chats of Dec 6 to 8 (word counts, some noise), about 1 in 6 of 325 film requests with a person asked for big acting in words ("eyes widen", "tear slides down her cheek; her chin trembles", "eyes glisten", "beaming"). Refilms that asked for "small, relaxed smile" and "calm, natural, small movements and a relaxed face" drew no note. Correcting it by words failed both ways: asked for "more warm", the Producer wrote a cheek stroke and glistening eyes; told "don't hug", it removed the hug and the owner then said "this doesn't give us any emotion". In the same chats about 1 in 4 of 84 ideas with people had a hug, tears or a hand to the chest. The reference gift ad Julian named as the bar shows an acted face in one shot; ours asked a face to act in at least two shots of each ad (spec #1484). Dec 24 2026, first ads of 7 shops: 3 of the 7 picked ideas opened on a person stopping, looking around or pointing at a problem, and Julian failed all 3, one for a nurse who "looks left and right". Her film request said "glances from one handle to the other, stopping just short" (spec #2102).
- **Status:** Told in the film form and with each people shot's starting picture; no check, no refusal; one prototype round with the Producer on `gpt-6.3-astra`, Dec 17 2026: 1 of 22 people shots still asked for acting, and Julian graded the three filmed ads "everything looks great". The words on looks, stops and hesitation: tested Dec 24 and 25 2026 on 7 ads, 0 of 37 film requests asked for a stop or hesitation (before: 1 of 28).

## 25. A shiny surface turns dark or black

- **What H3 does:** A polished or mirror-finish surface (silver jewelry, glass) turns dark, sometimes almost black, for part of a clip or up to its end. That is how a real one looks on camera: it mirrors what is in front of it and goes dark when the light on it is blocked.
- **How we get around it:** Nothing to get around: it is not a fault (Julian, Dec 11 2026, with no limit on how long it stays dark). The clip judge's product check lists it under "Not a fault" (`jobs/clip_judge.py:SHINY_SURFACE_NOT_A_FAULT`). The Producer is told the same fact in the `film` tool and in the keep form's `seen_in_frames` box, where it says what looks wrong: keep those seconds and don't film again for it; the shop owner's words decide (`agents/one_agent_filming.py:SHINY_DARK_FACT`). No code cuts, refuses or refilms for it.
- **Proof:** Dec 11 2026, one test chat of three ads with a tiny polished sterling silver cross: the clip judge failed one clip ("The pendant face changes from polished silver to a sustained black fill"), and the Producer, reading the frames itself, cut one shot to 2.4 s, shortened others and replaced a shot after two takes "the cross turned black". Replaying the failed check with the same pictures and frames: today's words failed it 3 of 3; with the bullet added it passed 3 of 3 (#1620).
- **Status:** Told to the judge and the Producer; no check, no refusal; no graded round yet.

## 26. A tiny product thins within seconds

- **What H3 does:** It redraws the product in every frame. A small product (a few dozen pixels tall in the frame) turns thinner and flatter within about 3 seconds, so its shape is no longer the shop's.
- **How we get around it:** For a tiny product (main part under 30 mm, `jobs/tiny_product.py:is_tiny`) the Producer is told the fact at planning with the Look line (`jobs/tiny_product.py:VIDEO_FACT`). Each starting picture's answer adds the main part's measured height when it is under 4.5% of the picture's height, with the fact and how to pin the last frame (`agents/scene_agent/small_in_frame.py:line`). A `film` call from such a picture with no pinned last frame (no end picture, and not a push in to a close frame; a pull back ends on the wide picture) is refused before anything is sent, paid or counted as a try, with the two ways out and the height that passes in that picture (`agents/one_agent_filming.py:FilmScene._refuse_an_unpinned_clip`). Every refusal is recorded as the developer notice `tiny_film_blocked`, not sent to Sentry. `TINY_FILM_BLOCK=0` turns the refusal off; the fact stays. Clips from example pictures or a video moment are not touched. See ADR 0033.
- **Proof:** One 9 mm cross in filmed ads: 36 to 73 px tall in a 1920 px frame turned thin and flat by about 3 s; 82 px and up held; with the last frame pinned to a close picture it held. Told twice (at planning and with each small starting picture), the Producer still filmed 2 of 4 such shots unpinned (45 and 57 px of 2048) and the cross was thin and flat by 3 s in both. With the refusal: one test ad had 2 refused calls on one shot (39 px, then 66 px after a closer redraw), then an end picture; two more ads had 1 refused call in 9; the cross kept its shape to the last frame in all 9 shots that show it (spec #1623).
- **Status:** Told to the Producer, and refused when unpinned (#1630). Tested on one product only; 4.5% is a starting number.

- **Before filming, in the starting picture:** A shot drawn from one real photo gets one zoom repair before the picture check when the product's longer side is under 500 pixels on a 1152-wide frame. The repair can recover the shape of a small part. In a distant headset picture, it fixed the ear pad shape in 5 of 5 tries, while the housing stayed too thick and the logo stayed unreadable. The original drawing goes to the check if the repair fails or the product moves more than 20% in width or height. Estimated cost is $0.135 and 55 to 60 seconds per small-product picture. `ZOOM_SMALL_AFTER_DRAW=0` disables this image step. [Ticket #1896](https://github.com/Julian-Win-Stack/adforge/issues/1896)

## 27. The shop's real product turns into a look-alike within a second

- **What H3 does:** It redraws a product's small parts within about a second of a clip whose last frame is not fixed. A starting picture holding the shop's real product ends as a drawing close to it, whatever the product's size.
- **How we get around it:** A starting picture whose ruling has `real_product: true` tells the Producer to use a fixed last frame made from the real product when the shot allows it (`agents/scene_agent/small_in_frame.py:REAL_PRODUCT_FILM_FACT`, `line`). For a shot that cannot end on a fixed picture, keep the clip 2 to 4 seconds, keep the same side of the product facing the camera, keep it clear of objects passing in front, and keep it large in the frame. The real-product fact accompanies any cut-edge or tiny-product guidance. The tiny-product refusal in section 26 still applies.
- **Which pictures get it:** Code sets the mark on a shop photo fitted by crop or extend when the drawn-product finder finds the product, with the shop photo as its reference (`small_in_frame.measured_real_product`). A pasted picture gets the mark too, as does an edit once code pastes the real product again. An end picture or a closer cut gets the real product pasted again for the fixed last frame. If code cannot find the new copy in an edit or end picture, it keeps the model's drawing and tells the Producer (`agents/scene_agent/real_product_again.py`, `close_frame._pasted_again`, spec #1640 part 8).
- **Proof:** In the real-product prototype (spec #1640 part 9), unpinned clips kept the product in 0 of 2. Clips pinned to a close last frame made from the real product kept it in 6 of 6, then 8 of 10 in a later round. Under the blanket refusal, many shots that could not use an end picture fell back to drawing the product.
- **Status:** Told to the Producer. A changed product in the new unpinned clips Julian grades is evidence to bring back the refusal. [ADR 0046](adr/0046-advise-a-fixed-last-frame-for-the-real-product.md) supersedes ADR 0034.

The check's verdict and its own words reach the Producer for a pasted starting picture,
edit or end picture. A product flag on a pasted starting picture also brings the usual
guidance for drawing the product next (#1879).

## 28. It draws a glint on a gemstone as a star burst

- **What H3 does:** A glint, sparkle or flash asked for on a gemstone comes out as a white star burst that covers the stone. Light that passes softly over the stone keeps it in view. Moving light on smooth gold, glass, copper or pearl, and on the background, looks fine.
- **How we get around it:** The `actions` box of the `film` form tells the Producer this fact with its reason, and that the shop owner's words decide when they ask for a sparkle (`agents/one_agent_filming.py:FILM_ACTIONS_HELP`). The product-shot playbook keeps its moving-light tips word for word. No check, no refusal, no code that edits a film request.
- **Proof:** Julian, Dec 21 2026, on a live ring ad: "at 9 seconds of this ad, there was a very shiny light. it is not good and so artifical". The request said the sun "glints on the gold branches then the marquise facets"; a second clip of the same ring ("a natural glint crosses the marquise") had the same star burst. Refilmed with only the light words changed ("a soft band of morning sun drifts slowly across the resting hand, passes over the ring and moves on"), Julian: "the new clip looks right." 12 of 231 film requests in 31 live chats since Dec 18 used a flash word.
- **Status:** Told in the film form; no check, no refusal; filming-off proof on 2 jewelry chats pending.

## 29. It turns the product to a side it never saw, and finishes half-done movements

- **What H3 does:** When the request doesn't say which way the product faces, H3 can turn it, or the body wearing it, and make up the side the picture didn't show. It also finishes what it finds half done: a lifted heel or "a shift of weight" in the request became a step or a pivot 2 of 2 times.
- **How we get around it:**
  - Before every film request the Producer is told to say which way the product faces and that it stays, and, when the clip ends on a pinned picture, to choose movement with no end position (`jobs/picture_rules.py:BEFORE_FILM_FACT`).
  - In a clothes ad's close shot of a detail the person stands there and the body under the detail faces the camera, in the picture and in the request. The fabric in a breeze, something behind and the camera move. Ending on a closer crop is advice, with its cost (`jobs/clothes_ad_notes.py`). Before filming, only a shot whose plan says it ends on an end picture is told this (`jobs/picture_rules.py:CLOTHES_AD_STAY_IN_PLACE`); a shot saved before the plan asked that keeps the earlier note, which has the advice in it. Told before every shot, it froze a walking person in the middle of a step (spec #2194).
  - Where an end picture fits in a clothes ad: only where the person stays in place, with a camera move or a movement that has no end position, such as fabric in a breeze. Not on walking, stairs, a turn or a whole-body action. Each shot of the plan answers this in its "ends on an end picture" box (`jobs/clothes_ad_notes.py:END_PICTURE_WHEN`).
  - Fine texture (an open or fine weave, a small pattern) goes soft while the body wearing it moves, and filming the shot again did not bring it back (one lace garment, 3 takes in a row, Dec 31 2026). So the clip check does not fail a clothes ad's shot for it when the shot is marked wide and does not end on an end picture. Shape, parts, colour and an extra or missing piece still fail there, and a close or detail shot is still checked for texture (`jobs/clip_judge.py:excuses_soft_texture`).
  - A person must still look alive, for every product: hair, hands and wind in the clothes show on film; breathing and slowly drifting light do not. The light-or-background-only rule for a pinned move, and its default movement, never reached a shot with a listed person; they no longer apply to a shot with only a hand in it either (`agents/one_agent_filming.py:FilmScene`).
  - After filming, the clip judge asks whether the product turned to a side its pictures don't show, and when (`jobs/clip_judge.py:TURN_CHECK`). A yes fails nothing: the Producer gets one picture with that second enlarged beside the starting and end pictures, and decides (`agents/scene_agent/turn_sheet.py`).
- **Proof:** Dec 31 2026, one lace garment, one take each. With the facing and "the feet stay" in the request, no turn in 6 of 6 takes. With an end picture as well, the feet and the lace held in 4 of 4. The cost of an end picture: the last half second goes nearly still, and someone crossing behind may never come out the other side. The question flagged the turned clip (1.2 s) and not the still one, one ask each.
- **Status:** Told, and flagged; never a fail or a refusal. Tested on one product only.

## How to fix a failed clip (Julian, R11)

- The Producer reads the check's findings and can try a bigger view of the product, a different framing or a different picture. It isn't told to make the action smaller: that shrank a walk until the person stood frozen in the middle of a step. A changed scene still serves the same purpose (`agents/one_agent_filming.py:finished`).
- For an owner's change, `film` asks why the result will differ if a finished take of the same scene used that starting picture. The Producer can use a new picture or fill `same_picture_reason` and film again. Asking uses no try. (#1785.)
- The picture and film results report the current run's budgets (`agents/scene_agent/lifecycle.py:tries_used`). An owner note opens a new run with fresh tries.
- **End picture cases:** use an edited picture for an exact ending the idea calls for, such as a page-backed result where the product touched. To hold the product still or land on a readable label, use a previewed crop for a pinned move. For drift during action, try a bigger product, a shorter clip or a still product with a moving camera.
- After each failed clip, the agent gets that try's starting picture back with its frames.

Evidence (R11 p03, p05 clip 4301, p09 clip 4239): the same picture retried failed 5 of 6 times; a new picture fixed 4 of 6.

## Tried and dropped

- **Before-filming move check:** dropped with #651. It passed 68 of 68 checks on real baseline-2 runs and never fired. It judged the planned move, but H3 invented its own: both Crocs s3 pictures kept the strap behind the ankle, while the clip swung it through the ankle and back. Replaced by PASS_THROUGH on the made clip.
- **Several shots in one clip:** parts got lost at each cut.
- **"The camera stays still" for B-roll:** the real fault was the forced zoom. (Talking scenes have item 18's steady phone.)
- **Fixed phone line "the side facing the camera stays toward the camera":** replaced by the side rule, as recorded in the earlier prompt forms.
- **Reference mode (example pictures) for every clip:** it redrew the product in every clip.
- **Page photos with no drawn starting picture (round 7):** backgrounds leaked and parts were invented.
- **A drawn side picture for every product:** 4 drawings were wrong.
- **One "priority line" leading a retry:** fixed the brush's back, then a second brush appeared.
- **HeyGen for talking scenes:** H3 speaks the line itself (ADR 0012).
- **Spelling the label's letters to H3:** Julian: "letters spelled out doesn't really work".
- **A picture gate on label size** (product a third of the picture's height): failed 43 of 63 pictures, and a product in use can't meet it. Replaced by the label rule (item 9).
- **Code refusals of slow, announcer or delivery words, and of re-filming a judge-failed picture pair:** never fired on a real plan or clip, so deleted; the instructions stay.
- **Holding her body still** to stop flips or bends: replaced by the product lock and `product_move` (items 2, 3, 17).

## Still unsolved

- **Hands:** the brush swaps hands (hand round 1, wetbrush v5).
- **Letters drift** on lettered products (item 9).
- **Hair tools and brushes** still move like AI. Tools the hair wraps around (round brushes, volumizers, curlers) no longer film the wrapping: she shows the after hair, clearly different from earlier scenes (`jobs/picture_rules.py:HAIR_TOOL_RULE`, round 13 retest). Not proven yet.
- **Dreamfarm Garject** failed every round. Set aside: "even creatify fails this".

## Sources

- Julian's grades: `runs/round-*/julian-grades/` and `runs/hand-rounds/` in the project files.
- Decisions: `decisions/` in the project files.
- In this repo: `docs/lessons.md`, `docs/creatify-ad-lessons.md` §2, `docs/adr/0011`, `docs/adr/0012`, `docs/adr/0012-legacy/`.
