# AdForge

A chat app that turns a product page link into a finished short UGC video ad. The shop owner talks to the Producer in one place. The Producer reads the page, saves the idea and plan, makes the cast portraits and scenes, and assembles and reviews the ad. It asks for the owner's help when it needs evidence or approval.

## Language

### The conversation

**Account**:
A person's sign-in: their email and a password they chose from an invite. A shop owner's account sees only the sessions and folders it made.

**Staff**:
An account that sees and can act in every session, and makes invites. Scripts on the machine act as the staff account `machine`.

**Staff note**:
A staff account's private text on one session, for faults to fix later. Shop owners and the Producer never see it. It can carry a status set by hand and shown in the chat list. Staff make the statuses themselves (name and colour); the app starts with Fixing, Fixed, Ready to send and Already sent.

**Activity**:
Everything one account did in the app, as rows with a time: what the app already saves (messages, ads, cards) and, from spec #1766 on, visits, clicks, plays, downloads, offer views, sign-ins and link opens. Staff and `machine` are never recorded. Only staff read it.

**Stuck alert**:
One email to staff when a shop owner gets stuck and can't go on alone: the agent stopped, no answer, picked ads very late, the page or product photo not fixed, a failed click or video, the out-of-ads box, our paid account out of money, or a sign-up email that couldn't go (spec #1830). One email per incident, at most 20 a Pacific day. The app being down is told by an outside checker opening the health page instead.

**Visit**:
One unbroken stretch of the app's page being on the person's screen (tab visible). Hiding the tab, closing it or locking the phone ends it; coming back starts a new one.

**Post question**:
The one question a shop owner is asked under each of their first three finished ads, once they have watched it: would you post this ad? Only staff see the answer.

**Shared question**:
The one question a viewer is asked under a shared video from a staff account's session, once it is paused or over: is it good enough to post? Kept per viewer; only staff see the answer.

**Invite**:
A link staff make for one email. Opened once within 14 days, it makes that person's account, or sets a new password on it.

**Shared link**:
A link the shop owner makes for one video the Producer made in their session. Anyone holding it, with no account, can watch and download that exact file, and nothing else. It works until the owner stops sharing or hides the session; sharing again makes a new link.

**Session**:
One chat thread, named and returned to. Holds the whole conversation and every ad made in it.
_Avoid_: Chat, thread, conversation, project

**Folder**:
A named group of sessions in the sidebar. Removing a folder keeps its sessions outside any folder. Deleting it with its sessions hides them together.

**Hidden session**:
A session the owner deleted from the app. Its conversation, ads, files and costs are kept. Clearing its deletion time in the admin restores it.

**Free ads**:
The ads an account that is not staff may start without asking, in total across all its chats and products, while the free ad limit is on (`AD_LIMIT_FROM`). Each account has its own number: a new account starts with 1, accounts made before Dec 21 2026 kept 3 plus any added, and staff change it 1 at a time on People. An ad uses one when it gets its story (an idea accepted for it), and keeps using it when dropped. Fixes and new versions of an ad that already started are free.

**Ask for more ads**:
A shop's one tap, at 0 ads left, that emails staff. It stays open until staff add ads to the account on People; an account has at most one open.

**Founding offer**:
The offer a limited account is shown when it runs out of ads (spec #1544): add a card now, get a month of ads free until launch day, pay one price once on launch day. Its numbers and every word are on the staff Offer page and live on save.
_Avoid_: Plan, subscription, pricing tier

**Card on file**:
A card a shop saved through Stripe for the founding offer, not charged yet. Staff can remove it; a removed card is never charged. After launch a shop with no card pays on a Stripe pay page instead; that keeps a Card that is already paid, with no saved card behind it (blank brand and last 4). A card kept from the **Pay link** for an email with no account **waits** for it: one per email, charged like any other, and it joins the account made later with that email, by invite, sign-up link or the pay link's done page (`accounts/founding_offer.py:take_waiting_card`). Its months, or its paid month, start when it joins.
_Avoid_: Subscription, payment

**Pay link**:
The public page `/pay` (ticket #1989) where anyone adds their card for the founding offer with only their email, no sign-in: the same box a new account sees, plus one email box (`/pay?email=` fills it; a signed-in shop gets none). An email with an account gets that account's own card, pay or retry page; an email with no account gets a waiting card. Back from Stripe, the done page makes the account with one password while none has the email. Staff copy it from People.
_Avoid_: Payment link (Stripe's own product), checkout link

**Month**:
30 days of founding-offer ads: back to back from the card being saved until launch, then one paid month from the payment (the launch-day charge, or paying in the app). A shop that pays in the app after launch gets only the paid month.
_Avoid_: Billing cycle, period

**Launch day**:
The day the app owner opens AdForge to paying customers and presses Charge the cards. Never shown to shops.
_Avoid_: Go-live, release

**Terms version**:
One saved text of the Terms. Every changed save makes a new one; old ones stay as they were, so what a shop agreed to is kept.

**Message**:
One turn in a session, from the user or the producer, or a notice. The only way the user and AdForge communicate.
_Avoid_: Comment, note, activity entry

**Notice**:
What the code records after a fallback or failure, or tells the user they can act on. Its kind decides who sees it. The chat shows what the user must act on or a reply to what they just did. Every other kind goes to the **developer record**. Notices stay with the product or the ad they concern and outside model input.
_Avoid_: error message (for a fallback the user can't act on)

**Developer record**:
The product's or ad's warnings, with failures grouped in Sentry by kind.

**Step line**:
The short line in the waiting bubble that describes the newest operation still running. It names the scene for scene work. Page-reading lines belong to the chat and appear before there are scenes. A Step line is shown only while the operation runs.

**Wait box**:
The box that takes the waiting bubble's place while the ads the owner picked are made for the first time. It says how long the ads usually take, shows the four stages (writing the scenes, pictures, filming, joining) with where the round is, and tells the owner they can close the tab. Its clock counts from the pick. Later work, such as a fix, shows the waiting bubble.

**Ideas steps**:
What takes the waiting bubble's place while the first Ideas card is made after the owner's product link: four steps (opening the page, reading what it says, picking the photos, writing three ideas), each with what the app really found so far, such as the page's name, facts it read and the photos it picked. No time is promised; a small line says when it runs late. When the app has nothing to tell, the waiting bubble shows instead.

**Nudge**:
A note code gives the producer, never shown to the user, when it went to stop with the ad unfinished and nothing running or waiting on the user: carry on, or say why you can't. At most 2 per user message. None is given while the work is **On hold**.

**Attachment**:
A file a message carries: a photo the user attached, or a picture, sound or video the producer made. A scene's starting picture or clip carries its scene's number.
_Avoid_: Media, upload, asset

**Brief**:
What the user asks for in their own words: the link, the length, a promo code, anything else. Not a form and not a stored record.
_Avoid_: Request, prompt, order

**Quote**:
An exact passage from the shop owner's own message. The app checks which owner message contains it and keeps that source with the requested change.
_Avoid_: Summary, instruction, paraphrase

**Passage**

Part of the Producer's earlier message or Ideas card that the shop owner selected to reply to. The owner writes a comment on each passage.

_Avoid_ Quote

**Marked fix**

A moment on a finished ad or a scene clip, with the owner's words, up to three boxes and optional photos. The owner can send several marked fixes on one video as one message.

**Asked change**:
One result the shop owner asked for on their ad. The producer files it when it passes the owner's note. It can cover one scene or several.

**Asked-change try**:
A filmed attempt counted against one scene's allowance for an asked change. A technical failure that leaves no clip leaves the try available.

**Closed**:
An asked change that has used every try on a scene. Filming for that change on that scene ends for the rest of the session.

**Try history**:
What code tells the producer when the owner repeats an asked change. It includes what each earlier try did and how it ended.

**Ways out**:
The three choices the producer offers when a scene of a change spanning several scenes closes.

**Interrupt**:
A message that arrives while the producer is working. The producer decides what it means for work already in flight. It is given on the Producer's next model call, which comes once the tool call running finishes (the turn's calls not started yet are not run), after the reply and tool call answers of the turn that never saw it, with one line from the app saying it arrived mid-work. It keeps that place and that line on every later turn.
_Avoid_: Cancel, abort

**Waiting message**:
A shop owner's message whose number is past the session's Producer read mark. The chat shows “waiting” until the Producer has gathered it for its next model call. A pasted page waits until the page panel records its check result.
The owner can edit its text or remove it and its files until the Producer or another reader has taken it, or until they use **Send now** on it. A passage reply or a message with marked fixes can only be removed. Send now shows on it while it waits; once used, the mark says it is sending now until the Producer gathers it.

**Pause**:
The shop owner's button that stops the Producer at once and starts nothing until they write again. The Producer's turn in flight becomes a **Cut turn**; queued scene steps are cancelled. A running step finishes the paid request it already sent, keeps what it made, and stops before its next paid request. The chat's paused line is code's, and the Producer is not woken: it reads the pause's note and how far each step got with the owner's next message or plan card answer, which ends the pause. Every Pause also puts the work **On hold**, which the owner writing does not end by itself: the Producer reads their message as the instruction and resumes unless it says to wait, stop, talk or decide first. The chat's "Resumed." line, also code's, marks when the hold ends.
_Avoid_: Stop, hold, cancel

**On hold**:
The state of a session's work from a **Pause** until the Producer's `resume` call succeeds. `resume` must quote the owner's own words from a message sent after the Pause; code checks them. While on hold every Producer tool that starts work is refused, a step that finishes is saved without a chat message or picture and wakes nobody, no **Nudge** is given, and a worker restart starts no turn. Each turn that reads a new owner message on hold ends with a line saying that message is the owner's instruction: a change or correction the Producer is sure of is made and the work carries on in the same turn, with a line saying what changed; a message that only asks or says something that changes nothing is answered and the work carries on; "wait", "stop", or wanting to talk or decide first is answered and nothing starts; only when it can't tell what they want does it ask one short question. Free changes to the plan (editing, adding, removing or reordering scenes, filing a scene change, dropping an ad) still run on hold, so the Producer can apply a change before it resumes. When `resume` succeeds, each result that finished on hold is looked at once: it is shown in the chat (or its scene's card is told) as it would have been, before any notice of new work, only when its scene is still in the plan, it is still its scene's newest, and neither that scene's plan nor the ad's chosen plan changed since its step started; otherwise, or when code can't tell, it stays saved and is never shown. Until then even a scene's card isn't told. A successful `resume` puts a line in the chat, the pair of the Pause's: "Resumed." followed by the Producer's one-line `carries_on`, shown before those results; a refused `resume`, or one when the work is not on hold, shows nothing.
_Avoid_: Paused (that ends when the owner writes)

**Cut turn**:
A Producer turn whose reply and unstarted tool calls are thrown away because the owner pressed Pause or used Send now after the turn began. Each Pause, and each Send now with a turn in flight, raises the session's cut stamp; a turn remembers the stamp it began under, so it stays cut even once the owner's next message has ended the pause. A developer record keeps what a turn cut before it was saved said and asked for.

**Send now**:
The shop owner's action that makes the Producer read a waiting message at once: a "Send now" on the waiting message, or Cmd/Ctrl+Enter in the message box while the Producer works. With a turn in flight it becomes a **Cut turn**, and the Producer starts a new turn that reads every waiting message in the order typed, with one line from the app before the message sent now naming the calls not run and the steps still being made. Nothing else stops: steps keep running, nothing is cancelled, the chat is not paused. With no turn in flight it is an ordinary send; during a Pause it lets the Producer run and read it.
_Avoid_: Force send, interrupt

### The outreach

**Outreach thread**:
One email conversation with one shop that Julian started, in Instantly or Gmail (spec #2012): the shop, its emails, its pile, and whether it must never be written to again. It can be matched to the session its video is made in.
_Avoid_: Conversation, lead

**Mailbox**:
Where outreach emails go out from and come back to: Instantly as a whole, or one Gmail account. A Gmail app password is kept encrypted and never shown.
_Avoid_: Connection, inbox (one of the addresses Instantly sends from)

**Pile**:
What a shop's reply was sorted into: clear yes, no, machine reply, or anything else. Not sorted until then. A thread's pile is that of the shop's newest email that is no machine reply.
_Avoid_: Category, label (Instantly's own interest label is a separate thing)

**Shop's own link**:
The one link made for a shop that replied (`/start/<token>`): it opens a page with the shop's product filled in, makes its account in one tap, and signs whoever holds it into that account from then on. It never expires; staff can switch it off.
_Avoid_: Start link, invite, sign-up link

**Automatic reply**:
The one email AdForge sends to a shop by itself: Julian's own words with the shop's own link, once per shop, to a clear yes ([ADR 0056](docs/adr/0056-one-automatic-email-only-and-code-decides-if-it-goes.md)).
_Avoid_: Auto-responder, machine reply (what a shop's own system sends us)

**Draft**:
An email to a shop that waits on To send until Julian presses Send: video ready, answer to an unclear reply, or follow-up. The kind video owed has no text and reminds him to make the shop's video.

**Writing rules**:
Julian's words and rules for emails to shops, one box per kind of email, on the staff page How I write to shops. The automatic reply's box is sent word for word; the others guide the model that writes drafts.

### The agents

**Agent**:
A model in a loop that chooses which tool to call next.
_Avoid_: Bot, assistant

**Producer**:
The one agent the owner talks to for the whole session. It reads the page, saves the plan, makes pictures, clips and music, and edits and reviews the finished ad. It keeps the name Producer in the app's records.
_Avoid_: Orchestrator, main agent, "the agent"

**Scene agent**:
The retired per-scene helper named in historical run, try and clip records. The Producer handles new scene work.
_Avoid_: Director, fixing agent, worker

**Playbook**:
A file of advice for one kind of scene or one step in making the ad.

**Tips**
The playbook advice the Producer receives once per chat with the answer for the step when it applies. It can ask to read a file again. The owner's words take precedence.

**See**:
The Producer tool that shows requested pictures or time-labelled clip frames in its own conversation. It can open a clip, scene version or try, a scene card's numbered starting or end picture, the presenter, a place, a full-size library picture or the numbered library sheets. Older pictures can leave the conversation and be requested again. See ADR 0021.

### The work

**Product**:
The record of the one product a session is about. It holds the page, its photos and videos, the library, product facts, and notices shared by every ad.

**On-screen check**:
One vision answer per library picture: whether a shop would show that exact picture, as it is, on screen in a paid ad. A picture that fails (a buyer's casual snapshot, a chart or text card) can guide a drawing. Words or a logo printed over a product photo, and a tight crop, do not fail it. A failing real picture can still start a clip. The Producer reads the check's reason on the picture's library line and decides. The words page can draw it and tells the Producer why it failed.
_Avoid_: quality check, photo grade

**Job**:
One numbered ad for the session's product, with its own plan, choices, scenes, and finished video.
_Avoid_: Ad, run, task, order

**Dropped ad**:
An ad the shop owner said not to make. It keeps everything made for it, is out of every list of the chat's ads, and every tool refuses it until it is brought back. Its number is never reused.
_Avoid_: Deleted ad, cancelled ad

**Variant**:
A job that points at another job in the same session as the one it varies, so the two can be compared. Variants are siblings, not versions of each other.
_Avoid_: Version, copy, alternative

**Run**:
One stretch of making a scene, from its first making step to a kept clip or a give-up decision. It has separate allowances for starting pictures, end pictures and filmed tries. The Producer can give up with tries unused if it gives a reason and an alternative. A later requested remake can open a new run.
_Avoid_: Session, fix, try

**Idea**:
The ad's idea in one sentence, kept word for word when the Producer saves the plan. The Ideas card offers proposals with titles so the owner can choose. Each proposal starts with the buyer in one specific moment, then a private story that the Producer uses to write the plan for the chosen idea.

**Product-shot idea**:
An Ideas card proposal with no story: close shots of the product, the camera moving in on what makes it worth buying, each shot with its own look. The Producer puts one on the card when how the product looks is what sells it, and makes all three product-shot ideas when the shop owner asks for product shots.
_Avoid_: Product hero (one ad type), product-only story

**Purpose**
The one thing a scene needs to show for the ad's idea to work. A different scene can serve the same purpose.
_Avoid_: Job of a scene

**Look**
The light, place, colours and movement of the whole ad, chosen from its feeling and the product. It guides new pictures and clips.

**Cast**
The people saved for one ad. Each has a name, a description of their looks, voice words if they speak, and one portrait when they appear.

**Ideas card**:
The session's card with three proposed ideas and the Producer's questions, each with a recommended answer. After reading the page, the Producer shows the card and, by default, waits for the shop owner's go. The Producer reads the go from the owner's words, typed anywhere in the chat or on the card; when they already said "your picks", it starts the picks with the card. A **Plan card** is the earlier version still found in chat history.
_Avoid_: Brief, form, questionnaire

**First reply**:
The Producer's short message after a single product link has been read and checked. It says what the product is and asks any questions the page and the owner's messages leave open, with a recommended answer for each. The Producer keeps working on the Ideas card while the owner can reply.

**Plan** (on a plan card):
One of the 3 ideas for the ad on a plan card: its style, length, title, what it is built on, how it opens, and the buyer's doubt it answers. Not the scene-by-scene plan, which is written only once the card is answered.
_Avoid_: Option, concept

**Plan form**:
The Producer's way to save the ad after the owner's go. It keeps the idea, look, cast, music and product choices. The ordered scenes say what each needs to show, who appears and speaks, where its first picture comes from and how long it plays.

**Key moment**:
The scene where the ad's feeling lands, or the scene a product idea is about. The Producer describes what happens on screen and who does it, first in each Ideas card idea and then in the plan for the chosen scene. It is also where an ad's shown emotion (a face acting a feeling, or a gesture only there to show it, such as a hug) usually sits: the video model looks most fake there, so the forms tell the Producer to show emotion as little as the story needs, small, and to make people in the other shots busy with something of their own that the product is part of. Nothing counts or refuses it, and the owner's words win. Each idea also names who is in view then (`face_on_screen`): with a face shown (`face_in_view`; older ads saved `face_shows_feeling`, read the same), with people but no face shown, or with only the product. When a person carries the feeling, the plan can name the cast member whose face stays in view. The shop owner can ask for hands only, a hidden face or no people. The note marks the scene, action and any named face. The key scene's starting-picture request carries that action too. For a kept clip, the Producer marks the source seconds where the planned action is visible. The cut must show at least one second of that mark, or all of it when the mark is shorter.

**Saved person**:
A named cast member whose looks and voice words are kept for the ad. The plan says who appears in a scene and which one person speaks. A speaker outside the scene's visible people is heard off camera.

**Product option**:
One of the versions a page sells under one listing (two stones, four colours, three sizes), in the page's own names. A page with two or more gets a question on the plan card asking which the ad is for, and the ad is then offered only that option's photos and those that show no single one. Not a **Variant**, which is a job.
_Avoid_: Variant, version, SKU

**Scene**:
One part of an ad and everything produced for it. A scene has its own choices for who appears, what starts the picture, what is heard and how long it plays.
_Avoid_: Shot, beat, clip, segment

**People shot**:
A filmed scene whose plan shows a person or part of one (hands, a body) and that is not a talking scene. A voice-over over a person who does not speak to the camera is one. Text scenes, product-only shots and the owner's own footage are not. Only people shots are told how natural people are drawn and filmed, before the pictures and before each film request.

**Cut window**:
The part of a scene's saved clip that plays in the ad, measured by its start and length inside that clip. It belongs to the clip it was chosen for. Setting it changes the next join, and a newly filmed clip starts with its usual planned cut.

**Only-text scene**:
A cut that plays over music at its planned length. The join provides a plain backdrop for the words and graphics on the ad's words page. The cut plays without a filmed clip.

**Silent scene**:
A scene whose sound choice is music. Its clip can start from a **real photo** or a drawn picture. Its planned length and picture belong to that scene.
_Avoid_: Product shot, hero shot, B-roll

**Real photo** (of a silent scene):
The shop's own product photo or look frame used as the scene's starting picture, its pixels kept: code crops it to the tall frame, or the picture model extends its background and code pastes the photo back over it. A plain photo (the product alone on a plain background) is put in a **new place**: the product stays where the photo has it, the picture model draws the place and light the Producer writes around it, and code pastes the photo's own product pixels back. The opposite is an **AI scene**, a starting picture drawn from the photos. If a photo can't be fitted or fails its check, the Producer is told why and the scene stays as planned.
_Avoid_: Hero photo, original

**Talking scene**:
A scene in which the saved person speaks to camera, face in frame, while showing or using the product or showing its result.
_Avoid_: A-roll, presenter scene

**B-roll scene**:
A scene that shows the product or someone using it, with off-camera speech or music.
_Avoid_: Cutaway, product shot, insert

**Scene kind**:
A stored scene label such as talking, B-roll or silent. Code derives it from the scene's picture, sound and starting reference choices on the plan form.
_Avoid_: Type, has face, reading the kind from the action

**Talking style**:
A camera setup stored on older talking scenes: selfie (she holds the phone at arm's length), propped (phone set down, both hands free), or talking while doing it (using the product on herself, filmed propped). A B-roll scene has none.
_Avoid_: Pose, shot type

**Product state**:
A label stored on older talking scenes for where the product is: in its box, out of the box, in use, or beside its box.
_Avoid_: Product position, prop state

**Kind's why**:
An explanation stored on older B-roll scenes of what the person's hands could not show at arm's length. It is used in historical grading records.
_Avoid_: Owner explanation, tool reason

**Voice words**:
The description of how the presenter's voice sounds (warm, natural, chatty, age, casual accent), sent with the checked line in every clip. Describes a voice, not a person or an ad. Not a voice file or audio sample.
_Avoid_: Voice ID, voice sample, line audio

**Scene step**:
One piece of background scene work, such as drawing a picture, filming or reading the words heard in the clip. When it finishes, its result can bring pictures back to the Producer.
_Avoid_: Task, job, render

**End picture**:
The frame a clip must end on: an edit of its starting picture showing where the clip's one action ends. Not a second state.
_Avoid_: End frame, last frame, ending pic, keyframe.

**Draw around**:
A wider starting picture made by laying the whole real photo on a grey canvas and asking the picture model to draw the wider scene. Code checks where the photo ended up and tells the Producer. The result is filmed as a drawing.

**Polish**:
One picture-model edit of a real picture kept as the shot after failing its on-screen check. It keeps the product, people and framing in the request and sends clear product photos as references. The original fitted picture remains on the record.

**Starting picture**:
The first frame a scene's clip is made from. It can be a new drawing, a fitted shop photo or a picture already made in the chat. The owner's chat shows it only once it is filmed, unless the Producer posts it earlier with `show_pictures`.
_Avoid_: Start frame, keyframe, thumbnail

**Before-picture**:
One picture per ad of the place its B-roll scenes happen in, before any of them starts: every thing they act on, with its problems, and no product or person.
_Avoid_: Base picture, background, set

**Shared picture**:
One picture per ad of the presenter in the before-picture's room, relaxed, drawn in one go from her portrait and words, never by merging a portrait with a room. The room alone for B-roll is this picture with her taken out.
_Avoid_: Person-in-room merge, composite

**Line's audio**:
The separately spoken line of ads made before the H3 switch. New clips get their voice from H3 inside the clip.
_Avoid_: Voiceover, recording, clip

**Transcript**:
What was heard in a clip's own sound, word by word with timings, exactly as spoken. Kept with that clip; runs even with quality checks off, for captions.
_Avoid_: Captions, subtitles

**Caption**:
A few of a line's written words drawn along the bottom while they are said, timed from its clip's transcript.
_Avoid_: Subtitle, lower third

**Overlay**:
The on-screen text for one scene, such as the price, written by the producer when it plans; drawn in a band along the top. The producer decides which scenes get one by the on-screen words advice (a line only where a viewer with the sound off would not understand the shot), so a scene may have none.
_Avoid_: Caption, graphic, text layer, on-screen text

**Script format**:
The structure an ad's body plays in, between hook and call to action: problem-agitate-solve, feature cascade, before and after, or day in the life. One per ad.
_Avoid_: Template, framework, ad format

**Part**:
What a scene does in the script: the hook first, the call to action last, the script format's parts between. Each is one scene.
_Avoid_: Beat, section, stage

**Second state**:
A B-roll scene showing the second of two end states one claim needs (a second way of use, or proof seen only after an action), playing just after the scene showing the first.
_Avoid_: Pair, variant, alternate use

**Clip**:
A scene's moving picture with its own sound and any spoken line. It can be filmed from a starting picture or from example pictures. The clip judge reports what it sees.
_Avoid_: Video, render, shot

**Finished ad**:
The ad's clips and only-text scenes joined in order with clip sound, captions, a words page and music through the end card. Older edits use scene overlays and an end card from parts. A changed edit is kept as a new version.
_Avoid_: Final video, render, output

**Words page**:
The Producer's HTML and inline CSS for one ad's readable words and graphics over the scenes, with the app's end card after them. It follows the cut timeline, can span cuts and draws above the clips and below spoken captions. A page written before the app placed its card holds the end card the Producer typed.

**End card**:
The final stretch of a finished ad after its last cut, with music alone for 3 seconds by default. The app draws it on the words page from the ad's saved facts: shop logo, product photo, product name, fact line, price, rating, Shop now button and website. A part changes only with the owner's words that asked for it, and the change is saved on the ad. The words page sets its duration. The legacy card is made of parts in an order, each shown or hidden and in one of three sizes: product photo, headline, price (with the old price crossed out and a "% off" badge on a sale), the sale's end date, one small line in the page's own words, the shop line, and what the shop owner added (an extra line, a second photo, a logo). Its words pop in one part after another. Counts toward the ad's length. Not the call to action the person says.
_Avoid_: CTA, outro, closing frame

**Music ending**:
The ad plays an unbroken stretch from the song's first sound and fades it under the end card. When a shorter track repeats, it fades under the card too. If it plays once and runs out during the ad, it fades over its own last two seconds.

**Accent colour**:
The one colour an ad's end card headline, price and badge are drawn in, readable on white. Near-black until something sets it. Not the product colour, which stays the colour option the ad is for.
_Avoid_: Brand colour, theme colour

**Shop line**:
The end card's line that says where to buy: today the website of the product's link.
_Avoid_: Footer, URL line

**Person**:
A member of the ad's cast. A voice change can require refilming the scenes that use that voice.
_Avoid_: Avatar, actor, character, persona

**Product size**:
How big the product is, judged from the photos: tiny (fits on a fingertip), handheld, or large (can't be held). Decides the pose. Not the same as a **tiny product**, which is decided by the look line writer's number in millimetres and decides what the Producer is told about the picture and video models.
_Avoid_: Scale, dimensions, category

**Tiny product**:
A product whose main part's longest side, as the look line's **writer** read it from the page or the photos, is above 0 and under 30 mm (`jobs/tiny_product.py:is_tiny`). No number means not tiny. For a tiny product the Producer is told, right after the Look line, that the picture model draws it exactly only in a close frame and that the video model thins it within seconds unless it is bigger in the frame or the clip's last frame is pinned. Unlike **product size**, it is a measured number, not a judged class, and it does not decide the pose.

**Pinned last frame**:
The clip ends on a given picture: an end picture (`film`'s `end_picture`), or a push in to a close frame previewed with `show_close_frame` (`film`'s `move` "push in" with `close_frame`). A pull back is not one: it ends on the wide starting picture.
_Avoid_: Locked end, fixed ending

**Small in the frame**:
A **tiny product** whose **main part** the picture check measured under 4.5% of the starting picture's height (`agents/scene_agent/small_in_frame.py`). No measurement means not small. The picture's answer tells the Producer the size, and `film` refuses a clip of it with no **pinned last frame** (ADR 0033; `TINY_FILM_BLOCK=0` turns the refusal off).

**Main part**:
The part of the product that carries its shape (a pendant, a charm, the head of a tool), without any chain, cord or strap that leads to it. A tiny product's size and its **guides** are about the main part.
_Avoid_: Head, body

**Solid body**:
The part of a shop photo's product that code pastes into a drawn scene: what the cut-out model finds as product, its thin parts (a chain, cord or strap) left out, so the picture model draws those to fit the scene (`jobs/product_cut_out.py:body_of`). Close to the **main part**, but found in pixels by a model, not named by the look line.
_Avoid_: Mask, cut-out (the cut-out is the model's whole answer, thin parts included)

**Stand-in**:
The picture model's copy of the product used only as a place-holder: when the copy can't be lined up with the shop photo, or can't be brought to its true size by a resize, code covers the copy with the surface around it and pastes the **solid body** over it at the copy's place, angle and join with its strand (`jobs/paste_over_copy.py`; ADR 0035). The Producer is told the product was "pasted over it" and at which size.
_Avoid_: Replacement, swap

**Guide** (of a tiny product):
An enlarged cut of the **main part** from one **real photo**: a square four times the main part's longer side, centred on it, kept inside the photo, enlarged to 1024x1024 (`jobs/product_guides.py`). At most two per product, made once and shared by all its ads: the photo with the most pixels on the main part, and the true-colour photo when it is usable and different. A photo with under 60 px on the main part's longer side makes none. Made again when the product's real photos change. Sent last, each with its own numbered line, with every starting picture, edit and product shot's bare call that sends a real photo as the product; never with a product shot's add call or an end picture.
_Avoid_: Zoom, enlarged reference

**Pose**:
How the presenter is placed with the product in a scene's starting picture.
_Avoid_: Framing, composition, blocking

**Page text**:
The shopper-visible words in page order, with distractions and buyers' words removed, followed by prices and declared product data. The models read this as a source of product facts.
_Avoid_: Page content, scraped text, HTML

**Reviews**:
Buyers' reviews and shoppers' questions and answers about the product. Their words are kept where found on the page, with limits on how many and how long. The Producer gets them as buyers' words.

**Selling facts**:
The shop's offers in its own words, including bundles of the product, guarantees, shipping, returns and pay-later. Stock comes from the shop record or the page's declared data. Rating and review count come from the page's declared data. A sale deadline comes from the page's visible words or the shop owner's confirmation. Selling facts also include the shop's logo and brand colours, kept with the Product when found on the page. The logo is a separate picture from the product photos.

**Product card**:
The product's name, brand, real size and physical behaviour, written from the checked page. A size inferred from a visible reference is marked as an estimate. The card is shared by the scenes and the ads of the chat. The Producer corrects one line at a time from the shop owner's words, and the page read keeps those corrections.

**Look line**:
The app's written description of what the product really looks like: one per product, shared by every ad of the chat. Written once by the **writer** from the product's **real photos** in fixed parts (what it is, parts, size, proportions, depth, edges and surface, how the parts join, what most products of its kind have that it doesn't, colour and material, printed words, sides the photos show, anything else), saved as those parts and joined by code. The Product card shows it to the Producer, and code adds it to every drawing of the product. The owner sees it once with the first plan card; when they say it is wrong, the Producer changes only the parts that are wrong. When the owner says the product looks wrong in a scene, the Producer first answers the **look check**.
_Avoid_: Product description, look (the ad's **Look** is something else)

**Look check**:
The Producer's answer about the look line after filing an owner's change whose box says the product itself looks wrong in a scene (`check_product_look`): the parts that are wrong, or that the look line is right and only the picture is wrong. Until it answers, the tools that redo that scene's pictures are refused; then code redoes them.
_Avoid_: Look review

**Writer** (of the look line):
The model call that writes the look line. It is not the Producer.

**Real photo** (of the product), or **real picture**:
A product photo from the shop's page or sent by the owner, as it came, a look frame, or a crop of the original pixels. A real photo cut from a page graphic is its own library picture. The look line reads photos before look frames. Both the look line and the picture model's product references leave out how-to pictures. The picture model sees the real product pixels in these references.
_Avoid_: Reference (for these), source photo

**Measuring photo**:
The one real photo the look line's proportions are measured on: the one that shows the product largest and sharpest, front on, in its true colour.

**Measuring cut**:
The product cut out of the measuring photo and enlarged, so the writer can read its proportions.

**Bare picture** (of a product shot):
Call 1's picture of a product shot drawn by `draw_product_shots`: the product whole with nothing on it and no hand touching it. Kept on the picture's record; never filmed or checked when a second call ran, since only the final picture is.

**Add call**:
The second call of a product shot, made when its `on_product` names something: an edit of the bare picture that adds what touches, holds or lies on the product and keeps the product as drawn.

**Product photo**:
A photo the shop uses to sell what's on the page. The picker keeps these from the numbered screenshot and adds distinct shots from the shop's own gallery. It leaves out distractions such as cross-sells, pop-ups and logos. The labels identify which version each photo shows.
_Avoid_: Image, picture (for these), asset

**Customer photo**:
A numbered photo in a reviews, customer, buyer, creator, social or shoppable section of the product's own page that passed the background check against shop photos. It has its own library source and can only guide a drawing.

**Hidden picture**:
A picture on the product page that the screenshot can't show because a scroll box or carousel clips it; shown to the photo picker beside the screenshot.
_Avoid_: Off-screen image, lazy image

**Product video**:
A video the shop placed in the product's gallery or in a reviews, customer, buyer, creator, social or shoppable-video section of that product's page. The **Watcher** checks that it shows the product before the plan. Gallery transcripts count as the shop's words. Transcripts from customer sections are attributed to the people in those videos.
_Avoid_: Media, asset, clip (a clip is a made ad clip)

**Video picture**:
A product photo cut from a product video at a look frame the watcher named. Counts as a product photo (looks only); never a reference photo.
_Avoid_: Frame, still, keyframe, video frame

**Page panel**:
The panel in the chat where the shop owner pastes the page's text and attaches its photos, shown when the page can't be read.
_Avoid_: Shed, form, manual mode

**Owner-pasted page**:
Page text the shop owner pasted in the page panel, kept and used as the page text.
_Avoid_: Override, manual input, pasted facts

**User-supplied fact**:
Something the user states that the page does not, such as a promo code or a replacement line. Used as written.
_Avoid_: Override, manual input

### The library

**Library**:
Everything the app knows about one product's pictures and videos: kept page photos, cleaned owner photos, watched page videos, product-only and recoloured versions.
_Avoid_: Asset pool, gallery, media

**Labelling call**:
The call that gives a photo the picker never saw (an owner photo, or one the page only declares) the picker's fields and label.
_Avoid_: Tagger, classifier

**Library number**:
An item's number in the library, fixed for the ad, counting from 1 in the order items enter. The Producer names library pictures by that number.
_Avoid_: Index, photo number (a product photo's position is another number)

**Photo showing the product this way**:
The plan's `photo_this_way` box. It names an original library photo showing the product used, worn, held, open or beside something at its real size, or says `"none"`. The separate `photo_showing_shot` box names a photo whose real product pixels can go into the shot.

**Library sheet**:
A picture the Producer sees with several library pictures, each with its number and label.
_Avoid_: Grid (the picker's), contact sheet

**Look picture**:
A picture whose job is to show the product's look (a side or a state).
_Avoid_: Side picture, reference picture

**Scene picture**:
A picture one scene needs (content, result, in use).
_Avoid_: Reference photo (the owner's photo on a note)

**Piece**:
A 2-15 s cut of a video the owner sent, sent as a reference video. Page videos are watched for ideas but never sent, since the video model copies their footage into the ad.
_Avoid_: Clip (a clip is a made ad clip), segment

**Owner footage shot**:
A scene whose clip is a stretch of a video the owner attached in this chat, played as it was filmed, cut to the ad's tall frame; placed only when the owner asks. No picture is drawn and the video model isn't called. A piece, by contrast, is only a movement reference the video model films a new clip from.
_Avoid_: Piece, page video (a page video's footage never plays in the ad)

**Moment**:
One action in a page video, with its start and end seconds, numbered per video from 1. A piece is named by its moment's number.
_Avoid_: Scene, shot, video picture

**Reference ad**:
A video the shop owner attaches and asks the Producer to make an ad like. Its structure guides the new ad, which uses this product's own facts, words, presenter and brand.

**Breakdown** (of a reference ad):
The measured length, cuts and timed speech, plus the hook, pace and labels for each shot. Kept in the session and shown as a short written account to the Producer.

**Shot**:
A stretch of a reference ad between two cuts, measured in seconds from the start of the video.
_Avoid_: Scene, moment, clip

**Watcher**:
The model that watches a page or owner video. It says whether the video shows this product and writes its moments, look frames and the product's colour. ElevenLabs transcribes its audio before the watch and gives the Watcher the words. The video keeps the transcript with the time of each word.
_Avoid_: Video reader (the old one)

**Look frame**:
A frame of a page video the watcher named as the best view of one product state, kept in the library. It can start a shot or guide a drawing. When a fit or close frame needs sharpening, code uses a resize and an unsharp mask to preserve its detail.
_Avoid_: Video picture (its product-photo copy)

**Sent list**:
What a clip was sent: its mode, starting picture, any piece of an owner's video and prompt (for B-roll, also the photos the starting picture was drawn from, shown only to the clip judge).
_Avoid_: References, inputs, pictures sent

### Fixing a scene

**Note**:
The shop owner's own words about a scene they were shown, such as "the tea should actually pour", or about the whole ad, such as "the music is too sad". The Producer files the requested result and works from the owner's words.
_Avoid_: Feedback, comment, complaint

**Fix**:
A run to address an owner note. The previously kept clip can stay in the ad while the fix runs and can be restored if the new run gives up.
_Avoid_: Change request, edit, revision

**System note**:
A short update from the app to the Producer about a pause, a version swap, a failure or another change in state. A background step's result is a separate update and can carry pictures. Both come in the Producer's conversation where it was first given them: after everything it was given or made before, and among what is new on that turn in the order it happened. They keep that place on every later turn.
_Avoid_: Producer message, event

### Machinery

**The note**
The app's current account of the ad, built from what the Producer has saved and sent once at the end of each turn's input. IDEA keeps the idea sentence and cast. SCENES reports what each scene needs, what has been made and the findings. NOW names the step in progress.

**Tool**:
One thing an agent can do, such as reading the page or making a scene's clip. The agent chooses which to call and when; the tool enforces the rules that matter.
_Avoid_: Step, action, function, capability

**Tool answer**:
The outcome of a tool call in the Producer's conversation. It can carry pictures, a result, advice or a refusal with a reason. A background making tool first answers that it started. The finished step brings its own result and pictures.
_Avoid_: Error, refusal, result

**Hard list**:
The limits the tools enforce. A chat keeps one product, the picture model leaves out the page's how-to photos, and filming stays within the video service's input limits. The refusal tells the Producer what it can do instead.
_Avoid_: Guards, rules, blocks

**Stale**:
A scene step whose inputs changed since it ran. Code marks it and says so; the producer decides whether to rerun it. Code never reruns on its own.
_Avoid_: Dirty, outdated, invalid

**Producer conversation**:
The owner and Producer messages, tool calls with their thinking, and tool and background answers sent to Claude. Each turn adds to the previous conversation until Claude summarizes its older part. The note that reports the current state of the ad follows the conversation on each turn. A chat with historical folds or hidden pictures can still reopen the complete saved answers.

**Summary**:
A signed block Claude writes on request to replace the older part of the Producer conversation. Recent turns follow it in full. The app then shows the photos in use and the tip pages still needed. [ADR 0026](docs/adr/0026-keep-the-producer-conversation-append-only.md)

**Exclude list**:
Library items the owner does not want used for one scene; the exclusion also covers versions of those items.
_Avoid_: Blocklist, banned pictures

**Why**:
The one sentence the producer writes with every tool call, stored with the call and shown on the per-ad page of what the agent did.
_Avoid_: Reason, rationale

**Checkpoint**:
The record of a finished tool call: tool, arguments, output, cost. What a restart resumes from.
_Avoid_: State, snapshot, progress marker

**Gateway**:
The single place every model call passes through: validates the handoff, retries, records the call with its cost, and answers an already-paid call from its record.
_Avoid_: Client, wrapper, adapter, provider

**Handoff**:
The validated data passed into a model call, and the validated shape expected back. Checked before money is spent.
_Avoid_: Payload, request body, contract

**Model call**:
One attempt at one model, recorded with its cost, duration, outcome and reason.
_Avoid_: API call, request, generation

**Replay**:
Making an ad again from the saved output of an earlier eval stage, so only the later stages run and are paid for. The owner-note replay remakes saved round ads from their saved pictures and clips, voice and music faked (`evals/owner_notes`), so owner notes cost only the text models.
_Avoid_: Fixture ad, test ad

### Checks

**Planning check**:
A timing check: whether each spoken line fits its clip and whether the ad fits the shop owner's target length.
_Avoid_: Validation, pre-flight, gate

**Quality check**:
Checks on produced work, switched on or off together: the picture check and the clip judge.
_Avoid_: QA, review, gate

**Picture check**:
The separate check on a scene's starting picture for product match and physics. It reviews the picture and its evidence separately from the Producer's conversation.
_Avoid_: Clip judge, talking picture check

**Product flag**:
A picture check ruling whose `status` is `failed` and whose `product_same` answer does not pass: the check found the drawn product unlike the real one. Code acts on it with a product redraw.
_Avoid_: product fail, bad product

**Patch**:
A square cut out of a drawn picture around the product's main part (the part that carries its shape, without any chain, cord or strap leading to it): 4 times the main part's longer side, at least 200 px, never larger than the picture.
_Avoid_: crop, tile

**Product redraw**:
Code redrawing a picture's patch, enlarged to 1024x1024 beside up to 3 real photos and the look line, pasting it back with a soft edge, and running the picture check again. It runs once on every product flag on a drawn starting picture, product shot or end picture (a tiny product: from its guides when it has them, and again from the last picture with the check's own words while the check still flags it, up to 4 times), uses none of the run's picture tries, and never blocks: when it can't be made, the picture and its first ruling are kept and a developer notice is recorded. See ADR 0032.
_Avoid_: repair, fix pass

**Auto-fix**:
The Producer's next try after a picture or clip check finds a problem, in the same chat and within the run's allowance. Needs no owner approval.
_Avoid_: Retry, redo (a redo is made for a fix), round (a round is one batch of owner notes)

**Clip version picker**:
A scene card's strip of saved clips. Each clip has its version number and check result, and the clip in the ad is outlined. A new clip appears while its check runs. "Use this in the ad" swaps it in for free. The owner can also ask to keep a clip in chat using the number on the card.
_Avoid_: Previous/Latest, "Use this one"

**Try**:
One filmed clip in a run. The Producer can film up to two tries of the scene as written and up to two more of a different scene with the same purpose. Saved tries stay available on the card.
_Avoid_: Round, remake, attempt

**Version**:
One scene's kept starting picture and clip as the owner was shown them, numbered from 1 in the order shown.
_Avoid_: Variant (a variant is another job), copy

**Reference photo**:
A photo the owner attaches to show how something in a scene should look. It enters the library cleaned and labelled; never sent directly to the video model.
_Avoid_: Reference picture, owner picture

**Reference mode**:
The video model takes example pictures and can also take a watched video moment as a movement reference.
_Avoid_: Reference picture mode, way 3

**Owner part**:
A part of the product no photo shows, described by the owner or in the plan. Its library picture is drawn, checked and shown in chat. The Producer decides when to use it. An owner note can correct its looks with words or a photo, and the app redraws it.
_Avoid_: Invented part, described part, part approval

### Evals

**Eval judge**:
The strict judge of saved regression runs: fails every real flaw its questions cover,
even one Julian would ship. Runs outside the app, only when asked, and never remakes
anything. Separate from the app's lenient clip judge.

**Flaw**:
A real defect in what was made, whether or not the ad ships with it.

**Eval question**:
One yes/no about what the owner sees, for example "is the product in this clip the real one?". Answered by code, by a judge that agrees with Julian's grades, or by Julian.
_Avoid_: Outcome, rule, check (a check is the app's own guard)

**Case**:
One answer to one eval question that Julian graded, saved with its inputs.
_Avoid_: Example, sample, test

**Regression case**:
A case that passed and must keep passing.
_Avoid_: Locked outcome, golden case

**Capability case**:
A case the agent fails today; together they are the to-do list.
_Avoid_: Regression case, hard case

**Regression eval**:
Every scenario run on a new version of the app and compared with the baseline, to show nothing that passed now fails. Passes close to 100%.
_Avoid_: Test round, exam, benchmark

**Scenario**:
One product plus one situation (a page with only two photos, a see-through bottle), replayed the same way every time: the same saved page and the same first message.
_Avoid_: Test product, fixture, test case

**Note case**:
One finished ad frozen in a saved eval run plus one note written the way a shop owner writes (what looks wrong and roughly where, never how to fix it). A note run sends the note to a fresh copy of that ad's chat on the latest app, so only the app changes. One note per problem.
_Avoid_: Owner-note scenario, note test

**Full scenario**:
A scenario made all the way to a finished ad. Every scenario in the set is one.
_Avoid_: Full run, long scenario

**Picture scenario**:
A scenario made only up to its starting pictures; no clip is filmed. Dropped from the set on Nov 15; older saved runs still hold them.
_Avoid_: Short scenario, cheap scenario

**Eval stage**:
One of the six points in making an ad where an eval looks at what was made: page read, plan, starting pictures, clips, finished ad, owner note. Each eval question is asked at the earliest stage where its answer shows.
_Avoid_: Place, step (a scene step is background scene work), checkpoint (a checkpoint is a finished tool call's record)

**Baseline**:
The last graded run of every scenario that passed the ship rule; a new version is compared with it. The first one is graded on the app as it is when the scenarios are chosen. A run that fails never becomes the baseline.
_Avoid_: Reference run, golden run, old version

**Ship rule**:
What a new version must meet before it is trusted: no regression case fails, and Julian, watching old and new side by side, finds the new no worse. A change meant to change an answer rewrites that case first, so it does not count as a failure.
_Avoid_: Release gate, quality bar

**Test round**:
A batch of new ads, usually on new products, that Julian grades to find what the app fails.
_Avoid_: Round (a round is one batch of owner notes), exam
