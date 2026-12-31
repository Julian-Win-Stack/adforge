# Decisions

The big decisions in AdForge's design, in order. Each one has a page with what we saw, what we
decided, what we turned down and why. When a later decision replaces an earlier one, both stay,
so you can follow how the design changed.

| # | Since | Decision | Replaced by |
|---|---|---|---|
| [0001](0001-agent-loop-with-safety-in-the-tools.md) | Oct 19 or earlier | An agent loop instead of a fixed pipeline, with the safety rules inside the tools | [0027](0027-no-limit-on-tool-calls-per-owner-message.md) (tool-call cap) |
| [0002](0002-facts-come-only-from-the-page-and-the-user.md) | Oct 19 or earlier | Facts come only from the product page and the shop owner | |
| [0003](0003-checkpoints-not-conversation-replay.md) | Oct 19 or earlier | Resume from checkpoints, not by replaying the conversation | |
| [0004](0004-a-producer-and-a-director-per-scene.md) | Oct 19 or earlier | A producer and a director per scene, following Creatify's published producer, director and critic design | 0005, [0024](0024-one-agent-makes-the-whole-ad.md) |
| [0005](0005-one-agent-first.md) | Oct 19 or earlier | One agent first; directors only if measured | (extended by 0010) |
| [0006](0006-owner-pasted-page-text-is-the-page.md) | Oct 20 | Text the shop owner pastes counts as the page | |
| [0007](0007-videos-read-with-the-planners-own-prompt.md) | Oct 20 | Page videos are read by a separate call with the planner's own prompt | 0009 |
| [0008](0008-clip-judge-asks-once.md) | Oct 22 | The clip judge asks each check once | |
| [0009](0009-videos-watched-whole-by-the-watcher.md) | Oct 29 | Page videos are watched whole, not read as thinned frames | 0020 |
| [0010](0010-one-agent-after-the-first-clip.md) | Oct 29 | One agent after the first clip too; looking at pictures is a sub-call that answers in words. It replaced the Oct 16 decider, which had no page of its own | 0021 (sub-call), [0024](0024-one-agent-makes-the-whole-ad.md) (split) |
| [0011](0011-one-agent-per-broll-scene.md) | Nov 3 | One agent per B-roll scene, with eyes, that picks its photos, draws the starting picture, gets it checked and films it; the owner's words reach it as the producer's instruction plus quotes code has checked | [0024](0024-one-agent-makes-the-whole-ad.md) |
| [0012](0012-every-scene-made-with-h3.md) | Nov 3 | Every scene made by its scene agent with H3 speaking the line; HeyGen and Inworld retired | 0014 (word-check decisions only), [0024](0024-one-agent-makes-the-whole-ad.md) (scene ownership) |
| [0013](0013-more-broll-whole-clips.md) | Nov 6 | Middle scenes B-roll by default, at least one B-roll scene per ad, talking scenes in different styles and product states, the lens only first or last; silent B-roll shots over her voice turned down | 0022 (scene order) |
| [0014](0014-script-captions-without-word-check.md) | Nov 14 | Remove the clip word check; captions always show the script, timed from the transcript | |
| [0015](0015-code-counts-tries-for-asked-changes.md) | Nov 24 | The producer identifies asked changes and code counts tries per scene | |
| [0016](0016-producer-sees-the-product-photos.md) | Nov 27 | The producer is given the page text and sees the product photos as real pictures; looks stay for everything else | 0018 (photo cap and display), 0021 (other media), 0022 (ad styles) |
| [0018](0018-show-the-producer-the-product-library.md) | Nov 30 | The Producer sees numbered library sheets and video notes, with a budget for older pictures | 0021 (picture budget) |
| [0020](0020-watch-product-videos-on-gpt.md) | Nov 30 | The watcher sees time-labelled frames with the transcript on the clip judge's GPT route | |
| [0021](0021-producer-sees-media-directly.md) | Nov 30 | The Producer sees requested pictures and time-labelled clip frames in its own conversation | |
| [0022](0022-one-checked-plan-form.md) | Dec 1 | The Producer writes one checked plan form for mixed scenes | |
| [0023](0023-read-one-link-before-the-producer-turn.md) | Dec 1 | Read one product link directly and give the owner a fast first reply before the Ideas card | |
| [0024](0024-one-agent-makes-the-whole-ad.md) | Dec 2 | The Producer plans, makes and edits the whole ad through background scene steps | |
| [0025](0025-run-the-producer-on-claude-opus.md) | Dec 6 | The Producer runs on Claude Opus 5.5 | [0026](0026-keep-the-producer-conversation-append-only.md) (conversation handling) |
| [0026](0026-keep-the-producer-conversation-append-only.md) | Dec 6 | The Producer adds to its conversation between Claude summaries | |
| [0027](0027-no-limit-on-tool-calls-per-owner-message.md) | Dec 7 | No limit on the Producer's tool calls per owner message | |
| [0028](0028-silent-clips-play-to-the-kept-end.md) | Dec 9 | Silent clips play to the end the Producer kept; music never moves a cut | Added to by [0068](0068-tell-the-beats-and-let-the-producer-pick-every-cut.md) |
| [0029](0029-real-photo-first-for-product-only-shots.md) | Dec 9 | Product-only shots start from the shop photo that shows them; a plain photo gets a new place; reverses #1142's push | |
| [0030](0030-one-look-line-per-product.md) | Dec 10 | One look line per product, written by code from the real photos, added to every product drawing | |
| [0031](0031-wide-guide-picture-then-each-shot-at-full-size.md) | Dec 10 | The wide picture is a guide; each product shot is drawn alone at full size | [0037](0037-draw-a-product-shot-bare-first-with-no-wide-guide.md) |
| [0032](0032-code-redraws-the-product-patch-on-a-product-flag.md) | Dec 11 | Code redraws the product's patch on a product flag | |
| [0033](0033-refuse-an-unpinned-clip-of-a-small-tiny-product.md) | Dec 11 | An unpinned clip of a tiny product small in the frame is refused | |
| [0034](0034-refuse-an-unpinned-clip-of-the-shops-real-product.md) | Dec 13 | An unpinned clip of a picture holding the shop's real product is refused | [0046](0046-advise-a-fixed-last-frame-for-the-real-product.md) |
| [0035](0035-paste-the-shops-real-product-into-drawn-scenes.md) | Dec 13 | The shop's real product is pasted into drawn scenes, never only drawn | |
| [0036](0036-paste-the-real-product-by-default.md) | Dec 14 | Paste the real product by default | [0038](0038-take-paste-by-default-off-main.md) |
| [0037](0037-draw-a-product-shot-bare-first-with-no-wide-guide.md) | Dec 14 | A drawn product shot is drawn bare first, with no wide guide picture | |
| [0038](0038-take-paste-by-default-off-main.md) | Dec 14 | Paste by default taken off main; the bare-first drawing stays | Supersedes 0036 |
| [0039](0039-old-pictures-leave-the-producers-chat-on-bedrock.md) | Dec 15 | Old pictures leave the Producer's chat where pictures go inside the request | Amends 0026 |
| [0040](0040-draw-pictures-on-image-2-6-with-azure-on-2-5.md) | Dec 16 | Pictures are drawn on gpt-image-2.6-sunburst; the Azure money fallback stays on 2.5 | [0071](0071-draw-pictures-on-azure-first.md), in part |
| [0072](0072-the-app-opens-another-products-chat.md) | Dec 30 | The app opens another product's chat by itself and moves the shop there; no shop is told to start one | |
| [0073](0073-staff-charge-a-card-on-any-day.md) | Dec 31 | Staff charge one shop's card on any day with one button; "nothing for at least 14 days" is a promise in words, not a check | |
| [0041](0041-give-model-facts-before-the-producer-writes.md) | Dec 16 | Give model facts before writing and start product shots from the photo chosen in the plan | |
| [0042](0042-tell-the-producer-how-people-are-written-at-four-moments.md) | Dec 17 | Tell the Producer how people are written at four moments | |
| [0044](0044-plan-product-shots-from-real-pictures.md) | Dec 18 | Plan product shots from real pictures first and explain the five ways to make a shot | Extends 0041 |
| [0045](0045-tell-where-real-pictures-cut-off-the-product.md) | Dec 19 | Tell where real pictures cut off the product before filming | |
| [0046](0046-advise-a-fixed-last-frame-for-the-real-product.md) | Dec 19 | Advise a fixed last frame when the shot can use one | Supersedes 0034 |
| [0050](0050-repair-a-drawn-product-part-from-one-photo.md) | Dec 19 | Repair a drawn product part from one photo | |
| [0051](0051-the-app-places-the-end-card.md) | Dec 20 | The app places the end card; a part changes only with the owner's words | |
| [0052](0052-draw-new-when-asked-to-draw.md) | Dec 22 | Draw a new picture when the Producer asks for one; draw around a real picture only when it asks | Amends 0047 |
| [0053](0053-write-the-story-first-and-pick-pictures-at-the-plan.md) | Dec 22 | The Producer writes the ideas story first and gives shots their pictures at the plan | [0062](0062-build-every-story-on-the-buyers-want.md), in part |
| [0054](0054-find-a-shops-product-page-by-web-search.md) | Dec 22 | A shop's product page is found by AI web search, checked by code, with the shop's own list as backup | |
| [0055](0055-a-shops-own-link-opens-its-account-without-a-password.md) | Dec 22 | A shop's own link signs any browser into the one account it made, with no password, and into no other | |
| [0056](0056-one-automatic-email-only-and-code-decides-if-it-goes.md) | Dec 22 | The reply to a clear yes is the only email sent to a shop without Julian, and code, not the model, decides if it goes | [0070](0070-a-silent-shop-gets-one-follow-up-by-itself.md), in part |
| [0057](0057-an-email-to-a-shop-waits-as-a-draft-and-code-puts-its-links-in.md) | Dec 22 | Every other email waits as a draft for Julian; a model writes the words, code puts in the links, and Julian picks between chats | [0060](0060-julian-steers-a-draft-with-a-note-per-shop.md), in part |
| [0058](0058-one-ad-by-itself-for-a-shop-that-wants-its-video.md) | Dec 22 | A shop that wants its video and starts no ad in 10 minutes gets one made by itself, once ever; it waits on To send | |
| [0059](0059-two-products-shown-together-are-one-product-with-two-pieces.md) | Dec 22 | A second product page joins the chat's one product as a second piece, so both get every photo, look and check the product gets | |
| [0060](0060-julian-steers-a-draft-with-a-note-per-shop.md) | Dec 23 | Julian tells AdForge what to change in one shop's email; notes beat rules, rules beat his sent emails, and a saved rule reaches the waiting drafts | |
| [0061](0061-the-file-goes-only-to-shops-with-a-card.md) | Dec 24 | Only a shop with a card downloads its ads; everyone else watches, with a preview mark Julian can turn on | |
| [0062](0062-build-every-story-on-the-buyers-want.md) | Dec 25 | Every story is built on the buyer's want, what is special is the proof inside it, and every story shot has the product in use | Amends 0053; amended by [0064](0064-a-storys-length-comes-from-its-parts.md) |
| [0063](0063-a-person-asks-for-the-card.md) | Dec 25 | Every offer box opens with a note from Julian asking for the card himself, because the problem is trust, not price | |
| [0064](0064-a-storys-length-comes-from-its-parts.md) | Dec 25 | A story's length comes from its parts, every shot changes something, and the feeling shows in what someone does after the change | Amends 0062; amended by [0065](0065-decide-what-is-missed-and-why-to-buy-before-the-story.md) |
| [0065](0065-decide-what-is-missed-and-why-to-buy-before-the-story.md) | Dec 26 | What the buyer misses and why to buy at this price are decided before the story, and each shot says what it is for before it is written | Amends 0064 |
| [0066](0066-fold-activity-when-it-is-read-never-when-it-is-stored.md) | Dec 26 | Everything a shop does is stored as it happened and joined only when read; typed words, copied text and file names are never kept | |
| [0067](0067-a-link-sent-to-the-wrong-shop-is-told-and-locks-on-a-press.md) | Dec 29 | One shop's link in an email to another is told to Julian; only his press locks the link or writes the right email | |
| [0068](0068-tell-the-beats-and-let-the-producer-pick-every-cut.md) | Dec 29 | The app finds the music's beats and tells them, and the Producer picks every cut; the clothes ad takes the try-on's place in new chats | Adds to [0028](0028-silent-clips-play-to-the-kept-end.md); amended by [0069](0069-tell-the-clothes-ad-longer-shots-and-keep-the-apps-floor.md) |
| [0069](0069-tell-the-clothes-ad-longer-shots-and-keep-the-apps-floor.md) | Dec 30 | The clothes ad has 6 or 7 shots and the Producer is told none plays under 1.5 seconds; the app's floor stays 1 second | Amends [0068](0068-tell-the-beats-and-let-the-producer-pick-every-cut.md) |
| [0070](0070-a-silent-shop-gets-one-follow-up-by-itself.md) | Dec 30 | A shop silent after its video gets one follow-up by itself, with fixed words and code deciding when | |
| [0071](0071-draw-pictures-on-azure-first.md) | Dec 30 | Pictures are drawn on Azure first (2.6, then 2.5); OpenAI draws only for shop owners' accounts, or after Azure's safety filter refused | Replaces [0040](0040-draw-pictures-on-image-2-6-with-azure-on-2-5.md) in part |

All dates are 2026. "Since" is when the page first appears in this repository. The repository's
history starts on Oct 19, so a decision made before then shows "Oct 19 or earlier".

## Adding one

Write a decision page only when the decision is hard to undo, would puzzle a later reader, and came
from a real choice between options. Give it the next number and add its line here. On the page,
say what we saw, what we decided, what we turned down and why, what would change our mind, and what
it changes in the app. When it replaces an earlier page, say so at the top of both.
