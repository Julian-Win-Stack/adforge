# AdForge words

Words that mean something special in this app, or are easily mixed up. How things work is in [How it works](docs/how-it-works.md); decisions are in [docs/adr/](docs/adr/). Add a word only if a new reader would get it wrong, in one or two lines.

## Language

### Accounts and money

- **Session**: one chat, with every ad made in it. It is about one product, which can be made of two joined pages. Another product the owner asks about gets a session of its own, which the app opens. A **hidden session** is one the owner deleted; everything in it is kept.
- **Joined page**: a second product page whose photos and words were added to the chat's product, so the ad shows the two together. It can also be the owner's photos and words when they have no link. Each page's product is then a **piece** of the one product; neither is the main one.
- **Staff**: an account that sees every session. Scripts sign in as the staff account `machine`.
- **Staff note**: staff's private text on a session. Shop owners and the Producer never see it.
- **Post question** and **Shared question**: the first asks a shop owner whether they'd post their own finished ad; the second asks a viewer of a staff account's shared video whether it is good enough to post.
- **Free ads**: how many ads an account may start in total. One is used when an ad gets its story, and dropping the ad doesn't give it back. Fixes and new versions are free.
- **Card on file**: a card saved for the founding offer and not charged yet. Staff charge it on any day, alone or with all the others; the shop can remove it itself until then. A removed card is never charged. A **waiting card** came through the pay link from an email with no account yet; it joins the account made later with that email.
- **Download lock**: an account with no card on file and no payment can watch the Producer's videos but not download them; Download opens the founding offer instead.
- **Preview mark**: see-through "AdForge preview" words across a finished ad. While its switch on the Offer page is on, whoever the download lock locks watches the preview copy; off, they watch the clean ad.
- **Founder note**: Julian's own words at the top of the founding offer's box, asking for the card. Not the box's quiet line (`note`), and not a staff note.
- **Founder video**: Julian's own video beside the founder note, chosen on the Offer page. Not an ad.
- **Offer look**: one person seeing one offer box in one page load, with how much of the founder video they played.
- **Pay link**: our public `/pay` page, not Stripe's Payment Links.
- **Month**: 30 days of founding-offer ads, not a calendar month. Free ones run back to back from the card being saved until it is charged; then one paid month. A shop reads it as unlimited ads; its number is a silent limit only staff see.
- **Launch day**: when Julian presses Charge the cards. Never shown to shops.

### The conversation

- **Notice**: what code records after a failure or fallback. The chat shows only what the owner can act on; the rest goes to the **developer record** (and Sentry).
- **Step line**, **Wait box**, **Ideas steps**: what the chat shows while work runs: the usual one-line status; the box while picked ads are first made; the four steps while the first Ideas card is made.
- **Nudge**: a hidden note from code when the Producer stops with the ad unfinished. At most 2 per owner message.
- **Passage**: part of an earlier Producer message or Ideas card the owner selected to reply to. A **Quote** is the owner's own exact words, checked by code.
- **Marked fix**: a moment the owner marked on a video, with their words.
- **Asked change**: one result the owner asked for; can cover several scenes. Each scene gets a set number of filmed tries for it, then it is **closed** there for the session.
- **Pause**: the owner's button. Stops the Producer until the owner writes, and puts the work **On hold**.
- **On hold**: lasts past the owner's next message, until the Producer's `resume` succeeds. No tool that starts work runs; free plan changes do.
- **Send now**: makes the Producer read a waiting message at once. Unlike Pause, scene steps keep running.
- **Cut turn**: a Producer turn thrown away by Pause or Send now.

### The outreach

- **Outreach thread**: one email conversation with one shop, in Instantly or Gmail.
- **Side thread**: another Gmail thread of the same outreach thread, begun by a shop's answer that Gmail did not tie to our email.
- **Mailbox**: Instantly as a whole, or one Gmail account.
- **Pile**: what a shop's reply was sorted into: clear yes, no, machine reply, or anything else. A thread's pile comes from the shop's newest email that is not a machine reply. Not Instantly's own interest label.
- **Shop's own link**: `/start/<token>`, one per shop that replied. It makes the shop's account and signs in whoever holds it. Never expires; staff can switch it off, or lock it once it went to another shop: then it asks for the shop's email. Not an invite.
- **Wrong link**: one shop's own link, or its video's link, in Julian's email to another shop. A line on To send tells him; only his press does anything ([ADR 0067](docs/adr/0067-a-link-sent-to-the-wrong-shop-is-told-and-locks-on-a-press.md)).
- **Automatic reply**: one of the two emails AdForge sends to a shop by itself: Julian's words with the shop's own link, once per shop, to a clear yes ([ADR 0056](docs/adr/0056-one-automatic-email-only-and-code-decides-if-it-goes.md)).
- **Draft**: an email that goes out only when Julian presses Send. The kind "video owed" has no text; it reminds him to make the video.
- **Note**: what Julian told AdForge about one shop, on its draft's row or when he asked for an email. An instruction for the email it was typed for, only background for later ones ([ADR 0060](docs/adr/0060-julian-steers-a-draft-with-a-note-per-shop.md)). Not a staff note on a session.
- **An email you asked for**: a draft Julian had written from a shop's panel on Activity, when nothing else waited for that shop.
- **Automatic follow-up**: the other one: fixed words with letters to answer, once per shop, to one that stays silent 2 hours after watching its video, or 3 days after the email when it didn't watch ([ADR 0070](docs/adr/0070-a-silent-shop-gets-one-follow-up-by-itself.md)).
- **Letter**: the answer a shop picks in a follow-up email by replying with one letter.
- **Automatic ad**: the one ad AdForge makes by itself for a shop that wants its video and hasn't started its own after 10 minutes, in a session of staff's ([ADR 0058](docs/adr/0058-one-ad-by-itself-for-a-shop-that-wants-its-video.md)).
- **Ready to send**: the status staff set on a session, or AdForge on an automatic ad's, so that its shop's draft is written. After Send it is **Already sent**.
- **Writing rules**: Julian's words per kind of email. The automatic reply's are sent word for word; the others guide the model that drafts, and a change to one has its waiting drafts written again.

### The agents

- **Producer**: the one agent. It talks to the owner and makes the whole ad.
- **Scene agent**, **fixing agent**: retired helpers. The names live on in old records and in `agents/scene_agent/`, whose code the Producer's tools use.
- **Tips**: playbook advice the Producer gets once per chat, at the step it applies to. The owner's words win over them.
- **The note**: the app's account of the ad's current state, sent at the end of every Producer turn. Not an owner's **Note**.
- **System note**: a short update from the app to the Producer, which keeps its place in the conversation.
- **Stale**: a scene step whose inputs changed since it ran. Code marks it and never reruns it on its own.
- **Gateway**: the one place every model call passes through. A **handoff** there is a model call's checked input and output.

### The ad

- **Job**: one numbered ad. A **dropped ad** keeps its files and number and can be brought back.
- **Variant**, **Product option**, **Version**: another job made to compare; a colour or size the page sells; one scene's picture and clip as the owner saw them.
- **Ideas card**: the three proposed ideas and the Producer's questions. **Plan card** is its older form.
- **Clothes ad**: idea 1 when the page sells clothes a person wears: one person wears the piece in 6 or 7 short shots, where it looks its best, cut on the music's beats. It has at most a thin story.
- **Try-on**: the earlier ad for clothes, which only older chats still hold: one person in one room wears them in every scene and checks the fit. It has no story.
- **Key moment**: the scene where the ad's feeling lands, or that a product idea is about.
- **Look**: the light, place, colours and movement of the whole ad. Not the **Look line**.
- **Purpose**: what a scene must show for the idea to work. A different scene can serve the same purpose.
- **Scene**: one part of our ad. A **shot** is a stretch between two cuts of a reference ad.
- **Scene kind**: talking (speaks to camera), B-roll or silent (music only). Code derives it from the plan form.
- **People shot**: a filmed scene showing any part of a person, hands included, that is not a talking scene.
- **Only-text scene**: words and graphics over a plain backdrop; no clip.
- **Voice words**: a description of the voice sent with every spoken clip. There is no voice file.
- **Run** and **Try**: a run is one stretch of making a scene; a try is one filmed clip in it.
- **Clip**: a scene's filmed video. The **cut window** is the part of it that plays in the ad.
- **Caption** and **Overlay**: spoken words along the bottom; planned text along the top, in older edits. Newer ads put on-screen text on the **words page**, the Producer's HTML.
- **Finished ad**: clips and only-text scenes joined with captions, words page, music and end card. Each changed edit is a new version.
- **Preview copy**: a finished ad's second video file, the same but for "AdForge preview" in see-through words across the whole picture. It belongs to the ad's video file, so versions and chat copies that share the file share it.
- **End card**: the last seconds, drawn by the app from saved facts. The Producer picks its product photo; any other part changes only on the owner's words. Not the spoken call to action.

### Pictures and the product

- **Starting picture**: a clip's first frame. The owner sees it only once it is filmed, unless the Producer posts it.
- **End picture**: the frame a clip must end on, edited from its starting picture.
- **Pinned last frame**: the clip ends on an end picture or on a push-in's close frame. A pull back is not one.
- **Fix step**: in a clothes ad, one of the three ordered ways to fix a product that came out wrong in a shot: the product does not move, an end picture, zoom in.
- **Real photo** (or real picture): the shop's or owner's own pixels: a product photo, a look frame, or a crop of one. How-to pictures are never sent to the picture model.
- **Customer photo**: from the page's review or social sections. It can only guide a drawing.
- **On-screen check**: would a shop show this library picture, as it is, in a paid ad? A real picture that fails can still start a clip; the Producer decides.
- **Polish**: one picture-model edit of a real picture that failed the on-screen check.
- **Draw around**: the picture model draws a wider scene around a whole real photo. Filmed as a drawing.
- **Picture check**: checks a starting picture for product match and physics. The **clip judge** checks filmed clips. **Quality checks** (`QUALITY_CHECKS`) turns both on or off.
- **Product flag**: the picture check says the drawn product is not the real one. Code answers with a **product redraw** of the **patch**, the square around the main part ([ADR 0032](docs/adr/0032-code-redraws-the-product-patch-on-a-product-flag.md)).
- **Bare picture** and **Add call**: a product shot is drawn with nothing touching the product, then edited to add what touches it.
- **Product size**: tiny, handheld or large, judged from photos; decides the pose. Not the same as a **tiny product**.
- **Tiny product**: main part under 30 mm, as measured by the look line's writer. No number means not tiny.
- **Small in the frame**: a tiny product whose main part is under 4.5% of the picture's height. Filming it needs a pinned last frame ([ADR 0033](docs/adr/0033-refuse-an-unpinned-clip-of-a-small-tiny-product.md)).
- **Main part**: the part that carries the product's shape, without its chain, cord or strap. The **solid body** is nearly the same, but found in pixels by the cut-out model; it is what code pastes.
- **Stand-in**: the picture model's copy of the product, covered and pasted over with the real one ([ADR 0035](docs/adr/0035-paste-the-shops-real-product-into-drawn-scenes.md)).
- **Guide**: an enlarged cut of a tiny product's main part, sent with its drawings.
- **Owner part**: a part of the product no photo shows, described by the owner or invented in the plan. Its picture is drawn, checked and shown in chat.
- **Reference photo**: an owner's photo showing how something in a scene should look. Never sent straight to the video model.
- **Reference mode**: the video model films from example pictures instead of a starting picture.

### What the app knows about the product

- **Page text**: the page's words with distractions and buyers' words removed. An **owner-pasted page** counts the same.
- **Reviews**: buyers' words, kept apart from the page text and given to the Producer as buyers' words.
- **Product card**: name, brand, real size, how it behaves. The owner's corrections survive a new page read.
- **Look line**: the app's one description of how the product really looks, added to every drawing of it. Written by the **writer**, a model call that is not the Producer.
- **Look check**: when the owner says the product looks wrong, the Producer first says whether the look line or only the picture is wrong.
- **Library**: all of the product's pictures and videos. A **library number** is fixed and is not the photo's position on the page.
- **Watcher**: the model that watches page and owner videos.
- **Look frame**: a frame of a page video that shows the product best. A **moment** is one timed action in a video.
- **Piece** and **Owner footage shot**: a piece of the owner's video is only a movement reference for a new clip; owner footage plays in the ad as filmed, only when they ask. Page videos are neither: they are never sent to the video model.
- **Reference ad**: a video the owner wants an ad like. Only its structure is copied.

### Fixing a scene

- **Note**: the owner's own words about a scene or the ad.
- **Fix**: a run to answer an owner's note. The old clip stays in the ad until the fix ends.
- **Auto-fix**: the Producer's next try after a check finds a problem. Needs no owner approval.

### Evals

- **Eval judge**: strict: fails every real **flaw**, even one Julian would ship. Not the app's lenient clip judge.
- **Case**: one eval question about one output, graded by Julian. A **regression case** passed and must keep passing; a **capability case** fails today.
- **Scenario**: one product plus one situation, replayed the same way each time.
- **Note case**: a finished ad frozen in a saved run, plus one owner-style note that says what looks wrong, never how to fix it.
- **Baseline**: the last graded run that passed the ship rule. A failed run never becomes it.
- **Ship rule**: no regression case fails, and Julian, watching old and new side by side, finds the new no worse. A change meant to change an answer rewrites that case first.
- **Test round**: a batch of new ads Julian grades. A "round" alone is one batch of owner notes.
