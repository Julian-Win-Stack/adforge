# How it works, part by part

The [README](../README.md) gives the overview. [CONTEXT.md](../CONTEXT.md) defines the terms.
One Producer handles every chat. Saved conversations still show their cards, versions and finished ads. The Producer handles new messages in those chats. [Producer](../backend/agents/producer.py) · [Decision](adr/0024-one-agent-makes-the-whole-ad.md)

## One agent, from product link to finished ad

1. **Read the page and agree on an idea.** A single link can start the page read before
   the Producer's first model turn. The first reply gives the owner questions they can
   answer while the page's photos and the rest of the evidence are gathered. Two to five links
   from one site can start a comparison first. The Producer sees numbered library sheets and
   watched video moments, offers the Ideas card, and waits for the owner's go. Product facts
   come from the page and the owner. An attached reference ad can supply the hook, scene order
   and pace when the owner asks to follow it. The first page tool that brings the page into the
   conversation carries the planning tips. [Page intake](../backend/agents/producer_page.py) · [First reply](../backend/agents/first_reply.py) · [Product comparison](../backend/agents/producer_comparison.py) · [Reference ads](../backend/agents/producer_reference_ads.py) · [Ideas card](../backend/agents/plan_card.py)
2. **Save the plan.** The Producer writes the idea sentence and the purpose of each scene.
   The Producer chooses one look for the ad’s light, place, colours and movement from its
   feeling and the product. The app adds the saved look verbatim to drawn picture
   requests and shows it in the words-page answer. Fitting a shop photo follows its
   own instructions to preserve its original pixels. Changing the look guides new work and
   keeps existing footage available. The plan keeps the cast, product choices and a music
   brief that opens with the ad’s feeling. Each scene has its own action, duration, visible
   people, speaker and starting reference. A speaker outside the visible cast is heard off camera.
   Code derives the older scene labels used by the edit and cards. The plan answer names the
   key moment scene and repeats its purpose. For an approved Ideas card choice with someone
   on screen, the plan names whose face shows the feeling at that moment. The person must be
   in the cast and visible in the filmed scene. An idea about the product can say "no one."
   The owner can ask for hands only, a hidden face or no people in the chat. A replan carries
   the same scene and face through a reorder and checks the choice again if the scene or
   visible person changes.
   Each cast member has a planned age, style, voice and whether they wear the product, with
   an original shop photo as a worn reference when available. When showing the plan, the
   Producer names each cast member's gender, age and style.
   The plan tool returns its warnings, four questions for the Producer's review and any tips
   the chat has yet to receive. A first plan needs no second go, because the Ideas card's go
   covers it: the Producer tells the owner the plan and starts making it, and code removes a go
   ask from that reply ([Second go](../backend/agents/second_go.py)). A replan of an approved ad
   waits for a new go. [Plan tools](../backend/agents/plan_tools.py) · [Plan form](../backend/jobs/plan_form.py) · [Cast](../backend/jobs/cast.py) · [Look](../backend/jobs/scene_look.py)
3. **Make pictures in parallel.** The Producer uses `create_person` with each visible cast
   member's name to draw their portrait or save an owner photo. A cast member who wears the
   product gets a whole-person picture at eye level. The tool includes their age, a worn
   shop photo when selected for fit, and product photos for design. The Producer calls
   `draw_scene_picture`
   with the scene, its own description and any specific references. The tool adds saved
   product references and every visible cast member's saved picture, then reports the picture
   check. Pick each visible person who wears the product to draw even a close or cropped shot
   from their saved picture. The tool labels those references with their gender and age.
   `use_shop_photo` fits original shop pixels. A shop photo needs at least 600 real pixels
   across the fitted frame to start a scene, unless the owner asks for that photo as the shot.
   Photos below the line can still be drawing references. `edit_scene_picture`,
   `make_end_picture` and `show_close_frame` handle a single change, an exact ending and a
   previewed crop. References
   can come from earlier pictures in the same chat. `set_owner_part` lets several scenes share
   one checked drawing of a part the owner describes. [Draw and run records](../backend/agents/one_agent_scenes.py) · [Shop photos and frames](../backend/agents/one_agent_pictures.py) · [Portraits](../backend/agents/producer_person.py) · [Owner parts](../backend/jobs/owner_parts.py)
4. **Film and decide.** `film` queues H3 with a starting picture, optionally with a pinned
   ending or crop, or with example pictures. A watched moment of a video the owner sent goes with the examples; the shop's page videos are for watching only and never reach filming.
   Code adds product, reference and speech lines using the planned speaker's voice.
   The same Producer gets the clip's
   frames, check findings and words heard. It has up to two filmed tries as written, then two
   for a different scene that serves the same purpose. It can `keep_clip` with a finding and
   the clean seconds or `give_up` with a reason and an alternative. While tries remain and
   the latest try produced a clip, giving up without an earlier clip requires a different
   starting picture or scene description on try three or four. A failed scene can prompt
   a change to the whole ad. [Filming](../backend/agents/one_agent_filming.py) · [Clip judge](../backend/jobs/clip_judge.py)
   A flawed clip's clean stretch must be within half a second of the planned length while
   tries remain, except when the owner asked for a remake and the Producer keeps the earlier take.
5. **Edit and join.** The last settled scene triggers editing and sound tips when they are
   still due. A plan made entirely of text or already-kept footage can enter editing on save.
   The Producer sets cut windows, makes or reuses the music, saves a words page and joins.
   When it keeps the key-moment clip, it marks where the moment happens inside that clip.
   The cut must show at least one second of the marked moment, or all of a shorter moment.
   Beat fitting preserves that range and the join checks the final cut. If a replan names a
   different key moment with footage already kept, the Producer marks it with `set_cut_windows`.
   At least half the planned video scenes, rounded up, must play a kept clip. The count comes
   from the saved plan and updates when the owner changes it. Text-only scenes and the end
   card are outside the count. For older ads without a saved count the join works as before.
   If the join is refused, the Producer sees the number of clips and remaining tries and can
   film replacement shots or report what could not be filmed and offer an alternative.
   The join keeps cuts inside any saved clean stretch. A requested window and a beat-fitted
   cut need at least two seconds, or one and a half for the opening scene. Short lines can
   play for less. Both editing tools explain changes to a requested window or a short scene.
   When a video is shown, the owner hears once per length if a filmed scene plays more than
   a second shorter than planned.
   Captions use the script with timings from the words heard in the clip. The first join is
   held for the Producer's look at the whole ad against the saved idea. It can change cuts or
   words, or spend remaining scene tries and join again. The first delivery is one video. The
   owner gets the revised join if it worked. Otherwise they get the first join. The Producer
   tells them what changed. [Cut windows](../backend/agents/producer_cuts.py) · [Words page](../backend/agents/producer_words.py) · [Join and first review](../backend/agents/producer_versions.py)
6. **Handle a follow-up.** The owner can choose a saved version, ask about a scene, or send
   words and photos naming what to change. The Producer files filmable requests through
   `file_scene_change`, carries the owner's exact words from the saved message and starts
   the needed scene work. A change has a separate count on each affected scene. The owner
   can pause: queued steps are cancelled, and a running step stops before its next paid request, keeping what it already made. [Asked changes](#asked-changes) · [Scene version picker](../backend/jobs/card_versions.py) · [Pause](../backend/agents/pause.py)

The first making step anchors a run. Later making calls attach their own steps to that run.
The scene's attempts, checked pictures and kept clip are saved independently. Every finished
or failed background step can wake the Producer while others run. Results that arrive during
its turn are combined on the next turn. The step returns text and pictures to the Producer;
the owner-facing chat and cards read their existing saved signals and attachments.
[Step worker](../backend/agents/tasks.py) · [Conversation loop](../backend/agents/loop.py) · [Scene cards](../backend/chat/api.py)

The app builds the note from saved state and sends it once at the end of the Producer's input.
Its three parts are IDEA and cast, SCENES, and NOW when work is active. Each ad has its own
saved idea and scene list, even if the owner suggests another idea in chat. The note marks
the key moment alongside its scene and gives the
Producer the scene state, findings and current work without repeating the full playbooks.
[Note](../backend/agents/one_agent_note.py) · [Snapshot](../backend/agents/snapshot.py) · [Fold](../backend/agents/fold.py)

## Accounts

Every API call needs a signed-in account (a session cookie) or, for scripts on the machine, the machine key; without either the API answers 401. A session or folder belongs to the account that made it, and a copy to whoever copied it. A shop owner gets 404 for anyone else's session, its messages, scenes, plan cards and jobs; staff see them all. Folder names are unique per account. Accounts come only from invites (`backend/accounts/api.py`, `backend/accounts/auth.py`, `backend/chat/api.py:_visible_sessions`).

## Shared tools and behavior

- **Reading the page.** When the owner sends one link in a chat without a product, the app begins reading it before the Producer takes a turn. Once the full page is back and the page check passes, a fast text model writes the Producer's first reply while the marked screenshot and shop record can still be on the way. The same answer gives the chat a short product name, which replaces the name taken from the owner's first words but never a name the owner typed or a copy's name (`backend/agents/first_reply.py:_finish`, `backend/chat/waiting_messages.py:name_if_automatic`). A pasted page and a chat with an existing product follow their usual paths. The Product card and the page's video watch run separately. A finished watch gives the next Producer turn its moments, transcript and numbered look frames without starting another turn. If the owner says to go first, planning waits up to the watcher's answer limit and carries on with the material available if the watch fails (`backend/agents/page_video_watch.py`). ElevenLabs transcribes page and owner videos with word times. The watcher sees time-labelled sheets at five frames per second and gets each part's transcript on the clip judge's GPT route (`backend/jobs/watcher.py`). The watcher can carry on when transcription fails and records the failure for the developer. A page that can't be read can be pasted in the page panel. ([why](why/read-the-page.md))
- **Page photos.** Face notes the picker could not supply run together, and so do labels that need a separate call. Each group runs up to three calls at once. Photos and library entries are saved in page order, and the Ideas card waits for them (`backend/jobs/work.py:save_photos`, `backend/jobs/library_items.py:add_kept_photos`).
- **Product page text.** A model marks numbered text blocks as distractions or buyers' words. Code keeps the remaining words in page order and appends prices and declared product data. Each structured data block is read through its first JSON value, even when text follows it. Firecrawl's product record supplies prices when it has them. Otherwise declarations for the selected page supply an unambiguous price or separate exact prices labelled with the shop's option names. A sale deadline comes from the page's visible words or the owner. Reviews and shopper Q&A reach the Producer separately. Linked and pasted pages use the same filter. When the filter fails, the raw page text is kept and a developer notice records why (`backend/jobs/page_text.py:filter_page`).
- **Product option and colour labels.** A model choosing from an existing list answers with a number. The app uses the listed name for photo labels and the plan card, including punctuation and emoji (`backend/jobs/choice_numbers.py`).
- **Comparing product pages.** When a message has two to five links from one site and the chat has no product or earlier comparison, the app starts comparing before the Producer takes a turn. The waiting bubble says the pages are being compared. The tool reads each link through Firecrawl's shared limits and shows its text, buying facts and numbered sheets of up to eight declared photos. It reports links it cannot read. If the owner asked the Producer to choose, it says which product it picked and why in the turn that starts reading the chosen page. The read checks the saved page answer while Firecrawl fetches the marked screenshot and product record. A failed check triggers a fresh page read. The Ideas card follows after the photos are ready. All ads in the chat use the chosen product (`backend/agents/producer_comparison.py`, `backend/agents/producer_page.py`, `backend/jobs/work.py`).
- **Product photos.** The picker keeps the pictures that sell what's on the page, wherever they appear, including the main photo, bundles sold on the page and every version the page offers. It drops distractions such as cross-sells, pop-ups, logos and icons. It adds distinct photos from the shop's own gallery and names options from the page's choosers (`backend/jobs/photos.py`).
- **The Producer's page view.** The page answer gives the text, video moments and transcripts, and the current library on sheets of up to four numbered pictures. `see_page` refreshes the library and can start at a later library number. A picture budget keeps the latest library in view during long conversations. ([ADR 0018](adr/0018-show-the-producer-the-product-library.md))
- **Reference ad.** When the owner attaches a video and asks for an ad like it, the Producer calls `break_down_reference_ad` after reading the product page. Code measures the cuts and length, transcribes the speech and shows the labelling model time-labelled frames from every shot on up to 25 sheets. The Producer sees the written breakdown until a new ad has its plan saved. The plan follows the reference's type of hook, shot order and pace, the kinds of words on screen and who speaks. It uses this product's own facts (`backend/agents/producer_reference_ads.py`, `backend/jobs/reference_shots.py`, `backend/jobs/reference_ads.py`, `backend/agents/snapshot.py`).
- **Ideas and go.** The first reply says what the product is and asks any questions that the page and the owner's messages leave open, with the Producer's pick for each. After it reads the full evidence, the Producer shows the Ideas card with three ideas, its recommendation and any questions still open or raised by the photos and the full page. Each idea lists its shots, each as long as its action takes at real speed, and the app adds the end card to work out the idea's length, 15 to 30 seconds. The card's length step offers the length the selected idea needs as the Producer's pick, with 15 and 30 seconds as other choices. No answer means each idea's own length, and the card keeps any length the owner already gave. Without an owner's length, each saved plan keeps its own length from 15 to 30 seconds (`backend/agents/plan_card.py:OneAgentShowPlanCard`, `backend/agents/plan_tools.py:_SavedPlan.save_plan`). The card uses any answers the owner typed in the meantime. When the early reply is skipped or fails, the card asks all the questions. It asks which price is live when the page is unclear, recommends which version to show when the shop sells several, and asks before using a deadline the page's visible words don't state. Its state includes today's date to assess offers (`backend/agents/producer.py`, `backend/agents/snapshot.py`). In a gift season (Christmas: November 1 to December 24) that state also tells it to make one of the three ideas a gift moment, someone giving the product to a person they love, and to make it the pick when people often give the product as a present; any other pick says why the gift idea isn't it. It names a gift box, wrap, note or delivery date only when the page states one (`backend/agents/gift_season.py`). When the owner asks to follow an attached reference ad, the Producer recommends the reference idea alongside two original ideas and says how any unavailable shots will change. The owner can pick an Idea, use all the Producer's recommendations, or give an idea of their own. The Producer waits for the go before it plans or makes anything. Once the owner says go, the Producer decides the rest and only asks again if it cannot continue. The card only starts new ads, so while an ad the owner said go to has a plan or anything made, no finished video and work in the last 30 minutes, a new card is refused and an open one is closed and can't be answered; changes to an ad being made go through its plan (`backend/agents/ads_in_making.py`).
- **People and feeling.** The Ideas card saves who appears, what they do with the product, any spoken lines, and the feeling each idea should leave. The Producer reads those details when the owner chooses an idea and carries them into the idea sentence it saves with the plan. The owner's card still shows the usual idea summary. [Ideas card](../backend/agents/plan_card.py) · [Plan tool](../backend/agents/plan_tools.py)
- **Product options.** When photos carry option tags, the Ideas card offers photographed versions or an “all” choice. Details such as pack count and clothing size can stay in the choice's words when they leave the product's appearance unchanged. Saving a plan requires a usable shop photo of the selected version when the usable photos show other tagged versions. The refusal names the photographed versions and asks for a current photo if the shop no longer offers any of them. An earlier draft keeps its saved option when the Producer edits one of its scenes. [Ideas card](../backend/agents/plan_card.py) · [Plan validation](../backend/jobs/plan_checks.py)
- **Plan checks.** The plan tools check timing, the library and scene choices together. `run_planning_checks` reports unsupported claims and length findings without editing the ad. The same tool can check the visible words page. The filming tool enforces the service's clip and speech limits. [Planning checks](../backend/agents/producer_scenes.py) · [Fact sources](adr/0002-facts-come-only-from-the-page-and-the-user.md)
- **Live clips.** A scene opened in the ads panel fetches saved clips while a scene works, including between chat messages (`frontend/src/sceneWork.ts`). The card shows the clip's number and marks it Checking, then Redoing with the check's reason if it fails. The clip the scene uses is marked Kept. Earlier clips stay available to watch with their verdicts (`backend/jobs/card_versions.py`).
- **Ads panel.** The right side holds one tab per ad. **Your ads** opens the scene cards as soon as the ad has scene work, before the first delivery (`frontend/src/AdsPanel.tsx`, `Chat.tsx:Chat`). A finished ad shows its newest video, Download, its earlier videos and a bar with a button per scene. A press plays the ad from that scene and opens it, to preview and swap versions and write a note. Add moves a note, with its files, into one list for the whole chat in the message box ("3 scene notes"), where a note can be changed or removed; the one send sends every note, one "Ad 2, scene 3: ..." line each, with the typed words and replies (`sceneWork.ts:useSceneWork`, `Composer.tsx:Composer`, `scenes.ts:notesMessage`). The panel opens by itself when an ad finishes while the chat is open, and on a scene of an unfinished ad when a notice's clip link, a suggested note or the tries card asks the owner about it. In the chat, a finished video is a small card that opens the panel (`FinishedAd.tsx:AdReady`). Under 1100px wide the panel covers the chat.
- **Waiting messages.** An owner can remove a waiting message. They can edit its text while it waits if it has no passages or marked fixes. Editing keeps its attachments. Removing a message takes its files out of the chat and leaves the other file numbers in place. The chat title follows its first text unless the owner renamed it (`backend/chat/waiting_messages.py`).
- **Replies to a passage.** The owner can comment on selected words from a Producer message or Ideas card. The Producer reads each selected passage with its source and the owner's comment. Quote checks and other readers get the owner's words alone (`backend/chat/api.py:session_messages`, `backend/chat/messages.py:as_read`).
- **Marked video fixes.** Before the Producer reads a fixes message, the worker makes and keeps the frame at each marked moment and one close-up per box. It uses the saved video version, groups the owner's exact words by the cuts that were playing, and shows the whole picture, close-ups and owner photos in that order. The chat gains the whole picture's URL when it is ready. If a picture cannot be made, the worker records a developer notice and still reads the fix. Marked pictures share the Producer's picture budget. The Producer can reopen them with `see` using the owner message number and, optionally, the fix number. [Preparation and labels](../backend/chat/marked_fix_pictures.py) · [Drawing](../backend/jobs/marked_frames.py) · [Reopening](../backend/agents/see.py)
- **See.** The Producer calls `see` for an individual picture, clip, scene version, try, presenter, place or library view. Pictures and time-labelled frame sheets reach the Producer's own turn. The waiting bubble identifies which media the Producer is looking at. A picture budget keeps the latest direct answer and library view in sight, then keeps older pictures newest first. ([ADR 0021](adr/0021-producer-sees-media-directly.md))
- **Fold.** After a turn uses more than half the model's window, the app hides the oldest batch of pictures and keeps the full answers with directions for seeing them again. The latest library sheets, latest look and fresh background results keep their pictures. Once there are no older pictures left to hide, the oldest tool answers fold to one line each. The app saves the decision when it keeps the turn and retains the original answers and pictures (`backend/agents/fold.py:fold_if_past`).
- **Picture progress.** When an owner-requested picture or a scene's starting picture will be shown in chat, a frame with the finished picture's dimensions appears while it is drawn. The fill percentage estimates progress from elapsed time and the usual draw time. Successful pictures replace their frames as they arrive. A failed drawing's frame fades out. [Progress reporting](../backend/chat/picture_progress.py) · [Progress frame](../frontend/src/PictureProgress.tsx) · [Recordings](screenshots/picture-progress/README.md)
- **Pictures in chat.** The Producer can make a picture without starting an ad. It uses numbered chat pictures whole, including the owner's photos and pictures it already posted. When the owner asks for a picture on its own, it uses medium quality at the usual size to shorten the wait. Pictures made for an ad use high quality. If the product has a library, the Producer also checks, labels and keeps the new picture there (`backend/agents/producer_pictures.py:MakePicture.run`, `backend/jobs/made_pictures.py:make_picture`).
- **Messages during work.** The chat saves the owner's message right away and marks it waiting until the Producer gathers it for its next model call. Scene steps can keep running while the Producer answers the owner. The Producer reads everything in the order it happened to it: a message, note or step result it hasn't been given yet comes after its own last reply and tool calls, and a message that arrived during a turn carries a line saying that turn didn't see it (`backend/agents/loop.py:_in_the_order_given`). [Message intake](../backend/chat/api.py) · [Producer loop](../backend/agents/loop.py)
- **Versions.** Every try is kept. The producer or the user can put any version back. If the voice or presenter has changed, the producer asks before refilming the old version (`backend/agents/version_refilms.py`).
- **Make a copy.** A chat with nothing being made can be copied whole, rows and history included, so notes can be tried on the copy while the original stays as it was. Files are shared, not duplicated (`backend/chat/session_copy.py`).
- **Delete.** The sidebar can hide a session or hide all the sessions in a folder together. Active work must finish first. A video watch waiting in a paused session stays queued and cannot start while the session is hidden. Rows, files and costs are kept, and the admin can restore the session by clearing its deletion time (`frontend/src/SessionList.tsx`, `backend/chat/api.py:session`, `backend/chat/api.py:folder`, `backend/chat/admin.py:SessionAdmin`).
- **Approval and pause.** The Ideas card records the owner's go before making the first ad. Voice changes and refilming saved versions can require separate approval. Pause cuts the Producer's turn in flight (a [Cut turn](../CONTEXT.md): its reply and unstarted calls are thrown away) and cancels queued scene steps; a running step finishes the paid request in flight and starts no further one (`backend/agents/pause.py:stop_before_paid_work`). Nothing starts the Producer until the owner writes. The Producer drops a whole ad with `drop_ad`, and brings it back with `bring_back_ad`, only on the owner's words, which code finds as whole sentences of a message they typed after the ad started (or after the drop). [Cut turns](../backend/agents/cut.py) · [Pause](../backend/agents/pause.py) · [Dropped ads](../backend/agents/dropped_ads.py) · [Voice changes](../backend/agents/voice_changes.py) · [Restoring versions](../backend/agents/version_refilms.py)
- **Waiting bubble.** The chat reports the current step and names the ad and scene when applicable. After the first reply it shows ideas being written until the Ideas card appears or the Producer stops. The owner can send a message while work runs. [Step lines](../backend/jobs/step_lines.py) · [Message poll](../backend/chat/api.py)
- **What the app can't do.** The producer is told the app's limits (`docs/limitations.md`) and the video model's hard limits (`docs/h3-limits.md`), so it says "can't, because" and offers what can be done before any paid call.
- **Hard list.** Code refuses another product's page mid-ad, a page's how-to photo sent to the picture model, and the video API's limits (`backend/agents/hard_list.py`).
- **Notices.** Every fallback or failure posts a notice written by code, not the producer. The user sees only what they must act on; the rest goes to the developer record and Sentry (`backend/jobs/notices.py`). When an AI safety filter blocks a step the ad can't do without, the ad stops and says why.
- **Shared limits.** Calls to the picture model, Firecrawl and transcription wait in one line across workers, under each account's limits (`backend/gateway/service_limits.py`).
- **Cut windows.** `set_cut_windows` saves the start and length to use from a scene's current clip. It returns the source seconds, where each cut lands in the ad, and when the end card starts. Speech keeps whole words and the usual silence trims inside the window. In an all-music ad the start stays fixed and the end follows the closest beat that fits inside the clip. A replacement clip uses the usual cut and the Producer is told its old window cleared. Only joining the ad renders the choices (`backend/agents/producer_cuts.py`, `backend/jobs/work.py:ad_timeline`).
- **Words page.** After the scene clips and music are ready, the Producer sets any cut windows and saves one HTML page per ad with `write_words_page`. It names the library's images, shipped fonts, and any retained shop logo and brand colours. The sandboxed Chromium renderer has access to those assets and refuses scripts and outside requests. It renders a transparent layer on the cut timeline and returns sample frames. Timing can name cut boundaries or the final end-card stretch. Changing a cut moves anything tied to it. A new page needs a new join. The fact check reads the page's visible DOM text on the current cut timeline and reports claims that lack support, leaving edits to the Producer (`backend/agents/producer_words.py`, `backend/jobs/ad_words.py`, `backend/jobs/words_page.py`).
- **Words and end-card review.** The Producer can leave a filmed shot without words or speech. Its words-page answer shows the saved idea and look, then names colours read from a product photo visible on the end card or, if needed, a product photo selected on the same ad’s plan. It ignores near-white studio backgrounds. The shop website colours follow and are the fallback if the product colours cannot be read. The edit playbook keeps words and end-card parts between 285 and 1540 pixels from the top. Editing starts with an editable HTML example filled from the ad's product photo, colours, name, price, and shop record. The Producer can edit or discard it. The words-page tool returns the held end card, a first-second strip, a product close-up, and previews of text as it lands over the source clip frames. It checks visible text, entrance animation, the end card's library product photo and its price when the plan or shop record gives one. The browser also measures parts arriving together, the ground and its contrast with the product, the product picture's edge and scale, and a missing ground or blank opening. At the next join, older saved layers receive these checks on their existing timeline while the media and saved readable text stay the same. Findings still present at the join appear in the developer record. The end card defaults to 2.4 seconds for ads planned at 20 seconds or less and accepts 2 to 2.5 seconds. Longer ads default to 3 seconds and accept 2 to 4. Adjust cut windows if the edit needs more time.
- **Only-text scenes.** The Producer can make a new scene without video when the owner asks for one, using their request from the chat. Otherwise it puts words over footage or on the end card. Saved text-only scenes can still be edited and joined. The plan sets the cut's length, and the timeline reports it as having no clip. At the join FFmpeg provides a plain backdrop, the words page draws the text and any background, and the instrumental music continues. Changing the text saves an updated words page and runs the join again (`backend/jobs/work.py:ad_timeline`, `backend/jobs/assembly.py:join`).
- **Assembly.** Each speaking or voice-over cut keeps its clip's sound, is cut half a second after its last word, and gets captions timed from its transcript. Music-only cuts mute their clips and use the planned lengths. If every cut is music-only, the clips follow the beats closest to those lengths (`backend/jobs/work.py:ad_timeline`). The ad's planned mood gives the instrumental music its direction. The music model writes a whole song, about two minutes long, whatever length is asked, and the whole song is kept (`backend/gateway/gateway.py:make_music`). The ad plays the song's opening, then joins the song's own ending onto it so the final hit lands on the end card's first frame (see **Join timing and music**). Beats are read only as far as the ad reaches. When an existing track is too short for a music-only edit or a words page, it repeats through the end, fading out at the ad's end, and the developer is told. FFmpeg joins clips, adds a plain end-card stretch, then puts the transparent words-page layer below the spoken captions. On ads without a page, code draws scene overlays and the 3-second end card: its parts (`backend/jobs/card_parts.py`: product photo, headline, price with any old price and "% off" badge, sale end date, small line, shop line, extra line, second photo, logo), each shown or hidden, sized and ordered as the job's record says, laid out inside the safe area by `assembly.end_card_layout`, in the accent colour and the Inter font kept in `backend/jobs/fonts/`, each part of words popping in. Until something sets the record, the card is the product's name, the plan's price and line, and the link's website (`work.end_card_parts`). Music starts at 0.2 while someone talks and 0.9 wherever no one does for half a second or more, including between lines and on the end card. The join tool (`assemble_ad`) can set and save both levels for the ad or choose another level for a stretch of the finished timeline. Later joins keep the saved mix, and a reset restores the starting levels. Every join answer gives the levels used. The music transitions over 0.2 s just before the voice and over 0.5 s after it, timed from the words heard in each clip (`assembly.py:speech_times`, `music_level`). A scene with sound and no timed words uses the speaking level throughout. The photo is a page photo with no stranger's face; when every photo shows one, a page photo cropped to the product at the side picker's box, with no face in the crop (`backend/jobs/work.py:end_card_photo`).
- **Loudness.** FFmpeg measures the audio kept from each speaking clip and brings the voices to the median level of those clips, with up to 12 dB of gain for a quiet clip. After mixing speech and music at the selected levels, it measures the whole soundtrack and normalizes it to -14 LUFS integrated. The limiter targets -1.5 dBTP before AAC encoding. FFmpeg checks the finished file for loudness and the -1 dBTP peak ceiling, and measures any corrected encode again. If it cannot get both levels, it keeps the closest measured mix within the peak ceiling or falls back to the original mix, with a developer notice. A join renders versions saved before mastering once with the new audio steps (`backend/jobs/assembly.py`, `backend/jobs/audio_loudness.py`).
- **Join timing and music.** FFmpeg uses a bounded hold for each clip's last frame. The words layer and the clips share one frame clock, so a covered end card starts on the first frame after the last shot. The music model gets the full brief from the plan or `create_music`, including the length, tempo, instruments, musical structure and what to avoid (`backend/jobs/assembly.py:join`, `backend/jobs/work.py:music_prompt`). **Music ending (#1180).** The song's final hit (the attack of its last decay to silence) is found once and saved with the music. The hit plays on the end card's first frame, or on the first later beat that leaves no more than 0.5 s of silence at the end; a ring-out still sounding at the ad's end fades over its last second. The seam where the opening hands over to the ending lies one to four bars before the hit, on a beat of both pieces where their sound matches best (50 ms crossfade), or at the quietest match 2 to 8 s before the hit when no beats were found (250 ms crossfade); a seam on a scene cut is preferred and one inside a spoken word is never used. A track with no usable ending (it fades out, stops while playing, or its ending comes too soon) fades out as before, with a developer notice (`music_ending_not_found`). The join answer says how the music ended (`backend/jobs/music_ending.py`, `backend/jobs/beats.py:music_join`, `assembly.py:music_graph`).
- **Full-screen photos on the words page.** The browser draws the photo and moving words together, so the checks see both and the join uses the planned stretch. The browser sends each frame straight to a lossless movie encoder. After the first frame, the movie stores changes such as the moving words and reuses the photo pixels that stayed the same. If that encoding reaches the disk limit, the drawing tries the previous PNG encoding within its original budget. This keeps graphics such as moving gradients usable (`backend/jobs/words_page.py:draw_words_draft`).
- **Finished-ad look.** The first join is saved for the Producer. It calls `see` with the ad number for time-labelled four-frame sheets and a list of cuts. It can fix words or cuts and join once more. When it replies, the owner gets one video for each ad it has tried to review. The chat shows the revised join if it succeeded, or the first join if it made no change or the review failed. Later joins requested by the owner are shown as soon as they finish (`backend/agents/producer_versions.py:AssembleAd` and `publish_first_joins`).

**How the checks look.** The clip judge's product check is told to describe the product in its reference photos, then in each frame, before its verdict. A product fault (its shape or colour changed, or an extra piece appeared) or something passing through a body or a solid object fails a clip, for first clips and note remakes alike (`backend/jobs/clip_judge.py`). Every clip is transcribed for timing; captions always show the scene's script line. The picture check reports whether the product matches the references and whether the picture breaks physics. For a starting picture it also reports whether the product is visibly ready for the action. It names every wrong part it sees.

## Tips for the Producer

The Producer's system instructions cover the whole chat. Guidance for a specific operation
appears in its tool description or the answer that starts that step.
[Producer instructions](../backend/agents/producer.py) · [Tool guidance](../backend/agents/one_agent_guidance.py)

The Producer gets each file once per chat at the end of the tool reply. A saved plan gives
its findings and four questions before any new tips. When the Producer needs a file again,
it calls `read_tips` with the name. The note's NOW section names the current work and
keeps its short reminders.

| Moment | Tool | Tip files |
| --- | --- | --- |
| The full product page is first shown | `read_page`, `use_photos` or `see_page` | Planning, starting guide, ad examples, choosing the person, product shots, and setting the scene |
| The Ideas card is shown | `show_plan_card` | People when an idea puts someone on screen, and talking scenes when an idea has spoken lines |
| A plan is saved | `write_plan` | Checking, plus any people or talking-scene tips the chat has yet to receive for scenes with a person or a line |
| An edit or addition introduces a new kind of scene | `edit_scene` or `add_scene` | The relevant scene tips the chat has yet to receive |
| The last scene is kept or given up | `keep_clip` or `give_up` | Editing and sound |
| A saved plan or edit leaves every scene ready for editing | `write_plan`, `edit_scene`, `add_scene` or `remove_scene` | Editing and sound |

Replies with full page tips stay whole until a plan is saved. Product-shot and setting
tips can stay in a folded reply during scene work. Checking stays whole during scene work.
Replies carrying people or talking-scene tips stay whole from the Ideas card through the
last filmed scene being kept or given up. Editing and sound stay whole until every ad with
scenes has been shown to the owner. If the owner starts another ad later, the relevant tips
can return in the folded reply while the new ad needs them.
The [tip table](../backend/agents/producer_tips.py) sets these rules.

## Asked changes

An **asked change** is one result the shop owner wants. The producer files a scene note with the
number of an existing asked change or a sentence describing a new result. To link several scenes to
one new change, it uses the same sentence for each scene in one call. Each scene has its own try
count, even if it moves to a different position in the ad.
[Filing tool](../backend/agents/one_agent_changes.py) · [Asked-change records](../backend/agents/asked_changes.py)

- **One try per scene per message.** Combine changes to the same scene in one note. A failed try
  keeps the previous clip. A technical breakdown with no clip leaves the try available in the
  same message. Filming another try after a counted run needs another owner request.
  [Counting and opening an asked-change run](../backend/agents/one_agent_changes.py)
- **Before a repeat films.** The first repeat filing with tries left returns the earlier
  instructions and results. The producer sends a clearly different action, or resends the
  note as it is if the action already differs. If a try failed and tries remain, the producer
  explains what's still wrong and what it tried.
  [`_brief_repeat` and `run_ended`](../backend/agents/asked_changes.py)
- **After three tries by default.** The result of the last try tells the producer the change
  is closed on that scene. If the owner still wants it, the producer says plainly that it
  couldn't make the change, explains what it tried and offers the closest alternative.
  A different result the owner accepts gets its own tries.
  [`ASKED_CHANGE_TRY_LIMIT`](../backend/adforge/settings.py) · [`_closing_guidance`](../backend/agents/asked_changes.py)
- **When one change spans scenes.** A repeat can remake only the scene the owner asks about.
  A scene added later starts at its first try. If one scene closes and the change is still
  wanted, the producer explains which scenes have it, then waits for the owner to choose a
  different shot for that scene, a different approach for all linked scenes, or a return to
  earlier versions. Either filmed choice starts a new asked change. `use_version` restores
  earlier clips that are available for free.
  [`_linked_choices`](../backend/agents/asked_changes.py) · [`UseVersion.run`](../backend/agents/producer_versions.py)
